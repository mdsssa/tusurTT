"""Тесты хранилища подписчиков и валидации настроек."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config  # noqa: E402
from storage import SubscriberStore  # noqa: E402


class TimeValidationTests(unittest.TestCase):
    def test_normalize_time(self) -> None:
        self.assertEqual(config.normalize_time("9:05"), "09:05")
        self.assertEqual(config.normalize_time("23:59"), "23:59")
        self.assertIsNone(config.normalize_time("24:00"))
        self.assertIsNone(config.normalize_time("12:60"))
        self.assertIsNone(config.normalize_time("abc"))

    def test_group_validation(self) -> None:
        self.assertTrue(config.is_valid_group("025"))
        self.assertTrue(config.is_valid_group("8-123"))
        self.assertFalse(config.is_valid_group("../../etc/passwd"))
        self.assertFalse(config.is_valid_group(""))

    def test_token_validation(self) -> None:
        self.assertFalse(config.is_valid_token(""))
        self.assertFalse(config.is_valid_token(config.TOKEN_PLACEHOLDER))
        self.assertTrue(config.is_valid_token("8123456789:" + "A" * 35))
        self.assertFalse(config.is_valid_token("8123456789:short"))


class StoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "subscribers.json"
        self.store = SubscriberStore(self.path, default_group="025", default_time="20:00")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_defaults_and_persistence(self) -> None:
        prefs = self.store.ensure(123)
        self.assertEqual(prefs["faculty"], "fit")
        self.assertEqual(prefs["group"], "025")
        self.assertEqual(prefs["send_time"], "20:00")
        self.assertIsNone(prefs["last_sent"])
        self.assertEqual(prefs["friends"], [])
        self.assertTrue(prefs["subscribed"])
        self.assertTrue(self.path.exists())

        reloaded = SubscriberStore(self.path, default_group="025", default_time="20:00")
        self.assertEqual(reloaded.get(123)["group"], "025")
        self.assertEqual(reloaded.get(123)["faculty"], "fit")

    def test_update_mark_and_remove(self) -> None:
        self.store.ensure(1)
        self.store.update(1, faculty="fet", group="8-123", send_time="21:30")
        self.store.mark_sent(1, date(2026, 12, 8))

        prefs = self.store.get(1)
        self.assertEqual(prefs["faculty"], "fet")
        self.assertEqual(prefs["group"], "8-123")
        self.assertEqual(prefs["send_time"], "21:30")
        self.assertEqual(prefs["last_sent"], "2026-12-08")

        self.assertTrue(self.store.remove(1))
        self.assertFalse(self.store.remove(1))
        self.assertIsNone(self.store.get(1))

    def test_all_returns_snapshot(self) -> None:
        self.store.ensure(1)
        self.store.ensure(2)
        snapshot = self.store.all()
        self.assertEqual({chat_id for chat_id, _ in snapshot}, {"1", "2"})
        snapshot[0][1]["group"] = "changed"
        self.assertEqual(self.store.get(1)["group"], "025")

    def test_friends_are_persisted(self) -> None:
        friend = {"name": "Иван", "faculty": "fit", "group": "025"}
        self.store.ensure(1)
        self.store.update(1, friends=[friend])
        reloaded = SubscriberStore(self.path, default_group="025", default_time="20:00")
        self.assertEqual(reloaded.get(1)["friends"], [friend])

    def test_subscription_toggle_keeps_profile(self) -> None:
        self.store.ensure(1)
        self.store.update(1, subscribed=False)
        prefs = self.store.get(1)
        self.assertFalse(prefs["subscribed"])
        self.assertEqual(prefs["group"], "025")

        reloaded = SubscriberStore(self.path, default_group="025", default_time="20:00")
        self.assertFalse(reloaded.get(1)["subscribed"])

    def test_old_records_get_default_faculty(self) -> None:
        self.path.write_text(
            json.dumps({"chats": {"7": {"group": "8-1", "send_time": "19:00"}}}),
            encoding="utf-8",
        )
        store = SubscriberStore(
            self.path,
            default_group="025",
            default_time="20:00",
            default_faculty="fit",
        )
        self.assertEqual(store.get(7)["faculty"], "fit")
        self.assertEqual(store.get(7)["group"], "8-1")
        self.assertEqual(store.get(7)["friends"], [])
        self.assertTrue(store.get(7)["subscribed"])

    def test_corrupt_file_does_not_crash(self) -> None:
        self.path.write_text("not json", encoding="utf-8")
        store = SubscriberStore(self.path, default_group="025", default_time="20:00")
        self.assertEqual(store.all(), [])
        store.ensure(5)
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertIn("5", data["chats"])


if __name__ == "__main__":
    unittest.main()
