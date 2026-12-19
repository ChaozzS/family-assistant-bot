import asyncio
import base64
from html import escape as html_escape
from urllib.parse import urlencode
import binascii
import hmac
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from aiogram.utils.web_app import safe_parse_webapp_init_data
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import admin, ai, assistant, budget, bugs, deploy, events, power, money, orders, repo
from app.config import settings
from app.db import EventParticipant, Item, Order, Transaction, User
from app.taxonomy import (CATEGORIES, EXPENSE_CATEGORIES, INCOME_CATEGORIES, LIST_TYPES, PROJECTS,
                           TYPE_LABELS)

WEBAPP_DIR = Path(__file__).resolve().parent.parent / "webapp"
api = FastAPI()
# Стискаємо відповіді: список рецептів займає сотні кілобайт
api.add_middleware(GZipMiddleware, minimum_size=1000)
api.mount("/static", StaticFiles(directory=WEBAPP_DIR / "static"), name="static")

# Мітка версії: після кожного перезапуску бота Telegram завантажить свіжі css і js, а не з кешу
STATIC_VERSION = str(int(datetime.now().timestamp()))


def check_init_data(init_data: str):
    try:
        data = safe_parse_webapp_init_data(token=settings.bot_token, init_data=init_data)
    except ValueError:
        raise HTTPException(401, "Невірний підпис")

    auth_date = data.auth_date
    if auth_date.tzinfo is None:
        auth_date = auth_date.replace(tzinfo=timezone.utc)
    if datetime.now(timezone.utc) - auth_date > timedelta(hours=24):
        raise HTTPException(401, "Дані застаріли, відкрий застосунок заново")

    if data.user is None or data.user.id not in settings.allowed_user_ids:
        raise HTTPException(403, "Немає доступу")
    return data.user


async def current_user(x_init_data: str = Header(...)) -> User:
    tg_user = check_init_data(x_init_data)
    return await repo.get_or_create_user(tg_user.id, tg_user.first_name)


async def admin_user(user: User = Depends(current_user)) -> User:
    """Технічне (баги) — лише адміністратору."""
    if not settings.is_admin(user.telegram_id):
        raise HTTPException(403, "Лише для адміністратора")
    return user


class NewItem(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    quantity: str | None = Field(None, max_length=50)


class DoneUpdate(BaseModel):
    done: bool


class VisibilityUpdate(BaseModel):
    shared: bool


class AssistantRequest(BaseModel):
    text: str = Field("", max_length=2000)
    # Зображення стискається в браузері до 1280 px, тож 4 МБ з запасом
    image_base64: str | None = Field(None, max_length=6_000_000)


class DiscoverRequest(BaseModel):
    query: str = Field("", max_length=300)
    use_stock: bool = False


class IngredientIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    amount: str | None = Field(None, max_length=50)
    staple: bool = False


class RecipeIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    body: str | None = Field(None, max_length=2000)
    ingredients: list[IngredientIn] = Field(default_factory=list, max_length=60)
    steps: list[str] = Field(default_factory=list, max_length=40)
    time_minutes: int | None = None
    servings: int | None = None


class MoneyIn(BaseModel):
    kind: str = Field(pattern="^(expense|income)$")
    amount: float = Field(gt=0, le=100_000_000)
    category: str = Field(max_length=50)
    note: str | None = Field(None, max_length=300)
    date: str | None = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    shared: bool = False
    repeat: bool = False  # повторювати щомісяця в цей самий день


class BudgetIn(BaseModel):
    category: str = Field(max_length=50)
    amount: float = Field(ge=0, le=100_000_000)  # 0 — прибрати ліміт
    scope: str = Field("mine", pattern="^(mine|shared)$")


class AmountIn(BaseModel):
    amount: float = Field(gt=0, le=100_000_000)


class OrderIn(BaseModel):
    recipe_id: int | None = None
    title: str | None = Field(None, max_length=300)
    when: str | None = Field(None, max_length=100)
    note: str | None = Field(None, max_length=300)


class OrderStatusIn(BaseModel):
    status: str = Field(pattern="^(accepted|declined|cooked|cancelled)$")


class CookedIn(BaseModel):
    finished_ids: list[int] = Field(default_factory=list, max_length=60)
    to_cart: bool = True
    order_id: int | None = None


class BugIn(BaseModel):
    text: str = Field(min_length=1, max_length=3000)
    severity: str = Field("major", pattern="^(critical|major|minor)$")
    image_base64: str | None = Field(None, max_length=6_000_000)


class BugStatusIn(BaseModel):
    status: str = Field(pattern="^(open|in_progress|fixed)$")


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def item_to_dict(item: Item, names: dict[int, str]) -> dict:
    return {
        "id": item.id,
        "title": item.title,
        "quantity": item.quantity,
        "done": item.is_done,
        "author": names.get(item.owner_id, "?"),
        "created_at": iso(item.created_at),
    }


def record_to_dict(item: Item, user: User, names: dict[int, str]) -> dict:
    return {
        "id": item.id,
        "type": item.type,
        "type_label": TYPE_LABELS.get(item.type, item.type),
        "title": item.title,
        "body": item.body,
        "category": item.category,
        "project": item.project,
        "important": item.is_important,
        "shared": item.visibility == "shared",
        "mine": item.owner_id == user.id,
        "author": names.get(item.owner_id, "?"),
        "created_at": iso(item.created_at),
        "details": assistant.format_details(item),
        "link": ((item.data or {}).get("url") or (item.data or {}).get("source_link")) if item.type != "recipe" else None,
        "source": (item.data or {}).get("source") if item.type != "recipe" else None,
        "past": repo.event_is_past(item) if item.type == "event" else False,
    }


def recipe_summary(recipe: Item, user: User, names: dict[int, str], stock: list[str]) -> dict:
    """Коротка картка для списку: без кроків, щоб список вантажився швидко."""
    data = recipe.data or {}
    status = repo.recipe_status(recipe, stock)
    catalog = bool(data.get("catalog"))
    return {
        "id": recipe.id,
        "title": recipe.title,
        "category": data.get("category"),
        "tags": data.get("tags", []),
        "time_minutes": data.get("time_minutes"),
        "servings": data.get("servings"),
        "ingredient_names": [i["name"] for i in status["ingredients"]],
        "missing_count": len(status["missing"]),
        "total_count": len(status["ingredients"]),
        "catalog": catalog,
        "source": data.get("source"),
        "mine": recipe.owner_id == user.id,
        "author": names.get(recipe.owner_id, "?"),
        "created_at": None if catalog else iso(recipe.created_at),
    }


def recipe_to_dict(recipe: Item, user: User, names: dict[int, str], stock: list[str]) -> dict:
    """Повний рецепт: інгредієнти з позначками «є / бракує» і кроки."""
    data = recipe.data or {}
    status = repo.recipe_status(recipe, stock)
    return {
        **recipe_summary(recipe, user, names, stock),
        "body": recipe.body,
        "ingredients": status["ingredients"],
        "steps": data.get("steps", []),
        "uses_recipes": data.get("uses_recipes", []),
        "source_full": data.get("source_full"),
    }


@api.get("/")
async def index():
    html = (WEBAPP_DIR / "index.html").read_text(encoding="utf-8").replace("{{v}}", STATIC_VERSION)
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})


