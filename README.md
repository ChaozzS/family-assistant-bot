# Family Assistant Bot

**A Telegram bot with a Mini App that runs a shared home: shopping, pantry, recipes, budget, reminders and power outages.**
Write a message or send a voice note in plain language, and the bot sorts it into the right list.

![Python](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)
![aiogram](https://img.shields.io/badge/aiogram-3-2CA5E0?logo=telegram&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-Mini_App_API-009688?logo=fastapi&logoColor=white)
![SQLAlchemy](https://img.shields.io/badge/SQLAlchemy-2_async-D71F00?logo=sqlalchemy&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-database-003B57?logo=sqlite&logoColor=white)
![MicroPython](https://img.shields.io/badge/MicroPython-ESP32-2B2728?logo=micropython&logoColor=white)
![Tests](https://img.shields.io/badge/tests-58_integration-brightgreen)

## Screenshots

| Shopping list | Recipes |
| :---: | :---: |
| <img src="docs/screenshots/shopping-list.png" width="400" alt="Shared shopping list in the Mini App"> | <img src="docs/screenshots/kitchen-recipes.png" width="400" alt="Recipe book that shows missing ingredients"> |
| **Notes and places** | **Power outages** |
| <img src="docs/screenshots/notes.png" width="400" alt="Personal notes, links and places"> | <img src="docs/screenshots/power-outages.png" width="400" alt="Battery charge and outage history"> |

## Features

- **Plain-language input.** "кава 85" (coffee 85) becomes an expense, "купити молоко" (buy milk) lands on the shopping list.
- **Voice messages** are recognized locally with faster-whisper, at no API cost.
- **Receipts from photos:** items, prices and product groups, with a monthly "What did we buy" report.
- **Telegram Mini App** with Shopping, Kitchen, Money and Notes tabs and an admin panel.
- **Recipe book** of 300+ recipes that shows what is missing from the pantry.
- **Events and reminders** with a calendar feed you can subscribe to.
- **Budgets and an AI spending cap:** every LLM call is counted and limited per day and month.
- **Power outage monitoring:** reads a home battery station over its local API and an ESP32 sensor,
  sends alerts about outages and low charge, keeps the history and shuts the server down safely.
- **Self-update from Telegram:** the admin taps "Update", the bot tests the new version, updates and restarts;
  `/rollback` brings back the previous one.
- **Roles:** technical commands and messages are shown only to the admin.

## Tech stack

| Area | Tools |
| --- | --- |
| Bot | Python 3.13, aiogram 3 |
| Mini App | FastAPI, uvicorn, HTML, CSS, vanilla JavaScript |
| Data | SQLAlchemy 2 (async), SQLite |
| AI | Anthropic API for text and receipts, faster-whisper for voice |
| Hardware | ESP32 with MicroPython, Marstek battery local API |
| Deploy | Linux, systemd, Caddy or Tailscale Funnel |

## Quick start

```bash
git clone https://github.com/ChaozzS/family-assistant-bot.git
cd family-assistant-bot
python -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env      # fill in BOT_TOKEN, ALLOWED_USER_IDS, ANTHROPIC_API_KEY, WEBAPP_URL
.venv/bin/python run.py
```

The Mini App needs a public HTTPS address in `WEBAPP_URL`. [DEPLOY.md](DEPLOY.md) shows how to get one and run the bot as a service.

## Tests

```bash
.venv/bin/python tests/test_integration.py
```

58 integration tests run the real database, API and bot handlers in a temporary folder,
without Telegram, the LLM or the battery station, so they cost nothing to run.

## Project structure

```
app/        bot handlers, Mini App API, AI parsing, money, events, power monitoring
webapp/     Mini App frontend (HTML, CSS, JavaScript)
esp32/      MicroPython firmware for the power sensor
deploy/     systemd service, update and rollback scripts
scripts/    database backup and frontend checks
tests/      integration tests
docs/       battery API notes and screenshots
data/       recipe book
```

## Documentation

- [README.uk.md](README.uk.md): overview and bot commands in Ukrainian
- [DEPLOY.md](DEPLOY.md): server setup, systemd, backups and updates via Telegram (Ukrainian)
