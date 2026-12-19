"""Marstek Venus E 3.0 («Марік»): зв'язок через Local API (JSON-RPC по UDP у локальній мережі).

Обережно: 1 грудня часті запити (ES.GetStatus, Bat.GetStatus, ES.GetMode раз на 30 с) під час відключення
світла перемкнули станцію з UPS у «Ручне», і розетка Backup знеструмилась разом із сервером. Тому:
- бот викликає лише методи з READ_METHODS, жодних Set*; ES.GetMode — ніколи;
- один запит за раз (замок), не частіше за MIN_INTERVAL;
- станція іноді не відповідає або каже «Parse error» на правильний запит — тоді один повтор через RETRY_DELAY.
Подробиці про API — у docs/marstek-local-api.md.
"""

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

from app import power, timeutil

READ_METHODS = frozenset({"Marstek.GetDevice", "ES.GetStatus", "Bat.GetStatus"})
TIMEOUT = 8.0        # с на відповідь
RETRY_DELAY = 5.0    # с перед єдиним повтором
MIN_INTERVAL = 2.0   # с між запитами до станції


class MarstekError(Exception):
    pass


class _Reply(asyncio.DatagramProtocol):
    def __init__(self, host: str):
        self.host = host
        self.future: asyncio.Future = asyncio.get_running_loop().create_future()

    def datagram_received(self, data: bytes, addr) -> None:
        if addr[0] == self.host and not self.future.done():
            self.future.set_result(data)

    def error_received(self, exc: Exception) -> None:
        if not self.future.done():
            self.future.set_exception(exc)


class Client:
    def __init__(self, host: str, port: int = 30000):
        self.host, self.port = host, port
        self.lock = asyncio.Lock()
        self.last_sent = 0.0
        self.request_id = 0

    async def call(self, method: str) -> dict:
        """Результат методу; MarstekError, якщо станція не відповіла й з другої спроби."""
        if method not in READ_METHODS:
            raise ValueError(f"{method}: бот викликає лише методи читання {sorted(READ_METHODS)}")
        params = {"ble_mac": "0"} if method == "Marstek.GetDevice" else {"id": 0}
        async with self.lock:
            started = time.monotonic()
            try:
                result = await self._once(method, params)
            except MarstekError as first:
                logging.info("Marstek %s: %s, повторюю через %.0f с", method, first, RETRY_DELAY)
                await asyncio.sleep(RETRY_DELAY)
                result = await self._once(method, params)
            # Кожен запит — у журнал із часом: якщо Backup знову «блимне», буде видно, чи був перед цим запит
            logging.info("Marstek %s: відповідь за %.1f с", method, time.monotonic() - started)
            return result

    async def _once(self, method: str, params: dict) -> dict:
        wait = MIN_INTERVAL - (time.monotonic() - self.last_sent)
        if wait > 0:
            await asyncio.sleep(wait)
        self.request_id += 1
        request_id = self.request_id
        payload = json.dumps({"id": request_id, "method": method, "params": params}).encode()
        loop = asyncio.get_running_loop()
        # Деякі прошивки відповідають на порт станції (30000), а не на порт відправника, тож слухаємо його;
        # якщо він зайнятий — будь-який вільний
        try:
            transport, protocol = await loop.create_datagram_endpoint(
                lambda: _Reply(self.host), local_addr=("0.0.0.0", self.port))
        except OSError:
            transport, protocol = await loop.create_datagram_endpoint(
                lambda: _Reply(self.host), local_addr=("0.0.0.0", 0))
        try:
            self.last_sent = time.monotonic()
            transport.sendto(payload, (self.host, self.port))
            try:
                data = await asyncio.wait_for(protocol.future, TIMEOUT)
            except asyncio.TimeoutError:
                raise MarstekError("немає відповіді") from None
            except OSError as e:
                raise MarstekError(type(e).__name__) from None
        finally:
            transport.close()
        try:
            reply = json.loads(data)
        except ValueError:
            raise MarstekError("відповідь не JSON") from None
        if "error" in reply:
            error = reply["error"] or {}
            raise MarstekError(f"помилка {error.get('code')} {error.get('message')}")
        result = reply.get("result")
        if reply.get("id") != request_id or not isinstance(result, dict):
            raise MarstekError("чужа або неповна відповідь")
        return result


