"""Тесты парсера iCal и форматирования сообщений (без сети и Telegram)."""

from __future__ import annotations

import sys
import unittest
from datetime import date
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from timetable import (  # noqa: E402
    FACULTIES,
    FACULTIES_ORDER,
    Lesson,
    TimetableClient,
    faculty_name,
    faculty_short,
    format_day_message,
    format_week_message,
    parse_ics,
    split_message,
)

TZ = ZoneInfo("Asia/Tomsk")

FIXTURE = """BEGIN:VCALENDAR
PRODID:-//timetable.tusur.ru//RU
VERSION:2.0
BEGIN:VEVENT
DTSTART;TZID=Asia/Novosibirsk;VALUE=DATE-TIME:20261209T131500
DTEND;TZID=Asia/Novosibirsk;VALUE=DATE-TIME:20261209T145000
DESCRIPTION:Практика\\, Лариошина И.А.
SUMMARY:Математическая логика и теория алгоритмов
LOCATION:ф 315б
END:VEVENT
BEGIN:VEVENT
DTSTART;TZID=Asia/Novosibirsk;VALUE=DATE-TIME:20261210T085000
DTEND;TZID=Asia/Novosibirsk;VALUE=DATE-TIME:20261210T102500
DESCRIPTION:Лекция\\, реализуется в эиос\\, Иванов И.И.
SUMMARY:Очень длинное название предмета
 , которое переносится на вторую строку
LOCATION:ф 220
END:VEVENT
BEGIN:VEVENT
DTSTART;VALUE=DATE:20261212
DTEND;VALUE=DATE:20261213
SUMMARY:Субботнее мероприятие
END:VEVENT
END:VCALENDAR
"""


class ParseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.lessons = parse_ics(FIXTURE, TZ)

    def test_event_count_and_order(self) -> None:
        self.assertEqual(len(self.lessons), 3)
        self.assertEqual(
            [lesson.start.date() for lesson in self.lessons],
            [date(2026, 12, 9), date(2026, 12, 10), date(2026, 12, 12)],
        )

    def test_fields(self) -> None:
        lesson = self.lessons[0]
        self.assertEqual(lesson.title, "Математическая логика и теория алгоритмов")
        self.assertEqual(lesson.kind, "Практика")
        self.assertEqual(lesson.teachers, ("Лариошина И.А.",))
        self.assertEqual(lesson.location, "ф 315б")
        self.assertEqual(lesson.start.strftime("%H:%M"), "13:15")
        self.assertEqual(lesson.end.strftime("%H:%M"), "14:50")
        self.assertEqual(lesson.start.tzinfo, TZ)

    def test_folding_notes_and_all_day(self) -> None:
        lecture = self.lessons[1]
        self.assertEqual(lecture.title, "Очень длинное название предмета, которое переносится на вторую строку")
        self.assertEqual(lecture.teachers, ("Иванов И.И.",))
        self.assertEqual(lecture.notes, ("реализуется в эиос",))

        all_day = self.lessons[2]
        self.assertTrue(all_day.all_day)
        self.assertEqual(all_day.time_range(), "весь день")


class FacultyTests(unittest.TestCase):
    def test_metadata(self) -> None:
        self.assertTrue(FACULTIES_ORDER)
        self.assertEqual(set(FACULTIES_ORDER), set(FACULTIES))
        self.assertIn("Факультет", faculty_name("fit"))
        self.assertEqual(faculty_short("fit"), "ФИТ")
        self.assertEqual(faculty_name("unknown"), "unknown")


class ClientTests(unittest.TestCase):
    def test_url_for_faculty_and_group(self) -> None:
        client = TimetableClient(faculty="fit", group="025", tz=TZ)
        self.assertEqual(
            client.url_for(),
            "https://timetable.tusur.ru/faculties/fit/groups/025.ics",
        )
        self.assertEqual(
            client.url_for(group="8-123", faculty="fet"),
            "https://timetable.tusur.ru/faculties/fet/groups/8-123.ics",
        )


class FormatTests(unittest.TestCase):
    def setUp(self) -> None:
        self.lessons = parse_ics(FIXTURE, TZ)

    def test_day_message(self) -> None:
        text = format_day_message(
            self.lessons, date(2026, 12, 9), TZ, "Расписание на завтра"
        )
        self.assertIn("Расписание на завтра", text)
        self.assertIn("среда, 9 декабря 2026", text)
        self.assertIn("13:15–14:50", text)
        self.assertIn("Тип: Практика", text)
        self.assertIn("Преподаватель: Лариошина И.А.", text)
        self.assertIn("Аудитория: ф 315б", text)
        self.assertIn("1.", text)

    def test_no_emoji(self) -> None:
        texts = [
            format_day_message(self.lessons, date(2026, 12, 9), TZ, "Расписание"),
            format_week_message(self.lessons, date(2026, 12, 7), TZ),
            format_day_message(self.lessons, date(2026, 12, 11), TZ),
        ]
        for text in texts:
            for char in text:
                code = ord(char)
                self.assertFalse(
                    0x1F000 <= code <= 0x1FAFF
                    or 0x2600 <= code <= 0x27BF
                    or code == 0xFE0F,
                    f"Найден эмодзи {char!r} в сообщении",
                )

    def test_empty_day(self) -> None:
        text = format_day_message(self.lessons, date(2026, 12, 11), TZ)
        self.assertIn("Занятий нет", text)

    def test_html_escaping(self) -> None:
        lesson = Lesson(
            start=parse_ics(FIXTURE, TZ)[0].start,
            end=parse_ics(FIXTURE, TZ)[0].end,
            title="<script>alert(1)</script>",
            kind="Лекция & практика",
        )
        text = format_day_message([lesson], date(2026, 12, 9), TZ)
        self.assertNotIn("<script>", text)
        self.assertIn("&lt;script&gt;", text)
        self.assertIn("Лекция &amp; практика", text)

    def test_week_message(self) -> None:
        text = format_week_message(self.lessons, date(2026, 12, 7), TZ)
        self.assertIn("7–13 декабря 2026", text)
        self.assertIn("Среда, 9 декабря", text)
        self.assertIn("Четверг, 10 декабря", text)
        self.assertIn("Суббота, 12 декабря", text)
        self.assertNotIn("Понедельник", text)

    def test_split_message(self) -> None:
        text = "\n\n".join(f"Блок {i} " + "x" * 800 for i in range(10))
        chunks = split_message(text, limit=1500)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(chunk) <= 1500 for chunk in chunks))
        self.assertEqual("\n\n".join(chunks), text)


if __name__ == "__main__":
    unittest.main()