@api.get("/api/me")
async def me(user: User = Depends(current_user)):
    return {"id": user.telegram_id, "first_name": user.name}


@api.get("/api/meta")
async def get_meta(user: User = Depends(current_user)):
    return {
        "types": {k: v for k, v in TYPE_LABELS.items() if k not in LIST_TYPES},
        "categories": CATEGORIES,
        "projects": list(PROJECTS),
        "show_bugs_tab": settings.show_bugs_tab and settings.is_admin(user.telegram_id),
        "is_admin": settings.is_admin(user.telegram_id),
    }


# ---------- ⚙️ Керування ботом (лише адмін) ----------

class DeployIn(BaseModel):
    sha: str = Field(min_length=7, max_length=40, pattern="^[0-9a-f]+$")


def _require_server():
    if not deploy.enabled():
        raise HTTPException(400, "Керування ботом працює лише на сервері")


def _restart_soon():
    # Спершу відповідь застосунку, потім штатна зупинка: systemd запустить бота знову
    asyncio.get_running_loop().call_later(1.0, deploy.restart)


@api.get("/api/admin/status")
async def admin_status(user: User = Depends(admin_user)):
    return await admin.status()


@api.get("/api/admin/errors")
async def admin_errors(user: User = Depends(admin_user)):
    return {"lines": await admin.recent_errors()}


@api.post("/api/admin/check")
async def admin_check(user: User = Depends(admin_user)):
    _require_server()
    try:
        found = await deploy.check()
    except deploy.DeployError as e:
        raise HTTPException(502, f"Не вдалося перевірити GitHub: {e}")
    return {"sha": found.sha, "commits": found.commits}


@api.post("/api/admin/update")
async def admin_update(body: DeployIn, user: User = Depends(admin_user)):
    _require_server()

    async def progress(text: str):
        pass

    try:
        text, restart = await deploy.update(body.sha, progress)
    except deploy.DeployError as e:
        raise HTTPException(409, f"Не оновив: {e}")
    if restart:
        _restart_soon()
    return {"text": text, "restarting": restart}


@api.post("/api/admin/rollback")
async def admin_rollback(user: User = Depends(admin_user)):
    _require_server()
    target = deploy.read("prev")
    if not target:
        raise HTTPException(409, "Попередньої версії не знаю: відкат можливий лише після оновлення")
    try:
        text = await deploy.rollback(target)
    except deploy.DeployError as e:
        raise HTTPException(409, f"Не відкотив: {e}")
    _restart_soon()
    return {"text": text, "restarting": True}


