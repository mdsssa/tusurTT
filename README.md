# TUSUR Timetable Bot

Telegram bot that sends the next day's class schedule for a TUSUR faculty and group.
It uses the official iCal export (`https://timetable.tusur.ru/faculties/{faculty}/groups/{group}.ics`)
instead of scraping HTML.

## Features

- Faculty and group registration with validation against the timetable site
- Inline-button menu for schedules, profile, registration, and friends
- Friends list with their own faculty/group schedules
- Daily schedule delivery at a configured time (default `20:00`, `Asia/Tomsk`)
- Unsubscribe from delivery without losing the profile or friends
- On-demand schedule for today, tomorrow, and the current week
- Per-chat faculty, group, and delivery time
- Multi-user support with a JSON subscriber file

## Requirements

- Python 3.10+
- A bot token from [@BotFather](https://t.me/BotFather)

## Setup

```bash
git clone https://github.com/mdsssa/tusurTT.git
cd tusurTT

python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

cp .env.example .env
```

Put the bot token into `.env` (or run `.venv/bin/python setup.py` to validate and save it),
then start the bot:

```bash
.venv/bin/python bot.py
```

## Configuration

Settings are read from `.env`:

| Variable | Default | Description |
|---|---|---|
| `BOT_TOKEN` | — | Bot token from @BotFather, required |
| `FACULTY` | `fit` | Default faculty code |
| `GROUP` | `025` | Default group number |
| `SEND_TIME` | `20:00` | Daily delivery time |
| `TIMEZONE` | `Asia/Tomsk` | Timezone for schedules and delivery |
| `DATA_FILE` | `subscribers.json` | Subscriber storage |
| `CACHE_TTL` | `1800` | iCal cache lifetime, seconds |
| `SCHEDULER_TICK` | `30` | Delivery check interval, seconds |
| `MAX_FRIENDS` | `10` | Maximum friends per chat |
| `HTTP_TIMEOUT` | `20` | Timetable request timeout, seconds |

## Commands

| Command | Description |
|---|---|
| `/start` | Open the main menu (register on first launch) |
| `/menu` | Open the main menu |
| `/register` | Re-register with another faculty and group |
| `/today` | Schedule for today |
| `/tomorrow` | Schedule for tomorrow |
| `/week` | Schedule for the current week |
| `/friends` | Friends list and their schedules |
| `/time 21:30` | Set the daily delivery time |
| `/profile` | Show profile and delivery settings |
| `/cancel` | Cancel registration |
| `/stop` | Disable daily delivery (profile is kept) |

## Deployment

On a Linux host with systemd, `./install_service.sh` installs and starts
`tusur-bot.service` with automatic restart and boot autostart.

## Tests

```bash
.venv/bin/python -m unittest discover -s tests
```

The parser, message formatting, storage, and validation logic are covered by unit tests.
