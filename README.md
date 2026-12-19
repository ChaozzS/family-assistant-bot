# StepBot — household assistant in Telegram

A Telegram bot with a Mini App for two people sharing a home: shopping list, pantry, recipes, notes, events, expenses and income.
You write in plain text or send a voice message, and the bot understands it with an LLM and puts everything in the right place.
The Mini App shows it all as tidy lists.

<!-- Screenshots: add 3–4 images of the Mini App tabs (Shopping, Kitchen, Money, Notes) and one chat with the bot. -->

## Features

- **Natural language input.** "кава 85" (coffee 85) becomes an expense, "купити молоко" (buy milk) lands on the shopping list.
- **Voice messages** recognized locally with faster-whisper.
- **Receipts from photos**: items, prices and product groups, with a "What did we buy" report by month.
- **Telegram Mini App** (FastAPI + vanilla JS): Shopping, Kitchen, Money and Notes tabs, admin panel.
- **Events and reminders** with a subscribable calendar feed.
- **Budgets and AI cost limit**: monthly spend on LLM calls is tracked and capped.
- **Power outage monitoring**: reads a home battery station over its local API and an ESP32 sensor (MicroPython),
  warns about outages and low charge, logs them and shuts the server down safely.
- **Self-update from Telegram**: the admin presses "Update", the bot runs the tests on the new version,
  updates and restarts itself; `/rollback` returns the previous version.
- **Roles**: technical commands and messages are shown only to the admin.

## Tech stack

Python 3.13 · aiogram 3 · FastAPI · SQLAlchemy 2 (async) · SQLite · Anthropic API · faster-whisper ·
httpx · MicroPython (ESP32) · systemd · Caddy / Tailscale Funnel

## Project structure

```
app/        bot handlers, Mini App API, AI parsing, money, events, power monitoring
webapp/     Mini App frontend (HTML, CSS, JS)
esp32/      firmware for the power sensor
deploy/     systemd service, update and guard scripts
tests/      integration tests (no Telegram, no AI calls)
```

## Documentation

- [README.uk.md](README.uk.md) — the same overview in Ukrainian, with all bot commands
- [DEPLOY.md](DEPLOY.md) — server setup, systemd, backups, updates via Telegram (Ukrainian)

## Run locally

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env      # fill in BOT_TOKEN, ALLOWED_USER_IDS, ANTHROPIC_API_KEY, WEBAPP_URL
.venv/bin/python run.py
```

## Tests

```bash
.venv/bin/python tests/test_integration.py
```

58 integration tests run the real database, API and bot handlers in a temporary folder, without Telegram,
the LLM or the battery station.
