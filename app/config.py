"""Конфигурация бота из переменных окружения."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import load_dotenv

from . import texts

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env", override=False)


class ConfigError(RuntimeError):
    """Конфигурация задана неверно."""


def _env(*names: str, default: str | None = None) -> str | None:
    for name in names:
        value = os.environ.get(name)
        if value is not None and value.strip() != "":
            return value
    return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "y", "on", "да", "вкл"}


def _env_int(name: str, default: int | None = None) -> int | None:
    raw = _env(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} должен быть числом, получено: {raw!r}") from exc


def _env_float(name: str, default: float) -> float:
    raw = _env(name)
    if raw is None:
        return default
    try:
        return float(raw.replace(",", "."))
    except ValueError as exc:
        raise ConfigError(f"{name} должен быть числом, получено: {raw!r}") from exc


def _default_data_dir() -> Path:
    raw = _env("DATA_DIR")
    if raw:
        return Path(raw).expanduser()
    if Path("/app").is_dir():
        # Bothost: /app/data сохраняется между перезапусками и обновлениями.
        return Path("/app/data")
    return BASE_DIR / "data"


def _parse_time(raw: str) -> time:
    try:
        hour_text, minute_text = raw.strip().split(":", 1)
        hour, minute = int(hour_text), int(minute_text)
        return time(hour=hour, minute=minute)
    except (ValueError, TypeError) as exc:
        raise ConfigError(
            f"AUTO_RAISE_TIME должен быть в формате ЧЧ:ММ, получено: {raw!r}"
        ) from exc


def _clean_username(value: str) -> str:
    return value.strip().lstrip("@").lower()


@dataclass(frozen=True, slots=True)
class Config:
    telegram_bot_token: str
    funpay_golden_key: str | None

    owner_telegram_id: int | None
    owner_telegram_username: str
    funpay_username: str

    auto_reply_enabled: bool
    auto_reply_cooldown_seconds: float
    owner_activity_grace_seconds: float
    tz_session_ttl_seconds: float

    auto_raise_enabled: bool
    auto_raise_time: time

    funpay_poll_interval: float
    funpay_user_agent: str | None
    funpay_proxy: str | None

    data_dir: Path
    db_path: Path
    timezone: str
    log_level: str
    notify_on_start: bool

    auto_reply_text: str
    order_accept_text: str
    tz_start_text: str
    tz_accepted_text: str
    tz_done_text: str
    tz_empty_done_text: str
    tz_not_active_text: str
    human_buyer_text: str

    @property
    def tzinfo(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @classmethod
    def from_env(cls) -> "Config":
        token = _env("TELEGRAM_BOT_TOKEN", "BOT_TOKEN")
        if not token:
            raise ConfigError(
                "Не задан токен Telegram-бота: укажите TELEGRAM_BOT_TOKEN "
                "(на Bothost достаточно BOT_TOKEN, он задаётся автоматически)."
            )

        golden_key = _env("FUNPAY_GOLDEN_KEY", "GOLDEN_KEY")
        if golden_key:
            golden_key = golden_key.strip()

        timezone = _env("TIMEZONE", "TZ", default="Europe/Moscow") or "Europe/Moscow"
        try:
            ZoneInfo(timezone)
        except ZoneInfoNotFoundError as exc:
            raise ConfigError(f"Неизвестный часовой пояс: {timezone!r}") from exc

        owner_username = _clean_username(_env("OWNER_TELEGRAM_USERNAME", default="MrVibeYT") or "")
        if not owner_username:
            raise ConfigError("OWNER_TELEGRAM_USERNAME не может быть пустым")

        cooldown_hours = _env_float("AUTO_REPLY_COOLDOWN_HOURS", 6.0)
        if cooldown_hours < 0:
            raise ConfigError("AUTO_REPLY_COOLDOWN_HOURS не может быть отрицательным")
        owner_grace_minutes = _env_float("OWNER_ACTIVITY_GRACE_MINUTES", 15.0)
        if owner_grace_minutes < 0:
            raise ConfigError("OWNER_ACTIVITY_GRACE_MINUTES не может быть отрицательным")
        tz_ttl_minutes = _env_float("TZ_SESSION_TTL_MINUTES", 60.0)
        if tz_ttl_minutes <= 0:
            raise ConfigError("TZ_SESSION_TTL_MINUTES должен быть больше нуля")

        poll_interval = _env_float("FUNPAY_POLL_INTERVAL", 5.0)
        if poll_interval < 1:
            raise ConfigError("FUNPAY_POLL_INTERVAL должен быть не меньше 1 секунды")

        data_dir = _default_data_dir()
        db_path = Path(_env("DB_PATH", "DATABASE_PATH") or (data_dir / "bot.db")).expanduser()

        return cls(
            telegram_bot_token=token,
            funpay_golden_key=golden_key,
            owner_telegram_id=_env_int("OWNER_TELEGRAM_ID"),
            owner_telegram_username=owner_username,
            funpay_username=_env("FUNPAY_USERNAME", default="MrVibeTT") or "MrVibeTT",
            auto_reply_enabled=_env_bool("AUTO_REPLY_ENABLED", True),
            auto_reply_cooldown_seconds=cooldown_hours * 3600,
            owner_activity_grace_seconds=owner_grace_minutes * 60,
            tz_session_ttl_seconds=tz_ttl_minutes * 60,
            auto_raise_enabled=_env_bool("AUTO_RAISE_ENABLED", True),
            auto_raise_time=_parse_time(_env("AUTO_RAISE_TIME", default="10:00") or "10:00"),
            funpay_poll_interval=poll_interval,
            funpay_user_agent=_env("FUNPAY_USER_AGENT"),
            funpay_proxy=_env("FUNPAY_PROXY"),
            data_dir=data_dir,
            db_path=db_path,
            timezone=timezone,
            log_level=(_env("LOG_LEVEL", default="INFO") or "INFO").upper(),
            notify_on_start=_env_bool("NOTIFY_ON_START", True),
            auto_reply_text=_env("AUTO_REPLY_TEXT") or texts.AUTO_REPLY_TEXT,
            order_accept_text=_env("ORDER_ACCEPT_TEXT") or texts.ORDER_ACCEPT_TEXT,
            tz_start_text=_env("TZ_START_TEXT") or texts.TZ_START_TEXT,
            tz_accepted_text=_env("TZ_ACCEPTED_TEXT") or texts.TZ_ACCEPTED_TEXT,
            tz_done_text=_env("TZ_DONE_TEXT") or texts.TZ_DONE_TEXT,
            tz_empty_done_text=_env("TZ_EMPTY_DONE_TEXT") or texts.TZ_EMPTY_DONE_TEXT,
            tz_not_active_text=_env("TZ_NOT_ACTIVE_TEXT") or texts.TZ_NOT_ACTIVE_TEXT,
            human_buyer_text=_env("HUMAN_BUYER_TEXT") or texts.HUMAN_BUYER_TEXT,
        )
