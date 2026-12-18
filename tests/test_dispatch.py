from __future__ import annotations

from dataclasses import replace

import pytest
from funpaybotengine.dispatching.events import NewMessageEvent, NewSaleEvent
from funpaybotengine.types import Message, MessageType
from funpaybotengine.types.messages import MessageMeta

from app.funpay_service import FunPayService
from tests.helpers import FakeBot, FakeNotifier


def _message(message_id: int, text: str | None, meta: MessageMeta, sender_id: int | None = 777):
    return Message(
        raw_source="",
        id=message_id,
        is_heading=True,
        sender_id=sender_id,
        sender_username="BuyerNick" if sender_id else None,
        badge=None,
        send_date_text="17.12.2026 10:00",
        text=text,
        image_url=None,
        chat_id=555,
        chat_name=None,
        meta=meta,
    )


@pytest.mark.asyncio
async def test_funpay_dispatcher_delivers_new_message(config, db) -> None:
    notifier = FakeNotifier()
    service = FunPayService(replace(config, funpay_golden_key="dummy"), db, notifier)
    bot = FakeBot()
    service._bot = bot
    service._ready = True

    msg = _message(101, "Привет", MessageMeta(raw_source="", type=MessageType.NON_SYSTEM))
    event = NewMessageEvent(object=msg, tag=None).as_(bot)
    await service._dispatcher.event_entry(event)

    assert len(bot.sent) == 1
    assert "автоответчику" in bot.sent[0]["text"]
    assert notifier.texts


@pytest.mark.asyncio
async def test_funpay_dispatcher_delivers_new_sale(config, db) -> None:
    notifier = FakeNotifier()
    service = FunPayService(replace(config, funpay_golden_key="dummy"), db, notifier)
    bot = FakeBot()
    service._bot = bot
    service._ready = True

    meta = MessageMeta(
        raw_source="",
        type=MessageType.NEW_ORDER,
        order_id="ORDER-1",
        buyer_username="BuyerNick",
        order_desc="Ресурспак 32x",
    )
    msg = _message(102, None, meta, sender_id=None)
    related = NewMessageEvent(object=msg, tag=None).as_(bot)
    event = NewSaleEvent(
        object=msg, tag=None, related_new_message_event=related
    ).as_(bot)
    await service._dispatcher.event_entry(event)

    assert any("Новый оплаченный заказ" in text for text, _ in notifier.texts)
    assert len(bot.sent) == 1
    assert "BuyerNick" in bot.sent[0]["text"]