# ---------- Джерело для app/power.py ----------

WINDOW = timedelta(minutes=60)   # з якого проміжку дивимось, як змінюється залишок енергії
MIN_SPAN = timedelta(minutes=3)  # коротший проміжок ще нічого не каже
MIN_DROP_WH = 3                  # менше падіння — шум
RATE_DROP_WH = 10                # споживання рахуємо за свіжий відрізок, де залишок упав хоча б на стільки
EXPECTED_SHARE = 0.5             # без світла батарея втрачає ~навантаження × час; беремо хоча б половину
MIN_DRAIN_W = 9                  # без даних про навантаження: розряд, якщо батарея втрачає хоча б стільки
# Залишок стоїть, хоча за цей час мало б піти стільки Вт·год, — отже, живить мережа. З запасом: повна батарея
# без світла перші хвилини «ховає» ~4 Вт·год (02.12: 3 хвилини на 5120 при 70 Вт)
STEADY_WH = 10
STEADY_MINUTES = 45              # те саме без даних про навантаження: залишок не рухається стільки хвилин
RESERVE_SHARE = 0.12             # нижче станція не розряджає (глибина розряду 88 % за замовчуванням)


@dataclass
class Reading:
    at: datetime
    capacity: float          # залишок енергії, Вт·год (Bat.GetStatus → bat_capacity)
    load: int | None = None  # навантаження на Backup, Вт (ES.GetStatus → offgrid_power), якщо питали
    grid_energy: int | None = None  # лічильник енергії з мережі, Вт·год


