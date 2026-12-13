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
        self.path = Path(self.tmp.name) / "bot.db"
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
        self.store.mark_delivered(1, date(2026, 12, 8))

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

    def test_stats_and_active_dedup(self) -> None:
        day = date(2026, 12, 8)
        self.store.ensure(1)
        self.store.ensure(2)
        self.store.record_active(1, day)
        self.store.record_active(1, day)
        self.store.record_active(2, day)
        self.store.record_event(1, "schedule", day)
        self.store.record_event(1, "schedule", day)
        self.store.record_event(1, "registration", day)

        stats = self.store.stats(day)
        self.assertEqual(stats["total_users"], 2)
        self.assertEqual(stats["subscribed"], 2)
        self.assertEqual(stats["active_today"], 2)
        self.assertEqual(stats["events"]["schedule"], 2)
        self.assertEqual(stats["events"]["registration"], 1)
        self.assertEqual(stats["actions_today"], 5)

        total, users = self.store.users_page(0)
        self.assertEqual(total, 2)
        self.assertEqual(len(users), 2)
        self.assertEqual(users[0]["chat_id"], "2")

    def test_identity_and_pagination(self) -> None:
        self.store.ensure(1)
        self.store.update(1, username="ivan", first_name="Иван")
        self.store.ensure(2)
        self.store.update(2, username="petr", first_name="Пётр")
        self.store.ensure(3)

        total, first_page = self.store.users_page(0, per_page=2)
        self.assertEqual(total, 3)
        self.assertEqual([user["chat_id"] for user in first_page], ["3", "2"])

        total, second_page = self.store.users_page(1, per_page=2)
        self.assertEqual(total, 3)
        self.assertEqual(len(second_page), 1)
        self.assertEqual(second_page[0]["chat_id"], "1")
        self.assertEqual(second_page[0]["username"], "ivan")

        self.store.update_identity(1, "new_ivan", "Новый Иван")
        _, page = self.store.users_page(0, per_page=10)
        ivan = next(user for user in page if user["chat_id"] == "1")
        self.assertEqual(ivan["username"], "new_ivan")
        self.assertEqual(ivan["first_name"], "Новый Иван")

    def test_json_migration(self) -> None:
        json_path = Path(self.tmp.name) / "subscribers.json"
        json_path.write_text(
            json.dumps(
                {
                    "chats": {
                        "7": {
                            "faculty": "fet",
                            "group": "8-1",
                            "send_time": "19:00",
                            "subscribed": False,
                            "friends": [
                                {"name": "Иван", "faculty": "fit", "group": "025"}
                            ],
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        db_path = Path(self.tmp.name) / "migrated.db"
        store = SubscriberStore(
            db_path,
            default_group="025",
            default_time="20:00",
            default_faculty="fit",
        )
        prefs = store.get(7)
        self.assertEqual(prefs["faculty"], "fet")
        self.assertEqual(prefs["group"], "8-1")
        self.assertFalse(prefs["subscribed"])
        self.assertEqual(prefs["friends"][0]["name"], "Иван")
        self.assertFalse(json_path.exists())
        self.assertTrue((Path(self.tmp.name) / "subscribers.json.migrated").exists())

    def test_corrupt_json_migration_does_not_crash(self) -> None:
        json_path = Path(self.tmp.name) / "subscribers.json"
        json_path.write_text("not json", encoding="utf-8")
        db_path = Path(self.tmp.name) / "corrupt.db"
        store = SubscriberStore(db_path, default_group="025", default_time="20:00")
        self.assertEqual(store.all(), [])
        store.ensure(5)
        self.assertEqual(store.get(5)["group"], "025")


if __name__ == "__main__":
    unittest.main()
