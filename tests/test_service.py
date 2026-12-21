from __future__ import annotations

import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from funpaybotengine.exceptions import BotUnauthenticatedError
from funpaybotengine.types import MessageType, SubcategoryType

from app.db import Database
from app.funpay_service import FunPayService, _runner_log_action
from tests.helpers import FakeBot, FakeMessage, FakeNotifier


def make_service(config, db: Database, bot: FakeBot | None = None):
    if bot is None:
        bot = FakeBot()
    notifier = FakeNotifier()
    service = FunPayService(config, db, notifier)
    service._bot = bot
    service._ready = True
    return service, bot, notifier


@pytest.mark.asyncio
async def test_auto_reply_is_sent_once_and_messages_are_forwarded(config, db) -> None:
    service, bot, notifier = make_service(config, db)

    await service._handle_message(FakeMessage(1, "Привет, нужен ресурспак"))
    assert len(bot.sent) == 1
    assert "автоответчику" in bot.sent[0]["text"]
    assert any("BuyerNick" in text and "Привет" in text for text, _ in notifier.texts)

    await service._handle_message(FakeMessage(2, "Ещё вопрос"))
    # Автоответ уже был — второго быть не должно, но сообщение переслано.
    assert len(bot.sent) == 1
    assert len([1 for text, _ in notifier.texts if "BuyerNick" in text]) == 2


@pytest.mark.asyncio
async def test_auto_reply_is_not_repeated_after_cooldown(config, db) -> None:
    config = replace(config, auto_reply_cooldown_seconds=0)
    service, bot, _ = make_service(config, db)

    await service._handle_message(FakeMessage(101, "Привет"))
    await service._handle_message(FakeMessage(102, "Ещё вопрос"))

    auto_replies = [text for text in bot.sent_texts() if "автоответчику" in text]
    assert len(auto_replies) == 1


@pytest.mark.asyncio
async def test_auto_reply_is_not_sent_after_first_command(config, db) -> None:
    service, bot, _ = make_service(config, db)

    await service._handle_message(FakeMessage(103, "/человек"))
    await service._handle_message(FakeMessage(104, "Привет"))

    assert not any("автоответчику" in text for text in bot.sent_texts())


@pytest.mark.asyncio
async def test_non_minecraft_chat_is_ignored(config, db) -> None:
    service, bot, notifier = make_service(config, db)
    bot._sales = [SimpleNamespace(buyer="BuyerNick", category_text="Standoff 2, Золото")]

    await service._handle_message(FakeMessage(105, "Привет"))

    assert bot.sent == []
    assert notifier.texts == []


@pytest.mark.asyncio
async def test_minecraft_chat_is_handled(config, db) -> None:
    service, bot, notifier = make_service(config, db)
    bot._sales = [SimpleNamespace(buyer="BuyerNick", category_text="Minecraft, Услуги")]

    await service._handle_message(FakeMessage(106, "Привет"))

    assert any("автоответчику Артемию" in text for text in bot.sent_texts())
    assert any("BuyerNick" in text for text, _ in notifier.texts)


@pytest.mark.asyncio
async def test_owner_activity_suppresses_auto_reply(config, db) -> None:
    config = replace(config, auto_reply_cooldown_seconds=0)
    service, bot, _ = make_service(config, db)
    db.update_chat_state(555, last_owner_message_at=time.time())

    await service._handle_message(FakeMessage(3, "Здравствуйте"))
    assert bot.sent == []


@pytest.mark.asyncio
async def test_human_command_notifies_owner_and_replies(config, db) -> None:
    service, bot, notifier = make_service(config, db)

    await service._handle_message(FakeMessage(10, "/человек"))

    assert len(bot.sent) == 1
    assert bot.sent[0]["text"] == config.human_buyer_text
    assert any("зовёт вас в чат" in text for text, _ in notifier.texts)


@pytest.mark.asyncio
async def test_tz_flow(config, db) -> None:
    service, bot, notifier = make_service(config, db)

    await service._handle_message(FakeMessage(20, "/ТЗ"))
    assert bot.sent[-1]["text"] == config.tz_start_text
    assert db.get_chat_state(555).tz_mode == "waiting"

    await service._handle_message(FakeMessage(21, "Нужен ресурспак 16x, стиль PvP"))
    assert bot.sent[-1]["text"] == config.tz_accepted_text
    assert db.get_chat_state(555).tz_mode == "collecting"
    assert db.get_chat_state(555).tz_confirmed is True
    assert any("📝 ТЗ от BuyerNick" in text for text, _ in notifier.texts)

    sent_before = len(bot.sent)
    await service._handle_message(FakeMessage(22, "Ещё референс: тёмные мечи"))
    assert len(bot.sent) == sent_before, "Дополнение ТЗ не должно снова подтверждаться"
    assert any("ТЗ (дополнение)" in text for text, _ in notifier.texts)

    await service._handle_message(FakeMessage(23, "/готово"))
    assert bot.sent[-1]["text"] == config.tz_done_text
    assert db.get_chat_state(555).tz_mode is None
    assert any("завершил(а) отправку ТЗ" in text for text, _ in notifier.texts)


@pytest.mark.asyncio
async def test_tz_command_with_payload_confirms_immediately(config, db) -> None:
    service, bot, _ = make_service(config, db)

    await service._handle_message(FakeMessage(30, "/ТЗ: нужен пак 32x"))

    assert bot.sent[-1]["text"] == config.tz_accepted_text
    assert db.get_chat_state(555).tz_confirmed is True