class Source:
    """Показ станції для power.Monitor. Ознаку світла рахує з того, як змінюється залишок енергії:

    - світло є → залишок не падає (повна батарея стоїть, неповна заряджається);
    - світла нема → залишок падає приблизно на навантаження × час;
    - повна батарея при світлі: залишок довго стоїть, хоча навантаження є.

    Бот питає лише Bat.GetStatus, раз на POWER_POLL_SECONDS (5 хв): 02.12 після кількох десятків хвилин
    опитування двома запитами щохвилини розетка Backup «блимнула» і сервер вимкнувся. Чи винне опитування,
    не з'ясовано, тож запитів якомога менше. Навантаження без ES.GetStatus невідоме: під час розряду його
    оцінюємо з того, як швидко падає залишок.

    Ні `bat_cap` з ES.GetStatus (це номінал), ні `ongrid_power` (0 і при повній батареї, і без світла) для
    відключення не годяться, а `bat_soc` надто грубий. Повна батарея перші кілька хвилин без світла ще
    показує повний залишок, тож при малому навантаженні відключення видно через 10–15 хвилин.
    """

    name = "Marstek"

    def __init__(self, client: Client):
        self.client = client
        self.readings: list[Reading] = []

    async def fetch(self) -> power.Status:
        return self.status(await self.client.call("Bat.GetStatus"))

    def status(self, battery: dict, station: dict | None = None, at: datetime | None = None) -> power.Status:
        at = at or timeutil.now()
        station = station or {}
        load = station.get("offgrid_power")
        grid = station.get("total_grid_input_energy")
        reading = Reading(at=at, capacity=float(battery["bat_capacity"]),
                          load=int(load) if load is not None else None,
                          grid_energy=int(grid) if grid is not None else None)
        previous = self.readings[-1] if self.readings else None
        self.readings = [r for r in self.readings if at - r.at <= WINDOW] + [reading]

        # Заряд з мережі: залишок росте; з ES.GetStatus ще й ongrid_power від'ємний (−1390 Вт 02.12)
        # або росте лічильник з мережі
        grid_rose = bool(previous and reading.grid_energy is not None and previous.grid_energy is not None
                         and reading.grid_energy > previous.grid_energy)
        charging = (int(station.get("ongrid_power") or 0) < 0 or grid_rose
                    or bool(previous and reading.capacity > previous.capacity))
        if charging:
            self.readings = [reading]  # покази часу відключення більше не рахуються
        discharging, drain_watts = self._discharging()
        steady = self._steady()
        watts = reading.load if reading.load is not None else (drain_watts if discharging else None)
        rated = float(battery.get("rated_capacity") or 0)
        reserve = rated * RESERVE_SHARE
        remain = (round((reading.capacity - reserve) / watts * 60)
                  if watts and reading.capacity > reserve else None)
        return power.Status(
            soc=int(battery.get("soc") if battery.get("soc") is not None else station.get("bat_soc") or 0),
            input_watts=abs(int(station.get("ongrid_power") or 0)), output_watts=watts or 0,
            grid_on=(charging or steady) and not discharging, discharging=discharging, at=at,
            remain_minutes=remain, min_dsg_soc=round(RESERVE_SHARE * 100) if rated else None)

    @staticmethod
    def _load(stretch: list[Reading]) -> float | None:
        loads = [r.load for r in stretch if r.load is not None]
        return sum(loads) / len(loads) if loads else None

    def _steady(self) -> bool:
        """Залишок не змінюється так довго, що без світла вже мав би впасти. Потрібно, коли бот стартував
        посеред відкритого відключення, а батарея вже знову повна."""
        last = self.readings[-1]
        start = len(self.readings) - 1
        while start > 0 and self.readings[start - 1].capacity == last.capacity:
            start -= 1
        stretch = self.readings[start:]
        minutes = (last.at - stretch[0].at).total_seconds() / 60
        load = self._load(stretch)
        if load is None:
            return minutes >= STEADY_MINUTES
        return load * minutes / 60 >= STEADY_WH

    def _discharging(self) -> tuple[bool, int | None]:
        """Чи розряджається батарея і з якою потужністю. Рахуємо від останнього показу, де залишок ще був
        найбільшим у вікні: він має впасти щонайменше на MIN_DROP_WH і на половину того, що мало піти при
        такому навантаженні (а без даних про навантаження — зі швидкістю хоча б MIN_DRAIN_W)."""
        peak = max(r.capacity for r in self.readings)
        start = max(i for i, r in enumerate(self.readings) if r.capacity == peak)
        stretch = self.readings[start:]
        span = stretch[-1].at - stretch[0].at
        if span < MIN_SPAN:
            return False, None
        drop = stretch[0].capacity - stretch[-1].capacity
        hours = span.total_seconds() / 3600
        drain = round(drop / hours)
        load = self._load(stretch)
        enough = drop >= EXPECTED_SHARE * load * hours if load is not None else drain >= MIN_DRAIN_W
        return (drop >= MIN_DROP_WH and enough), self._recent_drain(stretch)

    @staticmethod
    def _recent_drain(stretch: list[Reading]) -> int:
        """Споживання зараз: швидкість падіння за найкоротший свіжий відрізок, де залишок упав хоча б на
        RATE_DROP_WH. Середнє за всю годину бреше: 03.12 чайник на 1,5 кВт о 15:10 ще о 15:40 давав
        «400 Вт», хоча станція показувала 94 Вт. Якщо падіння мале, беремо весь відрізок розряду."""
        last = stretch[-1]
        for first in reversed(stretch[:-1]):
            span = last.at - first.at
            if first.capacity - last.capacity >= RATE_DROP_WH and span >= MIN_SPAN:
                break
        span = (last.at - first.at).total_seconds() / 3600
        return round((first.capacity - last.capacity) / span) if span else 0


def from_settings() -> Source | None:
    """Джерело, якщо в .env задано MARSTEK_HOST."""
    from app.config import settings

    return Source(Client(settings.marstek_host, settings.marstek_port)) if settings.marstek_host else None
