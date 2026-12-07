"""Загрузка и разбор расписания ТУСУР (iCal) + форматирование сообщений."""

from __future__ import annotations

import html
import logging
import re
import threading
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from time import monotonic
from typing import Iterable
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests

LOG = logging.getLogger(__name__)

DEFAULT_TZ = "Asia/Tomsk"
ICS_URL_TEMPLATE = "https://timetable.tusur.ru/faculties/{faculty}/groups/{group}.ics"
USER_AGENT = "Mozilla/5.0 (compatible; tusur-timetable-bot/1.0)"

MONTHS_GEN = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)
WEEKDAYS = (
    "понедельник", "вторник", "среда", "четверг",
    "пятница", "суббота", "воскресенье",
)
WEEKDAYS_CAP = (
    "Понедельник", "Вторник", "Среда", "Четверг",
    "Пятница", "Суббота", "Воскресенье",
)
WEEKDAYS_SHORT = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")

# Коды и названия факультетов ТУСУР с сайта timetable.tusur.ru.
FACULTIES = {
    "fit": "Факультет инновационных технологий",
    "fvs": "Факультет вычислительных систем",
    "fsu": "Факультет систем управления",
    "iret": "Институт радиоэлектронной техники",
    "ef": "Экономический факультет",
    "gf": "Гуманитарный факультет",
    "yuf": "Юридический факультет",
    "fb": "Факультет безопасности",
    "fdo": "Факультет дистанционного обучения",
    "pish": "Передовая инженерная школа электронного приборостроения",
    "aspirantura": "Аспирантура",
}
FACULTY_SHORT = {
    "fit": "ФИТ",
    "fvs": "ФВС",
    "fsu": "ФСУ",
    "iret": "ИРЭТ",
    "ef": "ЭФ",
    "gf": "ГФ",
    "yuf": "ЮФ",
    "fb": "ФБ",
    "fdo": "ФДО",
    "pish": "ПИШ",
    "aspirantura": "Аспирантура",
}
FACULTIES_ORDER = (
    "fit", "fvs", "fsu", "iret", "ef", "gf",
    "yuf", "fb", "fdo", "pish", "aspirantura",
)


def faculty_name(code: str) -> str:
    return FACULTIES.get(code, code)


def faculty_short(code: str) -> str:
    return FACULTY_SHORT.get(code, code)

TELEGRAM_LIMIT = 4096


class TimetableError(Exception):
    """Расписание не удалось получить или разобрать."""


@dataclass(frozen=True)
class Lesson:
    start: datetime
    end: datetime
    title: str
    kind: str = ""
    teachers: tuple[str, ...] = ()
    location: str = ""
    notes: tuple[str, ...] = ()
    all_day: bool = False

    def local_start(self, tz: ZoneInfo) -> datetime:
        return self.start.astimezone(tz)

    def time_range(self) -> str:
        if self.all_day:
            return "весь день"
        return f"{self.start.strftime('%H:%M')}–{self.end.strftime('%H:%M')}"


# --------------------------------------------------------------------------
# Разбор iCal
# --------------------------------------------------------------------------

