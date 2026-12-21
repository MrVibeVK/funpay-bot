from __future__ import annotations

from funpaybotengine.utils import check_message_text, enforce_message_text_whitespaces

from app import texts
from app.utils import render, split_for_funpay, split_text


def _check_funpay(text: str) -> None:
    check_message_text(enforce_message_text_whitespaces(text))


def test_default_funpay_texts_fit_funpay_limits() -> None:
    _check_funpay(texts.AUTO_REPLY_TEXT)
    _check_funpay(
        texts.ORDER_ACCEPT_TEXT.format(buyer="BuyerNick", order_name="Ресурспак 32x")
    )
    for text in (
        texts.TZ_START_TEXT,
        texts.TZ_ACCEPTED_TEXT,
        texts.TZ_DONE_TEXT,
        texts.TZ_EMPTY_DONE_TEXT,
        texts.TZ_NOT_ACTIVE_TEXT,
        texts.HUMAN_BUYER_TEXT,
    ):
        _check_funpay(text)


def test_auto_reply_contains_top5_faq_and_fits_one_message() -> None:
    for question in (
        "Сколько стоит?",
        "Сколько ждать?",
        "Какие версии и клиенты?",
        "Сколько правок?",
        "Как установить?",
    ):
        assert question in texts.AUTO_REPLY_TEXT
    assert "автоответчику Артемию" in texts.AUTO_REPLY_TEXT
    assert "MrVibeTT" not in texts.AUTO_REPLY_TEXT
    assert len(split_for_funpay(texts.AUTO_REPLY_TEXT)) == 1


def test_render_handles_placeholders() -> None:
    assert render("Привет, {buyer}! Заказ {order_name}", buyer="A", order_name="B") == (
        "Привет, A! Заказ B"
    )
    assert render("Неизвестно {x}", buyer="A") == "Неизвестно {x}"


def test_split_text_long() -> None:
    text = "a" * 25
    parts = split_text(text, limit=10)
    assert "".join(parts) == text
    assert all(len(part) <= 10 for part in parts)


def test_split_for_funpay_respects_line_limit() -> None:
    text = "\n".join(f"строка {i}" for i in range(40))
    parts = split_for_funpay(text)
    assert "".join(part.replace("\n", "") for part in parts)
    assert all(part.count("\n") + 1 <= 18 for part in parts)
    assert all(len(part) <= 1900 for part in parts)
