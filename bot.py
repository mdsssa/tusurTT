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
    format_date,
    format_date_range,
    format_day_message,
    split_message,
)

LOG = logging.getLogger("tusur-bot")


DAY_SWITCH_HOUR = 12
CATCHUP_WINDOW = timedelta(hours=4)


def delivery_target(moment: datetime, send_time: str) -> tuple[date, str]:
    hours = int(send_time.split(":", 1)[0])
    if hours < DAY_SWITCH_HOUR:
        return moment.date(), "Расписание на сегодня"
    return moment.date() + timedelta(days=1), "Расписание на завтра"


COMMANDS = [
    ("start", "главное меню"),
    ("menu", "главное меню"),
    ("register", "указать факультет и группу"),
    ("today", "расписание на сегодня"),
    ("tomorrow", "расписание на завтра"),
    ("week", "расписание на неделю"),
    ("nextweek", "расписание на следующую неделю"),
    ("friends", "расписание друзей"),
    ("time", "время рассылки, например /time 21:30"),
    ("profile", "профиль"),
    ("id", "узнать свой telegram id"),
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
        tz = ZoneInfo(DEFAULT_TZ)
    except ZoneInfoNotFoundError:
        LOG.error(
            "Не найдена часовая зона %s. Установи пакет tzdata "
            "(pip install tzdata).",
            DEFAULT_TZ,
        )
        sys.exit(1)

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
    telebot.apihelper.ENABLE_MIDDLEWARE = True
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


    def today() -> date:
        return datetime.now(tz).date()

    def faculty_of(prefs: dict) -> str:
        return str(prefs.get("faculty") or config.FACULTY)

    def group_of(prefs: dict) -> str:
        return str(prefs.get("group") or config.DEFAULT_GROUP)

    def friends_of(prefs: dict) -> list[dict]:
        raw = prefs.get("friends")
        if not isinstance(raw, list):
            return []
        return [
            friend
            for friend in raw
            if isinstance(friend, dict) and friend.get("group") and friend.get("faculty")
        ]

    def save_friends(chat_id: int | str, friends: list[dict]) -> None:
        store.update(chat_id, friends=friends)

    def get_friend(chat_id: int | str, index: int) -> dict | None:
        prefs = store.get(chat_id)
        if prefs is None:
            return None
        friends = friends_of(prefs)
        if 0 <= index < len(friends):
            return friends[index]
        return None

    def make_keyboard(rows: list[list[tuple[str, str]]]) -> InlineKeyboardMarkup:
        markup = InlineKeyboardMarkup()
        for row in rows:
            markup.row(
                *[InlineKeyboardButton(label, callback_data=data) for label, data in row]
            )
        return markup

    def main_keyboard(chat_id: int | str | None = None) -> InlineKeyboardMarkup:
        rows: list[list[tuple[str, str]]] = [
            [("Сегодня", "menu:today"), ("Завтра", "menu:tomorrow")],
            [("Неделя", "menu:week"), ("Друзья", "menu:friends")],
            [("Следующая неделя", "menu:nextweek")],
            [("Профиль", "menu:profile")],
        ]
        if chat_id is not None and config.is_admin(chat_id):
            rows.append([("Админ-панель", "admin:stats")])
        return make_keyboard(rows)

    def week_keyboard(start: date, week_offset: int = 0) -> InlineKeyboardMarkup:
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
        if week_offset > 0:
            rows.append([("Текущая неделя", "menu:week")])
        else:
            rows.append([("Следующая неделя", "menu:nextweek")])
        rows.append([("В главное меню", "menu:main")])
        return make_keyboard(rows)

    def day_keyboard(week_offset: int = 0) -> InlineKeyboardMarkup:
        back = "menu:nextweek" if week_offset > 0 else "menu:week"
        return make_keyboard(
            [[("К неделе", back), ("В главное меню", "menu:main")]]
        )

    def menu_button_keyboard() -> InlineKeyboardMarkup:
        return make_keyboard([[("Открыть меню", "menu:main")]])

    def profile_keyboard(prefs: dict) -> InlineKeyboardMarkup:
        if prefs.get("subscribed", True):
            subscription_row = [("Отписаться от рассылки", "profile:unsubscribe")]
        else:
            subscription_row = [("Подписаться на рассылку", "profile:subscribe")]
        return make_keyboard(
            [
                [("Изменить время", "profile:time")],
                subscription_row,
                [("Перерегистрация", "reg:start")],
                [("В главное меню", "menu:main")],
            ]
        )

    def faculty_keyboard(prefix: str, manual: str, cancel: str) -> InlineKeyboardMarkup:
        rows: list[list[tuple[str, str]]] = []
        row: list[tuple[str, str]] = []
        for code in FACULTIES_ORDER:
            row.append((faculty_short(code), f"{prefix}:fac:{code}"))
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append([("Ввести код вручную", manual)])
        rows.append([("Отмена", cancel)])
        return make_keyboard(rows)

    def registration_keyboard() -> InlineKeyboardMarkup:
        return faculty_keyboard("reg", "reg:manual", "reg:cancel")

    def friend_faculty_keyboard() -> InlineKeyboardMarkup:
        return faculty_keyboard("freg", "friend:manual", "friend:cancel")

    def friends_keyboard(prefs: dict) -> InlineKeyboardMarkup:
        friends = friends_of(prefs)
        rows: list[list[tuple[str, str]]] = []
        for index, friend in enumerate(friends):
            name = str(friend.get("name") or "Друг")
            label = f"{name} ({friend.get('group')})"
            if len(label) > 60:
                label = label[:57] + "..."
            rows.append([(label, f"friend:view:{index}")])
        if len(friends) < config.MAX_FRIENDS:
            rows.append([("Добавить друга", "friend:add")])
        if friends:
            rows.append([("Удалить друга", "friend:delete")])
        rows.append([("В главное меню", "menu:main")])
        return make_keyboard(rows)

    def friend_week_keyboard(index: int, start: date) -> InlineKeyboardMarkup:
        rows: list[list[tuple[str, str]]] = []
        row: list[tuple[str, str]] = []
        for offset in range(7):
            day = start + timedelta(days=offset)
            row.append(
                (
                    f"{WEEKDAYS_SHORT[offset]} {day.day:02d}.{day.month:02d}",
                    f"friend:weekday:{index}:{day.isoformat()}",
                )
            )
            if len(row) == 3:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append([("К друзьям", "friend:back"), ("В главное меню", "menu:main")])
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
            f"Факультет: {html.escape(faculty_name(code))}\n"
            f"Группа: {html.escape(group_of(prefs))}\n"
            f"Рассылка: {html.escape(str(prefs.get('send_time', config.DEFAULT_SEND_TIME))) if prefs.get('subscribed', True) else 'выключена'}\n\n"
            "Выбери раздел:"
        )

    def profile_text(prefs: dict) -> str:
        code = faculty_of(prefs)
        return (
            "<b>Профиль</b>\n\n"
            f"Факультет: {html.escape(faculty_name(code))}\n"
            f"Группа: {html.escape(group_of(prefs))}\n"
            f"Время рассылки: {html.escape(str(prefs.get('send_time', config.DEFAULT_SEND_TIME)))}\n"
            f"Ежедневная рассылка: {'включена' if prefs.get('subscribed', True) else 'выключена'}\n\n"
            "Чтобы сменить факультет и группу, пройди перерегистрацию."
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
        keyboard = main_keyboard(chat_id)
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

    def view_profile(
        chat_id: int | str, call: telebot.types.CallbackQuery | None = None
    ) -> None:
        prefs = store.get(chat_id)
        if prefs is None:
            view_registration(chat_id, call)
            return
        text = profile_text(prefs)
        keyboard = profile_keyboard(prefs)
        if call is not None:
            render(call, text, keyboard)
        else:
            bot.send_message(
                chat_id, text, reply_markup=keyboard, disable_web_page_preview=True
            )

    def view_admin(
        chat_id: int | str, call: telebot.types.CallbackQuery | None = None
    ) -> None:
        if not config.is_admin(chat_id):
            view_main(chat_id, call)
            return
        stats = store.stats(today())
        events = stats["events"]
        text = (
            "<b>Админ-панель</b>\n\n"
            f"Пользователей: <b>{stats['total_users']}</b>\n"
            f"С подпиской: <b>{stats['subscribed']}</b>\n"
            f"Друзей: <b>{stats['friends']}</b>\n\n"
            f"<b>Сегодня, {html.escape(format_date(today()))}</b>\n"
            f"Активных: {stats['active_today']}\n"
            f"Просмотров расписания: {events.get('schedule', 0)}\n"
            f"Регистраций: {events.get('registration', 0)}\n"
            f"Добавлений друзей: {events.get('friend_add', 0)}\n"
            f"Отправлено рассылок: {events.get('daily_sent', 0)}\n"
            f"Всего действий: {stats['actions_today']}"
        )
        keyboard = make_keyboard(
            [
                [("Обновить", "admin:stats")],
                [("Пользователи", "admin:users")],
                [("В главное меню", "menu:main")],
            ]
        )
        if call is not None:
            render(call, text, keyboard)
        else:
            bot.send_message(
                chat_id, text, reply_markup=keyboard, disable_web_page_preview=True
            )

    def view_admin_users(
        chat_id: int | str,
        page: int = 0,
        call: telebot.types.CallbackQuery | None = None,
        per_page: int = 10,
    ) -> None:
        if not config.is_admin(chat_id):
            view_main(chat_id, call)
            return

        page = max(0, page)
        total, users = store.users_page(page, per_page)
        pages = max(1, (total + per_page - 1) // per_page)
        if page >= pages:
            page = pages - 1
            total, users = store.users_page(page, per_page)

        lines = [
            "<b>Пользователи</b>",
            f"Всего: <b>{total}</b> · страница {page + 1}/{pages}",
            "",
        ]
        if not users:
            lines.append("Пока никого.")
        else:
            for index, user in enumerate(users, start=page * per_page + 1):
                username = str(user.get("username") or "").strip()
                first_name = str(user.get("first_name") or "").strip()
                if username and first_name:
                    title = f"@{username} ({first_name})"
                elif username:
                    title = f"@{username}"
                elif first_name:
                    title = first_name
                else:
                    title = "без username"
                subscribed = "подписка вкл" if user["subscribed"] else "подписка выкл"
                lines.append(f"{index}. <b>{html.escape(title)}</b>")
                lines.append(
                    f"{html.escape(faculty_short(str(user['faculty'])))} / "
                    f"{html.escape(str(user['group']))}, {subscribed}, "
                    f"друзей: {user['friends']}, "
                    f"id: <code>{html.escape(str(user['chat_id']))}</code>"
                )

        rows: list[list[tuple[str, str]]] = []
        nav: list[tuple[str, str]] = []
        if page > 0:
            nav.append(("Назад", f"admin:users:{page - 1}"))
        if page < pages - 1:
            nav.append(("Вперёд", f"admin:users:{page + 1}"))
        if nav:
            rows.append(nav)
        rows.append([("Обновить", f"admin:users:{page}")])
        rows.append([("К админ-панели", "admin:stats")])
        rows.append([("В главное меню", "menu:main")])

        text = "\n".join(lines)
        keyboard = make_keyboard(rows)
        if call is not None:
            render(call, text, keyboard)
        else:
            bot.send_message(
                chat_id, text, reply_markup=keyboard, disable_web_page_preview=True
            )

    def view_week(
        chat_id: int | str,
        call: telebot.types.CallbackQuery | None = None,
        week_offset: int = 0,
    ) -> None:
        prefs = store.get(chat_id)
        if prefs is None:
            view_registration(chat_id, call)
            return
        store.record_event(chat_id, "schedule", today())
        monday = today() - timedelta(days=today().weekday()) + timedelta(
            days=7 * week_offset
        )
        title = (
            "Расписание на следующую неделю"
            if week_offset > 0
            else "Расписание на неделю"
        )
        text = (
            f"<b>{title}</b>\n"
            f"<i>{format_date_range(monday, monday + timedelta(days=6))}</i>\n\n"
            "Выбери день:"
        )
        keyboard = week_keyboard(monday, week_offset)
        if call is not None:
            render(call, text, keyboard)
        else:
            bot.send_message(
                chat_id, text, reply_markup=keyboard, disable_web_page_preview=True
            )

    def view_friends(
        chat_id: int | str, call: telebot.types.CallbackQuery | None = None
    ) -> None:
        prefs = store.get(chat_id)
        if prefs is None:
            view_registration(chat_id, call)
            return
        friends = friends_of(prefs)
        if friends:
            text = (
                "<b>Друзья</b>\n\n"
                "Выбери друга, чтобы посмотреть его расписание:"
            )
        else:
            text = (
                "<b>Друзья</b>\n\n"
                "Список пуст. Добавь друга по факультету и группе."
            )
        keyboard = friends_keyboard(prefs)
        if call is not None:
            render(call, text, keyboard)
        else:
            bot.send_message(
                chat_id, text, reply_markup=keyboard, disable_web_page_preview=True
            )

    def view_friend(
        chat_id: int | str,
        index: int,
        call: telebot.types.CallbackQuery | None = None,
    ) -> None:
        friend = get_friend(chat_id, index)
        if friend is None:
            view_friends(chat_id, call)
            return
        name = html.escape(str(friend.get("name") or "Друг"))
        faculty = str(friend["faculty"])
        group = html.escape(str(friend["group"]))
        text = (
            f"<b>{name}</b>\n"
            f"{html.escape(faculty_name(faculty))}, группа {group}\n\n"
            "Выбери день:"
        )
        keyboard = make_keyboard(
            [
                [("Сегодня", f"friend:today:{index}"), ("Завтра", f"friend:tomorrow:{index}")],
                [("Неделя", f"friend:week:{index}")],
                [("К друзьям", "friend:back"), ("В главное меню", "menu:main")],
            ]
        )
        if call is not None:
            render(call, text, keyboard)
        else:
            bot.send_message(
                chat_id, text, reply_markup=keyboard, disable_web_page_preview=True
            )

    def view_friend_day(
        chat_id: int | str,
        index: int,
        target: date,
        heading: str,
        call: telebot.types.CallbackQuery | None = None,
    ) -> None:
        friend = get_friend(chat_id, index)
        if friend is None:
            view_friends(chat_id, call)
            return
        name = str(friend.get("name") or "Друг")
        faculty = str(friend["faculty"])
        group = str(friend["group"])
        try:
            lessons = client.get_lessons(group=group, faculty=faculty)
        except TimetableError as exc:
            LOG.warning(
                "Не удалось получить расписание друга %s/%s: %s", faculty, group, exc
            )
            text = "Не удалось получить расписание с сайта ТУСУР. Попробуй позже."
        else:
            text = format_day_message(
                lessons, target, tz, f"Расписание: {name}"
            )
        keyboard = make_keyboard(
            [
                [("Сегодня", f"friend:today:{index}"), ("Завтра", f"friend:tomorrow:{index}")],
                [("Неделя", f"friend:week:{index}")],
                [("К друзьям", "friend:back"), ("В главное меню", "menu:main")],
            ]
        )
        if call is not None:
            render(call, text, keyboard)
        else:
            bot.send_message(
                chat_id, text, reply_markup=keyboard, disable_web_page_preview=True
            )

    def view_friend_week(
        chat_id: int | str,
        index: int,
        call: telebot.types.CallbackQuery | None = None,
    ) -> None:
        friend = get_friend(chat_id, index)
        if friend is None:
            view_friends(chat_id, call)
            return
        name = html.escape(str(friend.get("name") or "Друг"))
        monday = today() - timedelta(days=today().weekday())
        text = (
            f"<b>Расписание: {name}</b>\n"
            f"<i>{format_date_range(monday, monday + timedelta(days=6))}</i>\n\n"
            "Выбери день:"
        )
        keyboard = friend_week_keyboard(index, monday)
        if call is not None:
            render(call, text, keyboard)
        else:
            bot.send_message(
                chat_id, text, reply_markup=keyboard, disable_web_page_preview=True
            )

    def view_friend_delete(
        chat_id: int | str, call: telebot.types.CallbackQuery | None = None
    ) -> None:
        prefs = store.get(chat_id)
        if prefs is None:
            view_registration(chat_id, call)
            return
        friends = friends_of(prefs)
        if not friends:
            view_friends(chat_id, call)
            return
        rows: list[list[tuple[str, str]]] = []
        for index, friend in enumerate(friends):
            name = str(friend.get("name") or "Друг")
            label = f"Удалить: {name} ({friend.get('group')})"
            if len(label) > 60:
                label = label[:57] + "..."
            rows.append([(label, f"friend:del:{index}")])
        rows.append([("Назад", "friend:back")])
        text = "<b>Удаление друга</b>\n\nВыбери друга:"
        keyboard = make_keyboard(rows)
        if call is not None:
            render(call, text, keyboard)
        else:
            bot.send_message(
                chat_id, text, reply_markup=keyboard, disable_web_page_preview=True
            )

    def view_friend_delete_confirm(
        chat_id: int | str,
        index: int,
        call: telebot.types.CallbackQuery | None = None,
    ) -> None:
        friend = get_friend(chat_id, index)
        if friend is None:
            view_friends(chat_id, call)
            return
        name = html.escape(str(friend.get("name") or "Друг"))
        group = html.escape(str(friend["group"]))
        text = f"Удалить <b>{name}</b> ({group}) из списка друзей?"
        keyboard = make_keyboard(
            [
                [("Удалить", f"friend:delok:{index}")],
                [("Отмена", "friend:back")],
            ]
        )
        if call is not None:
            render(call, text, keyboard)
        else:
            bot.send_message(
                chat_id, text, reply_markup=keyboard, disable_web_page_preview=True
            )

    def view_friend_faculty(
        chat_id: int | str, call: telebot.types.CallbackQuery | None = None
    ) -> None:
        prefs = store.get(chat_id)
        if prefs is None:
            view_registration(chat_id, call)
            return
        if len(friends_of(prefs)) >= config.MAX_FRIENDS:
            text = f"Достигнут лимит друзей ({config.MAX_FRIENDS})."
            keyboard = friends_keyboard(prefs)
        else:
            with pending_lock:
                pending[chat_id] = {"step": "friend_faculty"}
            text = "<b>Добавление друга</b>\n\nВыбери факультет:"
            keyboard = friend_faculty_keyboard()
        if call is not None:
            render(call, text, keyboard)
        else:
            bot.send_message(
                chat_id, text, reply_markup=keyboard, disable_web_page_preview=True
            )

    def ask_friend_group(
        chat_id: int | str,
        faculty: str,
        call: telebot.types.CallbackQuery | None = None,
    ) -> None:
        with pending_lock:
            pending[chat_id] = {"step": "friend_group", "faculty": faculty}
        text = (
            f"Факультет: <b>{html.escape(faculty_name(faculty))}</b>.\n\n"
            "Введи номер группы друга, например <b>025</b>."
        )
        keyboard = cancel_keyboard("friend:cancel")
        if call is not None:
            render(call, text, keyboard)
        else:
            bot.send_message(
                chat_id, text, reply_markup=keyboard, disable_web_page_preview=True
            )

    def ask_friend_name(
        chat_id: int | str,
        faculty: str,
        group: str,
        call: telebot.types.CallbackQuery | None = None,
    ) -> None:
        with pending_lock:
            pending[chat_id] = {
                "step": "friend_name",
                "faculty": faculty,
                "group": group,
            }
        text = (
            f"Факультет: <b>{html.escape(faculty_name(faculty))}</b>, "
            f"группа <b>{html.escape(group)}</b>.\n\n"
            "Введи имя друга."
        )
        keyboard = cancel_keyboard("friend:cancel")
        if call is not None:
            render(call, text, keyboard)
        else:
            bot.send_message(
                chat_id, text, reply_markup=keyboard, disable_web_page_preview=True
            )

    def save_friend(chat_id: int | str, name: str, state: dict[str, str]) -> None:
        prefs = store.get(chat_id)
        if prefs is None:
            view_registration(chat_id)
            return
        friends = friends_of(prefs)
        if len(friends) >= config.MAX_FRIENDS:
            clear_pending(chat_id)
            bot.send_message(
                chat_id,
                f"Достигнут лимит друзей ({config.MAX_FRIENDS}).",
            )
            view_friends(chat_id)
            return
        faculty = state.get("faculty") or config.FACULTY
        group = state.get("group") or config.DEFAULT_GROUP
        friends.append(
            {
                "name": name[:50],
                "faculty": faculty,
                "group": group,
            }
        )
        save_friends(chat_id, friends)
        store.record_event(chat_id, "friend_add", today())
        clear_pending(chat_id)
        bot.send_message(
            chat_id,
            f"Друг добавлен: <b>{html.escape(name[:50])}</b>, "
            f"группа {html.escape(group)}.",
        )
        view_friends(chat_id)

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
        target_monday = target - timedelta(days=target.weekday())
        current_monday = today() - timedelta(days=today().weekday())
        week_offset = max(0, (target_monday - current_monday).days // 7)
        try:
            lessons = client.get_lessons(group=group, faculty=faculty)
        except TimetableError as exc:
            LOG.warning(
                "Не удалось получить расписание %s/%s: %s", faculty, group, exc
            )
            text = "Не удалось получить расписание с сайта ТУСУР. Попробуй позже."
            keyboard = day_keyboard(week_offset)
        else:
            store.record_event(chat_id, "schedule", today())
            text = format_day_message(lessons, target, tz, heading)
            keyboard = day_keyboard(week_offset)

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
            }
        text = (
            f"Факультет: <b>{html.escape(faculty_name(faculty))}</b>.\n\n"
            "Введи номер группы, например <b>025</b>."
        )
        keyboard = cancel_keyboard(back)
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

    def save_registration(
        chat_id: int | str,
        group: str,
        state: dict[str, str],
        user: telebot.types.User,
    ) -> None:
        faculty = state.get("faculty") or config.FACULTY
        store.update(
            chat_id,
            faculty=faculty,
            group=group,
            username=user.username,
            first_name=user.first_name,
        )
        store.record_event(chat_id, "registration", today())
        clear_pending(chat_id)
        bot.send_message(
            chat_id,
            "Регистрация завершена.\n"
            f"Факультет: <b>{html.escape(faculty_name(faculty))}</b>\n"
            f"Группа: <b>{html.escape(group)}</b>",
        )
        view_main(chat_id)

    def save_time(chat_id: int | str, normalized: str) -> None:
        store.update(chat_id, send_time=normalized)
        clear_pending(chat_id)
        bot.send_message(
            chat_id,
            f"Время рассылки изменено на <b>{normalized}</b>.",
        )
        view_profile(chat_id)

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

    @bot.middleware_handler(update_types=["message", "callback_query"])
    def track_activity(bot_instance, update) -> None:
        try:
            if isinstance(update, telebot.types.CallbackQuery):
                if update.message is None:
                    return
                chat_id = update.message.chat.id
            elif isinstance(update, telebot.types.Message):
                chat_id = update.chat.id
            else:
                return
            store.record_active(chat_id, today())
            store.update_identity(
                chat_id, update.from_user.username, update.from_user.first_name
            )
        except Exception:
            LOG.exception("Не удалось записать активность")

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
            keyboard = main_keyboard(chat_id)
        bot.send_message(chat_id, text, reply_markup=keyboard, disable_web_page_preview=True)

    @bot.message_handler(commands=["id"])
    def cmd_id(message: telebot.types.Message) -> None:
        text = f"Твой Telegram ID: <code>{message.chat.id}</code>"
        if config.is_admin(message.chat.id):
            text += "\nРоль: админ."
        bot.reply_to(message, text)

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

    @bot.message_handler(commands=["nextweek"])
    def cmd_nextweek(message: telebot.types.Message) -> None:
        if not require_registration(message):
            return
        view_week(message.chat.id, week_offset=1)

    @bot.message_handler(commands=["friends"])
    def cmd_friends(message: telebot.types.Message) -> None:
        if not require_registration(message):
            return
        view_friends(message.chat.id)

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

    @bot.message_handler(commands=["profile", "settings"])
    def cmd_profile(message: telebot.types.Message) -> None:
        if not require_registration(message):
            return
        view_profile(message.chat.id)

    @bot.message_handler(commands=["stop"])
    def cmd_stop(message: telebot.types.Message) -> None:
        chat_id = message.chat.id
        clear_pending(chat_id)
        if store.get(chat_id) is None:
            bot.send_message(chat_id, "Ты и так не подписан.")
            return
        store.update(chat_id, subscribed=False)
        bot.send_message(
            chat_id,
            "Рассылка отключена. Профиль и доступ к расписанию сохранены.",
            reply_markup=main_keyboard(chat_id),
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

        if step == "friend_faculty":
            faculty = text.lower()
            if not config.is_valid_faculty(faculty):
                bot.reply_to(
                    message,
                    "Код факультета может содержать латинские буквы, цифры, "
                    "дефис и подчёркивание. Пример: <b>fit</b>\nДля отмены: /cancel",
                )
                return
            ask_friend_group(chat_id, faculty)
            return

        if step == "friend_group":
            group = text
            if not config.is_valid_group(group):
                bot.reply_to(
                    message,
                    "Некорректная группа. Пример: <b>025</b>\nДля отмены: /cancel",
                )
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
            ask_friend_name(chat_id, faculty, group)
            return

        if step == "friend_name":
            save_friend(chat_id, text, state)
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
            save_registration(chat_id, group, state, message.from_user)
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
                elif data == "menu:nextweek":
                    view_week(chat_id, call, week_offset=1)
                elif data in ("menu:profile", "menu:settings"):
                    view_profile(chat_id, call)
                elif data == "menu:friends":
                    view_friends(chat_id, call)
                else:
                    view_main(chat_id, call)

            elif data.startswith("day:"):
                try:
                    target = date.fromisoformat(data.split(":", 1)[1])
                except ValueError:
                    target = today()
                view_day(chat_id, target, "Расписание", call)

            elif data == "profile:time":
                ask_time(chat_id, call, back="profile:back")

            elif data == "profile:back":
                clear_pending(chat_id)
                view_profile(chat_id, call)

            elif data == "settings:group":
                # Старые сообщения с кнопкой смены группы: ведём в перерегистрацию.
                view_registration(chat_id, call)

            elif data == "settings:time":
                ask_time(chat_id, call, back="profile:back")

            elif data == "settings:back":
                clear_pending(chat_id)
                view_profile(chat_id, call)

            elif data in ("profile:unsubscribe", "profile:stop", "settings:stop"):
                clear_pending(chat_id)
                if store.get(chat_id) is None:
                    view_registration(chat_id, call)
                else:
                    store.update(chat_id, subscribed=False)
                    view_profile(chat_id, call)

            elif data == "profile:subscribe":
                clear_pending(chat_id)
                if store.get(chat_id) is None:
                    view_registration(chat_id, call)
                else:
                    store.update(chat_id, subscribed=True)
                    view_profile(chat_id, call)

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

            elif data == "friend:back":
                clear_pending(chat_id)
                view_friends(chat_id, call)

            elif data == "friend:add":
                view_friend_faculty(chat_id, call)

            elif data == "friend:manual":
                with pending_lock:
                    pending[chat_id] = {"step": "friend_faculty"}
                render(
                    call,
                    "<b>Добавление друга</b>\n\n"
                    "Введи код факультета, например <b>fit</b>.",
                    cancel_keyboard("friend:cancel"),
                )

            elif data.startswith("freg:fac:"):
                code = data.split(":", 2)[2]
                if code not in FACULTIES:
                    render(call, "Неизвестный факультет. Выбери из списка.", friend_faculty_keyboard())
                else:
                    ask_friend_group(chat_id, code, call)

            elif data == "friend:cancel":
                clear_pending(chat_id)
                view_friends(chat_id, call)

            elif data.startswith("friend:view:"):
                try:
                    index = int(data.rsplit(":", 1)[1])
                except ValueError:
                    index = 0
                view_friend(chat_id, index, call)

            elif data.startswith("friend:today:"):
                try:
                    index = int(data.rsplit(":", 1)[1])
                except ValueError:
                    index = 0
                view_friend_day(chat_id, index, today(), "Расписание на сегодня", call)

            elif data.startswith("friend:tomorrow:"):
                try:
                    index = int(data.rsplit(":", 1)[1])
                except ValueError:
                    index = 0
                view_friend_day(
                    chat_id, index, today() + timedelta(days=1), "Расписание на завтра", call
                )

            elif data.startswith("friend:week:"):
                try:
                    index = int(data.rsplit(":", 1)[1])
                except ValueError:
                    index = 0
                view_friend_week(chat_id, index, call)

            elif data.startswith("friend:weekday:"):
                parts = data.split(":")
                if len(parts) == 4:
                    try:
                        index = int(parts[2])
                        target = date.fromisoformat(parts[3])
                    except ValueError:
                        index, target = 0, today()
                else:
                    index, target = 0, today()
                view_friend_day(chat_id, index, target, "Расписание", call)

            elif data == "friend:delete":
                view_friend_delete(chat_id, call)

            elif data.startswith("friend:del:"):
                try:
                    index = int(data.rsplit(":", 1)[1])
                except ValueError:
                    index = 0
                view_friend_delete_confirm(chat_id, index, call)

            elif data.startswith("friend:delok:"):
                try:
                    index = int(data.rsplit(":", 1)[1])
                except ValueError:
                    index = -1
                prefs = store.get(chat_id)
                friends = friends_of(prefs) if prefs else []
                if 0 <= index < len(friends):
                    removed = friends.pop(index)
                    save_friends(chat_id, friends)
                    LOG.info("Чат %s удалил друга %s", chat_id, removed.get("name"))
                clear_pending(chat_id)
                view_friends(chat_id, call)

            elif data == "admin:stats":
                if config.is_admin(chat_id):
                    view_admin(chat_id, call)
                else:
                    view_main(chat_id, call)

            elif data == "admin:users" or data.startswith("admin:users:"):
                if not config.is_admin(chat_id):
                    view_main(chat_id, call)
                else:
                    page = 0
                    if data.startswith("admin:users:"):
                        try:
                            page = int(data.rsplit(":", 1)[1])
                        except ValueError:
                            page = 0
                    view_admin_users(chat_id, page, call)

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
            for chat_id, prefs in store.all():
                if not prefs.get("subscribed", True):
                    continue
                send_time = config.normalize_time(
                    str(prefs.get("send_time") or config.DEFAULT_SEND_TIME)
                )
                if send_time is None:
                    continue
                hours, minutes = map(int, send_time.split(":"))
                scheduled = now.replace(
                    hour=hours, minute=minutes, second=0, microsecond=0
                )
                if now < scheduled:
                    continue
                if now - scheduled > CATCHUP_WINDOW:
                    continue

                target, heading = delivery_target(scheduled, send_time)
                if target.weekday() == 6:
                    continue
                last_sent = prefs.get("last_sent")
                if last_sent:
                    try:
                        if date.fromisoformat(last_sent) >= target:
                            continue
                    except ValueError:
                        LOG.warning(
                            "Некорректная дата last_sent у чата %s: %r",
                            chat_id,
                            last_sent,
                        )

                if time.monotonic() - last_attempt.get(chat_id, 0.0) < 600:
                    continue

                last_attempt[chat_id] = time.monotonic()
                try:
                    lessons = client.get_lessons(
                        group=group_of(prefs), faculty=faculty_of(prefs)
                    )
                    text = format_day_message(lessons, target, tz, heading)
                    send_long(chat_id, text, menu_button_keyboard())
                    store.mark_delivered(chat_id, target)
                    store.record_event(chat_id, "daily_sent", today())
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
        "Бот запущен. Факультет по умолчанию: %s, группа: %s, рассылка в %s",
        config.FACULTY,
        config.DEFAULT_GROUP,
        config.DEFAULT_SEND_TIME,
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
