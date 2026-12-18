from datetime import datetime, time
from zoneinfo import ZoneInfo

from app.scheduler import next_run_at, previous_run_at

TZ = ZoneInfo("Europe/Moscow")


def test_next_run_at_later_today() -> None:
    now = datetime(2026, 12, 17, 9, 0, tzinfo=TZ)
    assert next_run_at(now, time(10, 0), TZ) == datetime(2026, 12, 17, 10, 0, tzinfo=TZ)


def test_next_run_at_tomorrow_when_time_passed() -> None:
    now = datetime(2026, 12, 17, 11, 0, tzinfo=TZ)
    assert next_run_at(now, time(10, 0), TZ) == datetime(2026, 12, 18, 10, 0, tzinfo=TZ)


def test_previous_run_at() -> None:
    now = datetime(2026, 12, 17, 9, 0, tzinfo=TZ)
    assert previous_run_at(now, time(10, 0), TZ) == datetime(2026, 12, 16, 10, 0, tzinfo=TZ)
    now = datetime(2026, 12, 17, 11, 0, tzinfo=TZ)
    assert previous_run_at(now, time(10, 0), TZ) == datetime(2026, 12, 17, 10, 0, tzinfo=TZ)
