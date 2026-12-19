"""Замовлення страв партнеру і «приготували» зі списанням продуктів зі складу."""

import logging

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import or_, select

from app import repo, timeutil
from app.config import settings
from app.db import Item, Order, Session, User
from app.matching import same_product

STATUS_LABELS = {
    "new": "🕐 Чекає відповіді",
    "accepted": "👨‍🍳 Готується",
    "declined": "❌ Не вийде",
    "cooked": "🍽 Готово",
    "cancelled": "↩️ Скасовано",
}
ACTIVE = ("new", "accepted")


class OrderCb(CallbackData, prefix="ord"):
    action: str  # accept / decline / cooked / cancel / missing
    order_id: int


class FinishCb(CallbackData, prefix="fin"):
    stock_id: int


# ---------- Хто є хто ----------

def partner_tg(user: User) -> int | None:
    """Telegram ID іншої людини з дозволених. Замовлення завжди адресується партнеру."""
    others = [tid for tid in settings.allowed_user_ids if tid != user.telegram_id]
    return others[0] if others else None


async def name_of(telegram_id: int) -> str:
    async with Session() as s:
        user = await s.scalar(select(User).where(User.telegram_id == telegram_id))
    return user.name if user else "Партнер"


# ---------- Склад після готування ----------

async def used_stock(user: User, recipe_id: int | None) -> list[tuple[Item, str]]:
    """Продукти зі складу, які пішли на страву: (запис складу, назва інгредієнта)."""
    if recipe_id is None:
        return []
    recipe = await repo.get_item(user, recipe_id)
    if recipe is None or recipe.type != "recipe":
        return []
    stock = await repo.list_stock(user)
    used, seen = [], set()
    for ing in (recipe.data or {}).get("ingredients", []):
        if ing.get("staple"):
            continue
        for item in stock:
            if item.id not in seen and same_product(ing["name"], item.title):
                used.append((item, ing["name"]))
                seen.add(item.id)
                break
    return used


def finish_keyboard(used: list[tuple[Item, str]]) -> InlineKeyboardMarkup | None:
    if not used:
        return None
    kb = InlineKeyboardBuilder()
    for item, _ in used[:10]:
        kb.button(text=f"🛒 {item.title[:28]} закінчився", callback_data=FinishCb(stock_id=item.id))
    kb.adjust(1)
    return kb.as_markup()


FINISH_PROMPT = "Що з продуктів закінчилось? Натисни — приберу зі складу й додам у покупки."


async def record_cooked(user: User, recipe: Item | None, title: str) -> Order:
    """Історія: «приготували» без замовлення записується як замовлення самому собі."""
    async with Session() as s:
        order = Order(recipe_id=recipe.id if recipe else None, title=title,
                      requester_tg=user.telegram_id, cook_tg=user.telegram_id, status="cooked")
        s.add(order)
        await s.commit()
        return order


# ---------- Замовлення ----------

async def find_recipe(user: User, dish: str) -> Item | None:
    found, _ = await repo.find_recipes(user, dish, limit=1)
    return found[0][0] if found else None


async def create(user: User, title: str, recipe: Item | None = None,
                 when: str | None = None, note: str | None = None) -> Order | None:
    cook = partner_tg(user)
    if cook is None:
        return None
    async with Session() as s:
        order = Order(
            recipe_id=recipe.id if recipe else None,
            title=(recipe.title if recipe else repo.clean_title(title))[:300],
            requester_tg=user.telegram_id,
            cook_tg=cook,
            when_text=(when or "").strip()[:100] or None,
            note=(note or "").strip()[:300] or None,
        )
        s.add(order)
        await s.commit()
    await notify_new(order, user)
    return order


async def get(order_id: int) -> Order | None:
    async with Session() as s:
        return await s.scalar(select(Order).where(Order.id == order_id))