@api.post("/api/admin/restart")
async def admin_restart(user: User = Depends(admin_user)):
    _require_server()
    _restart_soon()
    return {"text": "🔄 Перезапускаюсь…", "restarting": True}


# ---------- Покупки ----------

@api.get("/api/cart")
async def get_cart(user: User = Depends(current_user)):
    names = await repo.user_names()
    return [item_to_dict(i, names) for i in await repo.list_cart(user)]


@api.post("/api/cart")
async def post_cart(body: NewItem, user: User = Depends(current_user)):
    item, status = await repo.add_purchase(user, body.title, body.quantity)
    return {"item": item_to_dict(item, await repo.user_names()), "status": status}


@api.patch("/api/cart/{item_id}")
async def patch_cart(item_id: int, body: DoneUpdate, user: User = Depends(current_user)):
    item = await repo.set_done(user, item_id, body.done)
    if item is None:
        raise HTTPException(404, "Не знайдено")
    return item_to_dict(item, await repo.user_names())


@api.post("/api/cart/clear-done")
async def post_clear_done(user: User = Depends(current_user)):
    return {"deleted": await repo.clear_done(user)}


# ---------- Склад ----------

@api.get("/api/stock")
async def get_stock(user: User = Depends(current_user)):
    names = await repo.user_names()
    return [item_to_dict(i, names) for i in await repo.list_stock(user)]


@api.post("/api/stock")
async def post_stock(body: NewItem, user: User = Depends(current_user)):
    item, status = await repo.add_stock(user, body.title, body.quantity)
    return {"item": item_to_dict(item, await repo.user_names()), "status": status}


@api.post("/api/stock/{item_id}/to-cart")
async def stock_to_cart(item_id: int, user: User = Depends(current_user)):
    result = await repo.stock_to_cart(user, item_id)
    if result is None:
        raise HTTPException(404, "Не знайдено")
    item, status = result
    return {"item": item_to_dict(item, await repo.user_names()), "status": status}


# ---------- Рецепти ----------

@api.get("/api/recipes")
async def get_recipes(user: User = Depends(current_user)):
    names = await repo.user_names()
    stock = await repo.stock_titles(user)
    return [recipe_summary(r, user, names, stock) for r in await repo.list_recipes(user)]


@api.get("/api/recipes/{recipe_id}")
async def get_recipe(recipe_id: int, user: User = Depends(current_user)):
    recipe = await repo.get_item(user, recipe_id)
    if recipe is None or recipe.type != "recipe":
        raise HTTPException(404, "Рецепт не знайдено")
    return recipe_to_dict(recipe, user, await repo.user_names(), await repo.stock_titles(user))


@api.post("/api/recipes/{recipe_id}/add-missing")
async def post_add_missing(recipe_id: int, user: User = Depends(current_user)):
    results = await repo.add_missing_to_cart(user, recipe_id)
    if results is None:
        raise HTTPException(404, "Рецепт не знайдено")
    return {
        "added": [i.title for i, status in results if status != "exists"],
        "already": [i.title for i, status in results if status == "exists"],
    }


@api.post("/api/recipes/discover")
async def post_discover(body: DiscoverRequest, user: User = Depends(current_user)):
    stock = await repo.stock_titles(user)
    saved = [r.title for r in await repo.list_recipes(user) if not (r.data or {}).get("catalog")][:50]
    try:
        proposals = await ai.discover_recipes(body.query, stock, body.use_stock, saved, user_id=user.id)
    except budget.BudgetExceeded as e:
        raise HTTPException(429, str(e))
    except Exception:
        logging.exception("Помилка підбору рецептів")
        raise HTTPException(502, "ШІ зараз недоступний, спробуй трохи пізніше")

    ideas = []
    for p in proposals:
        data = repo.clean_recipe_data(p)
        status = repo.ingredients_status(data["ingredients"], stock)
        ideas.append({
            "title": repo.clean_title(p.get("title") or "Рецепт"),
            "body": p.get("body"),
            "time_minutes": data["time_minutes"],
            "servings": data["servings"],
            "ingredients": status["ingredients"],
            "steps": data["steps"],
            "missing_count": len(status["missing"]),
            "total_count": len(status["ingredients"]),
        })
    return ideas


@api.post("/api/recipes")
async def post_recipe(body: RecipeIn, user: User = Depends(current_user)):
    recipe, status = await repo.save_recipe(user, body.model_dump())
    stock = await repo.stock_titles(user)
    return {"recipe": recipe_to_dict(recipe, user, await repo.user_names(), stock), "status": status}


# ---------- Помічник (як чат з ботом) ----------

@api.post("/api/assistant")
async def post_assistant(body: AssistantRequest, user: User = Depends(current_user)):
    image = None
    if body.image_base64:
        try:
            image = base64.b64decode(body.image_base64, validate=True)
        except (binascii.Error, ValueError):
            raise HTTPException(400, "Не вдалося прочитати зображення")
    if not body.text.strip() and not image:
        raise HTTPException(400, "Напиши щось або додай фото")
    try:
        result = await assistant.handle(user, body.text, image, "image/jpeg")
    except budget.BudgetExceeded as e:
        raise HTTPException(429, str(e))
    except Exception:
        logging.exception("Помилка запиту до Claude")
        raise HTTPException(502, "ШІ зараз недоступний, спробуй трохи пізніше")
    return {"text": result.text, "log_id": result.log_id}


