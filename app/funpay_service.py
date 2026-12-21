"""Связка FunPay ↔ Telegram: сообщения, заказы, /ТЗ, /человек, поднятие лотов."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections import defaultdict
from io import BytesIO
from typing import Any
from urllib.parse import urljoin

import aiohttp

from funpaybotengine import Bot as FunPayBot
from funpaybotengine import Dispatcher as FunPayDispatcher
from funpaybotengine.dispatching.events import NewSaleEvent
from funpaybotengine.exceptions import BotUnauthenticatedError, UnauthorizedError
from funpaybotengine.runner.config import RunnerConfig
from funpaybotengine.types import Message, MessageType, SubcategoryType

from .commands import parse_command
from .config import Config
from .db import ChatState, Database
from .notifier import TelegramNotifier
from . import texts
from .utils import chat_link, render, split_for_funpay

logger = logging.getLogger(__name__)

_DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:140.0) Gecko/20100101 Firefox/140.0"
)


class FunPayNotConnected(RuntimeError):
    """FunPay-клиент ещё не авторизован."""


_RUNNER_FAILED_MESSAGE = "Failed to collect events"
_RUNNER_RECOVERED_MESSAGE = "Connection established. Continuing collecting events."


def _runner_log_action(message: str) -> str | None:
    """Определить, означает ли сообщение лога runner'а потерю/восстановление связи."""
    if _RUNNER_FAILED_MESSAGE in message:
        return "down"
    if _RUNNER_RECOVERED_MESSAGE in message:
        return "up"
    return None


class _RunnerOutageLogHandler(logging.Handler):
    """Ловит сетевые сбои внутри runner'а: без этого они видны только в логах.

    Runner сам ретраит сетевые ошибки и не отдаёт их как события, поэтому
    уведомление владельцу делаем по его логу. Повторы гасит FunPayService.
    """

    def __init__(self, service: "FunPayService") -> None:
        super().__init__(level=logging.WARNING)
        self._service = service

    def emit(self, record: logging.LogRecord) -> None:
        try:
            action = _runner_log_action(record.getMessage())
            if action is None:
                return
            coro = (
                self._service._notify_connection_lost()
                if action == "down"
                else self._service._notify_connection_restored()
            )
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                coro.close()
                return
            loop.create_task(coro, name=f"funpay-outage-{action}")
        except Exception:  # noqa: BLE001
            pass