async def set_status(user: User, order_id: int, status: str) -> Order | None:
    """Прийняти / відмовити / «готово» може лише кухар, скасувати — лише замовник."""
    async with Session() as s:
        order = await s.scalar(select(Order).where(Order.id == order_id))
        if order is None:
            return None
        is_cook = order.cook_tg == user.telegram_id
        is_requester = order.requester_tg == user.telegram_id
        allowed = {
            "accepted": is_cook and order.status == "new",
            "declined": is_cook and order.status in ACTIVE,
            "cooked": is_cook and order.status in ACTIVE,
            "cancelled": is_requester and order.status in ACTIVE,
        }
        if not allowed.get(status):
            return None
        order.status = status
        order.updated_at = timeutil.now()
        await s.commit()
    await notify_status(order)
    return order


async def list_for(user: User) -> dict:
    tg = user.telegram_id
    async with Session() as s:
        rows = list(await s.scalars(
            select(Order)
            .where(or_(Order.cook_tg == tg, Order.requester_tg == tg), Order.requester_tg != Order.cook_tg)
            .order_by(Order.created_at.desc())
            .limit(40)
        ))
    return {
        "incoming": [o for o in rows if o.cook_tg == tg and o.status in ACTIVE],
        "outgoing": [o for o in rows if o.requester_tg == tg and o.status in ACTIVE],
        "history": [o for o in rows if o.status not in ACTIVE][:15],
    }


async def missing_for(order: Order, cook: User) -> list[str]:
    if order.recipe_id is None:
        return []
    recipe = await repo.get_item(cook, order.recipe_id)
    if recipe is None:
        return []
    return [m["name"] for m in repo.recipe_status(recipe, await repo.stock_titles(cook))["missing"]]


# ---------- Повідомлення в Telegram ----------

def order_text(order: Order, requester_name: str, missing: list[str] | None = None) -> str:
    lines = [f"🍽 {requester_name} замовляє: {order.title}"]
    if order.when_text:
        lines[0] += f" · {order.when_text}"
    if order.note:
        lines.append(f"💬 {order.note}")
    if missing:
        lines.append(f"Бракує: {', '.join(missing[:8])}")
    lines.append(STATUS_LABELS[order.status])
    return "\n".join(lines)


def cook_keyboard(order: Order, has_missing: bool) -> InlineKeyboardMarkup | None:
    kb = InlineKeyboardBuilder()
    if order.status == "new":
        kb.button(text="✅ Приготую", callback_data=OrderCb(action="accept", order_id=order.id))
        kb.button(text="❌ Не вийде", callback_data=OrderCb(action="decline", order_id=order.id))
    elif order.status == "accepted":
        kb.button(text="👨‍🍳 Готово", callback_data=OrderCb(action="cooked", order_id=order.id))
        kb.button(text="❌ Не вийде", callback_data=OrderCb(action="decline", order_id=order.id))
    else:
        return None
    if has_missing:
        kb.button(text="🛒 Відсутнє в покупки", callback_data=OrderCb(action="missing", order_id=order.id))
    kb.adjust(2)
    return kb.as_markup()


async def _send(telegram_id: int, text: str, markup=None) -> None:
    from app.bot import bot  # тут, а не вгорі: bot.py сам імпортує цей модуль
    try:
        await bot.send_message(telegram_id, text, reply_markup=markup)
    except Exception:
        # Наприклад, партнер ще жодного разу не натиснув /start у боті
        logging.exception("Не вдалося надіслати сповіщення %s", telegram_id)


async def notify_new(order: Order, requester: User) -> None:
    async with Session() as s:
        cook = await s.scalar(select(User).where(User.telegram_id == order.cook_tg))
    missing = await missing_for(order, cook) if cook else []
    await _send(order.cook_tg, order_text(order, requester.name, missing), cook_keyboard(order, bool(missing)))


async def notify_status(order: Order) -> None:
    cook_name = await name_of(order.cook_tg)
    requester_name = await name_of(order.requester_tg)
    messages = {
        "accepted": (order.requester_tg, f"👨‍🍳 {cook_name} готує: {order.title}"),
        "declined": (order.requester_tg, f"😔 {cook_name} не зможе приготувати: {order.title}"),
        "cooked": (order.requester_tg, f"🍽 Смачного! {order.title} готово"),
        "cancelled": (order.cook_tg, f"↩️ Замовлення скасовано: {order.title} (від {requester_name})"),
    }
    if order.status in messages:
        target, text = messages[order.status]
        await _send(target, text)
