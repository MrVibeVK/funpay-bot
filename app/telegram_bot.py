"""Telegram-часть: уведомления владельцу и его команды."""

from __future__ import annotations

import logging
from datetime import datetime

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import Message as TgMessage, User as TgUser

from . import texts
from .config import Config
from .db import Database
from .funpay_service import FunPayNotConnected, FunPayService
from .notifier import TelegramNotifier
from .scheduler import next_run_at
from .utils import chat_link, render

logger = logging.getLogger(__name__)


def _is_owner_candidate(config: Config, db: Database, user: TgUser | None) -> bool:
    if user is None:
        return False
    if config.owner_telegram_id is not None:
        return user.id == config.owner_telegram_id
    bound = db.get_owner_chat_id()
    if bound is not None:
        return user.id == bound
    return (user.username or "").lower() == config.owner_telegram_username


def _ensure_owner_bound(config: Config, db: Database, user: TgUser | None) -> bool:
    if not _is_owner_candidate(config, db, user):
        return False
    assert user is not None
    if db.get_owner_chat_id() != user.id:
        db.set_owner_chat_id(user.id)
    return True


def _status_text(config: Config, db: Database, service: FunPayService) -> str:
    if config.funpay_golden_key is None:
        funpay = "❌ не настроен (нет FUNPAY_GOLDEN_KEY)"
    elif service.is_ready:
        funpay = f"✅ подключён как {service.funpay_username or config.funpay_username}"
    else:
        funpay = "⚠️ не подключён (смотрите логи бота)"

    owner_id = db.get_owner_chat_id() or config.owner_telegram_id
    lines = [
        "📊 Статус бота",
        f"FunPay: {funpay}",
        f"Автоответ: {'вкл' if config.auto_reply_enabled else 'выкл'} "
        f"(кулдаун {config.auto_reply_cooldown_seconds / 3600:g} ч, "
        f"пауза после ответа продавца {config.owner_activity_grace_seconds / 60:g} мин)",
        f"ТЗ: сессия живёт {config.tz_session_ttl_seconds / 60:g} мин после последнего сообщения",
        f"Пользователь FunPay для справок: {config.funpay_username}",
        f"Telegram владельца: {owner_id if owner_id else 'ещё не привязан'}",
        f"Часовой пояс: {config.timezone}",
    ]
    if config.auto_raise_enabled:
        nxt = next_run_at(datetime.now(config.tzinfo), config.auto_raise_time, config.tzinfo)
        lines.append(
            f"Автоподнятие лотов: вкл, ежедневно в {config.auto_raise_time.strftime('%H:%M')}, "
            f"следующее {nxt.strftime('%d.%m.%Y %H:%M')}"
        )
    else:
        lines.append("Автоподнятие лотов: выкл")
    last_result = db.get_kv("last_raise_result")
    if last_result:
        short = last_result if len(last_result) <= 700 else last_result[:699] + "…"
        lines.append("Последнее поднятие лотов:\n" + short)
    return "\n".join(lines)