def _unfold(text: str) -> str:
    """Склеивает «свёрнутые» строки iCal (продолжение начинается с пробела)."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return re.sub(r"\n[ \t]", "", text)


def _unescape(value: str) -> str:
    """Раскрывает экранирование текстовых значений iCal."""
    def repl(match: re.Match[str]) -> str:
        char = match.group(1)
        if char in ("n", "N"):
            return "\n"
        return char

    return re.sub(r"\\([\\;,nN])", repl, value)


def _parse_datetime(value: str, params: dict[str, str], tz: ZoneInfo) -> tuple[datetime, bool]:
    """Возвращает (aware datetime, all_day)."""
    value = value.strip()
    if value.endswith("Z"):
        dt = datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        return dt, False
    if "T" in value:
        dt = datetime.strptime(value, "%Y%m%dT%H%M%S")
        tzid = params.get("TZID")
        source_tz = tz
        if tzid:
            try:
                source_tz = ZoneInfo(tzid)
            except (ZoneInfoNotFoundError, ValueError):
                LOG.warning("Неизвестная таймзона %r, использую %s", tzid, tz)
        return dt.replace(tzinfo=source_tz), False

    day = datetime.strptime(value, "%Y%m%d").replace(tzinfo=tz)
    return day, True


def _split_description(description: str) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    """Делит описание вида «Практика, реализуется в эиос, Иванов И.И.»."""
    if not description.strip():
        return "", (), ()

    parts = [part.strip() for part in description.split(",") if part.strip()]
    if not parts:
        return "", (), ()

    kind = parts[0]
    teachers: list[str] = []
    notes: list[str] = []
    for part in parts[1:]:
        low = part.lower()
        if low.startswith("с ") or "реализуется" in low or "дистанц" in low:
            notes.append(part)
        else:
            teachers.append(part)
    return kind, tuple(teachers), tuple(notes)


def _lesson_from_props(props: dict[str, tuple[str, dict[str, str]]], tz: ZoneInfo) -> Lesson | None:
    start_prop = props.get("DTSTART")
    if not start_prop:
        return None
    start, all_day = _parse_datetime(start_prop[0], start_prop[1], tz)

    end_prop = props.get("DTEND")
    if end_prop:
        end, _ = _parse_datetime(end_prop[0], end_prop[1], tz)
    elif all_day:
        end = start + timedelta(days=1)
    else:
        end = start + timedelta(minutes=90)

    title = _unescape(props.get("SUMMARY", ("", {}))[0]).strip() or "Без названия"
    description = _unescape(props.get("DESCRIPTION", ("", {}))[0])
    location = _unescape(props.get("LOCATION", ("", {}))[0]).strip()
    kind, teachers, notes = _split_description(description)

    return Lesson(
        start=start.astimezone(tz),
        end=end.astimezone(tz),
        title=title,
        kind=kind,
        teachers=teachers,
        location=location,
        notes=notes,
        all_day=all_day,
    )


def parse_ics(text: str, tz: ZoneInfo) -> list[Lesson]:
    """Разбирает iCal-календарь ТУСУР в список занятий."""
    text = _unfold(text)
    lessons: list[Lesson] = []
    current: dict[str, tuple[str, dict[str, str]]] | None = None

    for line in text.split("\n"):
        stripped = line.strip()
        if stripped == "BEGIN:VEVENT":
            current = {}
            continue
        if stripped == "END:VEVENT":
            if current is not None:
                lesson = _lesson_from_props(current, tz)
                if lesson is not None:
                    lessons.append(lesson)
            current = None
            continue
        if current is None or not line or line.startswith("BEGIN:"):
            continue

        name, sep, value = line.partition(":")
        if not sep:
            continue
        parts = name.split(";")
        prop = parts[0].upper()
        params: dict[str, str] = {}
        for part in parts[1:]:
            key, _, param_value = part.partition("=")
            params[key.upper()] = param_value
        current[prop] = (value, params)

    lessons.sort(key=lambda lesson: (lesson.start, lesson.end))
    return lessons


# --------------------------------------------------------------------------
# Загрузка с сайта
# --------------------------------------------------------------------------

class TimetableClient:
    """Клиент iCal-экспорта ТУСУР с кэшем."""

    def __init__(
        self,
        faculty: str = "fit",
        group: str = "025",
        tz: ZoneInfo | None = None,
        cache_ttl: int = 1800,
        timeout: int = 20,
    ) -> None:
        self.faculty = faculty
        self.group = group
        self.tz = tz or ZoneInfo(DEFAULT_TZ)
        self.cache_ttl = cache_ttl
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT})
        self._cache: dict[str, tuple[float, list[Lesson]]] = {}
        self._lock = threading.Lock()

    def url_for(self, group: str | None = None, faculty: str | None = None) -> str:
        group = group or self.group
        faculty = faculty or self.faculty
        return ICS_URL_TEMPLATE.format(
            faculty=quote(faculty, safe=""),
            group=quote(group, safe=""),
        )

    def get_lessons(
        self,
        group: str | None = None,
        faculty: str | None = None,
        force: bool = False,
    ) -> list[Lesson]:
        group = group or self.group
        faculty = faculty or self.faculty
        cache_key = f"{faculty}/{group}"
        now = monotonic()
        with self._lock:
            cached = self._cache.get(cache_key)
            if cached and not force and now - cached[0] < self.cache_ttl:
                return list(cached[1])

        lessons = self._fetch(faculty, group)
        with self._lock:
            self._cache[cache_key] = (monotonic(), lessons)
        return list(lessons)

    def _fetch(self, faculty: str, group: str) -> list[Lesson]:
        url = self.url_for(group=group, faculty=faculty)
        LOG.info("Загружаю расписание: %s", url)
        try:
            response = self.session.get(url, timeout=self.timeout)
            response.raise_for_status()
        except requests.RequestException as exc:
            raise TimetableError(f"Не удалось скачать расписание: {exc}") from exc

        text = response.content.decode("utf-8", errors="replace")
        if "BEGIN:VCALENDAR" not in text:
            raise TimetableError("Сайт вернул не iCal-файл (возможно, изменился адрес).")
        try:
            return parse_ics(text, self.tz)
        except ValueError as exc:
            raise TimetableError(f"Не удалось разобрать расписание: {exc}") from exc


# --------------------------------------------------------------------------
# Форматирование
# --------------------------------------------------------------------------

def format_date(d: date) -> str:
    return f"{d.day} {MONTHS_GEN[d.month - 1]} {d.year}"


def format_day_label(d: date) -> str:
    return f"{WEEKDAYS[d.weekday()]}, {format_date(d)}"


def format_date_range(start: date, end: date) -> str:
    if start.year == end.year and start.month == end.month:
        return f"{start.day}–{end.day} {MONTHS_GEN[start.month - 1]} {start.year}"
    if start.year == end.year:
        return (
            f"{start.day} {MONTHS_GEN[start.month - 1]} – "
            f"{end.day} {MONTHS_GEN[end.month - 1]} {start.year}"
        )
    return f"{format_date(start)} – {format_date(end)}"


def lessons_on(lessons: Iterable[Lesson], target: date, tz: ZoneInfo) -> list[Lesson]:
    result = [
        lesson
        for lesson in lessons
        if lesson.start.astimezone(tz).date() == target
    ]
    result.sort(key=lambda lesson: (lesson.start, lesson.end, lesson.title))
    return result


def _esc(value: str) -> str:
    return html.escape(value, quote=False)


def format_lesson(lesson: Lesson, index: int) -> str:
    lines = [
        f"{index}. {lesson.time_range()}",
        f"<b>{_esc(lesson.title)}</b>",
    ]
    if lesson.kind:
        lines.append(f"Тип: {_esc(lesson.kind)}")
    if lesson.teachers:
        lines.append(f"Преподаватель: {_esc(', '.join(lesson.teachers))}")
    if lesson.location:
        lines.append(f"Аудитория: {_esc(lesson.location)}")
    for note in lesson.notes:
        lines.append(f"Примечание: {_esc(note)}")
    return "\n".join(lines)


def format_day_message(
    lessons: Iterable[Lesson],
    target: date,
    tz: ZoneInfo,
    heading: str = "Расписание",
) -> str:
    day_lessons = lessons_on(lessons, target, tz)
    header = (
        f"<b>{_esc(heading)}</b>\n"
        f"<i>{format_day_label(target)}</i>"
    )
    if not day_lessons:
        return f"{header}\n\n<b>Занятий нет</b>"

    blocks = [format_lesson(lesson, i) for i, lesson in enumerate(day_lessons, start=1)]
    return header + "\n\n" + "\n\n".join(blocks)


def format_week_message(
    lessons: Iterable[Lesson],
    week_start: date,
    tz: ZoneInfo,
) -> str:
    week_end = week_start + timedelta(days=6)
    header = (
        "<b>Расписание на неделю</b>\n"
        f"<i>{format_date_range(week_start, week_end)}</i>"
    )

    blocks: list[str] = []
    for offset in range(7):
        day = week_start + timedelta(days=offset)
        day_lessons = lessons_on(lessons, day, tz)
        if not day_lessons:
            continue
        day_block = [f"<b>{WEEKDAYS_CAP[day.weekday()]}, {day.day} {MONTHS_GEN[day.month - 1]}</b>"]
        for i, lesson in enumerate(day_lessons, start=1):
            day_block.append(format_lesson(lesson, i))
        blocks.append("\n\n".join(day_block))

    if not blocks:
        return f"{header}\n\n<b>На этой неделе занятий нет</b>"
    return header + "\n\n" + "\n\n\n".join(blocks)


def split_message(text: str, limit: int = TELEGRAM_LIMIT - 96) -> list[str]:
    """Делит длинное сообщение по абзацам, не превышая лимит Telegram."""
    if len(text) <= limit:
        return [text]

    chunks: list[str] = []
    current = ""
    for block in text.split("\n\n"):
        candidate = f"{current}\n\n{block}" if current else block
        if len(candidate) <= limit:
            current = candidate
            continue
        if current:
            chunks.append(current)
            current = ""
        while len(block) > limit:
            chunks.append(block[:limit])
            block = block[limit:]
        current = block
    if current:
        chunks.append(current)
    return chunks
