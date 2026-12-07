"""Тесты выбора даты для ежедневной рассылки."""

from __future__ import annotations

import sys
import unittest
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot import delivery_target  # noqa: E402

TZ = ZoneInfo("Asia/Tomsk")


class DeliveryTargetTests(unittest.TestCase):
    def test_night_delivery_is_today(self) -> None:
        moment = datetime(2026, 12, 9, 0, 0, tzinfo=TZ)
        target, heading = delivery_target(moment, "00:00")
        self.assertEqual(target, date(2026, 12, 9))
        self.assertEqual(heading, "Расписание на сегодня")

    def test_morning_delivery_is_today(self) -> None:
        moment = datetime(2026, 12, 9, 9, 30, tzinfo=TZ)
        target, _ = delivery_target(moment, "09:30")
        self.assertEqual(target, date(2026, 12, 9))

    def test_evening_delivery_is_tomorrow(self) -> None:
        moment = datetime(2026, 12, 9, 20, 0, tzinfo=TZ)
        target, heading = delivery_target(moment, "20:00")
        self.assertEqual(target, date(2026, 12, 10))
        self.assertEqual(heading, "Расписание на завтра")

    def test_noon_switch(self) -> None:
        moment = datetime(2026, 12, 9, 12, 0, tzinfo=TZ)
        target, _ = delivery_target(moment, "12:00")
        self.assertEqual(target, date(2026, 12, 10))


if __name__ == "__main__":
    unittest.main()