class FunPayService:
    def __init__(self, config: Config, db: Database, notifier: TelegramNotifier) -> None:
        self.config = config
        self.db = db
        self.notifier = notifier

        self._bot: FunPayBot | None = None
        self._dispatcher: FunPayDispatcher | None = None
        self._ready = False
        self._stop_event = asyncio.Event()
        self._event_lock = asyncio.Lock()
        self._raise_lock = asyncio.Lock()
        self._last_error_notice_at = 0.0
        # Флаг хранится в БД: если процесс перезапустится во время аварии,
        # владелец не получит повторное сообщение.
        self._outage_notified = self.db.get_kv("funpay_outage_notified") == "1"
        self._missing_key_notified = False
        # Кэш «этот чат про Minecraft?»: ключ — chat_id, значение — (in_scope, время).
        self._scope_cache: dict[str, tuple[bool, float]] = {}

        if config.funpay_golden_key:
            self._bot = self._create_bot()
            self._dispatcher = self._create_dispatcher()

    # ------------------------------------------------------------------ setup
    def _create_bot(self) -> FunPayBot:
        headers: dict[str, str] | None = None
        if self.config.funpay_user_agent:
            headers = {"User-Agent": self.config.funpay_user_agent.strip()}
        return FunPayBot(
            golden_key=self.config.funpay_golden_key or "",
            proxy=self.config.funpay_proxy,
            default_headers=headers,
        )

    def _create_dispatcher(self) -> FunPayDispatcher:
        dp = FunPayDispatcher()

        @dp.on_new_message()
        async def on_message(message: Message) -> None:  # noqa: ANN202
            async with self._event_lock:
                await self._handle_message(message)

        @dp.on_new_sale()
        async def on_new_sale(event: NewSaleEvent) -> None:  # noqa: ANN202
            async with self._event_lock:
                await self._handle_new_sale(event)

        @dp.on_error()
        async def on_error(exception: Exception, on_event: Any = None) -> None:  # noqa: ANN202
            await self._handle_funpay_error(exception, on_event)

        @dp.on_unauthenticated()
        async def on_unauthenticated(delay: float | None = None) -> None:  # noqa: ANN202
            self._ready = False
            await self._notify_connection_lost(unauthorized=True)

        @dp.on_authenticated()
        async def on_authenticated() -> None:  # noqa: ANN202
            self._ready = True
            await self._notify_connection_restored()

        return dp

    @property
    def is_ready(self) -> bool:
        return self._ready and self._bot is not None

    @property
    def bot(self) -> FunPayBot | None:
        return self._bot

    @property
    def funpay_username(self) -> str | None:
        if self._bot is None:
            return None
        try:
            return self._bot.username
        except Exception:  # noqa: BLE001
            return None

    # ---------------------------------------------------------------- startup
    async def _notify_missing_key(self) -> None:
        if self._missing_key_notified:
            return
        self._missing_key_notified = True
        logger.error(
            "FUNPAY_GOLDEN_KEY не задан — FunPay-часть не запущена. "
            "Telegram-бот продолжит работу."
        )
        await self.notifier.notify_text(
            "⚠️ Не задан FUNPAY_GOLDEN_KEY. "
            "Добавьте его в переменные окружения и перезапустите бота.",
            with_keyboard=False,
        )

    async def _wait_or_stop(self, seconds: float) -> bool:
        """Подождать seconds; вернуть True, если пора остановиться."""
        try:
            await asyncio.wait_for(self._stop_event.wait(), timeout=seconds)
            return True
        except asyncio.TimeoutError:
            return False

    async def run(self) -> None:
        if self._bot is None or self._dispatcher is None:
            await self._notify_missing_key()
            return

        runner_config = RunnerConfig(
            interval=self.config.funpay_poll_interval,
            on_unauthenticated_error_policy="event",
        )
        runner_log = logging.getLogger("funpaybotengine.runner")
        monitor = _RunnerOutageLogHandler(self)
        runner_log.addHandler(monitor)

        # Повторяем инициализацию/прослушивание при сбоях сети, чтобы бот
        # восстановился сам, без ручного перезапуска.
        try:
            while not self._stop_event.is_set():
                try:
                    await self._bot.update()
                    if self._stop_event.is_set():
                        break
                    logger.info(
                        "FunPay подключён: username=%s user_id=%s",
                        self.funpay_username,
                        self._bot.userid if self.funpay_username else "?",
                    )
                    self._ready = True
                    await self._notify_connection_restored()
                    await self._bot.listen_events(self._dispatcher, config=runner_config)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    logger.exception("Ошибка FunPay-сервиса")
                    self._ready = False
                    if self._stop_event.is_set():
                        break
                    # listen_events сам обрабатывает большинство сетевых ошибок;
                    # сюда попадают в основном критические сбои.
                    await self._notify_connection_error(exc)
                    if await self._wait_or_stop(60):
                        break
                    continue
                finally:
                    self._ready = False

                # listen_events завершился без исключения.
                if self._stop_event.is_set():
                    break
                # Если прослушивание неожиданно завершилось — перезапускаем через минуту.
                if await self._wait_or_stop(60):
                    break
        finally:
            runner_log.removeHandler(monitor)

    async def stop(self) -> None:
        self._stop_event.set()
        self._ready = False
        if self._bot is not None:
            with contextlib.suppress(RuntimeError):
                await self._bot.stop_listening()

    @staticmethod
    def _is_auth_error(exc: Exception) -> bool:
        return (
            isinstance(exc, (UnauthorizedError, BotUnauthenticatedError))
            or "Unauthorized" in type(exc).__name__
            or "Unauthenticated" in type(exc).__name__
        )

    async def _notify_connection_error(self, exc: Exception) -> None:
        await self._notify_connection_lost(exc)

    async def _notify_connection_lost(
        self,
        exc: Exception | None = None,
        *,
        unauthorized: bool = False,
    ) -> None:
        """Сообщить о потере связи один раз до её восстановления."""
        if self._outage_notified:
            logger.info("Уведомление о потере связи уже было отправлено — повтор пропущен")
            return
        if unauthorized or (exc is not None and self._is_auth_error(exc)):
            reason = "FunPay не принял golden_key — сессия устарела или была заменена."
        else:
            reason = "Не удалось подключиться к FunPay. Проверьте интернет/прокси."
        text = texts.NOTIFY_FUNPAY_LOST.format(reason=reason)
        if exc is not None:
            text = f"{text}\nОшибка: {_short_error(exc)}"
        self._outage_notified = True
        with contextlib.suppress(Exception):
            self.db.set_kv("funpay_outage_notified", "1")
        try:
            await self.notifier.notify_text(text, with_keyboard=False)
        except Exception:
            logger.exception("Не удалось отправить уведомление о потере связи FunPay")

    async def _notify_connection_restored(self) -> None:
        """Сообщить о восстановлении связи один раз после потери."""
        if not self._outage_notified:
            return
        self._outage_notified = False
        with contextlib.suppress(Exception):
            self.db.set_kv("funpay_outage_notified", None)
        try:
            await self.notifier.notify_text(texts.NOTIFY_FUNPAY_RECOVERED, with_keyboard=False)
        except Exception:
            logger.exception("Не удалось отправить уведомление о восстановлении связи FunPay")

    async def _notify_error(self, text: str, cooldown: float = 60.0) -> None:
        if self._outage_notified:
            logger.info("Уведомление об ошибке подавлено: связь FunPay не восстановлена")
            return
        now = time.time()
        if now - self._last_error_notice_at < cooldown:
            logger.info("Уведомление об ошибке подавлено (cooldown): %s", text)
            return
        self._last_error_notice_at = now
        await self.notifier.notify_text(text, with_keyboard=False)

    async def _handle_funpay_error(self, exception: Exception, on_event: Any = None) -> None:
        logger.exception(
            "Ошибка при обработке события FunPay (%s)",
            type(on_event).__name__ if on_event is not None else "unknown",
            exc_info=exception,
        )
        if self._is_auth_error(exception):
            self._ready = False
            await self._notify_connection_lost(exception)
        else:
            await self._notify_error(
                texts.NOTIFY_FUNPAY_ERROR.format(error=_short_error(exception)),
                cooldown=60,
            )

    # ------------------------------------------------------------- FunPay I/O
    def _coerce_chat_id(self, chat_id: str | int) -> int | str:
        value = str(chat_id).strip()
        return int(value) if value.isdigit() else value

    def _require_bot(self) -> FunPayBot:
        if self._bot is None or not self._ready:
            raise FunPayNotConnected("FunPay ещё не подключён")
        return self._bot

    async def _send_text(self, chat_id: str | int, text: str, *, enforce_whitespaces: bool = False) -> None:
        bot = self._require_bot()
        chunks = split_for_funpay(text)
        for chunk in chunks:
            await bot.send_message(
                chat_id=self._coerce_chat_id(chat_id),
                text=chunk,
                enforce_whitespaces=enforce_whitespaces,
            )

    async def _send_typed_text(self, chat_id: str | int, text: str) -> None:
        await self._send_text(chat_id, text, enforce_whitespaces=True)

    async def send_owner_text(self, chat_id: str | int, text: str) -> None:
        await self._send_text(chat_id, text, enforce_whitespaces=False)
        self.db.record_owner_message(chat_id)

    async def send_owner_image(self, chat_id: str | int, image: bytes) -> None:
        bot = self._require_bot()
        await bot.send_message(
            chat_id=self._coerce_chat_id(chat_id),
            image=BytesIO(image),
        )
        self.db.record_owner_message(chat_id)

    # -------------------------------------------------------------- messages
    async def _handle_message(self, message: Message) -> None:
        chat_id = message.chat_identifier
        if chat_id is None:
            return
        cid = str(chat_id)
        now = time.time()
        state = self.db.get_chat_state(cid)

        is_owner = await self._resolve_is_owner(message, state)
        self.db.update_chat_state(cid, last_sender="owner" if is_owner else "buyer")
        if is_owner:
            self.db.record_owner_message(cid, now)
            return

        # Служебные сообщения FunPay (оплата, закрытие заказа и т.п.) обрабатываются
        # отдельными событиями; в обычном чате они не должны запускать автоответ.
        if getattr(message.meta, "type", None) is not MessageType.NON_SYSTEM:
            return

        if not self.db.claim_message(message.id):
            return

        # Истёкшее ТЗ не должно влиять на новые сообщения.
        if state is not None and state.tz_mode and self._tz_expired(state, now):
            self.db.update_chat_state(
                cid,
                tz_mode=None,
                tz_started_at=None,
                tz_updated_at=None,
                tz_confirmed=False,
            )
            state = self.db.get_chat_state(cid)

        buyer = message.sender_username or (state.username if state else None) or "покупатель"
        first_buyer_message = state is None or state.last_buyer_message_at is None
        if not await self._chat_in_scope(cid, buyer):
            logger.info("Чат %s вне Minecraft — сообщение пропущено", cid)
            return
        preview = message.text or ("🖼 Изображение" if message.image_url else "")
        self.db.record_buyer_message(cid, message.sender_username, preview, now)

        text = (message.text or "").strip()
        command = parse_command(text) if text else None
        if command is not None:
            await self._handle_command(message, command, cid, buyer)
            return

        if state is not None and state.tz_mode:
            await self._handle_tz_content(message, cid, buyer, state, text)
            return

        await self._forward_normal(message, cid, buyer, text)
        await self._maybe_auto_reply(cid, buyer, now, first_contact=first_buyer_message)

    async def _resolve_is_owner(self, message: Message, state: ChatState | None) -> bool:
        uid = None
        if self._bot is not None:
            with contextlib.suppress(Exception):
                uid = self._bot.userid
        if message.sender_id is not None and uid is not None:
            return message.sender_id == uid
        with contextlib.suppress(Exception):
            if await message.is_sent_by_bot():
                return True
        if message.sender_id is not None:
            return False
        if state is not None and state.last_sender is not None:
            return state.last_sender == "owner"
        return False

    # ------------------------------------------------------------- scope
    @staticmethod
    def _is_minecraft_text(text: str | None) -> bool:
        value = (text or "").casefold()
        return "minecraft" in value or "майнкрафт" in value

    def _remember_chat_scope(self, cid: str, in_scope: bool) -> None:
        self._scope_cache[cid] = (in_scope, time.time())

    async def _buyer_scope(self, buyer: str | None) -> bool | None:
        """Вернуть True/False для известной истории заказов, None — если неизвестно."""
        if self._bot is None or not buyer or buyer == "покупатель":
            return None
        try:
            batch = await self._bot.get_sales(buyer_username_filter=buyer)
        except Exception:  # noqa: BLE001
            logger.exception("Не удалось определить категорию чата покупателя %s", buyer)
            return None
        orders = list(getattr(batch, "orders", ()) or ())
        orders.sort(
            key=lambda order: getattr(order, "timestamp", 0) or 0,
            reverse=True,
        )
        for order in orders:
            category_text = (getattr(order, "category_text", "") or "").strip()
            if category_text:
                return self._is_minecraft_text(category_text)
        return None

    async def _chat_in_scope(self, cid: str, buyer: str | None) -> bool:
        cached = self._scope_cache.get(cid)
        if cached is not None and time.time() - cached[1] < 300:
            return cached[0]
        scope = await self._buyer_scope(buyer)
        # Если истории заказов нет (например, кастомный запрос), не теряем чат:
        # считаем его потенциально Minecraft. После первого заказа фильтр уточнится.
        in_scope = True if scope is None else scope
        self._remember_chat_scope(cid, in_scope)
        return in_scope

    def _tz_expired(self, state: ChatState, now: float) -> bool:
        last = state.tz_updated_at or state.tz_started_at
        return last is None or (now - last) > self.config.tz_session_ttl_seconds

    async def _handle_command(self, message: Message, command: Any, cid: str, buyer: str) -> None:
        if command.name == "human":
            await self.notifier.notify_text(
                texts.NOTIFY_HUMAN_CALLED.format(
                    buyer=buyer,
                    chat_link=chat_link(cid),
                ),
                funpay_chat_id=cid,
            )
            await self._send_typed_text(cid, self.config.human_buyer_text)
            return

        if command.name == "tz":
            await self._handle_tz_command(message, cid, buyer, command.payload)
            return

        if command.name == "done":
            await self._handle_tz_done(cid, buyer)
            return

    async def _handle_tz_command(self, message: Message, cid: str, buyer: str, payload: str) -> None:
        now = time.time()
        state = self.db.get_chat_state(cid)
        # /ТЗ после уже подтверждённого ТЗ начинаем новый цикл (например, новый заказ).
        # Если ТЗ только начато и подтверждения ещё не было — продолжаем его.
        if state is None or not state.tz_mode or state.tz_confirmed:
            self.db.update_chat_state(
                cid,
                tz_mode="waiting",
                tz_started_at=now,
                tz_updated_at=now,
                tz_confirmed=False,
            )
            state = self.db.get_chat_state(cid)
            started_new = True
        else:
            self.db.update_chat_state(cid, tz_updated_at=now)
            state = self.db.get_chat_state(cid)
            started_new = False

        if payload:
            # Текст после /ТЗ — первая часть ТЗ либо дополнение.
            await self._handle_tz_content(message, cid, buyer, state, payload)
        elif started_new:
            await self._send_typed_text(cid, self.config.tz_start_text)
        else:
            # Уже в режиме ТЗ — просто ждём следующие сообщения.
            await self._send_typed_text(cid, self.config.tz_start_text)

    async def _handle_tz_content(
        self,
        message: Message,
        cid: str,
        buyer: str,
        state: ChatState | None,
        text: str,
    ) -> None:
        now = time.time()
        is_addition = bool(state and state.tz_confirmed)
        await self._forward_tz_item(message, cid, buyer, text, is_addition=is_addition)
        self.db.update_chat_state(
            cid,
            tz_mode="collecting",
            tz_confirmed=True,
            tz_updated_at=now,
        )
        if not is_addition:
            await self._send_typed_text(cid, self.config.tz_accepted_text)

    async def _handle_tz_done(self, cid: str, buyer: str) -> None:
        state = self.db.get_chat_state(cid)
        if state is None or not state.tz_mode:
            await self._send_typed_text(cid, self.config.tz_not_active_text)
            return
        if not state.tz_confirmed:
            await self._send_typed_text(cid, self.config.tz_empty_done_text)
            return
        self.db.update_chat_state(
            cid,
            tz_mode=None,
            tz_started_at=None,
            tz_updated_at=None,
            tz_confirmed=False,
        )
        await self.notifier.notify_text(
            texts.NOTIFY_TZ_DONE.format(buyer=buyer, chat_id=cid),
            funpay_chat_id=cid,
        )
        await self._send_typed_text(cid, self.config.tz_done_text)

    async def _maybe_auto_reply(
        self,
        cid: str,
        buyer: str,
        now: float,
        *,
        first_contact: bool,
    ) -> None:
        # Приветствие — только на первое сообщение покупателя в чате.
        if not self.config.auto_reply_enabled or not first_contact:
            return
        state = self.db.get_chat_state(cid)
        if state is None or state.tz_mode:
            return
        if state.last_auto_reply_at is not None:
            return
        if state.last_owner_message_at is not None:
            if now - state.last_owner_message_at < self.config.owner_activity_grace_seconds:
                return
        text = render(
            self.config.auto_reply_text,
            buyer=buyer,
            seller=self.config.funpay_username,
        )
        try:
            await self._send_typed_text(cid, text)
        except Exception:
            logger.exception("Не удалось отправить автоответ в чат %s", cid)
            return
        self.db.set_last_auto_reply(cid, now)

    # ----------------------------------------------------------- forwarding
    async def _forward_normal(self, message: Message, cid: str, buyer: str, text: str) -> None:
        if message.image_url:
            await self._forward_image(
                message.image_url,
                caption=(
                    texts.NOTIFY_NEW_IMAGE_WITH_TEXT.format(buyer=buyer, chat_id=cid, text=text)
                    if text
                    else texts.NOTIFY_NEW_IMAGE.format(
                        buyer=buyer, chat_id=cid, chat_link=chat_link(cid)
                    )
                ),
                cid=cid,
            )
            if text:
                await self.notifier.notify_text(
                    texts.NOTIFY_NEW_MESSAGE.format(buyer=buyer, chat_id=cid, text=text),
                    funpay_chat_id=cid,
                )
            return
        if not text:
            return
        await self.notifier.notify_text(
            texts.NOTIFY_NEW_MESSAGE.format(buyer=buyer, chat_id=cid, text=text),
            funpay_chat_id=cid,
        )

    async def _forward_tz_item(
        self,
        message: Message,
        cid: str,
        buyer: str,
        text: str,
        *,
        is_addition: bool,
    ) -> None:
        if message.image_url:
            caption = texts.NOTIFY_TZ_IMAGE.format(buyer=buyer, chat_id=cid)
            if is_addition:
                caption = "🖼 ТЗ (дополнение): изображение от " + buyer + " · чат " + cid
            await self._forward_image(message.image_url, caption=caption, cid=cid)
            if text:
                await self.notifier.notify_text(
                    (texts.NOTIFY_TZ_ADDITION if is_addition else texts.NOTIFY_TZ_ITEM).format(
                        buyer=buyer, chat_id=cid, text=text
                    ),
                    funpay_chat_id=cid,
                )
            return
        template = texts.NOTIFY_TZ_ADDITION if is_addition else texts.NOTIFY_TZ_ITEM
        await self.notifier.notify_text(
            template.format(buyer=buyer, chat_id=cid, text=text),
            funpay_chat_id=cid,
        )

    async def _forward_image(self, image_url: str, *, caption: str, cid: str) -> None:
        image = await self._download_image(image_url)
        if image is not None:
            await self.notifier.notify_photo(image, caption, funpay_chat_id=cid)
        else:
            await self.notifier.notify_text(
                caption + f"\n\nНе удалось скачать изображение. Открыть чат: {chat_link(cid)}",
                funpay_chat_id=cid,
            )

    async def _download_image(self, image_url: str) -> bytes | None:
        if not image_url:
            return None
        url = urljoin("https://funpay.com/", image_url)
        headers: dict[str, str] = {
            "User-Agent": self.config.funpay_user_agent or _DEFAULT_USER_AGENT,
        }
        cookies: dict[str, str] = {}
        bot = self._bot
        if bot is not None:
            with contextlib.suppress(Exception):
                cookies["golden_key"] = bot.golden_key
            with contextlib.suppress(Exception):
                cookies["PHPSESSID"] = bot.phpsessid
            with contextlib.suppress(Exception):
                if bot.golden_seal:
                    cookies["golden_seal"] = bot.golden_seal
        try:
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=30)
            ) as session:
                async with session.get(url, headers=headers, cookies=cookies) as response:
                    if response.status != 200:
                        logger.warning("FunPay image HTTP %s: %s", response.status, url)
                        return None
                    content_type = response.headers.get("Content-Type", "")
                    if not content_type.lower().startswith("image/"):
                        logger.warning("FunPay image has unexpected Content-Type %r", content_type)
                        return None
                    data = await response.read()
                    if len(data) > 15 * 1024 * 1024:
                        logger.warning("FunPay image is too large (%s bytes)", len(data))
                        return None
                    return data
        except Exception:
            logger.exception("Не удалось скачать изображение из FunPay")
            return None

    # ----------------------------------------------------------------- orders
    async def _handle_new_sale(self, event: NewSaleEvent) -> None:
        message = event.message
        chat_id = message.chat_identifier
        if chat_id is None:
            return
        cid = str(chat_id)

        if not self.db.claim_message(message.id):
            return

        buyer = message.meta.buyer_username or ""
        order_name = message.meta.order_desc or "Заказ на ресурспак"
        order_id = message.meta.order_id or ""
        preview = None
        try:
            preview = await event.get_order_preview()
            if preview is not None:
                order_name = preview.title or order_name
                buyer = preview.counterparty.username or buyer
        except Exception:
            logger.exception("Не удалось получить данные заказа %s", order_id)

        if preview is not None:
            category_text = (getattr(preview, "category_text", "") or "").strip()
            if category_text:
                in_scope = self._is_minecraft_text(category_text)
                self._remember_chat_scope(cid, in_scope)
                if not in_scope:
                    logger.info(
                        "Заказ %s вне Minecraft (%s) — пропускаю",
                        order_id,
                        category_text,
                    )
                    return

        if not buyer:
            state = self.db.get_chat_state(cid)
            buyer = (state.username if state and state.username else None) or "покупатель"

        if not order_id:
            order_id = "—"
        await self.notifier.notify_text(
            texts.NOTIFY_NEW_SALE.format(
                order_name=order_name,
                buyer=buyer,
                chat_link=chat_link(cid),
            ),
            funpay_chat_id=cid,
        )

        greeting = render(
            self.config.order_accept_text,
            buyer=buyer,
            order_name=order_name,
        )
        if greeting.strip():
            await self._send_typed_text(cid, greeting)
            self.db.set_last_auto_reply(cid, time.time())
            self.db.update_chat_state(cid, username=buyer)

    # ------------------------------------------------------------------ raise
    def _raise_result_text(self, lines: list[str]) -> str:
        return "\n".join(lines)

    async def raise_lots_now(self, *, notify: bool = True) -> str:
        async with self._raise_lock:
            try:
                result = await self._raise_all_lots()
            except Exception as exc:
                text = texts.NOTIFY_RAISE_FAILED.format(error=_short_error(exc))
                self.db.set_kv("last_raise_at", str(time.time()))
                self.db.set_kv("last_raise_result", text)
                if notify:
                    await self.notifier.notify_text(text, with_keyboard=False)
                raise
            self.db.set_kv("last_raise_at", str(time.time()))
            self.db.set_kv("last_raise_result", result)
            if notify:
                await self.notifier.notify_text(result, with_keyboard=False)
            return result

    async def _raise_all_lots(self) -> str:
        bot = self._require_bot()
        profile = await bot.get_profile_page(bot.userid)
        offers_by_type = profile.offers or {}
        offers = offers_by_type.get(SubcategoryType.OFFERS, {}) if offers_by_type else {}
        if not offers:
            return "Лотов для поднятия не найдено."

        categories = [c for c in await bot.storage.get_categories() if c is not None]

        def build_mapping() -> tuple[dict[int, int], dict[int, str]]:
            sub_to_cat: dict[int, int] = {}
            cat_names: dict[int, str] = {}
            for category in categories:
                cat_names[category.id] = category.full_name
                for subcategory in category.subcategories:
                    if subcategory.type is SubcategoryType.OFFERS:
                        sub_to_cat[subcategory.id] = category.id
            return sub_to_cat, cat_names

        sub_to_cat, cat_names = build_mapping()
        missing = [sid for sid in offers if int(sid) not in sub_to_cat]
        if missing:
            await self._bot.update()
            categories = [c for c in await bot.storage.get_categories() if c is not None]
            sub_to_cat, cat_names = build_mapping()

        grouped: dict[int, list[int]] = defaultdict(list)
        unmapped: list[int] = []
        for subcategory_id in offers:
            sid = int(subcategory_id)
            category_id = sub_to_cat.get(sid)
            if category_id is None:
                unmapped.append(sid)
            else:
                grouped[category_id].append(sid)

        lines: list[str] = []
        for category_id, subcategory_ids in grouped.items():
            name = cat_names.get(category_id, str(category_id))
            try:
                response = await bot.raise_offers(category_id, *subcategory_ids)
                if response.error:
                    lines.append(f"❌ {name}: {response.msg}")
                else:
                    lines.append(f"✅ {name}: {response.msg or 'поднято'}")
            except Exception as exc:  # noqa: BLE001
                lines.append(f"❌ {name}: {_short_error(exc)}")
        for sid in unmapped:
            lines.append(f"⚠️ Подкатегория {sid}: не найдена категория")
        if not lines:
            return "Нет подходящих категорий для поднятия лотов."
        return "📈 Результат поднятия лотов:\n" + "\n".join(lines)


def _short_error(exc: BaseException, limit: int = 400) -> str:
    text = f"{type(exc).__name__}: {exc}"
    return text if len(text) <= limit else text[: limit - 1] + "…"
