"""Небольшое SQLite-хранилище состояния бота."""

from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

# Поля, которые разрешено менять в chat_state.
_CHAT_FIELDS = {
    "username",
    "tz_mode",
    "tz_started_at",
    "tz_updated_at",
    "tz_confirmed",
    "last_auto_reply_at",
    "last_owner_message_at",
    "last_buyer_message_at",
    "last_message_preview",
    "last_message_at",
    "last_sender",
}


@dataclass(frozen=True, slots=True)
class ChatState:
    chat_id: str
    username: str | None = None
    tz_mode: str | None = None
    tz_started_at: float | None = None
    tz_updated_at: float | None = None
    tz_confirmed: bool = False
    last_auto_reply_at: float | None = None
    last_owner_message_at: float | None = None
    last_buyer_message_at: float | None = None
    last_message_preview: str | None = None
    last_message_at: float | None = None
    last_sender: str | None = None

    @property
    def tz_active(self) -> bool:
        return self.tz_mode is not None


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=30000")
        self._init_schema()

    # ------------------------------------------------------------------ setup
    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS kv (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS chat_state (
                    chat_id TEXT PRIMARY KEY,
                    username TEXT,
                    tz_mode TEXT,
                    tz_started_at REAL,
                    tz_updated_at REAL,
                    tz_confirmed INTEGER NOT NULL DEFAULT 0,
                    last_auto_reply_at REAL,
                    last_owner_message_at REAL,
                    last_buyer_message_at REAL,
                    last_message_preview TEXT,
                    last_message_at REAL,
                    last_sender TEXT,
                    created_at REAL NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS tg_map (
                    tg_chat_id INTEGER NOT NULL,
                    tg_message_id INTEGER NOT NULL,
                    funpay_chat_id TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    PRIMARY KEY (tg_chat_id, tg_message_id)
                );
                CREATE TABLE IF NOT EXISTS processed_messages (
                    message_id INTEGER PRIMARY KEY,
                    created_at REAL NOT NULL
                );
                """
            )
            columns = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(chat_state)").fetchall()
            }
            if "last_sender" not in columns:
                self._conn.execute("ALTER TABLE chat_state ADD COLUMN last_sender TEXT")
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # -------------------------------------------------------------------- kv
    def get_kv(self, key: str, default: str | None = None) -> str | None:
        with self._lock:
            row = self._conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else default

    def set_kv(self, key: str, value: str | None) -> None:
        with self._lock:
            if value is None:
                self._conn.execute("DELETE FROM kv WHERE key = ?", (key,))
            else:
                self._conn.execute(
                    "INSERT INTO kv (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, str(value)),
                )
            self._conn.commit()

    def get_owner_chat_id(self) -> int | None:
        raw = self.get_kv("owner_chat_id")
        if not raw:
            return None
        try:
            return int(raw)
        except ValueError:
            return None

    def set_owner_chat_id(self, chat_id: int) -> None:
        self.set_kv("owner_chat_id", str(chat_id))

    # ------------------------------------------------------------ chat state
    @staticmethod
    def normalize_chat_id(chat_id: str | int) -> str:
        return str(chat_id).strip()

    @staticmethod
    def _row_to_state(row: sqlite3.Row) -> ChatState:
        return ChatState(
            chat_id=row["chat_id"],
            username=row["username"],
            tz_mode=row["tz_mode"],
            tz_started_at=row["tz_started_at"],
            tz_updated_at=row["tz_updated_at"],
            tz_confirmed=bool(row["tz_confirmed"]),
            last_auto_reply_at=row["last_auto_reply_at"],
            last_owner_message_at=row["last_owner_message_at"],
            last_buyer_message_at=row["last_buyer_message_at"],
            last_message_preview=row["last_message_preview"],
            last_message_at=row["last_message_at"],
            last_sender=row["last_sender"],
        )

    def _ensure_chat(self, chat_id: str) -> None:
        self._conn.execute(
            "INSERT OR IGNORE INTO chat_state (chat_id, created_at) VALUES (?, ?)",
            (chat_id, time.time()),
        )

    def get_chat_state(self, chat_id: str | int) -> ChatState | None:
        cid = self.normalize_chat_id(chat_id)
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM chat_state WHERE chat_id = ?", (cid,)
            ).fetchone()
            return self._row_to_state(row) if row else None

    def update_chat_state(self, chat_id: str | int, **fields: object) -> None:
        cid = self.normalize_chat_id(chat_id)
        unknown = set(fields) - _CHAT_FIELDS
        if unknown:
            raise ValueError(f"Неизвестные поля chat_state: {sorted(unknown)}")
        if not fields:
            return
        columns: list[str] = []
        values: list[object] = []
        for key, value in fields.items():
            if isinstance(value, bool):
                value = int(value)
            columns.append(f"{key} = ?")
            values.append(value)
        with self._lock:
            self._ensure_chat(cid)
            self._conn.execute(
                f"UPDATE chat_state SET {', '.join(columns)} WHERE chat_id = ?",
                (*values, cid),
            )
            self._conn.commit()

    def record_buyer_message(
        self,
        chat_id: str | int,
        username: str | None,
        preview: str | None,
        now: float | None = None,
    ) -> None:
        now = time.time() if now is None else now
        fields: dict[str, object] = {
            "last_buyer_message_at": now,
            "last_message_at": now,
            "last_message_preview": (preview or "")[:300],
        }
        if username:
            fields["username"] = username
        self.update_chat_state(chat_id, **fields)

    def record_owner_message(self, chat_id: str | int, now: float | None = None) -> None:
        now = time.time() if now is None else now
        self.update_chat_state(
            chat_id,
            last_owner_message_at=now,
            last_message_at=now,
        )

    def set_last_auto_reply(self, chat_id: str | int, now: float | None = None) -> None:
        self.update_chat_state(
            chat_id, last_auto_reply_at=time.time() if now is None else now
        )

    def recent_chats(self, limit: int = 10) -> list[ChatState]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM chat_state "
                "WHERE last_buyer_message_at IS NOT NULL "
                "ORDER BY COALESCE(last_message_at, last_buyer_message_at) DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [self._row_to_state(row) for row in rows]

    # ----------------------------------------------------- Telegram → FunPay
    def save_tg_mapping(
        self, tg_chat_id: int, tg_message_id: int, funpay_chat_id: str | int
    ) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO tg_map (tg_chat_id, tg_message_id, funpay_chat_id, created_at) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(tg_chat_id, tg_message_id) DO UPDATE SET "
                "funpay_chat_id = excluded.funpay_chat_id",
                (
                    tg_chat_id,
                    tg_message_id,
                    self.normalize_chat_id(funpay_chat_id),
                    time.time(),
                ),
            )
            self._conn.commit()

    def get_funpay_chat_id(self, tg_chat_id: int, tg_message_id: int) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT funpay_chat_id FROM tg_map WHERE tg_chat_id = ? AND tg_message_id = ?",
                (tg_chat_id, tg_message_id),
            ).fetchone()
            return row["funpay_chat_id"] if row else None

    # --------------------------------------------------------- processed IDs
    def claim_message(self, message_id: int) -> bool:
        """At-most-once processing: True if this FunPay message was not seen before."""
        with self._lock:
            cursor = self._conn.execute(
                "INSERT OR IGNORE INTO processed_messages (message_id, created_at) VALUES (?, ?)",
                (int(message_id), time.time()),
            )
            self._conn.commit()
            return cursor.rowcount == 1

    # --------------------------------------------------------------- cleanup
    def prune(self, tg_map_days: int = 90, processed_days: int = 30) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                "DELETE FROM tg_map WHERE created_at < ?",
                (now - tg_map_days * 86400,),
            )
            self._conn.execute(
                "DELETE FROM processed_messages WHERE created_at < ?",
                (now - processed_days * 86400,),
            )
            self._conn.commit()
