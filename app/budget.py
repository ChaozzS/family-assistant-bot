"""Ліміт витрат на ШІ.

Місячний бюджет (за замовчуванням $5) ділиться на дні плаваюче: денний ліміт =
залишок бюджету на місяць / кількість днів, що лишились (включно з сьогоднішнім).
Невитрачене переходить на наступні дні, перевитрата їх зменшує, а за місяць
більше бюджету не витратиться.
"""

import calendar
from datetime import timedelta

from sqlalchemy import func, select

from app import timeutil
from app.config import settings
from app.db import AIUsage, Session


class BudgetExceeded(Exception):
    """Ліміт вичерпано: запит до ШІ не робимо."""


def cost_micro(usage) -> int:
    """Вартість запиту в мільйонних частках долара ($ за мільйон токенів = μ$ за токен)."""
    inp = getattr(usage, "input_tokens", 0) or 0
    out = getattr(usage, "output_tokens", 0) or 0
    cache_write = getattr(usage, "cache_creation_input_tokens", 0) or 0
    cache_read = getattr(usage, "cache_read_input_tokens", 0) or 0
    price_in, price_out = settings.ai_price_input, settings.ai_price_output
    return round(inp * price_in + out * price_out + cache_write * price_in * 1.25 + cache_read * price_in * 0.1)


async def _spent(start, end) -> int:
    async with Session() as s:
        total = await s.scalar(
            select(func.coalesce(func.sum(AIUsage.cost_micro), 0))
            .where(AIUsage.day >= start, AIUsage.day < end)
        )
        return int(total or 0)


async def status() -> dict:
    """Скільки витрачено сьогодні й за місяць і який сьогоднішній ліміт (у μ$)."""
    today = timeutil.today()
    first = today.replace(day=1)
    days_in_month = calendar.monthrange(today.year, today.month)[1]
    days_left = days_in_month - today.day + 1

    month_budget = round(settings.ai_monthly_budget_usd * 1_000_000)
    spent_before_today = await _spent(first, today)
    spent_today = await _spent(today, today + timedelta(days=1))
    daily_limit = max(0, (month_budget - spent_before_today) // days_left)
    return {
        "spent_today": spent_today,
        "daily_limit": daily_limit,
        "spent_month": spent_before_today + spent_today,
        "month_budget": month_budget,
    }


async def check() -> dict:
    """Перед запитом до ШІ: кидає BudgetExceeded, якщо денний або місячний ліміт вичерпано."""
    st = await status()
    if st["spent_month"] >= st["month_budget"]:
        raise BudgetExceeded(
            f"Місячний бюджет на ШІ ({usd(st['month_budget'])}) вичерпано. "
            "Кнопки, списки й Mini App працюють і без ШІ; запити повернуться з 1 числа.")
    if st["spent_today"] >= st["daily_limit"]:
        raise BudgetExceeded(
            f"Ліміт ШІ на сьогодні ({usd(st['daily_limit'])}) вичерпано. "
            "Кнопки, списки й Mini App працюють і без ШІ; запити повернуться завтра.")
    return st


async def record(usage, kind: str, user_id: int | None = None) -> None:
    async with Session() as s:
        s.add(AIUsage(
            user_id=user_id,
            day=timeutil.today(),
            kind=kind,
            input_tokens=getattr(usage, "input_tokens", 0) or 0,
            output_tokens=getattr(usage, "output_tokens", 0) or 0,
            cost_micro=cost_micro(usage),
        ))
        await s.commit()


def usd(micro: int) -> str:
    return f"${micro / 1_000_000:.3f}".rstrip("0").rstrip(".") if micro else "$0"


def status_text(st: dict) -> str:
    return (f"🤖 ШІ сьогодні: {usd(st['spent_today'])} з {usd(st['daily_limit'])}\n"
            f"За місяць: {usd(st['spent_month'])} з {usd(st['month_budget'])}")
