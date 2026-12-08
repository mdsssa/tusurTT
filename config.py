"""Конфигурация бота (читается из переменных окружения и .env)."""

from __future__ import annotations

import os
import re
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

try:
    from dotenv import load_dotenv

    load_dotenv(BASE_DIR / ".env")
except ImportError:  # python-dotenv не обязателен
    pass


def _env(name: str, default: str) -> str:
    value = os.getenv(name)
    return value.strip() if value and value.strip() else default


BOT_TOKEN = _env("BOT_TOKEN", "")
FACULTY = "fit"
DEFAULT_GROUP = "025"
DEFAULT_SEND_TIME = "20:00"
DATA_FILE = Path(_env("DATA_FILE", str(BASE_DIR / "bot.db")))
CACHE_TTL = int(_env("CACHE_TTL", "1800"))
SCHEDULER_TICK = max(5, int(_env("SCHEDULER_TICK", "30")))
HTTP_TIMEOUT = int(_env("HTTP_TIMEOUT", "20"))
MAX_FRIENDS = max(1, int(_env("MAX_FRIENDS", "10")))

ADMIN_IDS = {
    int(part.strip())
    for part in _env("ADMIN_IDS", "").replace(";", ",").split(",")
    if part.strip().isdigit()
}


def is_admin(chat_id: int | str) -> bool:
    try:
        return int(chat_id) in ADMIN_IDS
    except (TypeError, ValueError):
        return False

GROUP_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
FACULTY_RE = GROUP_RE
TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")

TOKEN_PLACEHOLDER = "123456789:AAExampleTokenReplaceMe"
TOKEN_RE = re.compile(r"^\d{5,12}:[A-Za-z0-9_-]{30,}$")


def is_valid_token(token: str) -> bool:
    """Отсекает пустой/примерочный/явно битый токен до запросов к Telegram."""
    token = token.strip()
    if not token or token == TOKEN_PLACEHOLDER:
        return False
    return bool(TOKEN_RE.match(token))


def normalize_time(value: str) -> str | None:
    """Возвращает время в виде HH:MM или None, если формат неверный."""
    match = TIME_RE.match(value.strip())
    if not match:
        return None
    return f"{int(match.group(1)):02d}:{match.group(2)}"


def is_valid_group(value: str) -> bool:
    return bool(GROUP_RE.match(value.strip()))


def is_valid_faculty(value: str) -> bool:
    return bool(FACULTY_RE.match(value.strip()))


if __name__ == "__main__":
    print("BOT_TOKEN:", "задан" if BOT_TOKEN else "НЕ ЗАДАН")
    print("Группа:", DEFAULT_GROUP)
    print("Время рассылки:", DEFAULT_SEND_TIME)
    print("Файл данных:", DATA_FILE)
