"""Датчик світла: ESP32 у звичайній розетці (не від станції), прошивка — `esp32/main.py`.

Світло є — плата живе і відповідає на GET JSON-ом `{"uptime", "boot", "rssi"}`. Світла нема — плата
знеструмлена і мовчить, а роутер живиться від станції, тож сервер бачить саме мовчання плати. Ознака
світла — чи відповіла плата; скільки мовчання вважати відключенням, вирішує power.Monitor.

Якщо uptime став меншим, ніж минулого разу, плата між опитуваннями перезапускалась: світло на мить блимнуло.
Пишемо це в журнал — так видно, чи збігаються падіння сервера з блиманням мережі.
"""

import asyncio
import logging
import socket
import struct
from pathlib import Path

import httpx

TIMEOUT_SECONDS = 4
ROUTER_PORT = 80             # веб-інтерфейс роутера; відмова в з'єднанні теж означає, що роутер на зв'язку
ROUTER_TIMEOUT_SECONDS = 3


class EspSensor:
    name = "ESP32"

    def __init__(self, url: str):
        self.url = url
        self.uptime: int | None = None  # з останньої відповіді
        self.misses = 0                  # опитувань поспіль без відповіді

    async def alive(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
                reply = await client.get(self.url)
                reply.raise_for_status()
                data = reply.json()
        except Exception as e:
            self.misses += 1
            if self.misses == 1:
                logging.info("ESP32: немає відповіді (%s)", type(e).__name__)
            return False
        self.seen(data)
        return True

    def seen(self, data: dict) -> None:
        uptime = int(data.get("uptime") or 0)
        if self.misses:
            logging.info("ESP32: знову відповідає після %d пропусків (uptime %d с, старт: %s)",
                         self.misses, uptime, data.get("boot"))
        elif self.uptime is not None and uptime < self.uptime:
            logging.warning("ESP32: перезапустилась між опитуваннями (uptime %d с, старт: %s) — світло блимало?",
                            uptime, data.get("boot"))
        self.misses, self.uptime = 0, uptime


def default_gateway(route_table: Path = Path("/proc/net/route")) -> str | None:
    """Шлюз за замовчуванням з таблиці маршрутів Linux; None — не Linux або маршруту нема."""
    try:
        lines = route_table.read_text().splitlines()[1:]
    except OSError:
        return None
    for line in lines:
        fields = line.split()
        if len(fields) > 2 and fields[1] == "00000000" and fields[2] != "00000000":
            return socket.inet_ntoa(struct.pack("<L", int(fields[2], 16)))
    return None


def router_host() -> str | None:
    from app.config import settings

    host = settings.router_host.strip()
    if host.lower() == "auto":
        return default_gateway()
    return host or None


async def network_up() -> bool:
    """Чи досягає сервер роутера. Роутер живиться від станції, тож без світла він працює; якщо мовчить і
    він — це збій мережі самого сервера, і мовчання датчика нічого не каже про світло. Без адреси — True."""
    host = router_host()
    if not host:
        return True
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, ROUTER_PORT), ROUTER_TIMEOUT_SECONDS)
    except ConnectionRefusedError:
        return True  # роутер відповів відмовою — отже, на зв'язку
    except (OSError, asyncio.TimeoutError):
        return False
    writer.close()
    return True


def from_settings() -> EspSensor | None:
    """Датчик, якщо в .env задано LIGHT_SENSOR_URL."""
    from app.config import settings

    return EspSensor(settings.light_sensor_url) if settings.light_sensor_url else None
