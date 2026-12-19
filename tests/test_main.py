from __future__ import annotations

import asyncio
import signal
from pathlib import Path

import pytest

import main


@pytest.mark.asyncio
async def test_restart_watcher_signals_and_removes_file(tmp_path: Path, monkeypatch) -> None:
    calls: list[tuple[int, int]] = []
    monkeypatch.setattr(main.os, "kill", lambda pid, sig: calls.append((pid, sig)))
    path = tmp_path / "restart.request"
    path.write_text("", encoding="utf-8")

    await asyncio.wait_for(main._watch_restart_request(path), timeout=3)

    assert not path.exists()
    assert calls and calls[0][1] == signal.SIGINT
