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

import config
from storage import SubscriberStore
from timetable import (
    DEFAULT_TZ,
    TimetableClient,
    TimetableError,
    format_day_message,
    format_week_message,
    split_message,
)

LOG = logging.getLogger("tusur-bot")

COMMANDS = [
    ("start", "подписаться на рассылку"),
    ("register", "указать факультет и группу"),
    ("today", "расписание на сегодня"),
    ("tomorrow", "расписание на завтра"),
    ("week", "расписание на текущую неделю"),
    ("time", "время рассылки, например /time 21:30"),
    ("faculty", "сменить факультет"),
    ("group", "сменить группу"),
    ("settings", "текущие настройки"),
    ("cancel", "отменить регистрацию"),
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
    # Чат -> шаг регистрации: {"step": "faculty"|"group", "faculty": ...}
    registration: dict[int, dict[str, str]] = {}
    registration_lock = threading.Lock()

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
    # Вспомогательные функции
    # ------------------------------------------------------------------
    def today() -> date:
        return datetime.now(tz).date()

    def send_long(chat_id: int | str, text: str) -> None:
        for chunk in split_message(text):
            bot.send_message(chat_id, chunk, disable_web_page_preview=True)

    def send_error(chat_id: int | str) -> None:
        bot.send_message(
            chat_id,
            "Не удалось получить расписание с сайта ТУСУР.\n"
            "Попробуй ещё раз через пару минут.",
        )

    def faculty_of(prefs: dict) -> str:
        return str(prefs.get("faculty") or config.FACULTY)

    def group_of(prefs: dict) -> str:
        return str(prefs.get("group") or config.DEFAULT_GROUP)

    def send_day(
        chat_id: int | str,
        target: date,
        heading: str,
        faculty: str | None = None,
        group: str | None = None,
        mark_sent: bool = False,
        notify_error: bool = True,
    ) -> bool:
        prefs = store.ensure(chat_id)
        faculty = faculty or faculty_of(prefs)
        group = group or group_of(prefs)
        try:
            lessons = client.get_lessons(group=group, faculty=faculty)
        except TimetableError as exc:
            LOG.warning(
                "Не удалось получить расписание %s/%s: %s", faculty, group, exc
            )
            if notify_error:
                send_error(chat_id)
            return False

        text = format_day_message(lessons, target, tz, heading)
        send_long(chat_id, text)
        if mark_sent:
            store.mark_sent(chat_id, today())
        return True

    def send_week(chat_id: int | str) -> None:
        prefs = store.ensure(chat_id)
        faculty = faculty_of(prefs)
        group = group_of(prefs)
        try:
            lessons = client.get_lessons(group=group, faculty=faculty)
        except TimetableError as exc:
            LOG.warning(
                "Не удалось получить расписание %s/%s: %s", faculty, group, exc
            )
            send_error(chat_id)
            return

        monday = today() - timedelta(days=today().weekday())
        send_long(chat_id, format_week_message(lessons, monday, tz))

    def welcome_text(chat_id: int | str) -> str:
        prefs = store.ensure(chat_id)
        faculty = html.escape(faculty_of(prefs))
        group = html.escape(group_of(prefs))
        send_time = html.escape(str(prefs.get("send_time", config.DEFAULT_SEND_TIME)))
        return (
            "Бот расписания ТУСУР.\n\n"
            f"Факультет: <b>{faculty}</b>\n"
            f"Группа: <b>{group}</b>\n"
            f"Рассылка: каждый день в <b>{send_time}</b> ({config.TIMEZONE}), "
            "расписание на следующий день.\n\n"
            "Команды:\n"
            "/register - изменить факультет и группу\n"
            "/today - на сегодня\n"
            "/tomorrow - на завтра\n"
            "/week - на текущую неделю\n"
            "/time 21:30 - изменить время рассылки\n"
            "/faculty fit - сменить факультет\n"
            "/group 025 - сменить группу\n"
            "/settings - текущие настройки\n"
            "/stop - отписаться"
        )

    def require_registration(message: telebot.types.Message) -> bool:
        if store.get(message.chat.id) is not None:
            return True
        bot.reply_to(
            message,
            "Сначала укажи факультет и группу: /register",
        )
        return False

    def handle_blocked(chat_id: int | str, exc: Exception) -> None:
        """Удаляет чат, если пользователь заблокировал бота."""
        description = str(getattr(exc, "description", exc)).lower()
        if "blocked" in description or "chat not found" in description:
            if store.remove(chat_id):
                LOG.info("Чат %s заблокировал бота, удалён из рассылки", chat_id)

    # ------------------------------------------------------------------
    # Регистрация факультета и группы
    # ------------------------------------------------------------------
    def begin_registration(chat_id: int | str) -> None:
        with registration_lock:
            registration[chat_id] = {"step": "faculty"}
        bot.send_message(
            chat_id,
            "Регистрация.\n\n"
            "Введи код факультета, например <b>fit</b>.\n"
            "Код виден в адресе сайта: "
            "https://timetable.tusur.ru/faculties/<b>fit</b>/groups/025\n\n"
            "Для отмены: /cancel",
            disable_web_page_preview=True,
        )

    def finish_registration(
        chat_id: int | str, faculty: str, group: str
    ) -> None:
        store.update(chat_id, faculty=faculty, group=group)
        # Если регистрация завершилась после времени рассылки, не дублируем
        # сообщение в этот же день.
        store.mark_sent(chat_id, today())
        with registration_lock:
            registration.pop(chat_id, None)

        bot.send_message(
            chat_id,
            f"Регистрация завершена.\n"
            f"Факультет: <b>{html.escape(faculty)}</b>\n"
            f"Группа: <b>{html.escape(group)}</b>",
        )
        send_day(chat_id, today() + timedelta(days=1), "Расписание на завтра")

    def ask_group(chat_id: int | str, faculty: str) -> None:
        bot.send_message(
            chat_id,
            f"Факультет: <b>{html.escape(faculty)}</b>.\n"
            "Теперь введи номер группы, например <b>025</b>.\n\n"
            "Для отмены: /cancel",
        )

    # ------------------------------------------------------------------
    # Команды
    # ------------------------------------------------------------------
    @bot.message_handler(commands=["start"])
    def cmd_start(message: telebot.types.Message) -> None:
        chat_id = message.chat.id
        if store.get(chat_id) is None:
            begin_registration(chat_id)
            return
        with registration_lock:
            registration.pop(chat_id, None)
        bot.send_message(chat_id, welcome_text(chat_id), disable_web_page_preview=True)
        send_day(chat_id, today() + timedelta(days=1), "Расписание на завтра")

    @bot.message_handler(commands=["register"])
    def cmd_register(message: telebot.types.Message) -> None:
        begin_registration(message.chat.id)

    @bot.message_handler(commands=["cancel"])
    def cmd_cancel(message: telebot.types.Message) -> None:
        with registration_lock:
            existed = registration.pop(message.chat.id, None) is not None
        if existed:
            bot.reply_to(message, "Регистрация отменена. Начать заново: /register")
        else:
            bot.reply_to(message, "Сейчас нет активной регистрации.")

    @bot.message_handler(commands=["help"])
    def cmd_help(message: telebot.types.Message) -> None:
        if store.get(message.chat.id) is None:
            bot.send_message(
                message.chat.id,
                "Бот присылает расписание ТУСУР на следующий день.\n"
                "Сначала укажи факультет и группу командой /register.",
            )
            return
        bot.send_message(message.chat.id, welcome_text(message.chat.id), disable_web_page_preview=True)

    @bot.message_handler(commands=["today"])
    def cmd_today(message: telebot.types.Message) -> None:
        if not require_registration(message):
            return
        send_day(message.chat.id, today(), "Расписание на сегодня")

    @bot.message_handler(commands=["tomorrow"])
    def cmd_tomorrow(message: telebot.types.Message) -> None:
        if not require_registration(message):
            return
        send_day(message.chat.id, today() + timedelta(days=1), "Расписание на завтра")

    @bot.message_handler(commands=["week"])
    def cmd_week(message: telebot.types.Message) -> None:
        if not require_registration(message):
            return
        send_week(message.chat.id)

    @bot.message_handler(commands=["time"])
    def cmd_time(message: telebot.types.Message) -> None:
        if not require_registration(message):
            return
        parts = message.text.split(maxsplit=1)
        if len(parts) < 2:
            bot.reply_to(message, "Укажи время в формате ЧЧ:ММ, например:\n<code>/time 21:30</code>")
            return
        normalized = config.normalize_time(parts[1])
        if normalized is None:
            bot.reply_to(message, "Не понял время. Нужен формат ЧЧ:ММ, например <code>21:30</code>.")
            return
        store.update(message.chat.id, send_time=normalized)
        bot.reply_to(
            message,
            f"Готово. Теперь расписание будет приходить в <b>{normalized}</b> "
            f"({config.TIMEZONE}).",
        )

    @bot.message_handler(commands=["faculty"])
    def cmd_faculty(message: telebot.types.Message) -> None:
        if not require_registration(message):
            return
        prefs = store.ensure(message.chat.id)
        parts = message.text.split(maxsplit=1)
        if len(parts) < 2:
            bot.reply_to(
                message,
                f"Текущий факультет: <b>{html.escape(faculty_of(prefs))}</b>\n"
                "Сменить: <code>/faculty fit</code>",
            )
            return
        faculty = parts[1].strip().lower()
        if not config.is_valid_faculty(faculty):
            bot.reply_to(message, "Некорректный факультет. Пример: <code>/faculty fit</code>")
            return
        group = group_of(prefs)
        try:
            client.get_lessons(group=group, faculty=faculty, force=True)
        except TimetableError as exc:
            LOG.warning("Не удалось проверить %s/%s: %s", faculty, group, exc)
            bot.reply_to(
                message,
                f"Не удалось найти расписание для факультета <b>{html.escape(faculty)}</b> "
                f"и группы <b>{html.escape(group)}</b>.\n"
                "Проверь код факультета или используй /register.",
            )
            return

        store.update(message.chat.id, faculty=faculty)
        bot.reply_to(message, f"Факультет изменён на <b>{html.escape(faculty)}</b>.")
        send_day(message.chat.id, today() + timedelta(days=1), "Расписание на завтра")

    @bot.message_handler(commands=["group"])
    def cmd_group(message: telebot.types.Message) -> None:
        if not require_registration(message):
            return
        prefs = store.ensure(message.chat.id)
        parts = message.text.split(maxsplit=1)
        if len(parts) < 2:
            bot.reply_to(
                message,
                f"Текущая группа: <b>{html.escape(group_of(prefs))}</b>\n"
                "Сменить: <code>/group 025</code>",
            )
            return
        group = parts[1].strip()
        if not config.is_valid_group(group):
            bot.reply_to(message, "Некорректная группа. Пример: <code>/group 025</code>")
            return
        faculty = faculty_of(prefs)
        try:
            client.get_lessons(group=group, faculty=faculty, force=True)
        except TimetableError as exc:
            LOG.warning("Не удалось проверить %s/%s: %s", faculty, group, exc)
            bot.reply_to(
                message,
                f"Не удалось найти расписание для группы <b>{html.escape(group)}</b> "
                f"на факультете <b>{html.escape(faculty)}</b>.\n"
                "Проверь номер группы или используй /register.",
            )
            return

        store.update(message.chat.id, group=group)
        bot.reply_to(message, f"Группа изменена на <b>{html.escape(group)}</b>.")
        send_day(message.chat.id, today() + timedelta(days=1), "Расписание на завтра")

    @bot.message_handler(commands=["settings"])
    def cmd_settings(message: telebot.types.Message) -> None:
        if not require_registration(message):
            return
        prefs = store.ensure(message.chat.id)
        faculty = html.escape(faculty_of(prefs))
        group = html.escape(group_of(prefs))
        send_time = html.escape(str(prefs.get("send_time", config.DEFAULT_SEND_TIME)))
        bot.send_message(
            message.chat.id,
            "<b>Настройки</b>\n\n"
            f"Факультет: <b>{faculty}</b>\n"
            f"Группа: <b>{group}</b>\n"
            f"Время рассылки: <b>{send_time}</b> ({config.TIMEZONE})\n"
            "Статус: подписан",
        )

    @bot.message_handler(commands=["stop"])
    def cmd_stop(message: telebot.types.Message) -> None:
        with registration_lock:
            registration.pop(message.chat.id, None)
        removed = store.remove(message.chat.id)
        if removed:
            bot.reply_to(message, "Готово, больше не присылаю расписание.\nВернуться: /start")
        else:
            bot.reply_to(message, "Ты и так не подписан. Включить: /start")

    @bot.message_handler(func=lambda message: True, content_types=["text"])
    def cmd_text(message: telebot.types.Message) -> None:
        chat_id = message.chat.id
        text = (message.text or "").strip()

        if text.startswith("/"):
            bot.reply_to(message, "Неизвестная команда. Список команд: /help")
            return

        with registration_lock:
            state = registration.get(chat_id)
        if state is None:
            bot.reply_to(message, "Я понимаю только команды. Список команд: /help")
            return

        if state.get("step") == "faculty":
            faculty = text.lower()
            if not config.is_valid_faculty(faculty):
                bot.reply_to(
                    message,
                    "Код факультета может содержать латинские буквы, цифры, "
                    "дефис и подчёркивание. Пример: <b>fit</b>\n"
                    "Для отмены: /cancel",
                )
                return
            with registration_lock:
                state["faculty"] = faculty
                state["step"] = "group"
            ask_group(chat_id, faculty)
            return

        group = text
        if not config.is_valid_group(group):
            bot.reply_to(
                message,
                "Некорректная группа. Пример: <b>025</b>\n"
                "Для отмены: /cancel",
            )
            return

        faculty = state.get("faculty", config.FACULTY)
        try:
            client.get_lessons(group=group, faculty=faculty, force=True)
        except TimetableError as exc:
            LOG.warning("Не удалось проверить %s/%s: %s", faculty, group, exc)
            bot.reply_to(
                message,
                f"Не нашёл расписание для факультета <b>{html.escape(faculty)}</b> "
                f"и группы <b>{html.escape(group)}</b>.\n"
                "Проверь номер группы и введи его ещё раз, либо /cancel.",
            )
            return

        finish_registration(chat_id, faculty, group)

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
                    ok = send_day(
                        chat_id,
                        target,
                        "Расписание на завтра",
                        mark_sent=True,
                        notify_error=False,
                    )
                except ApiTelegramException as exc:
                    handle_blocked(chat_id, exc)
                    LOG.exception("Telegram API отказал для чата %s", chat_id)
                except Exception:
                    LOG.exception("Ошибка ежедневной отправки в чат %s", chat_id)
                else:
                    if ok:
                        last_attempt.pop(chat_id, None)
                        failures.pop(chat_id, None)
                        LOG.info("Отправлено расписание в чат %s на %s", chat_id, target)
                    else:
                        failures[chat_id] = failures.get(chat_id, 0) + 1
                        if failures[chat_id] == 3:
                            try:
                                bot.send_message(
                                    chat_id,
                                    "Уже несколько раз не получается загрузить расписание "
                                    "с сайта ТУСУР. Попробую позже.",
                                )
                            except Exception:
                                LOG.exception(
                                    "Не удалось отправить предупреждение в чат %s", chat_id
                                )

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
