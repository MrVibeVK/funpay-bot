from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from funpaybotengine.types import MessageType


class FakeMessage:
    def __init__(
        self,
        message_id: int,
        text: str | None,
        *,
        chat_id: int = 555,
        sender_id: int | None = 777,
        sender_username: str | None = "BuyerNick",
        meta_type: MessageType = MessageType.NON_SYSTEM,
        image_url: str | None = None,
        sent_by_bot: bool = False,
        order_id: str | None = None,
        buyer_username: str | None = None,
        order_desc: str | None = None,
    ) -> None:
        self.id = message_id
        self.text = text
        self.image_url = image_url
        self.chat_id = chat_id
        self.chat_identifier = chat_id
        self.sender_id = sender_id
        self.sender_username = sender_username
        self.meta = SimpleNamespace(
            type=meta_type,
            order_id=order_id,
            buyer_username=buyer_username,
            order_desc=order_desc,
        )
        self._sent_by_bot = sent_by_bot

    async def is_sent_by_bot(self) -> bool:
        return self._sent_by_bot


class FakeNotifier:
    def __init__(self) -> None:
        self.texts: list[tuple[str, Any]] = []
        self.photos: list[tuple[bytes, str, Any]] = []

    async def notify_text(self, text: str, *, funpay_chat_id: Any = None, with_keyboard: bool = True):
        self.texts.append((text, funpay_chat_id))
        return []

    async def notify_photo(self, photo: bytes, caption: str, *, funpay_chat_id: Any = None):
        self.photos.append((photo, caption, funpay_chat_id))
        return None


class FakeBot:
    def __init__(self, userid: int = 1, username: str = "MrVibeTT") -> None:
        self.userid = userid
        self.username = username
        self.sent: list[dict[str, Any]] = []
        self.raise_calls: list[tuple[int, tuple[int, ...]]] = []
        self._profile_page = SimpleNamespace(offers=None)
        self.storage = SimpleNamespace(get_categories=self._get_categories)
        self._categories: list[Any] = []
        self._sales: list[Any] = []
        self._next_message_id = 1000

    async def _get_categories(self, *args: Any) -> list[Any]:
        return list(self._categories)

    async def send_message(
        self,
        chat_id: Any,
        text: str | None = None,
        image: Any = None,
        enforce_whitespaces: bool = True,
        **kwargs: Any,
    ):
        self._next_message_id += 1
        self.sent.append(
            {
                "chat_id": chat_id,
                "text": text,
                "image": image,
                "enforce_whitespaces": enforce_whitespaces,
            }
        )
        return SimpleNamespace(id=self._next_message_id)

    async def get_sales(self, **kwargs: Any):
        buyer = kwargs.get("buyer_username_filter")
        orders = [
            order
            for order in self._sales
            if buyer is None or getattr(order, "buyer", None) == buyer
        ]
        return SimpleNamespace(orders=orders, next_order_id=None)

    async def get_profile_page(self, user_id: int):
        return self._profile_page

    async def raise_offers(self, category_id: int, *subcategory_ids: int):
        self.raise_calls.append((category_id, tuple(subcategory_ids)))
        return SimpleNamespace(error=False, msg="Лоты подняты", wait=0, unlock_at="")

    async def update(self):
        return self

    def sent_texts(self, chat_id: Any | None = None) -> list[str]:
        return [
            item["text"]
            for item in self.sent
            if item["text"] is not None and (chat_id is None or item["chat_id"] == chat_id)
        ]
