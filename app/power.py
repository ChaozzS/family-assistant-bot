"""Світло і зарядна станція, від якої живиться сервер. Не залежить від моделі станції.

Показники дає джерело (`source`): об'єкт з назвою і методом `fetch()`, що повертає `Status`. Без джерела
стеження вимкнене, а /power каже, що станцію не налаштовано. Попереднє джерело, EcoFlow, лежить у тезі
git `archive/ecoflow`.

«Світло зникло» пишемо, лише коли ознака відключення (світла нема і батарея віддає енергію) тримається
5 хвилин поспіль, а заряд за цей час не зріс. «Світло з'явилось» — після двох опитувань поспіль з ознакою
світла (або заряд пішов угору). Відключення пишемо в таблицю power_outages: так їх видно й після
перезапуску бота.

Без світла: попередження на 30 % і 15 %, на критичному заряді — повідомлення і штатне вимкнення
сервера (лише якщо POWER_SHUTDOWN_ENABLED=true). Коли станція не відповідає, заряд оцінюємо за
останнім прогнозом, щоб однаково встигнути вимкнутися.
"""

import asyncio
import logging
import shlex
from pathlib import Path
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Protocol

from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from sqlalchemy import select

from app import ecoflow, health, light_sensor, timeutil
from app.config import settings
from app.db import PowerOutage, Session

CONFIRM_READINGS = 2         # стільки опитувань поспіль зі світлом, щоб сказати «з'явилось»
OUTAGE_CONFIRM = timedelta(minutes=5)  # стільки має триматися ознака відключення
SENSOR_CONFIRM = timedelta(minutes=1)  # те саме з датчиком світла: він мовчить лише без світла
STATION_STALE = 3            # показ станції старший за стільки її опитувань — заряд уже невідомий
CRITICAL_ABOVE_STATION = 2   # критичний поріг щонайменше на 2 % вище за той, де станція вимикає вихід
MAX_PENDING = 20             # неотримані через збій інтернету сповіщення, які ще пробуємо дослати


@dataclass
class Status:
    soc: int                    # заряд, %
    input_watts: int            # заряд батареї з мережі; мережу, що йде на розетку напряму, станція не міряє
    output_watts: int           # споживання
    grid_on: bool               # ознака світла
    discharging: bool           # батарея віддає енергію
    at: datetime
    remain_minutes: int | None = None  # скільки протягне від батареї, None — невідомо
    min_dsg_soc: int | None = None     # на якому заряді станція сама вимкне вихід
    soc_known: bool = True             # False — станція давно мовчить: світло знаємо від датчика, заряд — ні

    @property
    def known_soc(self) -> int | None:
        return self.soc if self.soc_known else None

    @property
    def grid_off(self) -> bool:
        """Ознака відключення: світла нема і батарея віддає енергію. Без розряду це лише мигання."""
        return not self.grid_on and self.discharging


class Source(Protocol):
    name: str                   # як показувати станцію людям: «Marstek»

    async def fetch(self) -> Status: ...


class Sensor(Protocol):
    name: str

    async def alive(self) -> bool: ...  # True — світло є


source: Source | None = None
sensor: Sensor | None = None  # датчик світла; з ним ознаку світла дає він, а станція — лише заряд


def enabled() -> bool:
    return source is not None


# ---------- Тексти ----------

def duration(minutes: float) -> str:
    minutes = max(0, round(minutes))
    hours, minutes = divmod(minutes, 60)
    return f"{hours} год {minutes} хв" if hours else f"{minutes} хв"


def remain_text(status: Status) -> str:
    return f"вистачить приблизно на {duration(status.remain_minutes)}" if status.remain_minutes else "прогнозу нема"


def critical_level(status: Status | None) -> int:
    level = settings.power_critical_soc
    if status and status.min_dsg_soc is not None:
        level = max(level, status.min_dsg_soc + CRITICAL_ABOVE_STATION)
    return level


def warn_levels() -> list[int]:
    levels = set()
    for part in settings.power_warn_levels.split(","):
        try:
            levels.add(int(part))
        except ValueError:
            if part.strip():
                logging.warning("POWER_WARN_LEVELS: «%s» — не число, пропускаю", part.strip())
    return sorted(levels, reverse=True)


# ---------- Вимкнення сервера ----------

