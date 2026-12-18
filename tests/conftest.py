from __future__ import annotations

from datetime import time
from pathlib import Path

import pytest

from app import texts
from app.config import Config
from app.db import Database


@pytest.fixture
def config(tmp_path: Path) -> Config:
    data_dir = tmp_path / "data"
    return Config(
        telegram_bot_token="test-token",
        funpay_golden_key=None,
        owner_telegram_id=None,
        owner_telegram_username="owner",
        funpay_username="MrVibeTT",
        auto_reply_enabled=True,
        auto_reply_cooldown_seconds=6 * 3600,
        owner_activity_grace_seconds=15 * 60,
        tz_session_ttl_seconds=60 * 60,
        auto_raise_enabled=True,
        auto_raise_time=time(10, 0),
        funpay_poll_interval=5.0,
        funpay_user_agent=None,
        funpay_proxy=None,
        data_dir=data_dir,
        db_path=data_dir / "bot.db",
        timezone="Europe/Moscow",
        log_level="DEBUG",
        notify_on_start=False,
        auto_reply_text=texts.AUTO_REPLY_TEXT,
        order_accept_text=texts.ORDER_ACCEPT_TEXT,
        tz_start_text=texts.TZ_START_TEXT,
        tz_accepted_text=texts.TZ_ACCEPTED_TEXT,
        tz_done_text=texts.TZ_DONE_TEXT,
        tz_empty_done_text=texts.TZ_EMPTY_DONE_TEXT,
        tz_not_active_text=texts.TZ_NOT_ACTIVE_TEXT,
        human_buyer_text=texts.HUMAN_BUYER_TEXT,
    )


@pytest.fixture
def db(config: Config) -> Database:
    database = Database(config.db_path)
    yield database
    database.close()