def register_telegram_handlers(
    dp: Dispatcher,
    *,
    tg_bot: Bot,
    config: Config,
    db: Database,
    notifier: TelegramNotifier,
    service: FunPayService,
) -> None:
    def owner_ok(message: TgMessage) -> bool:
        result = _ensure_owner_bound(config, db, message.from_user)
        if not result:
            logger.debug("Игнорирую сообщение в Telegram от не-владельца")
        return result

    async def report_error(message: TgMessage, exc: Exception) -> None:
        logger.exception("Ошибка обработки Telegram-сообщения")
        detail = f"{type(exc).__name__}: {exc}"
        for secret in (config.telegram_bot_token, config.funpay_golden_key):
            if secret:
                detail = detail.replace(secret, "***")
        await message.answer(f"⚠️ Ошибка: {detail}")

    @dp.message(CommandStart(ignore_case=True, ignore_mention=True))
    async def cmd_start(message: TgMessage) -> None:
        if not owner_ok(message):
            return
        await message.answer(
            "✅ Бот на связи. Уведомления о сообщениях FunPay будут приходить сюда.\n\n"
            + texts.TG_HELP_TEXT
        )

    @dp.message(Command("help", "помощь", ignore_case=True, ignore_mention=True))
    async def cmd_help(message: TgMessage) -> None:
        if not owner_ok(message):
            return
        await message.answer(texts.TG_HELP_TEXT)

    @dp.message(Command("status", "статус", ignore_case=True, ignore_mention=True))
    async def cmd_status(message: TgMessage) -> None:
        if not owner_ok(message):
            return
        await message.answer(_status_text(config, db, service))

    @dp.message(Command("chats", "чаты", ignore_case=True, ignore_mention=True))
    async def cmd_chats(message: TgMessage) -> None:
        if not owner_ok(message):
            return
        chats = db.recent_chats(10)
        if not chats:
            await message.answer(texts.TG_NO_CHATS)
            return
        lines = [texts.TG_CHATS_HEADER]
        for chat in chats:
            when = ""
            if chat.last_buyer_message_at:
                when = datetime.fromtimestamp(
                    chat.last_buyer_message_at, config.tzinfo
                ).strftime("%d.%m %H:%M")
            marker = " · ТЗ" if chat.tz_mode else ""
            preview = (chat.last_message_preview or "").replace("\n", " ")[:80]
            lines.append(
                f"• {chat.username or '—'} · чат {chat.chat_id} · {when}{marker}\n"
                f"  {preview}\n  {chat_link(chat.chat_id)}"
            )
        await message.answer("\n".join(lines))

    @dp.message(Command("reply", "answer", "ответ", ignore_case=True, ignore_mention=True))
    async def cmd_reply(message: TgMessage) -> None:
        if not owner_ok(message):
            return
        parts = (message.text or "").split(maxsplit=2)
        if len(parts) < 3 or not parts[2].strip():
            await message.answer("Использование: /reply <id_чата> <текст>")
            return
        chat_id, text = parts[1], parts[2]
        try:
            await service.send_owner_text(chat_id, text)
        except FunPayNotConnected:
            await message.answer(texts.TG_NOT_CONNECTED)
        except Exception as exc:  # noqa: BLE001
            await report_error(message, exc)
        else:
            await message.answer(render(texts.NOTIFY_OWNER_REPLIED, chat_id=chat_id))

    @dp.message(Command("raise", "поднять", ignore_case=True, ignore_mention=True))
    async def cmd_raise(message: TgMessage) -> None:
        if not owner_ok(message):
            return
        if not service.is_ready:
            await message.answer(texts.TG_NOT_CONNECTED)
            return
        try:
            result = await service.raise_lots_now(notify=False)
        except FunPayNotConnected:
            await message.answer(texts.TG_NOT_CONNECTED)
        except Exception as exc:  # noqa: BLE001
            await report_error(message, exc)
        else:
            await message.answer(result)

    @dp.message(F.reply_to_message)
    async def reply_to_notification(message: TgMessage) -> None:
        if not owner_ok(message):
            return
        source = message.reply_to_message
        if source is None:
            return
        chat_id = db.get_funpay_chat_id(message.chat.id, source.message_id)
        if chat_id is None:
            await message.answer(
                "Не понял, на какое уведомление отвечать. "
                "Используйте /reply <id_чата> <текст>."
            )
            return
        try:
            if message.text:
                await service.send_owner_text(chat_id, message.text)
            elif message.photo:
                photo = message.photo[-1]
                data = await tg_bot.download(photo)
                if data is None:
                    raise RuntimeError("Telegram не отдал фото")
                payload = data.getvalue() if hasattr(data, "getvalue") else data.read()
                if message.caption:
                    await service.send_owner_text(chat_id, message.caption)
                await service.send_owner_image(chat_id, payload)
            else:
                await message.answer("Поддерживаются текст и фото.")
                return
        except FunPayNotConnected:
            await message.answer(texts.TG_NOT_CONNECTED)
        except Exception as exc:  # noqa: BLE001
            await report_error(message, exc)
        else:
            await message.answer(render(texts.NOTIFY_OWNER_REPLIED, chat_id=chat_id))

    @dp.message()
    async def fallback(message: TgMessage) -> None:
        if not owner_ok(message):
            return
        if message.text and message.text.startswith("/"):
            await message.answer(texts.TG_UNKNOWN_COMMAND)
        else:
            await message.answer(
                "Чтобы ответить покупателю, ответьте (Reply) на его уведомление "
                "или используйте /reply <id_чата> <текст>.\n\n" + texts.TG_HELP_TEXT
            )
