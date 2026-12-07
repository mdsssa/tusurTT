#!/usr/bin/env python3
"""Telegram-бот с расписанием ТУСУР: присылает расписание на следующий день."""

from __future__ import annotations

import html
import logging
import sys
import threading
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import telebot
from telebot.apihelper import ApiTelegramException
from telebot.types import InlineKeyboardButton, InlineKeyboardMarkup

import config
from storage import SubscriberStore
from timetable import (
    DEFAULT_TZ,
    FACULTIES,
    FACULTIES_ORDER,
    WEEKDAYS_SHORT,
    TimetableClient,
    TimetableError,
    faculty_name,
    faculty_short,
    format_date_range,
    format_day_message,
    split_message,
)

LOG = logging.getLogger("tusur-bot")

COMMANDS = [
    ("start", "главное меню"),
    ("menu", "главное меню"),
    ("register", "указать факультет и группу"),
    ("today", "расписание на сегодня"),
    ("tomorrow", "расписание на завтра"),
    ("week", "расписание на неделю"),
    ("time", "время рассылки, например /time 21:30"),
    ("faculty", "сменить факультет"),
    ("group", "сменить группу"),
    ("settings", "настройки"),
    ("cancel", "отменить действие"),
    ("stop", "отписаться от рассылки"),
    ("help", "справка"),
]


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    if not config.BOT_TOKEN:
        LOG.error(
            "Не задан BOT_TOKEN. Создай файл .env на основе .env.example "
            "и вставь токен от @BotFather."
        )
        sys.exit(1)

    if not config.is_valid_token(config.BOT_TOKEN):
        LOG.error(
            "BOT_TOKEN в %s не похож на настоящий токен (сейчас там заглушка "
            "или опечатка).\n"
            "Открой файл .env и замени строку BOT_TOKEN=... на токен от @BotFather.\n"
            "Пример правильной строки: BOT_TOKEN=8123456789:AAH... (без кавычек и пробелов).",
            config.BASE_DIR / ".env",
        )
        sys.exit(1)

    try:
        tz = ZoneInfo(config.TIMEZONE)
    except (ZoneInfoNotFoundError, ValueError):
        LOG.error("Неизвестный часовой пояс %r, использую %s", config.TIMEZONE, DEFAULT_TZ)
        tz = ZoneInfo(DEFAULT_TZ)

    store = SubscriberStore(
        config.DATA_FILE,
        default_group=config.DEFAULT_GROUP,
        default_time=config.DEFAULT_SEND_TIME,
        default_faculty=config.FACULTY,
    )
    client = TimetableClient(
        faculty=config.FACULTY,
        group=config.DEFAULT_GROUP,
        tz=tz,
        cache_ttl=config.CACHE_TTL,
        timeout=config.HTTP_TIMEOUT,
    )
    bot = telebot.TeleBot(config.BOT_TOKEN, parse_mode="HTML")
    stop_event = threading.Event()

    # Чат -> шаг диалога: faculty / group / time.
    pending: dict[int, dict[str, str]] = {}
    pending_lock = threading.Lock()

    try:
        me = bot.get_me()
        LOG.info("Токен принят, бот: @%s (%s)", me.username, me.first_name)
    except ApiTelegramException as exc:
        if exc.error_code == 401:
            LOG.error(
                "Telegram отклонил токен (401 Unauthorized).\n"
                "Проверь, что в %s записан полный токен от @BotFather, "
                "что он не отозван и скопирован без лишних символов.",
                config.BASE_DIR / ".env",
            )
        else:
            LOG.error("Telegram API вернул ошибку: %s", exc)
        sys.exit(1)
    except Exception:
        LOG.exception("Не удалось подключиться к Telegram. Проверь интернет.")
        sys.exit(1)

    # ------------------------------------------------------------------
    # Общие помощники
    # ------------------------------------------------------------------
    def today() -> date:
        return datetime.now(tz).date()

    def faculty_of(prefs: dict) -> str:
        return str(prefs.get("faculty") or config.FACULTY)

    def group_of(prefs: dict) -> str:
        return str(prefs.get("group") or config.DEFAULT_GROUP)

    def make_keyboard(rows: list[list[tuple[str, str]]]) -> InlineKeyboardMarkup:
        markup = InlineKeyboardMarkup()
        for row in rows:
            markup.row(
                *[InlineKeyboardButton(label, callback_data=data) for label, data in row]
            )
        return markup

    def main_keyboard() -> InlineKeyboardMarkup:
        return make_keyboard(
            [
                [("Сегодня", "menu:today"), ("Завтра", "menu:tomorrow")],
                [("Неделя", "menu:week")],
                [("Настройки", "menu:settings")],
            ]
        )

    def week_keyboard(start: date) -> InlineKeyboardMarkup:
        rows: list[list[tuple[str, str]]] = []
        row: list[tuple[str, str]] = []
        for offset in range(7):
            day = start + timedelta(days=offset)
            row.append(
                (
                    f"{WEEKDAYS_SHORT[offset]} {day.day:02d}.{day.month:02d}",
                    f"day:{day.isoformat()}",
                )
            )
            if len(row) == 3:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append([("В главное меню", "menu:main")])
        return make_keyboard(rows)

    def day_keyboard() -> InlineKeyboardMarkup:
        return make_keyboard(
            [[("К неделе", "menu:week"), ("В главное меню", "menu:main")]]
        )

    def menu_button_keyboard() -> InlineKeyboardMarkup:
        return make_keyboard([[("Открыть меню", "menu:main")]])

    def settings_keyboard() -> InlineKeyboardMarkup:
        return make_keyboard(
            [
                [("Сменить группу", "settings:group"), ("Изменить время", "settings:time")],
                [("Сменить факультет", "reg:start")],
                [("Отписаться", "settings:stop")],
                [("В главное меню", "menu:main")],
            ]
        )

    def registration_keyboard() -> InlineKeyboardMarkup:
        rows: list[list[tuple[str, str]]] = []
        row: list[tuple[str, str]] = []
        for code in FACULTIES_ORDER:
            row.append((faculty_short(code), f"reg:fac:{code}"))
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append([("Ввести код вручную", "reg:manual")])
        rows.append([("Отмена", "reg:cancel")])
        return make_keyboard(rows)

    def cancel_keyboard(callback: str = "menu:main") -> InlineKeyboardMarkup:
        return make_keyboard([[("Отмена", callback)]])

    def send_long(chat_id: int | str, text: str, keyboard: InlineKeyboardMarkup | None = None) -> None:
        chunks = split_message(text)
        for index, chunk in enumerate(chunks):
            bot.send_message(
                chat_id,
                chunk,
                reply_markup=keyboard if index == len(chunks) - 1 else None,
                disable_web_page_preview=True,
            )

    def render(call: telebot.types.CallbackQuery, text: str, keyboard: InlineKeyboardMarkup) -> None:
        """Обновляет текущее окно, а если нельзя — отправляет новое."""
        chat_id = call.message.chat.id
        try:
            bot.edit_message_text(
                text=text,
                chat_id=chat_id,
                message_id=call.message.message_id,
                reply_markup=keyboard,
                disable_web_page_preview=True,
            )
        except ApiTelegramException as exc:
            if "message is not modified" in str(exc).lower():
                return
            LOG.warning("Не удалось обновить окно: %s", exc)
            bot.send_message(
                chat_id,
                text,
                reply_markup=keyboard,
                disable_web_page_preview=True,
            )

    def clear_pending(chat_id: int | str) -> None:
        with pending_lock:
            pending.pop(chat_id, None)

    # ------------------------------------------------------------------
    # Тексты окон
    # ------------------------------------------------------------------
    def menu_text(prefs: dict) -> str:
        code = faculty_of(prefs)
        return (
            "<b>Главное меню</b>\n\n"
            f"Факультет: {html.escape(faculty_name(code))} ({html.escape(code)})\n"
            f"Группа: {html.escape(group_of(prefs))}\n"
            f"Рассылка: {html.escape(str(prefs.get('send_time', config.DEFAULT_SEND_TIME)))}, "
            f"{html.escape(config.TIMEZONE)}\n\n"
            "Выбери раздел:"
        )

    def settings_text(prefs: dict) -> str:
        code = faculty_of(prefs)
        return (
            "<b>Настройки</b>\n\n"
            f"Факультет: {html.escape(faculty_name(code))} ({html.escape(code)})\n"
            f"Группа: {html.escape(group_of(prefs))}\n"
            f"Время рассылки: {html.escape(str(prefs.get('send_time', config.DEFAULT_SEND_TIME)))}\n"
            f"Часовой пояс: {html.escape(config.TIMEZONE)}"
        )

    # ------------------------------------------------------------------
    # Окна
    # ------------------------------------------------------------------
    def view_main(chat_id: int | str, call: telebot.types.CallbackQuery | None = None) -> None:
        prefs = store.get(chat_id)
        if prefs is None:
            view_registration(chat_id, call)
            return
        text = menu_text(prefs)
        keyboard = main_keyboard()
        if call is not None:
            render(call, text, keyboard)
        else:
            bot.send_message(
                chat_id, text, reply_markup=keyboard, disable_web_page_preview=True
            )

    def view_registration(
        chat_id: int | str, call: telebot.types.CallbackQuery | None = None
    ) -> None:
        with pending_lock:
            pending[chat_id] = {"step": "faculty"}
        text = "<b>Регистрация</b>\n\nВыбери факультет:"
        keyboard = registration_keyboard()
        if call is not None:
            render(call, text, keyboard)
        else:
            bot.send_message(
                chat_id, text, reply_markup=keyboard, disable_web_page_preview=True
            )

    def view_settings(
        chat_id: int | str, call: telebot.types.CallbackQuery | None = None
    ) -> None:
        prefs = store.get(chat_id)
        if prefs is None:
            view_registration(chat_id, call)
            return
        text = settings_text(prefs)
        keyboard = settings_keyboard()
        if call is not None:
            render(call, text, keyboard)
        else:
            bot.send_message(
                chat_id, text, reply_markup=keyboard, disable_web_page_preview=True
            )

    def view_week(
        chat_id: int | str, call: telebot.types.CallbackQuery | None = None
    ) -> None:
        prefs = store.get(chat_id)
        if prefs is None:
            view_registration(chat_id, call)
            return
        monday = today() - timedelta(days=today().weekday())
        text = (
            "<b>Расписание на неделю</b>\n"
            f"<i>{format_date_range(monday, monday + timedelta(days=6))}</i>\n\n"
            "Выбери день:"
        )
        keyboard = week_keyboard(monday)
        if call is not None:
            render(call, text, keyboard)
        else:
            bot.send_message(
                chat_id, text, reply_markup=keyboard, disable_web_page_preview=True
            )

    def view_day(
        chat_id: int | str,
        target: date,
        heading: str,
        call: telebot.types.CallbackQuery | None = None,
    ) -> None:
        prefs = store.get(chat_id)
        if prefs is None:
            view_registration(chat_id, call)
            return
        faculty = faculty_of(prefs)
        group = group_of(prefs)
        try:
            lessons = client.get_lessons(group=group, faculty=faculty)
        except TimetableError as exc:
            LOG.warning(
                "Не удалось получить расписание %s/%s: %s", faculty, group, exc
            )
            text = "Не удалось получить расписание с сайта ТУСУР. Попробуй позже."
            keyboard = day_keyboard()
        else:
            text = format_day_message(lessons, target, tz, heading)
            keyboard = day_keyboard()

        if call is not None:
            render(call, text, keyboard)
        else:
            bot.send_message(
                chat_id, text, reply_markup=keyboard, disable_web_page_preview=True
            )

    def ask_group(
        chat_id: int | str,
        faculty: str,
        call: telebot.types.CallbackQuery | None = None,
        back: str = "reg:cancel",
    ) -> None:
        with pending_lock:
            pending[chat_id] = {
                "step": "group",
                "faculty": faculty,
                "mode": "register",
            }
        text = (
            f"Факультет: <b>{html.escape(faculty_name(faculty))}</b> "
            f"({html.escape(faculty)}).\n\n"
            "Введи номер группы, например <b>025</b>."
        )
        keyboard = cancel_keyboard(back)
        if call is not None:
            render(call, text, keyboard)
        else:
            bot.send_message(
                chat_id, text, reply_markup=keyboard, disable_web_page_preview=True
            )

    def ask_group_change(
        chat_id: int | str, call: telebot.types.CallbackQuery | None = None
    ) -> None:
        prefs = store.get(chat_id)
        if prefs is None:
            view_registration(chat_id, call)
            return
        with pending_lock:
            pending[chat_id] = {
                "step": "group",
                "faculty": faculty_of(prefs),
                "mode": "group",
            }
        text = (
            f"Факультет: <b>{html.escape(faculty_name(faculty_of(prefs)))}</b> "
            f"({html.escape(faculty_of(prefs))}).\n\n"
            f"Текущая группа: <b>{html.escape(group_of(prefs))}</b>.\n"
            "Введи новый номер группы."
        )
        keyboard = cancel_keyboard("settings:back")
        if call is not None:
            render(call, text, keyboard)
        else:
            bot.send_message(
                chat_id, text, reply_markup=keyboard, disable_web_page_preview=True
            )

    def ask_time(
        chat_id: int | str,
        call: telebot.types.CallbackQuery | None = None,
        back: str = "menu:main",
    ) -> None:
        prefs = store.get(chat_id)
        if prefs is None:
            view_registration(chat_id, call)
            return
        with pending_lock:
            pending[chat_id] = {"step": "time"}
        text = (
            f"Текущее время: <b>{html.escape(str(prefs.get('send_time', config.DEFAULT_SEND_TIME)))}</b>.\n\n"
            "Введи новое время в формате ЧЧ:ММ, например <b>21:30</b>."
        )
        keyboard = cancel_keyboard(back)
        if call is not None:
            render(call, text, keyboard)
        else:
            bot.send_message(
                chat_id, text, reply_markup=keyboard, disable_web_page_preview=True
            )

    def save_registration(chat_id: int | str, group: str, state: dict[str, str]) -> None:
        faculty = state.get("faculty") or config.FACULTY
        mode = state.get("mode", "register")
        store.update(chat_id, faculty=faculty, group=group)
        clear_pending(chat_id)

        if mode == "register":
            bot.send_message(
                chat_id,
                "Регистрация завершена.\n"
                f"Факультет: <b>{html.escape(faculty_name(faculty))}</b> "
                f"({html.escape(faculty)})\n"
                f"Группа: <b>{html.escape(group)}</b>",
            )
        else:
            bot.send_message(
                chat_id,
                f"Группа изменена на <b>{html.escape(group)}</b>.",
            )
        view_main(chat_id)

    def save_time(chat_id: int | str, normalized: str) -> None:
        store.update(chat_id, send_time=normalized)
        clear_pending(chat_id)
        bot.send_message(
            chat_id,
            f"Время рассылки изменено на <b>{normalized}</b> ({html.escape(config.TIMEZONE)}).",
        )
        view_settings(chat_id)

    def require_registration(message: telebot.types.Message) -> bool:
        if store.get(message.chat.id) is not None:
            return True
        bot.reply_to(message, "Сначала укажи факультет и группу: /register")
        return False

    def handle_blocked(chat_id: int | str, exc: Exception) -> None:
        description = str(getattr(exc, "description", exc)).lower()
        if "blocked" in description or "chat not found" in description:
            if store.remove(chat_id):
                LOG.info("Чат %s заблокировал бота, удалён из рассылки", chat_id)

    # ------------------------------------------------------------------
    # Команды
    # ------------------------------------------------------------------
    @bot.message_handler(commands=["start", "menu"])
    def cmd_start(message: telebot.types.Message) -> None:
        chat_id = message.chat.id
        if store.get(chat_id) is None:
            view_registration(chat_id)
            return
        clear_pending(chat_id)
        view_main(chat_id)

    @bot.message_handler(commands=["register"])
    def cmd_register(message: telebot.types.Message) -> None:
        view_registration(message.chat.id)

    @bot.message_handler(commands=["cancel"])
    def cmd_cancel(message: telebot.types.Message) -> None:
        chat_id = message.chat.id
        had_pending = False
        with pending_lock:
            had_pending = pending.pop(chat_id, None) is not None
        if store.get(chat_id) is not None:
            view_main(chat_id)
            return
        text = "Действие отменено." if had_pending else "Сейчас нечего отменять."
        bot.send_message(
            chat_id,
            text + "\nНачать регистрацию: /start",
            reply_markup=make_keyboard([[("Регистрация", "reg:start")]]),
        )

    @bot.message_handler(commands=["help"])
    def cmd_help(message: telebot.types.Message) -> None:
        chat_id = message.chat.id
        if store.get(chat_id) is None:
            text = (
                "Бот присылает расписание ТУСУР на следующий день.\n\n"
                "Сначала укажи факультет и группу."
            )
            keyboard = make_keyboard([[("Регистрация", "reg:start")]])
        else:
            prefs = store.get(chat_id)
            text = (
                "Бот расписания ТУСУР.\n\n"
                f"Факультет: {html.escape(faculty_name(faculty_of(prefs)))}\n"
                f"Группа: {html.escape(group_of(prefs))}\n\n"
                "Управление находится в главном меню. Команды /today, /tomorrow "
                "и /week тоже работают."
            )
            keyboard = main_keyboard()
        bot.send_message(chat_id, text, reply_markup=keyboard, disable_web_page_preview=True)

    @bot.message_handler(commands=["today"])
    def cmd_today(message: telebot.types.Message) -> None:
        if not require_registration(message):
            return
        view_day(message.chat.id, today(), "Расписание на сегодня")

    @bot.message_handler(commands=["tomorrow"])
    def cmd_tomorrow(message: telebot.types.Message) -> None:
        if not require_registration(message):
            return
        view_day(message.chat.id, today() + timedelta(days=1), "Расписание на завтра")

    @bot.message_handler(commands=["week"])
    def cmd_week(message: telebot.types.Message) -> None:
        if not require_registration(message):
            return
        view_week(message.chat.id)

    @bot.message_handler(commands=["time"])
    def cmd_time(message: telebot.types.Message) -> None:
        if not require_registration(message):
            return
        parts = message.text.split(maxsplit=1)
        if len(parts) < 2:
            ask_time(message.chat.id)
            return
        normalized = config.normalize_time(parts[1])
        if normalized is None:
            bot.reply_to(message, "Не понял время. Нужен формат ЧЧ:ММ, например <code>21:30</code>.")
            return
        save_time(message.chat.id, normalized)

    @bot.message_handler(commands=["faculty"])
    def cmd_faculty(message: telebot.types.Message) -> None:
        if not require_registration(message):
            return
        parts = message.text.split(maxsplit=1)
        if len(parts) < 2:
            view_registration(message.chat.id)
            return
        faculty = parts[1].strip().lower()
        if not config.is_valid_faculty(faculty):
            bot.reply_to(message, "Некорректный факультет. Пример: <code>/faculty fit</code>")
            return
        prefs = store.get(message.chat.id) or {}
        group = group_of(prefs)
        try:
            client.get_lessons(group=group, faculty=faculty, force=True)
        except TimetableError as exc:
            LOG.warning("Не удалось проверить %s/%s: %s", faculty, group, exc)
            bot.reply_to(
                message,
                "Не удалось найти расписание для этого факультета и текущей группы.\n"
                "Смени факультет и группу через /register.",
            )
            return
        store.update(message.chat.id, faculty=faculty)
        bot.reply_to(message, "Факультет изменён.")
        view_settings(message.chat.id)

    @bot.message_handler(commands=["group"])
    def cmd_group(message: telebot.types.Message) -> None:
        if not require_registration(message):
            return
        parts = message.text.split(maxsplit=1)
        if len(parts) < 2:
            ask_group_change(message.chat.id)
            return
        group = parts[1].strip()
        if not config.is_valid_group(group):
            bot.reply_to(message, "Некорректная группа. Пример: <code>/group 025</code>")
            return
        prefs = store.get(message.chat.id) or {}
        faculty = faculty_of(prefs)
        try:
            client.get_lessons(group=group, faculty=faculty, force=True)
        except TimetableError as exc:
            LOG.warning("Не удалось проверить %s/%s: %s", faculty, group, exc)
            bot.reply_to(message, "Не удалось найти такую группу. Проверь номер.")
            return
        store.update(message.chat.id, group=group)
        bot.reply_to(message, "Группа изменена.")
        view_settings(message.chat.id)

    @bot.message_handler(commands=["settings"])
    def cmd_settings(message: telebot.types.Message) -> None:
        if not require_registration(message):
            return
        view_settings(message.chat.id)

    @bot.message_handler(commands=["stop"])
    def cmd_stop(message: telebot.types.Message) -> None:
        chat_id = message.chat.id
        clear_pending(chat_id)
        removed = store.remove(chat_id)
        if removed:
            text = "Готово, рассылка отключена."
        else:
            text = "Ты и так не подписан."
        bot.send_message(
            chat_id,
            text,
            reply_markup=make_keyboard([[("Зарегистрироваться", "reg:start")]]),
        )

    @bot.message_handler(func=lambda message: True, content_types=["text"])
    def cmd_text(message: telebot.types.Message) -> None:
        chat_id = message.chat.id
        text = (message.text or "").strip()

        if text.startswith("/"):
            bot.reply_to(message, "Неизвестная команда. Список команд: /help")
            return

        with pending_lock:
            state = dict(pending.get(chat_id) or {})

        if not state:
            bot.reply_to(message, "Я понимаю только команды. Список команд: /help")
            return

        step = state.get("step")

        if step == "faculty":
            faculty = text.lower()
            if not config.is_valid_faculty(faculty):
                bot.reply_to(
                    message,
                    "Код факультета может содержать латинские буквы, цифры, "
                    "дефис и подчёркивание. Пример: <b>fit</b>\nДля отмены: /cancel",
                )
                return
            ask_group(chat_id, faculty)
            return

        if step == "group":
            group = text
            if not config.is_valid_group(group):
                bot.reply_to(message, "Некорректная группа. Пример: <b>025</b>\nДля отмены: /cancel")
                return
            faculty = state.get("faculty") or config.FACULTY
            try:
                client.get_lessons(group=group, faculty=faculty, force=True)
            except TimetableError as exc:
                LOG.warning("Не удалось проверить %s/%s: %s", faculty, group, exc)
                bot.reply_to(
                    message,
                    "Не нашёл такую группу на этом факультете. "
                    "Проверь номер и введи ещё раз, либо /cancel.",
                )
                return
            save_registration(chat_id, group, state)
            return

        if step == "time":
            normalized = config.normalize_time(text)
            if normalized is None:
                bot.reply_to(message, "Не понял время. Нужен формат ЧЧ:ММ, например <b>21:30</b>.")
                return
            save_time(chat_id, normalized)

    # ------------------------------------------------------------------
    # Инлайн-кнопки
    # ------------------------------------------------------------------
    @bot.callback_query_handler(func=lambda call: True)
    def callback_handler(call: telebot.types.CallbackQuery) -> None:
        data = call.data or ""
        chat_id = call.message.chat.id
        try:
            if data.startswith("menu:"):
                clear_pending(chat_id)
                if data == "menu:today":
                    view_day(chat_id, today(), "Расписание на сегодня", call)
                elif data == "menu:tomorrow":
                    view_day(chat_id, today() + timedelta(days=1), "Расписание на завтра", call)
                elif data == "menu:week":
                    view_week(chat_id, call)
                elif data == "menu:settings":
                    view_settings(chat_id, call)
                else:
                    view_main(chat_id, call)

            elif data.startswith("day:"):
                try:
                    target = date.fromisoformat(data.split(":", 1)[1])
                except ValueError:
                    target = today()
                view_day(chat_id, target, "Расписание", call)

            elif data == "settings:group":
                ask_group_change(chat_id, call)

            elif data == "settings:time":
                ask_time(chat_id, call, back="settings:back")

            elif data == "settings:back":
                clear_pending(chat_id)
                view_settings(chat_id, call)

            elif data == "settings:stop":
                clear_pending(chat_id)
                removed = store.remove(chat_id)
                text = "Рассылка отключена." if removed else "Ты и так не подписан."
                render(
                    call,
                    text,
                    make_keyboard([[("Зарегистрироваться", "reg:start")]]),
                )

            elif data == "reg:start":
                view_registration(chat_id, call)

            elif data == "reg:manual":
                with pending_lock:
                    pending[chat_id] = {"step": "faculty"}
                render(
                    call,
                    "<b>Регистрация</b>\n\n"
                    "Введи код факультета, например <b>fit</b>.\n"
                    "Код виден в адресе сайта: "
                    "https://timetable.tusur.ru/faculties/<b>fit</b>/groups/025",
                    cancel_keyboard("reg:cancel"),
                )

            elif data.startswith("reg:fac:"):
                code = data.split(":", 2)[2]
                if code not in FACULTIES:
                    render(call, "Неизвестный факультет. Выбери из списка.", registration_keyboard())
                else:
                    ask_group(chat_id, code, call)

            elif data == "reg:cancel":
                clear_pending(chat_id)
                if store.get(chat_id) is None:
                    render(
                        call,
                        "Регистрация отменена.",
                        make_keyboard([[("Начать регистрацию", "reg:start")]]),
                    )
                else:
                    view_main(chat_id, call)

            else:
                view_main(chat_id, call)
        except Exception:
            LOG.exception("Ошибка обработки кнопки %r", data)
            try:
                bot.answer_callback_query(call.id, "Ошибка, попробуй ещё раз")
            except Exception:
                pass
        else:
            try:
                bot.answer_callback_query(call.id)
            except Exception:
                LOG.debug("Не удалось ответить на callback", exc_info=True)

    # ------------------------------------------------------------------
    # Ежедневная рассылка
    # ------------------------------------------------------------------
    def scheduler_loop() -> None:
        last_attempt: dict[str, float] = {}
        failures: dict[str, int] = {}
        LOG.info("Планировщик запущен (тик %s с)", config.SCHEDULER_TICK)
        while not stop_event.wait(config.SCHEDULER_TICK):
            now = datetime.now(tz)
            minutes_now = now.hour * 60 + now.minute
            for chat_id, prefs in store.all():
                send_time = config.normalize_time(
                    str(prefs.get("send_time") or config.DEFAULT_SEND_TIME)
                )
                if send_time is None:
                    continue
                hours, minutes = map(int, send_time.split(":"))
                if minutes_now < hours * 60 + minutes:
                    continue
                if prefs.get("last_sent") == now.date().isoformat():
                    continue
                if time.monotonic() - last_attempt.get(chat_id, 0.0) < 600:
                    continue

                last_attempt[chat_id] = time.monotonic()
                target = now.date() + timedelta(days=1)
                try:
                    lessons = client.get_lessons(
                        group=group_of(prefs), faculty=faculty_of(prefs)
                    )
                    text = format_day_message(lessons, target, tz, "Расписание на завтра")
                    send_long(chat_id, text, menu_button_keyboard())
                    store.mark_sent(chat_id, now.date())
                except ApiTelegramException as exc:
                    handle_blocked(chat_id, exc)
                    LOG.exception("Telegram API отказал для чата %s", chat_id)
                except TimetableError as exc:
                    LOG.warning(
                        "Не удалось получить расписание для %s: %s", chat_id, exc
                    )
                    failures[chat_id] = failures.get(chat_id, 0) + 1
                    if failures[chat_id] == 3:
                        try:
                            bot.send_message(
                                chat_id,
                                "Не получается загрузить расписание с сайта ТУСУР. "
                                "Попробую позже.",
                            )
                        except Exception:
                            LOG.exception(
                                "Не удалось отправить предупреждение в чат %s", chat_id
                            )
                except Exception:
                    LOG.exception("Ошибка ежедневной отправки в чат %s", chat_id)
                else:
                    last_attempt.pop(chat_id, None)
                    failures.pop(chat_id, None)
                    LOG.info("Отправлено расписание в чат %s на %s", chat_id, target)

    try:
        bot.set_my_commands(
            [telebot.types.BotCommand(command, description) for command, description in COMMANDS]
        )
    except Exception:
        LOG.warning("Не удалось обновить список команд бота", exc_info=True)

    thread = threading.Thread(target=scheduler_loop, name="scheduler", daemon=True)
    thread.start()

    LOG.info(
        "Бот запущен. Факультет по умолчанию: %s, группа: %s, рассылка в %s (%s)",
        config.FACULTY,
        config.DEFAULT_GROUP,
        config.DEFAULT_SEND_TIME,
        config.TIMEZONE,
    )
    try:
        bot.infinity_polling(timeout=30, long_polling_timeout=25, skip_pending=True)
    except ApiTelegramException as exc:
        if exc.error_code == 401:
            LOG.error("Telegram отклонил токен (401). Проверь BOT_TOKEN в .env и перезапусти бота.")
        else:
            LOG.exception("Telegram API завершил работу с ошибкой")
        sys.exit(1)
    except KeyboardInterrupt:
        LOG.info("Остановка по Ctrl+C")
    finally:
        stop_event.set()


if __name__ == "__main__":
    main()
