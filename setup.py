#!/usr/bin/env python3
"""Мастер настройки: запрашивает токен у @BotFather и сохраняет его в .env.

Запуск:
    python setup.py
"""

from __future__ import annotations

import getpass
import re
import shutil
import sys
from pathlib import Path

import requests

BASE_DIR = Path(__file__).resolve().parent
ENV_FILE = BASE_DIR / ".env"
EXAMPLE_FILE = BASE_DIR / ".env.example"
TOKEN_RE = re.compile(r"^\d{5,12}:[A-Za-z0-9_-]{30,}$")


def read_env() -> list[str]:
    if not ENV_FILE.exists():
        if not EXAMPLE_FILE.exists():
            print("Не найден .env.example — создай .env вручную.")
            sys.exit(1)
        shutil.copyfile(EXAMPLE_FILE, ENV_FILE)
        ENV_FILE.chmod(0o600)
    return ENV_FILE.read_text(encoding="utf-8").splitlines()


def check_token(token: str) -> str | None:
    """Возвращает имя бота, если токен рабочий, иначе None."""
    try:
        response = requests.get(f"https://api.telegram.org/bot{token}/getMe", timeout=15)
        data = response.json()
    except Exception as exc:  # сеть недоступна — не блокируем сохранение
        print(f"Внимание: не удалось проверить токен онлайн ({exc}). Сохраню как есть.")
        return ""
    if data.get("ok"):
        return data["result"].get("username", "")
    print("Ошибка: Telegram отклонил токен:", data.get("description", "неизвестная ошибка"))
    return None


def main() -> None:
    lines = read_env()
    print("Настройка бота расписания ТУСУР")
    print("Токен берётся у @BotFather в Telegram: /newbot → скопируй строку вида 8123456789:AAH...")
    print("Ввод не отображается на экране — это нормально.\n")

    token = ""
    while True:
        raw = getpass.getpass("Вставь токен: ").strip()
        if raw.lower().startswith("bot_token="):
            raw = raw.split("=", 1)[1].strip()
        if TOKEN_RE.match(raw):
            token = raw
            break
        print("Это не похоже на токен. Нужна строка из цифр, двоеточия и ~35 символов после него.\n")

    username = check_token(token)
    if username is None:
        sys.exit(1)
    if username:
        print(f"Токен рабочий, бот: @{username}")

    replaced = False
    for i, line in enumerate(lines):
        if line.strip().startswith("BOT_TOKEN"):
            lines[i] = f"BOT_TOKEN={token}"
            replaced = True
            break
    if not replaced:
        lines.insert(0, f"BOT_TOKEN={token}")

    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    ENV_FILE.chmod(0o600)
    print(f"\nТокен сохранён в {ENV_FILE}")
    print("Теперь запусти бота:\n    python bot.py")
    print("И нажми /start в Telegram.")


if __name__ == "__main__":
    main()
