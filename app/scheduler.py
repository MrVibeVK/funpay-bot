"""Ежедневное автоматическое поднятие лотов FunPay."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from .config import Config
from .funpay_service import FunPayService

logger = logging.getLogger(__name__)


def next_run_at(now: datetime, at: time, tz: ZoneInfo) -> datetime:
    """Ближайший момент времени at (в часовом поясе tz), строго позже now."""
    local_now = now.astimezone(tz)
    candidate = local_now.replace(hour=at.hour, minute=at.minute, second=0, microsecond=0)
    if candidate <= local_now:
        candidate += timedelta(days=1)
    return candidate


def previous_run_at(now: datetime, at: time, tz: ZoneInfo) -> datetime:
    """Последний момент времени at (в часовом поясе tz), не позже now."""
    local_now = now.astimezone(tz)
    candidate = local_now.replace(hour=at.hour, minute=at.minute, second=0, microsecond=0)
    if candidate > local_now:
        candidate -= timedelta(days=1)
    return candidate


async def _wait_until_ready(service: FunPayService, stop_event: asyncio.Event) -> bool:
    while not stop_event.is_set() and not service.is_ready:
        await asyncio.sleep(2)
    return not stop_event.is_set()


async def daily_raise_loop(
    service: FunPayService,
    config: Config,
    stop_event: asyncio.Event,
) -> None:
    if not config.auto_raise_enabled:
        return

    tz = config.tzinfo
    if not await _wait_until_ready(service, stop_event):
        return

    # Догоняем сегодняшнее поднятие, если бот был выключен в назначенное время.
    now = datetime.now(tz)
    previous = previous_run_at(now, config.auto_raise_time, tz)
    last_raw = service.db.get_kv("last_raise_at")
    last_ts: float | None
    try:
        last_ts = float(last_raw) if last_raw else None
    except ValueError:
        last_ts = None
    if last_ts is None or last_ts < previous.timestamp():
        if not service.is_ready:
            return
        try:
            await service.raise_lots_now()
        except Exception:  # noqa: BLE001
            logger.exception("Не удалось выполнить догоняющее поднятие лотов")

    while not stop_event.is_set():
        now = datetime.now(tz)
        nxt = next_run_at(now, config.auto_raise_time, tz)
        delay = max((nxt - now).total_seconds(), 1.0)
        logger.info("Следующее поднятие лотов: %s", nxt.isoformat())
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=delay)
        except asyncio.TimeoutError:
            pass
        else:
            break
        try:
            await service.raise_lots_now()
        except Exception:  # noqa: BLE001
            logger.exception("Не удалось поднять лоты по расписанию")