@api.get("/api/usage")
async def get_usage(user: User = Depends(current_user)):
    st = await budget.status()
    return {**st, "text": budget.status_text(st)}


# ---------- Світло ----------

@api.get("/api/power")
async def get_power(user: User = Depends(current_user)):
    return await power.snapshot()


@api.get("/api/widget")
async def get_widget(x_widget_key: str = Header("")):
    """Віджет на телефоні: без Telegram, за секретним ключем у заголовку (не в адресі: адреси пишуться в
    журнали). Без WIDGET_TOKEN або з чужим ключем — 404, щоб адреса не виглядала існуючою."""
    token = settings.widget_token
    if not token or not hmac.compare_digest(x_widget_key.encode(), token.encode()):
        raise HTTPException(404)
    return await power.widget()


@api.get("/api/power/history")
async def get_power_history(user: User = Depends(current_user)):
    if not power.enabled():
        return {"week": {"count": 0, "minutes": 0}, "month": {"count": 0, "minutes": 0}, "outages": []}
    return await power.history()


@api.post("/api/undo/{log_id}")
async def post_undo(log_id: int, user: User = Depends(current_user)):
    if not await repo.undo_log(user, log_id):
        raise HTTPException(404, "Вже скасовано")
    return {"ok": True}


# ---------- Гроші ----------

def tx_to_dict(tx: Transaction, user: User, names: dict[int, str]) -> dict:
    return {
        "id": tx.id,
        "kind": tx.kind,
        "amount_cents": tx.amount_cents,
        "category": tx.category,
        "icon": money.icon(tx),
        "note": tx.note,
        "items": tx.items or [],
        "date": tx.occurred_on.isoformat(),
        "shared": tx.shared,
        "mine": tx.owner_id == user.id,
        "author": names.get(tx.owner_id, "?"),
    }


@api.get("/api/money")
async def get_money(
    scope: str = Query("mine", pattern="^(mine|shared)$"),
    month: str | None = Query(None, pattern=r"^\d{4}-\d{2}$"),
    user: User = Depends(current_user),
):
    if month:
        year, mon = int(month[:4]), int(month[5:])
        if not 1 <= mon <= 12:
            raise HTTPException(400, "Невірний місяць")
    else:
        now = money.today()
        year, mon = now.year, now.month
    start, end = money.month_range(year, mon)
    txs = await money.list_for(user, scope, start, end)
    totals = money.summarize(txs)
    names = await repo.user_names()
    prev_start, prev_end = money.month_range(year - (mon == 1), 12 if mon == 1 else mon - 1)
    prev = money.summarize(await money.list_for(user, scope, prev_start, prev_end))
    budgets = await money.budgets_for(user, scope)
    spent = dict(totals["by_category"])
    # Категорії з лімітом показуємо, навіть якщо витрат ще не було
    rows = totals["by_category"] + [(c, 0) for c in budgets if c not in spent]
    purchases = money.purchases(txs)
    recurring = [r for r in await money.list_recurring(user)
                 if (r.shared if scope == "shared" else r.owner_id == user.id)]
    return {
        "month": f"{year}-{mon:02d}",
        "today": money.today().isoformat(),
        "income_cents": totals["income"],
        "expense_cents": totals["expense"],
        "balance_cents": totals["balance"],
        "prev_expense_cents": prev["expense"],
        "by_category": [{"category": c, "icon": EXPENSE_CATEGORIES.get(c, "📦"), "amount_cents": a,
                         "budget_cents": budgets.get(c)} for c, a in rows],
        "recurring": [{"id": r.id, "kind": r.kind, "amount_cents": r.amount_cents, "category": r.category,
                       "note": r.note, "day": r.day_of_month, "shared": r.shared,
                       "mine": r.owner_id == user.id} for r in recurring],
        "transactions": [tx_to_dict(t, user, names) for t in txs],
        "purchases": purchases,
        "purchase_groups": money.purchase_groups(purchases),
        "categories": {
            "expense": [{"name": n, "icon": i} for n, i in EXPENSE_CATEGORIES.items()],
            "income": [{"name": n, "icon": i} for n, i in INCOME_CATEGORIES.items()],
        },
    }


@api.get("/api/purchases")
async def get_purchases(
    q: str = Query(..., min_length=2, max_length=60),
    scope: str = Query("mine", pattern="^(mine|shared)$"),
    user: User = Depends(current_user),
):
    """Що і коли купували: пошук товару в усіх чеках."""
    return await money.search_purchases(user, scope, q)


