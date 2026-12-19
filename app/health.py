"""Стан сервера: сповіщення про увімкнення і зупинку, пінг health-check.

Аварійне вимкнення (зникло світло) відрізняємо від штатного (systemctl stop/restart) маркером у файлі:
після старту пишемо в нього «running», при штатній зупинці — «stopped». Якщо на старті там досі
«running», минулого разу бот не встиг зупинитися штатно.
"""

import asyncio
import logging
import os
from pathlib import Path

import httpx

from app import timeutil
from app.config import settings

MARKER = Path("shutdown.marker")  # у робочій папці бота, поруч зі stepbot.db
RUNNING, STOPPED = "running", "stopped"
HEALTHCHECK_EVERY_SECONDS = 5 * 60
SEND_TIMEOUT_SECONDS = 10  # при зупинці не чекаємо Telegram довше: systemd дає на все 90 с


def previous_was_clean(marker: Path = MARKER) -> bool:
    """Чи зупинився бот минулого разу штатно. Перший запуск (файлу ще нема) — теж штатно."""
    try:
        return marker.read_text(encoding="utf-8").strip() != RUNNING
    except FileNotFoundError:
        return True


def mark(state: str, marker: Path = MARKER) -> None:
    try:
        with open(marker, "w", encoding="utf-8") as f:
            f.write(state)
            f.flush()
            os.fsync(f.fileno())  # «stopped» має пережити вимкнення сервера одразу після зупинки бота
    except OSError:
        logging.exception("Не вдалося записати маркер зупинки %s", marker)


def startup_text(clean: bool) -> str:
    now = timeutil.now()
    text = f"🟢 Сервер увімкнувся {now:%d.%m.%Y} о {now:%H:%M}"
    return text if clean else text + " після аварійного вимкнення"


def chat_ids() -> list[int]:
    ids = []
    for part in settings.notify_chat_ids.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            ids.append(int(part))
        except ValueError:
            logging.warning("NOTIFY_CHAT_IDS: «%s» — не Telegram ID, пропускаю", part)
    return ids


async def notify(text: str) -> None:
    from app.bot import bot  # тут, а не вгорі: уникаємо циклічного імпорту

    for chat_id in chat_ids():
        try:
            await asyncio.wait_for(bot.send_message(chat_id, text), SEND_TIMEOUT_SECONDS)
        except Exception:
            logging.exception("Не вдалося надіслати сповіщення про стан сервера в %s", chat_id)


async def on_startup(clean: bool) -> None:
    await notify(startup_text(clean))
    mark(RUNNING)


async def on_shutdown() -> None:
    mark(STOPPED)  # спершу маркер: якщо Telegram не відповість і systemd доб'є процес, зупинка однаково штатна
    await notify("🔴 Бот зупиняється")


async def ping(client: httpx.AsyncClient, url: str) -> bool:
    """Один пінг health-check. Помилки лише в лог: бот через них не падає."""
    try:
        response = await client.get(url)
        response.raise_for_status()
        return True
    except httpx.HTTPStatusError as e:
        logging.warning("Health-check відповів %s", e.response.status_code)
    except Exception as e:
        # Без тексту помилки: у ньому буває адреса, а вона — секрет для пінгу
        logging.warning("Health-check недоступний: %s", type(e).__name__)
    return False


async def healthcheck_loop() -> None:
    """GET на HEALTHCHECK_URL раз на 5 хвилин. Пінги зникли — сервіс health-check сам повідомить про це."""
    if not settings.healthcheck_url:
        return
    async with httpx.AsyncClient(timeout=10) as client:
        while True:
            await ping(client, settings.healthcheck_url)
            await asyncio.sleep(HEALTHCHECK_EVERY_SECONDS)
