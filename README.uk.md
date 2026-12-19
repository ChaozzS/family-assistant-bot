# Family Assistant Bot

Telegram-бот для двох людей: покупки, запаси вдома, рецепти, нотатки, події, витрати й надходження.
Пишеш звичайним текстом або голосовим, ШІ (Claude Haiku) розкладає по місцях. Mini App «Відкрити»
показує все списками.

Стек: Python 3.13, aiogram 3, FastAPI (Mini App), SQLite (`stepbot.db`), faster-whisper для голосу.

## Запуск

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env     # налаштування; без .env бот не стартує
.venv/bin/python run.py
```

Встановлення на сервер, служба systemd, резервні копії — у [DEPLOY.md](DEPLOY.md).

## Тести

```bash
.venv/bin/python tests/test_integration.py
```

Справжня база, API і бот у тимчасовій папці, без Telegram, без Claude і без зарядної станції. Токени не витрачаються.

## Команди

| Команда | Що робить |
| --- | --- |
| `/start` | Привітання |
| `/power` | Чи є світло, заряд станції, споживання, залишок часу |
| `/outages` | Відключення за тиждень (лише адміністратору; щопонеділка о 9:00 приходить сам) |
| `/calendar` | Посилання на підписку календаря подій |
| `/usage` | Витрати на ШІ за місяць |
| `/bug …`, `/bugs` | Записати баг / список відкритих (список — лише адміністратору) |
| `/cancel` | Скасувати введення (назви, витрати) |

## Модулі

| Файл | Що в ньому |
| --- | --- |
| `app/bot.py` | Обробники Telegram |
| `app/api.py`, `webapp/` | Mini App |
| `app/assistant.py`, `app/ai.py` | Розбір повідомлень через Claude |
| `app/voice.py` | Розпізнавання голосових |
| `app/money.py`, `app/budget.py` | Гроші, бюджети, ліміт витрат на ШІ |
| `app/events.py` | Події, нагадування, календар |
| `app/health.py` | Сповіщення про увімкнення/зупинку сервера, health-check |
| `app/power.py` | Світло і зарядна станція: зникло/з'явилось, попередження про заряд, вимкнення сервера |

## Світло і зарядна станція

`app/power.py` не залежить від моделі станції: показники йому дає джерело (`power.source`). Коли джерела
нема, стеження вимкнене і плашки в Mini App нема. Бот пише в `NOTIFY_CHAT_IDS`, коли світло зникає і
з'являється, попереджає про заряд 30 % і 15 %, а на критичному заряді може штатно вимкнути сервер
(`POWER_SHUTDOWN_ENABLED=true`). Відключення записуються в таблицю `power_outages`. Подробиці — у
[DEPLOY.md](DEPLOY.md#світло-і-зарядна-станція).

Датчик світла (`power.sensor`, `LIGHT_SENSOR_URL`) — ESP32 у звичайній розетці, прошивка в
[esp32/main.py](esp32/main.py) (MicroPython; Wi-Fi — у `esp32/secrets.py`, лише на платі). Якщо датчик
налаштований, світло визначаємо за ним: плата мовчить хвилину — відключення. Станція тоді дає лише заряд.
Якщо в `esp32/secrets.py` задано `FIREBASE`, плата ще й пише свій стан і відключення у Firebase Realtime Database
(формат — на початку [esp32/main.py](esp32/main.py)).

Станція зараз — Marstek Venus E 3.0 (`app/marstek.py`); нотатки по API — у
[docs/marstek-local-api.md](docs/marstek-local-api.md). Попереднє джерело, EcoFlow RIVER 2 Pro, лежить у тезі git
`archive/ecoflow`.