@api.post("/api/money")
async def post_money(body: MoneyIn, user: User = Depends(current_user)):
    cents = money.to_cents(body.amount)
    if cents is None:
        raise HTTPException(400, "Невірна сума")
    day = money.parse_day(body.date)
    tx = await money.add(user, body.kind, cents, body.category, body.note, day, body.shared)
    if body.repeat:
        await money.add_recurring(user, body.kind, cents, body.category, body.note, day.day,
                                  body.shared, already_recorded=day)
    return tx_to_dict(tx, user, await repo.user_names())


@api.patch("/api/money/{tx_id}")
async def patch_money(tx_id: int, body: MoneyIn, user: User = Depends(current_user)):
    cents = money.to_cents(body.amount)
    if cents is None:
        raise HTTPException(400, "Невірна сума")
    tx = await money.update(user, tx_id, body.kind, cents, body.category, body.note,
                            money.parse_day(body.date), body.shared)
    if tx is None:
        raise HTTPException(404, "Не знайдено або це не твоя операція")
    return tx_to_dict(tx, user, await repo.user_names())


@api.put("/api/money/budget")
async def put_budget(body: BudgetIn, user: User = Depends(current_user)):
    await money.set_budget(user, body.category, money.to_cents(body.amount) or 0, body.scope)
    return {"ok": True}


@api.delete("/api/money/recurring/{rule_id}")
async def delete_recurring(rule_id: int, user: User = Depends(current_user)):
    if not await money.delete_recurring(user, rule_id):
        raise HTTPException(404, "Не знайдено або це не твоя операція")
    return {"ok": True}


@api.patch("/api/money/{tx_id}/shared")
async def patch_money_shared(tx_id: int, body: VisibilityUpdate, user: User = Depends(current_user)):
    tx = await money.set_shared(user, tx_id, body.shared)
    if tx is None:
        raise HTTPException(404, "Не знайдено або це не твоя операція")
    return tx_to_dict(tx, user, await repo.user_names())


@api.delete("/api/money/{tx_id}")
async def delete_money(tx_id: int, user: User = Depends(current_user)):
    if not await money.delete(user, tx_id):
        raise HTTPException(404, "Не знайдено або це не твоя операція")
    return {"ok": True}


@api.post("/api/cart/expense")
async def post_cart_expense(body: AmountIn, user: User = Depends(current_user)):
    """Записує витрату за відмічене купленим і прибирає ці пункти зі списку."""
    cents = money.to_cents(body.amount)
    if cents is None:
        raise HTTPException(400, "Невірна сума")
    bought = [i.title for i in await repo.list_cart(user) if i.is_done]
    tx = await money.add(user, "expense", cents, "Продукти", ", ".join(bought)[:300] or "Покупки",
                         shared=True, items=money.clean_items([{"name": t} for t in bought]))
    await repo.clear_done(user)
    return tx_to_dict(tx, user, await repo.user_names())


# ---------- Замовлення і «приготували» ----------

async def order_to_dict(order: Order, user: User) -> dict:
    return {
        "id": order.id,
        "title": order.title,
        "recipe_id": order.recipe_id,
        "when": order.when_text,
        "note": order.note,
        "status": order.status,
        "status_label": orders.STATUS_LABELS.get(order.status, order.status),
        "incoming": order.cook_tg == user.telegram_id,
        "requester": await orders.name_of(order.requester_tg),
        "cook": await orders.name_of(order.cook_tg),
        "created_at": iso(order.created_at),
    }


@api.get("/api/orders")
async def get_orders(user: User = Depends(current_user)):
    groups = await orders.list_for(user)
    return {key: [await order_to_dict(o, user) for o in rows] for key, rows in groups.items()}


@api.post("/api/orders")
async def post_order(body: OrderIn, user: User = Depends(current_user)):
    recipe = await repo.get_item(user, body.recipe_id) if body.recipe_id else None
    if recipe is not None and recipe.type != "recipe":
        recipe = None
    if recipe is None and not (body.title or "").strip():
        raise HTTPException(400, "Вкажи страву")
    order = await orders.create(user, body.title or "", recipe, body.when, body.note)
    if order is None:
        raise HTTPException(400, "Немає кому надіслати замовлення")
    return await order_to_dict(order, user)


@api.post("/api/orders/{order_id}/status")
async def post_order_status(order_id: int, body: OrderStatusIn, user: User = Depends(current_user)):
    order = await orders.set_status(user, order_id, body.status)
    if order is None:
        raise HTTPException(400, "Цю дію вже не можна виконати")
    return await order_to_dict(order, user)


@api.get("/api/recipes/{recipe_id}/used-stock")
async def get_used_stock(recipe_id: int, user: User = Depends(current_user)):
    used = await orders.used_stock(user, recipe_id)
    return [{"id": item.id, "title": item.title, "quantity": item.quantity, "ingredient": name}
            for item, name in used]


