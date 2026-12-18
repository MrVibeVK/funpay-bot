"""Отправка уведомлений владельцу в Telegram."""

from __future__ import annotations

import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import BufferedInputFile, InlineKeyboardButton, InlineKeyboardMarkup, Message

from .config import Config
from .db import Database
from .utils import chat_link, split_text

logger = logging.getLogger(__name__)


class TelegramNotifier:
    def __init__(self, bot: Bot, config: Config, db: Database) -> None:
        self._bot = bot
        self._config = config
        self._db = db

    @property
    def owner_chat_id(self) -> int | None:
        if self._config.owner_telegram_id is not None:
            return self._config.owner_telegram_id
        return self._db.get_owner_chat_id()

    @property
    def has_owner(self) -> bool:
        return self.owner_chat_id is not None

    def _keyboard(self, funpay_chat_id: str | int | None) -> InlineKeyboardMarkup | None:
        if funpay_chat_id is None:
            return None
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="🌐 Открыть чат FunPay",
                        url=chat_link(funpay_chat_id),
                    )
                ]
            ]
        )

    async def notify_text(
        self,
        text: str,
        *,
        funpay_chat_id: str | int | None = None,
        with_keyboard: bool = True,
    ) -> list[Message]:
        chat_id = self.owner_chat_id
        if chat_id is None:
            logger.warning("Владелец Telegram ещё не привязан — уведомление пропущено")
            return []

        parts = split_text(text or "")
        keyboard = self._keyboard(funpay_chat_id) if with_keyboard else None
        sent_messages: list[Message] = []
        for index, part in enumerate(parts):
            reply_markup = keyboard if index == len(parts) - 1 else None
            try:
                sent = await self._bot.send_message(chat_id, part, reply_markup=reply_markup)
            except TelegramAPIError:
                logger.exception("Не удалось отправить уведомление в Telegram")
                return sent_messages
            sent_messages.append(sent)
            if funpay_chat_id is not None:
                self._db.save_tg_mapping(sent.chat.id, sent.message_id, funpay_chat_id)
        return sent_messages

    async def notify_photo(
        self,
        photo: bytes,
        caption: str,
        *,
        funpay_chat_id: str | int | None = None,
    ) -> Message | None:
        chat_id = self.owner_chat_id
        if chat_id is None:
            logger.warning("Владелец Telegram ещё не привязан — фото пропущено")
            return None
        keyboard = self._keyboard(funpay_chat_id)
        caption = caption[:1024]
        try:
            sent = await self._bot.send_photo(
                chat_id,
                BufferedInputFile(photo, filename="funpay-image.jpg"),
                caption=caption,
                reply_markup=keyboard,
            )
        except TelegramAPIError:
            logger.exception("Не удалось отправить фото в Telegram, отправляю текстом")
            await self.notify_text(
                caption + (f"\n\nЧат: {chat_link(funpay_chat_id)}" if funpay_chat_id is not None else ""),
                funpay_chat_id=funpay_chat_id,
            )
            return None
        if funpay_chat_id is not None:
            self._db.save_tg_mapping(sent.chat.id, sent.message_id, funpay_chat_id)
        return sent
