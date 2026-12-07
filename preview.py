#!/usr/bin/env python3
"""Предпросмотр расписания без Telegram.

Примеры:
    python preview.py tomorrow
    python preview.py today
    python preview.py week
    python preview.py 2026-12-09
    python preview.py tomorrow --group 025 --faculty fit
    python preview.py tomorrow --ics ./sample.ics
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import config
from timetable import (
    TimetableClient,
    TimetableError,
    format_day_message,
    format_week_message,
    parse_ics,
)


def parse_target(value: str, tz: ZoneInfo) -> date:
    value = value.strip().lower()
    today = datetime.now(tz).date()
    if value == "today":
        return today
    if value == "tomorrow":
        return today + timedelta(days=1)
    if value in ("week", "current-week"):
        return today - timedelta(days=today.weekday())
    try:
        return date.fromisoformat(value)
    except ValueError:
        pass
    try:
        return datetime.strptime(value, "%d.%m.%Y").date()
    except ValueError:
        raise SystemExit(f"Не понял дату {value!r}. Примеры: tomorrow, today, week, 2026-12-09, 09.12.2026")


def main() -> None:
    parser = argparse.ArgumentParser(description="Показать расписание ТУСУР в виде сообщения бота")
    parser.add_argument("target", nargs="?", default="tomorrow", help="today | tomorrow | week | YYYY-MM-DD")
    parser.add_argument("--group", default=config.DEFAULT_GROUP, help="номер группы, например 025")
    parser.add_argument("--faculty", default=config.FACULTY, help="факультет в URL, например fit")
    parser.add_argument("--ics", type=Path, help="разобрать локальный .ics вместо загрузки с сайта")
    parser.add_argument("--timezone", default=config.TIMEZONE)
    args = parser.parse_args()

    tz = ZoneInfo(args.timezone)
    target = parse_target(args.target, tz)

    if args.ics:
        text = args.ics.read_text(encoding="utf-8")
        lessons = parse_ics(text, tz)
    else:
        client = TimetableClient(
            faculty=args.faculty,
            group=args.group,
            tz=tz,
            cache_ttl=0,
            timeout=config.HTTP_TIMEOUT,
        )
        try:
            lessons = client.get_lessons(force=True)
        except TimetableError as exc:
            print(f"Ошибка: {exc}", file=sys.stderr)
            sys.exit(1)

    if args.target.strip().lower() in ("week", "current-week"):
        print(format_week_message(lessons, target, tz))
    else:
        today = datetime.now(tz).date()
        if target == today:
            heading = "Расписание на сегодня"
        elif target == today + timedelta(days=1):
            heading = "Расписание на завтра"
        else:
            heading = "Расписание"
        print(format_day_message(lessons, target, tz, heading))


if __name__ == "__main__":
    main()