@api.post("/api/recipes/{recipe_id}/cooked")
async def post_cooked(recipe_id: int, body: CookedIn, user: User = Depends(current_user)):
    """Приготували: позначаємо замовлення готовим (або пишемо в історію) і прибираємо закінчене."""
    recipe = await repo.get_item(user, recipe_id)
    if recipe is None or recipe.type != "recipe":
        raise HTTPException(404, "Рецепт не знайдено")
    if body.order_id:
        await orders.set_status(user, body.order_id, "cooked")
    else:
        await orders.record_cooked(user, recipe, recipe.title)
    finished = []
    for stock_id in body.finished_ids:
        if body.to_cart:
            result = await repo.stock_to_cart(user, stock_id)
            if result:
                finished.append(result[0].title)
        else:
            item = await repo.get_item(user, stock_id)
            if item and item.type == "stock" and await repo.delete_item(user, stock_id):
                finished.append(item.title)
    return {"finished": finished}


# ---------- Події: пропозиції, участь, календар ----------

class RespondIn(BaseModel):
    going: bool


class MuteIn(BaseModel):
    muted: bool


async def dated_event(user: User, item_id: int) -> Item:
    item = await events.visible_item(user, item_id)
    if item is None or not events.has_date(item):
        raise HTTPException(404, "Подію не знайдено")
    return item


@api.post("/api/events/{item_id}/invite")
async def post_invite(item_id: int, user: User = Depends(current_user)):
    item = await dated_event(user, item_id)
    partner, status = await events.invite(item, user)
    if status == "no_partner":
        raise HTTPException(400, "Партнер ще не писав боту: хай натисне /start")
    if status == "invited":
        await events.notify_invite(item, user, partner)
    return {"status": status, "partner": partner.name}


@api.post("/api/events/{item_id}/respond")
async def post_respond(item_id: int, body: RespondIn, user: User = Depends(current_user)):
    item = await dated_event(user, item_id)
    await events.join(item, user.id, "going" if body.going else "declined")
    await events.notify_response(item, user, body.going)
    return {"status": "going" if body.going else "declined"}


@api.post("/api/events/{item_id}/mute")
async def post_mute(item_id: int, body: MuteIn, user: User = Depends(current_user)):
    await dated_event(user, item_id)
    if not await events.set_muted(item_id, user.id, body.muted):
        raise HTTPException(400, "Ти не учасник цієї події")
    return {"muted": body.muted}


@api.get("/api/calendar")
async def get_calendar(user: User = Depends(current_user)):
    token = await events.calendar_token(user)
    return {"subscribe_url": events.subscribe_url(token), "feed_url": events.feed_url(token)}


@api.post("/api/calendar/rotate")
async def rotate_calendar(user: User = Depends(current_user)):
    token = await events.calendar_token(user, rotate=True)
    return {"subscribe_url": events.subscribe_url(token), "feed_url": events.feed_url(token)}


# Ці адреси відкриває календар чи браузер без Telegram, тож доступ — за секретом у посиланні

def is_apple(request: Request) -> bool:
    agent = request.headers.get("user-agent", "")
    return any(word in agent for word in ("iPhone", "iPad", "Macintosh", "CalendarAgent", "dataaccessd"))


@api.get("/cal/{token}.ics")
async def calendar_feed(token: str):
    user = await events.user_by_token(token)
    if user is None:
        raise HTTPException(404, "Календар не знайдено")
    body = events.calendar(await events.feed_items(user), f"Події · {user.name}")
    return Response(body, media_type="text/calendar; charset=utf-8",
                    headers={"Cache-Control": "no-cache"})


async def token_event(item_id: int, token: str) -> tuple[User, Item]:
    user = await events.user_by_token(token)
    item = await events.visible_item(user, item_id) if user else None
    if item is None or not events.has_date(item):
        raise HTTPException(404, "Подію не знайдено")
    return user, item


@api.get("/cal/add/{item_id}")
async def calendar_add(item_id: int, request: Request, t: str = Query(..., max_length=64)):
    user, item = await token_event(item_id, t)
    if is_apple(request):
        # Вбудований браузер Telegram на iPhone не передає .ics у Календар, а лише завантажує файл.
        # Тому показуємо сторінку з кнопкою, яка відкриває файл у Safari.
        return HTMLResponse(add_page(item, user, events.base_url(), t))
    return RedirectResponse(events.google_template_url(item))


@api.get("/cal/ics/{item_id}")
async def calendar_event_file(item_id: int, t: str = Query(..., max_length=64)):
    """Файл однієї події: Safari на iPhone показує його як «Додати в Календар»."""
    user, item = await token_event(item_id, t)
    return Response(events.calendar([item], item.title), media_type="text/calendar; charset=utf-8",
                    headers={"Content-Disposition": f'inline; filename="event-{item.id}.ics"'})


