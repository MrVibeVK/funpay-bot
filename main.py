"""Точка входа: FunPay-бот + Telegram-уведомления."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import sys
from pathlib import Path

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.types import BotCommand

from app import __version__, texts
from app.config import Config, ConfigError
from app.db import Database
from app.funpay_service import FunPayService
from app.notifier import TelegramNotifier
from app.scheduler import daily_raise_loop
from app.telegram_bot import register_telegram_handlers

logger = logging.getLogger(__name__)


class _RedactingFormatter(logging.Formatter):
    """Форматтер, вырезающий токены из всех строк лога, включая traceback."""

    def __init__(self, fmt: str, secrets: tuple[str, ...]) -> None:
        super().__init__(fmt)
        self._secrets = tuple(s for s in secrets if s)

    def format(self, record: logging.LogRecord) -> str:
        result = super().format(record)
        for secret in self._secrets:
            result = result.replace(secret, "***")
        return result


def setup_logging(level: str, secrets: tuple[str, ...] = ()) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        _RedactingFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s", secrets)
    )
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    # Не логируем содержимое HTTP-запросов (там могут быть идентификаторы сессий).
    logging.getLogger("aiogram").setLevel(logging.WARNING)
    logging.getLogger("aiohttp").setLevel(logging.WARNING)


async def _watch_restart_request(path: Path) -> None:
    """Завершить процесс по файлу restart.request, чтобы watchdog поднял новый."""
    while True:
        if path.exists():
            with contextlib.suppress(OSError):
                path.unlink()
            logger.info("Получен restart.request — перезапускаю процесс")
            os.kill(os.getpid(), signal.SIGINT)
            return
        await asyncio.sleep(1.0)


async def _startup_notice(notifier: TelegramNotifier, config: Config) -> None:
    await asyncio.sleep(3)
    if not config.notify_on_start:
        return
    with contextlib.suppress(Exception):
        await notifier.notify_text(
            "🟢 Бот запущен и работает 24/7.\n"
            "Уведомления FunPay будут приходить сюда. /status — проверка.",
            with_keyboard=False,
        )


async def run() -> None:
    config = Config.from_env()
    secrets = tuple(s for s in (config.telegram_bot_token, config.funpay_golden_key) if s)
    setup_logging(config.log_level, secrets)

    logger.info("Запуск FunPay-бота версии %s", __version__)
    logger.info(
        "Настройки: FunPay=%s, golden_key=%s, timezone=%s, автоответ=%s, "
        "автоподнятие=%s (%s), data=%s",
        config.funpay_username,
        "задан" if config.funpay_golden_key else "НЕ ЗАДАН",
        config.timezone,
        "вкл" if config.auto_reply_enabled else "выкл",
        "вкл" if config.auto_raise_enabled else "выкл",
        config.auto_raise_time.strftime("%H:%M"),
        config.db_path,
    )

    db = Database(config.db_path)
    db.prune()

    tg_bot = Bot(
        token=config.telegram_bot_token,
        default=DefaultBotProperties(parse_mode=None),
    )
    tg_dp = Dispatcher()
    notifier = TelegramNotifier(tg_bot, config, db)
    service = FunPayService(config, db, notifier)
    register_telegram_handlers(
        tg_dp,
        tg_bot=tg_bot,
        config=config,
        db=db,
        notifier=notifier,
        service=service,
    )

    fp_task: asyncio.Task[None] | None = None
    scheduler_task: asyncio.Task[None] | None = None
    startup_task: asyncio.Task[None] | None = None
    restart_task: asyncio.Task[None] | None = None
    stop_event = asyncio.Event()

    try:
        try:
            me = await tg_bot.get_me()
            logger.info("Telegram-бот: @%s (id=%s)", me.username, me.id)
        except Exception as exc:  # noqa: BLE001
            message = f"{type(exc).__name__}: {exc}"
            for secret in secrets:
                message = message.replace(secret, "***")
            logger.error(
                "Не удалось обратиться к Telegram API (%s). "
                "Проверьте TELEGRAM_BOT_TOKEN/BOT_TOKEN.",
                message,
            )
            raise SystemExit(1) from None

        with contextlib.suppress(Exception):
            await tg_bot.delete_webhook(drop_pending_updates=False)
        with contextlib.suppress(Exception):
            await tg_bot.set_my_commands(
                [
                    BotCommand(command="start", description="Запуск и привязка владельца"),
                    BotCommand(command="status", description="Состояние бота"),
                    BotCommand(command="chats", description="Последние диалоги"),
                    BotCommand(command="reply", description="Ответить покупателю: /reply ID текст"),
                    BotCommand(command="raise", description="Поднять лоты сейчас"),
                    BotCommand(command="help", description="Справка"),
                ]
            )

        fp_task = asyncio.create_task(service.run(), name="funpay-service")
        if config.auto_raise_enabled:
            scheduler_task = asyncio.create_task(
                daily_raise_loop(service, config, stop_event),
                name="funpay-daily-raise",
            )
        startup_task = asyncio.create_task(_startup_notice(notifier, config), name="startup-notice")
        restart_task = asyncio.create_task(
            _watch_restart_request(Path(__file__).resolve().parent / "restart.request"),
            name="restart-watcher",
        )

        await tg_dp.start_polling(tg_bot, handle_signals=True)
    finally:
        stop_event.set()
        if restart_task is not None and not restart_task.done():
            restart_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await restart_task
        if startup_task is not None and not startup_task.done():
            startup_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await startup_task
        with contextlib.suppress(Exception):
            await service.stop()
        if scheduler_task is not None:
            scheduler_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await scheduler_task
        if fp_task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(fp_task), timeout=10)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                fp_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await fp_task
            except Exception:  # noqa: BLE001
                logger.exception("FunPay-задача завершилась с ошибкой")
        with contextlib.suppress(Exception):
            await tg_bot.session.close()
        db.close()
        logger.info("Бот остановлен")


def main() -> None:
    try:
        asyncio.run(run())
    except ConfigError as exc:
        print(f"Ошибка конфигурации: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
