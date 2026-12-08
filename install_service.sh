#!/usr/bin/env bash
# Установка бота как systemd-службы на Linux.
#
# Запуск на сервере из каталога проекта:
#     chmod +x install_service.sh
#     ./install_service.sh
#
# Удаление службы:
#     ./install_service.sh --uninstall

set -euo pipefail

SERVICE_NAME="tusur-bot"
UNIT_PATH="/etc/systemd/system/${SERVICE_NAME}.service"
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

usage() {
    cat <<EOF
Установка службы ${SERVICE_NAME} для бота расписания ТУСУР.

Использование:
    ./install_service.sh              установить и запустить службу
    ./install_service.sh --uninstall  остановить и удалить службу
    ./install_service.sh --help       показать эту справку

Скрипт должен находиться в каталоге проекта рядом с bot.py и .env.
Для установки нужны права root (можно запускать через sudo).
EOF
}

case "${1:-}" in
    --uninstall|-u)
        ACTION="uninstall"
        ;;
    --help|-h)
        usage
        exit 0
        ;;
    "")
        ACTION="install"
        ;;
    *)
        echo "Неизвестный аргумент: $1" >&2
        usage
        exit 1
        ;;
esac

if [ "$(uname -s)" != "Linux" ]; then
    echo "Ошибка: этот скрипт предназначен для Linux с systemd." >&2
    echo "На macOS/Windows просто запускай: python bot.py" >&2
    exit 1
fi

if ! command -v systemctl >/dev/null 2>&1; then
    echo "Ошибка: systemctl не найден. Нужен Linux с systemd." >&2
    exit 1
fi

run_root() {
    if [ "$(id -u)" -eq 0 ]; then
        "$@"
    else
        sudo "$@"
    fi
}

if [ "$ACTION" = "uninstall" ]; then
    run_root systemctl stop "$SERVICE_NAME" 2>/dev/null || true
    run_root systemctl disable "$SERVICE_NAME" 2>/dev/null || true
    if [ -f "$UNIT_PATH" ]; then
        run_root rm -f "$UNIT_PATH"
    fi
    run_root systemctl daemon-reload
    echo "Служба ${SERVICE_NAME} остановлена и удалена."
    exit 0
fi

if [ ! -f "$PROJECT_DIR/.env" ]; then
    echo "Ошибка: не найден $PROJECT_DIR/.env" >&2
    echo "Создай его: cp .env.example .env и вставь токен от @BotFather." >&2
    exit 1
fi

if [ ! -f "$PROJECT_DIR/bot.py" ]; then
    echo "Ошибка: в $PROJECT_DIR нет bot.py. Запусти скрипт из каталога проекта." >&2
    exit 1
fi

if [ -x "$PROJECT_DIR/.venv/bin/python" ]; then
    PYTHON="$PROJECT_DIR/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
    PYTHON="$(command -v python3)"
else
    echo "Ошибка: не найден python3 и нет .venv/bin/python." >&2
    exit 1
fi

if ! "$PYTHON" -c "import telebot, requests" >/dev/null 2>&1; then
    echo "Ошибка: в $PYTHON не установлены зависимости." >&2
    echo "Установи: $PYTHON -m pip install -r $PROJECT_DIR/requirements.txt" >&2
    exit 1
fi

# Служба должна работать от обычного пользователя, а не от root.
RUN_USER="${SUDO_USER:-$(id -un)}"
if ! id "$RUN_USER" >/dev/null 2>&1; then
    echo "Ошибка: пользователь $RUN_USER не существует." >&2
    exit 1
fi
RUN_GROUP="$(id -gn "$RUN_USER")"

UNIT_CONTENT="[Unit]
Description=TUSUR timetable Telegram bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${RUN_USER}
Group=${RUN_GROUP}
WorkingDirectory=${PROJECT_DIR}
ExecStart=${PYTHON} ${PROJECT_DIR}/bot.py
Environment=PYTHONUNBUFFERED=1
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target"

echo "Устанавливаю службу ${SERVICE_NAME}:"
echo "  каталог: $PROJECT_DIR"
echo "  python:  $PYTHON"
echo "  польз.:  $RUN_USER"

printf '%s\n' "$UNIT_CONTENT" | run_root tee "$UNIT_PATH" >/dev/null
run_root systemctl daemon-reload
run_root systemctl enable "$SERVICE_NAME"

if ! run_root systemctl restart "$SERVICE_NAME"; then
    echo
    echo "Не удалось запустить службу. Диагностика:" >&2
    run_root systemctl status "$SERVICE_NAME" --no-pager || true
    run_root journalctl -u "$SERVICE_NAME" -n 50 --no-pager || true
    exit 1
fi

sleep 2
echo
if run_root systemctl is-active --quiet "$SERVICE_NAME"; then
    echo "Служба ${SERVICE_NAME} запущена."
else
    echo "Служба ${SERVICE_NAME} не запустилась. Смотри лог:" >&2
    echo "  sudo journalctl -u ${SERVICE_NAME} -n 100 --no-pager" >&2
    exit 1
fi

echo
echo "Полезные команды:"
echo "  sudo systemctl status ${SERVICE_NAME}"
echo "  sudo journalctl -u ${SERVICE_NAME} -f"
echo "  sudo systemctl restart ${SERVICE_NAME}"
echo "  ./install_service.sh --uninstall"