def add_page(item: Item, user: User, base: str, token: str) -> str:
    from app.assistant import format_details

    ics = f"{base}/cal/ics/{item.id}?t={token}"
    safari = "x-safari-" + ics  # iOS 17+: відкрити посилання саме в Safari
    details = html_escape(format_details(item) or "")
    return f"""<!doctype html><html lang="uk"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{html_escape(item.title)}</title>
<style>
:root {{ color-scheme: light dark; --bg:#fff4ec; --card:#fff; --text:#1f1d2b; --muted:#8a8698; --accent:#ff7a59; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#1c1a29; --card:#25232f; --text:#f1eff7; --muted:#9b97ac; }} }}
body {{ margin:0; padding:24px 16px; font-family:system-ui,-apple-system,sans-serif; background:var(--bg); color:var(--text); }}
.card {{ max-width:520px; margin:0 auto; padding:20px; border-radius:18px; background:var(--card); }}
h1 {{ font-size:21px; margin:0 0 6px; }} .when {{ font-weight:600; margin-bottom:16px; }}
p, li {{ color:var(--muted); line-height:1.5; font-size:15px; }}
a.btn, a.btn2 {{ display:block; margin:10px 0; padding:14px; border-radius:14px; text-align:center; font-weight:600; text-decoration:none; }}
a.btn {{ background:var(--accent); color:#fff; }} a.btn2 {{ border:1px solid var(--muted); color:var(--text); }}
</style></head><body><div class="card">
<h1>{html_escape(item.title)}</h1>
<div class="when">{details}</div>
<a class="btn" id="add" href="{safari}">📅 Додати в Календар</a>
<a class="btn2" href="{ics}">Відкрити файл події</a>
<p>Кнопка відкриває подію в Safari, де iPhone одразу пропонує «Додати в Календар».
Якщо замість цього почалось завантаження файлу — натисни ⋯ або 🧭 угорі цього вікна,
вибери «Відкрити в Safari» і натисни кнопку ще раз.</p>
<p>Щоб не додавати події вручну, підпишись на календар: напиши боту /calendar.
Тоді всі події, на які ти йдеш, з'являтимуться в Календарі самі.</p>
</div>
<script>
  // Якщо сторінка вже відкрита в справжньому Safari — відкриваємо файл напряму
  var ua = navigator.userAgent;
  var realSafari = ua.indexOf("Safari/") !== -1 && !/CriOS|FxiOS|EdgiOS|Telegram/.test(ua) && !window.TelegramWebviewProxy;
  if (realSafari) document.getElementById("add").href = "{ics}";
</script>
</body></html>"""


@api.get("/cal/subscribe/{token}")
async def calendar_subscribe(token: str, request: Request):
    user = await events.user_by_token(token)
    if user is None:
        raise HTTPException(404, "Календар не знайдено")
    return HTMLResponse(subscribe_page(user.name, token, is_apple(request)))


def subscribe_page(name: str, token: str, apple: bool) -> str:
    feed, webcal = events.feed_url(token), events.webcal_url(token)
    google = "https://calendar.google.com/calendar/render?" + urlencode({"cid": webcal})
    primary = (f'<a class="btn" href="{webcal}">📅 Підписатися в Календарі iPhone</a>' if apple
               else f'<a class="btn" href="{google}">📅 Додати в Google Календар</a>')
    secondary = (f'<a class="btn2" href="{google}">Google Календар</a>' if apple
                 else f'<a class="btn2" href="{webcal}">Календар Apple</a>')
    return f"""<!doctype html><html lang="uk"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Календар подій</title>
<style>
:root {{ color-scheme: light dark; --bg:#fff4ec; --card:#fff; --text:#1f1d2b; --muted:#8a8698; --accent:#ff7a59; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#1c1a29; --card:#25232f; --text:#f1eff7; --muted:#9b97ac; }} }}
body {{ margin:0; padding:24px 16px; font-family:system-ui,-apple-system,"Segoe UI",sans-serif; background:var(--bg); color:var(--text); }}
.card {{ max-width:520px; margin:0 auto; padding:20px; border-radius:18px; background:var(--card); }}
h1 {{ font-size:22px; margin:0 0 6px; }} p, li {{ color:var(--muted); line-height:1.5; }}
.btn, .btn2 {{ display:block; margin:12px 0; padding:14px; border-radius:14px; text-align:center; font-weight:600; text-decoration:none; }}
.btn {{ background:var(--accent); color:#fff; }} .btn2 {{ border:1px solid var(--muted); color:var(--text); }}
input {{ width:100%; box-sizing:border-box; padding:10px; border-radius:10px; border:1px solid var(--muted); background:transparent; color:var(--text); }}
</style></head><body><div class="card">
<h1>Календар подій · {html_escape(name)}</h1>
<p>Події, на які ти йдеш, з'являтимуться в календарі самі. Оновлення — від години (iPhone) до доби (Google).</p>
{primary}{secondary}
<p><b>Google (Xiaomi, Android):</b></p>
<ol><li>Краще з комп'ютера: відкрий calendar.google.com → «Інші календарі» → «+» → «За URL».</li>
<li>Встав посилання нижче й натисни «Додати календар».</li>
<li>На телефоні в налаштуваннях Google Календаря увімкни синхронізацію календаря «Події · {html_escape(name)}».</li></ol>
<input readonly value="{feed}" onclick="this.select()">
<p>Посилання особисте. Якщо воно кудись потрапило — у боті напиши /calendar і натисни «Нове посилання».</p>
</div></body></html>"""