async def power_off() -> str | None:
    """Штатне вимкнення сервера. None — команду прийнято, інакше текст помилки."""
    try:
        proc = await asyncio.create_subprocess_exec(*shlex.split(settings.power_shutdown_command),
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        _, stderr = await asyncio.wait_for(proc.communicate(), 30)
    except Exception as e:
        return f"{type(e).__name__}: {e}"
    if proc.returncode:
        return stderr.decode(errors="replace").strip() or f"код {proc.returncode}"
    return None


# ---------- Стеження ----------

def recipients() -> list[int]:
    """Кому писати про світло: адмінам з NOTIFY_CHAT_IDS і всім з ALLOWED_USER_IDS (Олі теж).
    Порожній NOTIFY_CHAT_IDS вимикає сповіщення взагалі: так тестовий бот на ПК нікому не пише."""
    admins = health.chat_ids()
    return list(dict.fromkeys(admins + list(settings.allowed_user_ids))) if admins else []


class Monitor:
    """Що робити з черговим показом станції. Стан між перезапусками бота — у power_outages."""

    def __init__(self, shutdown=power_off):
        self.shutdown = shutdown
        self.outage_confirm = OUTAGE_CONFIRM
        self.grid: bool | None = None   # підтверджений стан; None — ще не знаємо
        self.off_since: datetime | None = None  # з якого опитування тримається ознака відключення
        self.off_soc: int | None = None         # заряд на ту мить (None — невідомий)
        self.on_count = 0                       # опитувань поспіль з ознакою світла під час відключення
        self.on_since: datetime | None = None
        self.low_soc: int | None = None         # найменший відомий заряд за відключення
        self.last: Status | None = None         # останній показ зі свіжим зарядом станції
        self.pending: list[tuple[int, str]] = []
        self.shutting_down = False

    # --- сповіщення ---

    async def announce(self, text: str, admin_note: str = "", admin_only: bool = False) -> None:
        """Про світло й заряд — усім з ALLOWED_USER_IDS; технічне (admin_note, admin_only) — лише адміну."""
        admins = health.chat_ids()
        for chat_id in admins if admin_only else recipients():
            message = f"{text}{admin_note}" if chat_id in admins else text
            if not await self._send(chat_id, message):
                self.pending = (self.pending + [(chat_id, message)])[-MAX_PENDING:]

    async def flush(self) -> None:
        """Досилає те, що не пішло через збій інтернету (часто саме тоді, коли зникло світло)."""
        pending, self.pending = self.pending, []
        for i, (chat_id, text) in enumerate(pending):
            if not await self._send(chat_id, text):
                self.pending = pending[i:] + self.pending
                return

    @staticmethod
    async def _send(chat_id: int, text: str) -> bool:
        from app.bot import bot  # тут, а не вгорі: уникаємо циклічного імпорту

        try:
            await asyncio.wait_for(bot.send_message(chat_id, text), health.SEND_TIMEOUT_SECONDS)
            return True
        except (TelegramForbiddenError, TelegramBadRequest) as e:
            # Людина не писала боту або заблокувала його: повтор не допоможе, а черга застрягла б на ній
            logging.warning("Світло: %s не отримає сповіщень: %s", chat_id, type(e).__name__)
            return True
        except Exception as e:
            logging.warning("Світло: не вдалося надіслати сповіщення в %s: %s", chat_id, type(e).__name__)
            return False

    # --- база ---

    @staticmethod
    async def open_outage() -> PowerOutage | None:
        async with Session() as s:
            return await s.scalar(select(PowerOutage).where(PowerOutage.ended_at.is_(None))
                                  .order_by(PowerOutage.id.desc()).limit(1))

    @staticmethod
    async def _save(outage: PowerOutage) -> None:
        async with Session() as s:
            await s.merge(outage)
            await s.commit()

    # --- головне ---

    async def handle(self, status: Status | None, now: datetime | None = None) -> None:
        """Черговий показ станції; None — станція не відповіла."""
        now = now or timeutil.now()
        if status is None:
            await self._check_estimate(now)
            return
        if status.soc_known:
            self.last = status
        if self.grid is None:
            await self._first_reading(status)
        elif self.grid:
            await self._watch_outage(status)
        else:
            await self._watch_return(status)
        if self.grid is False:
            if status.soc_known:
                await self._check_levels(status.soc, status)
            else:
                await self._check_estimate(now)  # світло знаємо від датчика, а заряд — лише за прогнозом

    async def _first_reading(self, status: Status) -> None:
        """Перше опитування після старту бота: звіряємось із тим, що записано в базі."""
        outage = await self.open_outage()
        if outage and status.grid_on:
            self.grid = True
            await self._power_back(status, status.at, outage, while_away=True)
        elif outage:
            self.grid, self.low_soc = False, status.known_soc
        else:
            self.grid = True
            await self._watch_outage(status)

    async def _watch_outage(self, status: Status) -> None:
        """Світло є: чи тримається ознака відключення 5 хвилин поспіль і заряд не росте."""
        soc = status.known_soc
        rising = bool(self.off_since and soc is not None and self.off_soc is not None and soc > self.off_soc)
        if not status.grid_off or rising:
            self.off_since = None  # мигання або заряд пішов угору — світло є
            return
        if self.off_since is None:
            self.off_since, self.off_soc = status.at, soc
        if status.at - self.off_since >= self.outage_confirm:
            since, self.off_since = self.off_since, None
            self.grid, self.low_soc, self.on_count = False, soc, 0
            await self._power_lost(status, since)

    async def _watch_return(self, status: Status) -> None:
        """Світла нема: два опитування поспіль з ознакою світла або із зарядом вище за найменший."""
        soc = status.known_soc
        rising = soc is not None and self.low_soc is not None and soc > self.low_soc
        if not (status.grid_on or rising):
            self.on_count = 0
            if soc is not None:
                self.low_soc = soc if self.low_soc is None else min(self.low_soc, soc)
            return
        if self.on_count == 0:
            self.on_since = status.at
        self.on_count += 1
        if self.on_count >= CONFIRM_READINGS:
            self.grid, self.on_count = True, 0
            await self._power_back(status, self.on_since)

    async def _power_lost(self, status: Status, since: datetime) -> None:
        outage = PowerOutage(started_at=since, soc_start=status.known_soc, warned=[])
        await self._save(outage)
        charge = (f"🔋 Заряд {status.soc}%, {remain_text(status)}" if status.soc_known
                  else "🔋 Заряд невідомий: станція не відповідає")
        await self.announce(f"⚡ Світло зникло о {since:%H:%M}\n{charge}")

    async def _power_back(self, status: Status, since: datetime, outage: PowerOutage | None = None,
                          while_away: bool = False) -> None:
        self.shutting_down = False
        outage = outage or await self.open_outage()
        charge = f"\n🔋 Заряд {status.soc}%" if status.soc_known else ""
        if not outage:
            await self.announce(f"💡 Світло з'явилось{charge}")
            return
        outage.ended_at, outage.soc_end = since, status.known_soc
        await self._save(outage)
        minutes = (since - outage.started_at).total_seconds() / 60
        note = " (бот у цей час не працював, кінець приблизний)" if while_away else ""
        await self.announce(f"💡 Світло з'явилось, не було {duration(minutes)}{note}{charge}")

    async def _check_levels(self, soc: float, status: Status | None, estimated: bool = False) -> None:
        outage = await self.open_outage()
        if not outage:
            return
        warned = list(outage.warned or [])
        critical = critical_level(status or self.last)
        if soc <= critical:
            if "critical" not in warned and not self.shutting_down:
                outage.warned = warned + ["critical"]
                await self._save(outage)
                await self._critical(soc, estimated)
            return
        crossed = [level for level in warn_levels() if soc <= level and level not in warned]
        if not crossed:
            return
        outage.warned = warned + crossed
        await self._save(outage)
        tail = f", {remain_text(status)}" if status else " (за оцінкою: зв'язку зі станцією нема)"
        await self.announce(f"🪫 Заряд станції {soc:.0f}%{tail}")

    async def _critical(self, soc: float, estimated: bool) -> None:
        what = f"за оцінкою ~{soc:.0f}% (зв'язку зі станцією нема)" if estimated else f"{soc:.0f}%"
        if not settings.power_shutdown_enabled:
            await self.announce(f"🟥 Критичний заряд станції: {what}",
                                ". Автовимкнення сервера вимкнене (POWER_SHUTDOWN_ENABLED=false)")
            return
        self.shutting_down = True
        await self.announce(f"🟥 Критичний заряд станції: {what}", ". Вимикаю сервер")
        logging.warning("Світло: критичний заряд %s, вимикаю сервер", what)
        error = await self.shutdown()
        if error:
            self.shutting_down = False
            logging.error("Світло: не вдалося вимкнути сервер: %s", error)
            await self.announce(f"❗️ Не вдалося вимкнути сервер: {error[:300]}", admin_only=True)

    async def _check_estimate(self, now: datetime) -> None:
        """Без зв'язку зі станцією під час відключення: заряд за останнім прогнозом."""
        last = self.last
        if self.grid is not False or not last or not last.remain_minutes:
            return
        floor = last.min_dsg_soc or 0
        elapsed = (now - last.at).total_seconds() / 60
        estimate = last.soc - (last.soc - floor) * min(1.0, elapsed / last.remain_minutes)
        await self._check_levels(estimate, None, estimated=True)


monitor = Monitor()


async def power_loop() -> None:
    if not enabled():
        logging.info("Станцію не налаштовано: стеження за світлом вимкнене")
        return
    if sensor:
        monitor.outage_confirm = SENSOR_CONFIRM
        logging.info("Світло визначаємо за датчиком %s, заряд — за %s", sensor.name, source.name)
    station: Status | None = None
    station_due = timeutil.now()
    while True:
        status = None
        if timeutil.now() >= station_due:
            station_due = timeutil.now() + timedelta(seconds=settings.power_poll_seconds)
            status = await fetch_station()
            station = status or station
        if sensor:
            status = await sensor_reading(monitor, station)
        try:
            await monitor.handle(status)
            await monitor.flush()
        except Exception:
            logging.exception("Помилка стеження за світлом")
        await asyncio.sleep(settings.light_sensor_seconds if sensor else settings.power_poll_seconds)


async def fetch_station() -> Status | None:
    try:
        return await source.fetch()
    except Exception as e:
        logging.warning("%s недоступна: %s", source.name, type(e).__name__)
        return None


async def with_sensor(station: Status | None, now: datetime | None = None) -> Status:
    """Останній показ станції з ознакою світла від датчика. Світло датчик визначає завжди, навіть коли
    станція давно мовчить: тоді заряд позначаємо невідомим, і Monitor оцінює його за прогнозом."""
    now = now or timeutil.now()
    alive = await sensor.alive()
    if not station:
        return Status(soc=0, input_watts=0, output_watts=0, grid_on=alive, discharging=not alive, at=now,
                      soc_known=False)
    fresh = now - station.at <= timedelta(seconds=STATION_STALE * settings.power_poll_seconds)
    return replace(station, grid_on=alive, discharging=not alive, at=now, soc_known=fresh)


_network_down = False  # щоб писати в журнал лише початок і кінець збою мережі


async def sensor_reading(m: Monitor, station: Status | None, now: datetime | None = None) -> Status | None:
    """Показ для Monitor з датчиком. Датчик мовчить, а сервер не досягає й роутера — це збій мережі сервера:
    стан невідомий (None), і відлік мовчання починається заново, щоб збій не склався у «світло зникло»."""
    global _network_down
    status = await with_sensor(station, now)
    if status.grid_on or await light_sensor.network_up():
        if _network_down:
            logging.info("Світло: мережа сервера знову працює")
            _network_down = False
        return status
    if not _network_down:
        logging.warning("Світло: датчик мовчить, але й роутер недосяжний — збій мережі сервера, не відключення")
        _network_down = True
    m.off_since = None
    return None


# ---------- /power і Mini App ----------

async def _none() -> None:
    return None


def current_status() -> tuple[Status | None, bool]:
    """Останній показ стеження і чи він застарілий. Станцію тут не питаємо ніколи: Mini App оновлюється
    щохвилини, а зайві запити до Маріка небезпечні (див. app/marstek.py). Свіжі дані дає лише power_loop."""
    last = monitor.last
    stale = not last or (timeutil.now() - last.at).total_seconds() >= 2 * settings.power_poll_seconds
    return last, stale


async def snapshot(status: Status | None = None, stale: bool = False) -> dict:
    """Усе про світло для /power і Mini App. Без status — останній показ стеження або новий запит;
    /power передає свій показ сам (stale — станція щойно не відповіла, показ старий)."""
    if not enabled():
        return {"enabled": False}
    if status is None and not stale:
        status, stale = current_status()
    if not status:
        # Станція не відповідала жодного разу, але світло може бути відоме від датчика
        return {"enabled": True, "available": False, "station": source.name, "grid": monitor.grid}
    grid = monitor.grid if monitor.grid is not None else status.grid_on
    outage = await Monitor.open_outage()
    now = timeutil.now()
    return {
        "enabled": True, "available": True, "stale": stale, "at": status.at.isoformat(),
        "station": source.name, "grid": grid,
        "outage_since": outage.started_at.isoformat() if outage and not grid else None,
        "outage_minutes": round((now - outage.started_at).total_seconds() / 60) if outage and not grid else None,
        "soc": status.soc, "input_watts": status.input_watts, "output_watts": status.output_watts,
        "remain_minutes": status.remain_minutes, "critical_soc": critical_level(status),
        "shutdown_enabled": settings.power_shutdown_enabled,
    }


WIDGET_OUTAGES = 5  # скільки останніх відключень віддавати віджету


async def widget() -> dict:
    """Дані для віджета на телефоні. Як і Mini App, бере лише те, що вже знає стеження: Маріка тут не питаємо
    ніколи. light: True / False / None (невідомо). Час — київський, без поясу, як усюди в боті.
    Перші поля (light … ecoflow_at) — основа; решта додана для великих розмірів віджета, старі версії
    застосунку їх просто не читають."""
    light = since = on_since = None
    marstek = None
    if enabled():
        status, _ = current_status()
        light = monitor.grid if monitor.grid is not None else (status.grid_on if status else None)
        if status:
            marstek = {"soc": status.soc, "at": status.at.isoformat(),
                       "watts": status.output_watts if status.discharging else None,
                       "remain_minutes": status.remain_minutes if status.discharging else None}
    recent = await history(days=7, limit=WIDGET_OUTAGES)
    last = recent["outages"][0] if recent["outages"] else None
    if light is False:
        outage = await Monitor.open_outage()
        since = outage.started_at.isoformat() if outage else None
    elif light and last and last["ended_at"]:
        on_since = last["ended_at"]
    eco = await ecoflow.status()
    if eco:
        eco["at"] = eco["at"].isoformat()
    return {
        "at": timeutil.now().isoformat(),
        "light": light, "light_off_since": since,
        "marstek": marstek["soc"] if marstek else None, "marstek_at": marstek["at"] if marstek else None,
        "ecoflow": eco["soc"] if eco else None, "ecoflow_at": eco["at"] if eco else None,
        "light_on_since": on_since,
        "marstek_info": marstek, "ecoflow_info": eco,
        "week": recent["week"],
        "outages": [{"start": o["started_at"], "end": o["ended_at"], "minutes": o["minutes"]}
                    for o in recent["outages"]],
    }


async def history(days: int = 30, limit: int = 20) -> dict:
    """Відключення за останні дні: список і підсумки за 7 і 30 днів."""
    now = timeutil.now()
    async with Session() as s:
        rows = list(await s.scalars(select(PowerOutage)
                                    .where(PowerOutage.started_at >= now - timedelta(days=days))
                                    .order_by(PowerOutage.started_at.desc())))

    def minutes(o: PowerOutage) -> float:
        return ((o.ended_at or now) - o.started_at).total_seconds() / 60

    def total(since_days: int) -> dict:
        chosen = [o for o in rows if o.started_at >= now - timedelta(days=since_days)]
        return {"count": len(chosen), "minutes": round(sum(minutes(o) for o in chosen))}

    return {
        "week": total(7), "month": total(days),
        "outages": [{"started_at": o.started_at.isoformat(),
                     "ended_at": o.ended_at.isoformat() if o.ended_at else None,
                     "minutes": round(minutes(o)), "soc_start": o.soc_start, "soc_end": o.soc_end}
                    for o in rows[:limit]],
    }


async def power_text(admin: bool = False) -> str:
    """/power: станцію і датчик питаємо просто зараз, а не беремо останній показ стеження.
    Адміністратору — ще й що відповів кожен пристрій."""
    if not enabled():
        return "Станцію не налаштовано: стеження за світлом вимкнене"
    # Станцію й датчик питаємо одночасно: Марік без відповіді тримає запит до ~20 с
    station, alive = await asyncio.gather(fetch_station(), sensor.alive() if sensor else _none())
    info = await snapshot(station) if station else await snapshot(monitor.last, stale=True)
    text = await _power_summary(info)
    if not admin:
        return text
    lines = ["", "🔎 Перевірено щойно:",
             f"• {source.name}: " + (f"відповів, заряд {station.soc}%" if station else "не відповідає")]
    if sensor:
        lines.append(f"• Датчик {sensor.name}: " + ("відповідає — світло є" if alive else "мовчить — світла нема"))
    return text + "\n" + "\n".join(lines)


async def _power_summary(info: dict) -> str:
    if not info["enabled"]:
        return "Станцію не налаштовано: стеження за світлом вимкнене"
    if not info["available"]:
        unreachable = f"Не вдалося зв'язатися зі станцією {info['station']}"
        if info.get("grid") is None:
            return unreachable + ". Спробуй за хвилину"
        light = "💡 Світло є" if info["grid"] else "⚡ Світла немає"
        return f"{light} (за датчиком)\n{unreachable}: заряд невідомий"
    if info["grid"]:
        lines = ["💡 Світло є"]
    elif info["outage_since"]:
        since = datetime.fromisoformat(info["outage_since"])
        lines = [f"⚡ Світла немає з {since:%H:%M} ({duration(info['outage_minutes'])})"]
    else:
        lines = ["⚡ Світла немає"]
    lines.append(f"🔋 Заряд: {info['soc']}%")
    if info["input_watts"]:
        lines.append(f"🔌 Заряджається з мережі: {info['input_watts']} Вт")
    if info["output_watts"]:
        lines.append(f"📤 Споживання: {info['output_watts']} Вт")
    if info["remain_minutes"]:
        label = "Без світла вистачить на" if info["grid"] else "Залишок часу"
        lines.append(f"⏳ {label}: {duration(info['remain_minutes'])}")
    if info["stale"]:
        lines.append(f"\nСтанція зараз не відповідає, дані на {datetime.fromisoformat(info['at']):%H:%M}")
    return "\n".join(lines)


# ---------- Тижневий звіт ----------

REPORT_WEEKDAY, REPORT_HOUR = 0, 9          # понеділок, 9:00 за Києвом
REPORT_MARKER = Path("weekly_report.marker")  # тиждень останнього звіту, у робочій папці бота
WEEKDAYS = ["пн", "вт", "ср", "чт", "пт", "сб", "нд"]


async def outages_text(now: datetime | None = None, days: int = 7) -> str:
    """Підсумок відключень за останні дні: скільки, як довго, найдовше, найнижчий заряд."""
    now = now or timeutil.now()
    since = now - timedelta(days=days)
    async with Session() as s:
        rows = list(await s.scalars(select(PowerOutage)
                                    .where(PowerOutage.started_at < now)
                                    .where((PowerOutage.ended_at.is_(None)) | (PowerOutage.ended_at > since))
                                    .order_by(PowerOutage.started_at)))
    head = f"📊 Світло за {since:%d.%m}–{now - timedelta(minutes=1):%d.%m}"
    if not rows:
        return f"{head}\nВідключень не було"

    def clipped(o: PowerOutage) -> float:
        return (min(o.ended_at or now, now) - max(o.started_at, since)).total_seconds() / 60

    total = sum(clipped(o) for o in rows)
    longest = max(rows, key=lambda o: ((o.ended_at or now) - o.started_at))
    long_minutes = ((longest.ended_at or now) - longest.started_at).total_seconds() / 60
    end = f"{longest.ended_at:%H:%M}" if longest.ended_at else "досі"
    lines = [head,
             f"⚡ Відключень: {len(rows)}, без світла {duration(total)} ({total / (days * 1440):.0%} часу)",
             f"⏱ Найдовше: {duration(long_minutes)} ({WEEKDAYS[longest.started_at.weekday()]} "
             f"{longest.started_at:%d.%m %H:%M}–{end})"]
    if longest.soc_start is not None and longest.soc_end is not None:
        lines[-1] += f", заряд {longest.soc_start} → {longest.soc_end}%"
    ends = [o.soc_end for o in rows if o.soc_end is not None]
    if ends:
        lines.append(f"🔋 Найнижчий заряд після відключення: {min(ends)}%")
    if any(o.ended_at is None for o in rows):
        lines.append("Світла немає й зараз")
    return "\n".join(lines)


def report_due(now: datetime, sent_week: str) -> str | None:
    """Тиждень («2026-W49»), за який пора надіслати звіт, або None."""
    year, week, weekday = now.isocalendar()
    key = f"{year}-W{week:02d}"
    if key == sent_week or (weekday - 1, now.hour) < (REPORT_WEEKDAY, REPORT_HOUR):
        return None
    return key


async def weekly_report_loop(marker: Path = REPORT_MARKER) -> None:
    """Щопонеділка о 9:00 — звіт за тиждень у NOTIFY_CHAT_IDS. Пропущений (сервер лежав) — щойно бот підніметься."""
    if not enabled():
        return
    while True:
        try:
            sent = marker.read_text().strip() if marker.exists() else ""
            key = report_due(timeutil.now(), sent)
            if key:
                await monitor.announce(await outages_text())
                marker.write_text(key)
        except Exception:
            logging.exception("Помилка тижневого звіту про світло")
        await asyncio.sleep(10 * 60)