@pytest.mark.asyncio
async def test_headingless_message_uses_last_sender(config, db) -> None:
    service, bot, notifier = make_service(config, db)
    db.update_chat_state(555, last_sender="owner")
    await service._handle_message(FakeMessage(40, "Продолжаю ответ", sender_id=None))
    assert bot.sent == []
    assert notifier.texts == []

    # Сообщение покупателя без heading после покупательского heading.
    db.update_chat_state(555, last_sender="buyer")
    await service._handle_message(FakeMessage(41, "Сообщение покупателя", sender_id=None))
    assert any("Сообщение покупателя" in text for text, _ in notifier.texts)


@pytest.mark.asyncio
async def test_new_sale_sends_order_instructions(config, db) -> None:
    service, bot, notifier = make_service(config, db)
    preview = SimpleNamespace(
        title="Ресурспак 32x",
        counterparty=SimpleNamespace(username="BuyerNick"),
        category_text="Minecraft, Услуги",
    )
    event = SimpleNamespace(
        message=FakeMessage(
            50,
            None,
            meta_type=MessageType.NEW_ORDER,
            sender_id=None,
            order_id="ORDER-1",
            buyer_username="BuyerNick",
            order_desc="Ресурспак 32x",
        ),
        get_order_preview=AsyncMock(return_value=preview),
    )

    await service._handle_new_sale(event)

    assert any("Новый оплаченный заказ" in text for text, _ in notifier.texts)
    assert len(bot.sent) == 1
    assert "BuyerNick" in bot.sent[0]["text"]
    assert "Ресурспак 32x" in bot.sent[0]["text"]
    assert "принят в работу" in bot.sent[0]["text"]


@pytest.mark.asyncio
async def test_non_minecraft_sale_is_ignored(config, db) -> None:
    service, bot, notifier = make_service(config, db)
    preview = SimpleNamespace(
        title="Ф6 с мк вк",
        counterparty=SimpleNamespace(username="BuyerNick"),
        category_text="PUBG Mobile, Metro Royale",
    )
    event = SimpleNamespace(
        message=FakeMessage(
            51,
            None,
            meta_type=MessageType.NEW_ORDER,
            sender_id=None,
            order_id="ORDER-2",
            buyer_username="BuyerNick",
            order_desc="Ф6 с мк вк",
        ),
        get_order_preview=AsyncMock(return_value=preview),
    )

    await service._handle_new_sale(event)

    assert notifier.texts == []
    assert bot.sent == []


@pytest.mark.asyncio
async def test_raise_lots_groups_subcategories_by_category(config, db) -> None:
    service, bot, notifier = make_service(config, db)
    bot._profile_page = SimpleNamespace(
        offers={
            SubcategoryType.OFFERS: {
                101: (object(),),
                102: (object(),),
                103: (object(),),
            }
        }
    )
    bot._categories = [
        SimpleNamespace(
            id=5,
            full_name="Minecraft",
            subcategories=[
                SimpleNamespace(id=101, type=SubcategoryType.OFFERS),
                SimpleNamespace(id=102, type=SubcategoryType.OFFERS),
            ],
        ),
        SimpleNamespace(
            id=6,
            full_name="Minecraft (другая)",
            subcategories=[SimpleNamespace(id=103, type=SubcategoryType.OFFERS)],
        ),
    ]

    result = await service._raise_all_lots()

    assert sorted(bot.raise_calls) == sorted([(5, (101, 102)), (6, (103,))])
    assert "Minecraft" in result


@pytest.mark.asyncio
async def test_connection_loss_is_notified_once_until_recovery(config, db) -> None:
    service, _, notifier = make_service(config, db)
    exc = BotUnauthenticatedError()

    await service._notify_connection_error(exc)
    await service._notify_connection_error(exc)
    await service._notify_error("ещё одна ошибка")

    assert len(notifier.texts) == 1
    assert "связь с аккаунтом потеряна" in notifier.texts[0][0]
    assert "golden_key" in notifier.texts[0][0]

    await service._notify_connection_restored()
    await service._notify_connection_restored()
    assert len(notifier.texts) == 2
    assert "связь восстановлена" in notifier.texts[1][0]

    await service._notify_connection_error(exc)
    assert len(notifier.texts) == 3


@pytest.mark.asyncio
async def test_outage_notification_survives_process_restart(config, db) -> None:
    service, _, notifier = make_service(config, db)
    await service._notify_connection_error(BotUnauthenticatedError())
    assert len(notifier.texts) == 1

    restarted, _, notifier2 = make_service(config, db)
    assert restarted._outage_notified is True
    await restarted._notify_connection_error(BotUnauthenticatedError())
    assert notifier2.texts == []

    await restarted._notify_connection_restored()
    assert len(notifier2.texts) == 1
    assert "связь восстановлена" in notifier2.texts[0][0]

    again, _, notifier3 = make_service(config, db)
    assert again._outage_notified is False
    await again._notify_connection_error(BotUnauthenticatedError())
    assert len(notifier3.texts) == 1


def test_runner_log_action_detects_outage_and_recovery() -> None:
    assert _runner_log_action("Failed to collect events. Current attempt: 1. Delay: 1.0.") == "down"
    assert (
        _runner_log_action("Connection established. Continuing collecting events.") == "up"
    )
    assert _runner_log_action("Some other message") is None


@pytest.mark.asyncio
async def test_network_error_is_notified_once_per_outage(config, db) -> None:
    service, _, notifier = make_service(config, db)

    await service._notify_connection_error(ConnectionError("network down"))
    await service._notify_connection_error(ConnectionError("network down"))

    assert len(notifier.texts) == 1
    assert "Не удалось подключиться к FunPay" in notifier.texts[0][0]


@pytest.mark.asyncio
async def test_real_dispatcher_is_constructed(config, db) -> None:
    service = FunPayService(replace(config, funpay_golden_key="dummy-key"), db, FakeNotifier())
    assert service.bot is not None
    assert service._dispatcher is not None