# ---------- Баги ----------

def bug_to_dict(bug, names: dict[int, str], user: User) -> dict:
    return {
        "id": bug.id,
        "text": bug.text,
        "severity": bug.severity,
        "severity_label": bugs.SEVERITY.get(bug.severity, bug.severity),
        "status": bug.status,
        "status_label": bugs.STATUS.get(bug.status, bug.status),
        "context": bug.context,
        "has_image": bug.has_image,
        "author": names.get(bug.author_id, "?"),
        "mine": bug.author_id == user.id,
        "created_at": iso(bug.created_at),
    }


@api.get("/api/bugs")
async def get_bugs(status: str = Query("open", pattern="^(open|fixed)$"), user: User = Depends(admin_user)):
    names = await repo.user_names()
    return [bug_to_dict(b, names, user) for b in await bugs.list_all(status)]


@api.post("/api/bugs")
async def post_bug(body: BugIn, user: User = Depends(admin_user)):
    image = None
    if body.image_base64:
        try:
            image = base64.b64decode(body.image_base64, validate=True)
        except (binascii.Error, ValueError):
            raise HTTPException(400, "Не вдалося прочитати зображення")
    bug = await bugs.create(user, body.text, body.severity, image)
    return bug_to_dict(bug, await repo.user_names(), user)


@api.post("/api/bugs/{bug_id}/status")
async def post_bug_status(bug_id: int, body: BugStatusIn, user: User = Depends(admin_user)):
    bug = await bugs.set_status(bug_id, body.status)
    if bug is None:
        raise HTTPException(404, "Не знайдено")
    return bug_to_dict(bug, await repo.user_names(), user)


@api.delete("/api/bugs/{bug_id}")
async def delete_bug(bug_id: int, user: User = Depends(admin_user)):
    if not await bugs.delete(bug_id):
        raise HTTPException(404, "Не знайдено")
    return {"ok": True}


@api.get("/api/bugs/export")
async def export_bugs(status: str = Query("open", pattern="^(open|fixed)$"), user: User = Depends(admin_user)):
    return PlainTextResponse(await bugs.export_text(status))


@api.get("/api/bugs/{bug_id}/image")
async def bug_image(bug_id: int, user: User = Depends(admin_user)):
    path = bugs.image_path(bug_id)
    if path is None:
        raise HTTPException(404, "Скріншота немає")
    return FileResponse(path, media_type="image/jpeg")


# ---------- Записи ----------

async def event_extras(items: list[Item], user: User) -> dict[int, dict]:
    """Хто йде на кожну подію з датою і посилання «В календар» для цієї людини."""
    dated = [i for i in items if events.has_date(i)]
    if not dated:
        return {}
    token = await events.calendar_token(user)
    partner_tg = events.partner_tg(user)
    partner = await events.user_by_tg(partner_tg) if partner_tg else None
    extras = {}
    everyone = await events.participants_of([item.id for item in dated])  # один запит на всі події
    for item in dated:
        rows = {p.user_id: p for p in everyone[item.id]}
        mine = rows.get(user.id)
        theirs = rows.get(partner.id) if partner else None
        extras[item.id] = {
            "me": mine.status if mine else None,
            "muted": bool(mine and mine.muted),
            "partner": theirs.status if theirs else None,
            "partner_name": partner.name if partner else None,
            "add_url": events.add_url(item, token),
            "maps_url": events.maps_url(item),
        }
    return extras


@api.get("/api/items")
async def get_items(
    scope: str = Query("mine", pattern="^(mine|shared)$"),
    item_type: str | None = Query(None, alias="type"),
    category: str | None = None,
    project: str | None = None,
    important: bool | None = None,
    q: str | None = Query(None, max_length=200),
    user: User = Depends(current_user),
):
    items = await repo.list_items(user, scope, item_type, category, project, important, q)
    names = await repo.user_names()
    extras = await event_extras(items, user)
    return [{**record_to_dict(i, user, names), "event": extras.get(i.id)} for i in items]


@api.patch("/api/items/{item_id}/visibility")
async def patch_visibility(item_id: int, body: VisibilityUpdate, user: User = Depends(current_user)):
    item = await repo.set_visibility(user, item_id, body.shared)
    if item is None:
        raise HTTPException(404, "Не знайдено або це не твій запис")
    return record_to_dict(item, user, await repo.user_names())


@api.delete("/api/items/{item_id}")
async def remove_item(item_id: int, user: User = Depends(current_user)):
    # Працює для будь-якого типу: запис, продукт на складі, рецепт
    if not await repo.delete_item(user, item_id):
        raise HTTPException(404, "Не знайдено")
    return {"ok": True}
