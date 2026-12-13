"""SQLite-хранилище пользователей и друзей."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Any

LOG = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    chat_id TEXT PRIMARY KEY,
    faculty TEXT NOT NULL,
    group_name TEXT NOT NULL,
    send_time TEXT NOT NULL,
    last_sent TEXT,
    subscribed INTEGER NOT NULL DEFAULT 1,
    username TEXT,
    first_name TEXT
);

CREATE TABLE IF NOT EXISTS friends (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id TEXT NOT NULL,
    name TEXT NOT NULL,
    faculty TEXT NOT NULL,
    group_name TEXT NOT NULL,
    FOREIGN KEY (chat_id) REFERENCES users(chat_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_friends_chat_id ON friends(chat_id);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day TEXT NOT NULL,
    chat_id TEXT NOT NULL,
    kind TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_day ON events(day);
"""


class SubscriberStore:
    """Потокобезопасное хранилище профилей и друзей в SQLite."""

    def __init__(
        self,
        path: Path | str,
        default_group: str,
        default_time: str,
        default_faculty: str = "fit",
    ) -> None:
        self.path = Path(path)
        self.default_group = default_group
        self.default_time = default_time
        self.default_faculty = default_faculty
        self._lock = threading.RLock()

        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(SCHEMA)
            self._migrate_schema()
            self._conn.commit()
            self._migrate_json()

    # ------------------------------------------------------------------
    # Внутреннее
    # ------------------------------------------------------------------
    def _migrate_schema(self) -> None:
        """Добавляет новые колонки в уже существующую базу."""
        columns = {
            row["name"] for row in self._conn.execute("PRAGMA table_info(users)")
        }
        for column in ("username", "first_name"):
            if column not in columns:
                self._conn.execute(f"ALTER TABLE users ADD COLUMN {column} TEXT")

    def _migrate_json(self) -> None:
        """Одноразовый перенос старого subscribers.json, если база пуста."""
        json_path = self.path.with_name("subscribers.json")
        if not json_path.exists():
            return
        count = self._conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        if count:
            return

        try:
            data = json.loads(json_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            LOG.error("Не удалось прочитать %s: %s", json_path, exc)
            return

        chats = data.get("chats") if isinstance(data, dict) else None
        if not isinstance(chats, dict) or not chats:
            return

        try:
            with self._conn:
                for chat_id, prefs in chats.items():
                    if not isinstance(prefs, dict):
                        continue
                    self._conn.execute(
                        """
                        INSERT OR IGNORE INTO users
                            (chat_id, faculty, group_name, send_time, last_sent, subscribed)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            str(chat_id),
                            prefs.get("faculty") or self.default_faculty,
                            prefs.get("group") or self.default_group,
                            prefs.get("send_time") or self.default_time,
                            prefs.get("last_sent"),
                            1 if prefs.get("subscribed", True) else 0,
                        ),
                    )
                    for friend in prefs.get("friends") or []:
                        if not isinstance(friend, dict):
                            continue
                        faculty = friend.get("faculty")
                        group = friend.get("group")
                        if not faculty or not group:
                            continue
                        self._conn.execute(
                            """
                            INSERT INTO friends (chat_id, name, faculty, group_name)
                            VALUES (?, ?, ?, ?)
                            """,
                            (
                                str(chat_id),
                                str(friend.get("name") or "Друг")[:50],
                                str(faculty),
                                str(group),
                            ),
                        )
            migrated = json_path.with_name(json_path.name + ".migrated")
            os.replace(json_path, migrated)
            LOG.info("Перенёс профили из %s в SQLite: %s", json_path, self.path)
        except Exception:
            LOG.exception("Не удалось перенести %s в SQLite", json_path)

    def _get_unlocked(self, chat_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            """
            SELECT chat_id, faculty, group_name, send_time, last_sent, subscribed
            FROM users WHERE chat_id = ?
            """,
            (chat_id,),
        ).fetchone()
        if row is None:
            return None
        return self._row_to_prefs(row, self._friends_unlocked(chat_id))

    def _row_to_prefs(self, row: sqlite3.Row, friends: list[dict]) -> dict[str, Any]:
        return {
            "faculty": row["faculty"],
            "group": row["group_name"],
            "send_time": row["send_time"],
            "last_sent": row["last_sent"],
            "subscribed": bool(row["subscribed"]),
            "friends": friends,
        }

    def _friends_unlocked(self, chat_id: str) -> list[dict[str, str]]:
        rows = self._conn.execute(
            """
            SELECT name, faculty, group_name FROM friends
            WHERE chat_id = ? ORDER BY id
            """,
            (chat_id,),
        ).fetchall()
        return [
            {
                "name": row["name"],
                "faculty": row["faculty"],
                "group": row["group_name"],
            }
            for row in rows
        ]

    def _ensure_unlocked(self, chat_id: str) -> None:
        self._conn.execute(
            """
            INSERT OR IGNORE INTO users
                (chat_id, faculty, group_name, send_time, subscribed)
            VALUES (?, ?, ?, ?, 1)
            """,
            (chat_id, self.default_faculty, self.default_group, self.default_time),
        )

    # ------------------------------------------------------------------
    # API
    # ------------------------------------------------------------------
    def get(self, chat_id: int | str) -> dict[str, Any] | None:
        with self._lock:
            return self._get_unlocked(str(chat_id))

    def all(self) -> list[tuple[str, dict[str, Any]]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT chat_id, faculty, group_name, send_time, last_sent, subscribed
                FROM users ORDER BY chat_id
                """
            ).fetchall()
            friend_rows = self._conn.execute(
                "SELECT chat_id, name, faculty, group_name FROM friends ORDER BY id"
            ).fetchall()

        friends_by_chat: dict[str, list[dict[str, str]]] = defaultdict(list)
        for row in friend_rows:
            friends_by_chat[row["chat_id"]].append(
                {
                    "name": row["name"],
                    "faculty": row["faculty"],
                    "group": row["group_name"],
                }
            )

        return [
            (
                row["chat_id"],
                self._row_to_prefs(row, friends_by_chat[row["chat_id"]]),
            )
            for row in rows
        ]

    def ensure(self, chat_id: int | str) -> dict[str, Any]:
        """Добавляет пользователя с настройками по умолчанию или возвращает его."""
        key = str(chat_id)
        with self._lock:
            self._ensure_unlocked(key)
            self._conn.commit()
            prefs = self._get_unlocked(key)
        assert prefs is not None
        return prefs

    def update(self, chat_id: int | str, **values: Any) -> dict[str, Any]:
        key = str(chat_id)
        allowed = {
            "faculty": "faculty",
            "group": "group_name",
            "send_time": "send_time",
            "last_sent": "last_sent",
            "subscribed": "subscribed",
            "username": "username",
            "first_name": "first_name",
        }
        friends = values.pop("friends", None)

        with self._lock:
            self._ensure_unlocked(key)

            assignments: list[str] = []
            params: list[Any] = []
            for field, value in values.items():
                if field not in allowed:
                    raise ValueError(f"Неизвестное поле профиля: {field}")
                if field == "subscribed":
                    value = 1 if value else 0
                assignments.append(f"{allowed[field]} = ?")
                params.append(value)

            if assignments:
                self._conn.execute(
                    f"UPDATE users SET {', '.join(assignments)} WHERE chat_id = ?",
                    (*params, key),
                )

            if friends is not None:
                self._conn.execute("DELETE FROM friends WHERE chat_id = ?", (key,))
                friend_rows = []
                for friend in friends:
                    if not isinstance(friend, dict):
                        continue
                    faculty = str(friend.get("faculty") or "").strip()
                    group = str(friend.get("group") or "").strip()
                    if not faculty or not group:
                        continue
                    friend_rows.append(
                        (
                            key,
                            str(friend.get("name") or "Друг").strip()[:50],
                            faculty,
                            group,
                        )
                    )
                self._conn.executemany(
                    """
                    INSERT INTO friends (chat_id, name, faculty, group_name)
                    VALUES (?, ?, ?, ?)
                    """,
                    friend_rows,
                )

            self._conn.commit()
            prefs = self._get_unlocked(key)

        assert prefs is not None
        return prefs

    def remove(self, chat_id: int | str) -> bool:
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM users WHERE chat_id = ?", (str(chat_id),)
            )
            self._conn.commit()
            return cursor.rowcount > 0

    def record_active(self, chat_id: int | str, day: date) -> None:
        """Отмечает уникальную активность пользователя за день."""
        key = str(chat_id)
        day_str = day.isoformat()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO events (day, chat_id, kind)
                SELECT ?, ?, 'active'
                WHERE NOT EXISTS (
                    SELECT 1 FROM events
                    WHERE day = ? AND chat_id = ? AND kind = 'active'
                )
                """,
                (day_str, key, day_str, key),
            )
            self._conn.commit()

    def record_event(self, chat_id: int | str, kind: str, day: date) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO events (day, chat_id, kind) VALUES (?, ?, ?)",
                (day.isoformat(), str(chat_id), kind),
            )
            self._conn.commit()

    def stats(self, day: date) -> dict[str, Any]:
        day_str = day.isoformat()
        with self._lock:
            total_users = self._conn.execute(
                "SELECT COUNT(*) FROM users"
            ).fetchone()[0]
            subscribed = self._conn.execute(
                "SELECT COUNT(*) FROM users WHERE subscribed = 1"
            ).fetchone()[0]
            total_friends = self._conn.execute(
                "SELECT COUNT(*) FROM friends"
            ).fetchone()[0]
            active_today = self._conn.execute(
                """
                SELECT COUNT(DISTINCT chat_id) FROM events
                WHERE day = ? AND kind = 'active'
                """,
                (day_str,),
            ).fetchone()[0]
            rows = self._conn.execute(
                """
                SELECT kind, COUNT(*) AS count FROM events
                WHERE day = ? GROUP BY kind
                """,
                (day_str,),
            ).fetchall()

        events = {row["kind"]: row["count"] for row in rows}
        return {
            "total_users": total_users,
            "subscribed": subscribed,
            "friends": total_friends,
            "active_today": active_today,
            "events": events,
            "actions_today": sum(events.values()),
        }

    def update_identity(
        self, chat_id: int | str, username: str | None, first_name: str | None
    ) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE users SET username = ?, first_name = ? WHERE chat_id = ?",
                (username, first_name, str(chat_id)),
            )
            self._conn.commit()

    def users_page(
        self, page: int, per_page: int = 10
    ) -> tuple[int, list[dict[str, Any]]]:
        per_page = max(1, per_page)
        offset = max(0, page) * per_page
        with self._lock:
            total = self._conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            rows = self._conn.execute(
                """
                SELECT u.chat_id, u.faculty, u.group_name, u.send_time,
                       u.subscribed, u.last_sent, u.username, u.first_name,
                       (SELECT COUNT(*) FROM friends f
                        WHERE f.chat_id = u.chat_id) AS friends_count
                FROM users u
                ORDER BY u.rowid DESC
                LIMIT ? OFFSET ?
                """,
                (per_page, offset),
            ).fetchall()
        return total, [
            {
                "chat_id": row["chat_id"],
                "faculty": row["faculty"],
                "group": row["group_name"],
                "send_time": row["send_time"],
                "subscribed": bool(row["subscribed"]),
                "last_sent": row["last_sent"],
                "username": row["username"],
                "first_name": row["first_name"],
                "friends": row["friends_count"],
            }
            for row in rows
        ]

    def mark_delivered(self, chat_id: int | str, target: date) -> None:
        """Запоминает дату расписания, которое уже отправлено."""
        self.update(chat_id, last_sent=target.isoformat())
