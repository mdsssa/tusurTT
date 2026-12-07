"""Простое JSON-хранилище подписчиков бота."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from datetime import date
from pathlib import Path
from typing import Any

LOG = logging.getLogger(__name__)


class SubscriberStore:
    """Потокобезопасное хранилище настроек чатов.

    Формат файла::

        {
          "chats": {
            "123456789": {
              "group": "025",
              "send_time": "20:00",
              "last_sent": "2026-12-08"
            }
          }
        }
    """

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
        self._data: dict[str, dict[str, Any]] = {"chats": {}}
        self._load()

    # ------------------------------------------------------------------
    # Файл
    # ------------------------------------------------------------------
    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            with self.path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            chats = data.get("chats")
            if isinstance(chats, dict):
                self._data = {
                    "chats": {str(k): dict(v) for k, v in chats.items() if isinstance(v, dict)}
                }
                # Записи, созданные старой версией, не содержат факультет.
                for prefs in self._data["chats"].values():
                    prefs.setdefault("faculty", self.default_faculty)
                    if not isinstance(prefs.get("friends"), list):
                        prefs["friends"] = []
                    prefs.setdefault("subscribed", True)
            else:
                LOG.warning("В %s нет секции 'chats', начинаю с пустого списка", self.path)
        except (OSError, json.JSONDecodeError) as exc:
            LOG.error("Не удалось прочитать %s: %s", self.path, exc)

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.path.parent), prefix=self.path.name + ".", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self._data, fh, ensure_ascii=False, indent=2)
                fh.write("\n")
            os.replace(tmp_name, self.path)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    # ------------------------------------------------------------------
    # API
    # ------------------------------------------------------------------
    def get(self, chat_id: int | str) -> dict[str, Any] | None:
        with self._lock:
            prefs = self._data["chats"].get(str(chat_id))
            return dict(prefs) if prefs else None

    def all(self) -> list[tuple[str, dict[str, Any]]]:
        with self._lock:
            return [(chat_id, dict(prefs)) for chat_id, prefs in self._data["chats"].items()]

    def ensure(self, chat_id: int | str) -> dict[str, Any]:
        """Добавляет чат с настройками по умолчанию или возвращает существующие."""
        key = str(chat_id)
        with self._lock:
            prefs = self._data["chats"].get(key)
            if prefs is None:
                prefs = {
                    "faculty": self.default_faculty,
                    "group": self.default_group,
                    "send_time": self.default_time,
                    "last_sent": None,
                    "friends": [],
                    "subscribed": True,
                }
                self._data["chats"][key] = prefs
                self._save()
            return dict(prefs)

    def update(self, chat_id: int | str, **values: Any) -> dict[str, Any]:
        key = str(chat_id)
        with self._lock:
            prefs = self._data["chats"].setdefault(
                key,
                {
                    "faculty": self.default_faculty,
                    "group": self.default_group,
                    "send_time": self.default_time,
                    "last_sent": None,
                    "friends": [],
                    "subscribed": True,
                },
            )
            prefs.update(values)
            self._save()
            return dict(prefs)

    def remove(self, chat_id: int | str) -> bool:
        with self._lock:
            existed = self._data["chats"].pop(str(chat_id), None) is not None
            if existed:
                self._save()
            return existed

    def mark_sent(self, chat_id: int | str, day: date) -> None:
        self.update(chat_id, last_sent=day.isoformat())
