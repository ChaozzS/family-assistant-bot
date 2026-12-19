"""Єдиний час для всього бота: Київ, незалежно від часового поясу комп'ютера чи сервера."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

KYIV = ZoneInfo("Europe/Kyiv")
UTC = ZoneInfo("UTC")


def now() -> datetime:
    # Зберігаємо київський час без позначки поясу: SQLite однаково її не зберігає
    return datetime.now(KYIV).replace(tzinfo=None)


def today() -> date:
    return datetime.now(KYIV).date()
