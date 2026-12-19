import re
from datetime import date, timedelta

from sqlalchemy import delete, or_, select

from app import events, timeutil
from app.db import ActionLog, Item, Session, Transaction, User
from app.matching import STOPWORDS, is_staple, same_product, stem
from app.taxonomy import CATEGORIES, ITEM_TYPES, LIST_TYPES, PROJECTS, SHARED_TYPES


def visible_to(user: User):
    # Свої записи + спільні. Чужі приватні й таємні сюди не потрапляють ніколи.
    return or_(Item.owner_id == user.id, Item.visibility == "shared")


def normalize(title: str) -> str:
    # "  Молоко! " і "молоко" вважаються однаковими
    return " ".join(title.casefold().split()).strip(" .,!;")


def clean_title(title: str) -> str:
    title = " ".join(str(title).split())
    return (title[:1].upper() + title[1:])[:300]


def snapshot(item: Item) -> dict:
    # Копія запису, щоб «Скасувати» могло його відновити після видалення
    return {"type": item.type, "title": item.title, "quantity": item.quantity,
            "owner_id": item.owner_id, "visibility": item.visibility}


# ---------- Користувачі ----------

async def get_or_create_user(telegram_id: int, name: str) -> User:
    async with Session() as s:
        user = await s.scalar(select(User).where(User.telegram_id == telegram_id))
        if user is None:
            user = User(telegram_id=telegram_id, name=name)
            s.add(user)
            await s.commit()
        return user


async def user_names() -> dict[int, str]:
    async with Session() as s:
        return {u.id: u.name for u in await s.scalars(select(User))}


# ---------- Покупки ----------

async def add_purchase(user: User, title: str, quantity: str | None = None) -> tuple[Item, str]:
    """Повертає (пункт, статус): added — новий, exists — вже в списку, restored — повернуто з купленого."""
    title = clean_title(title)
    key = normalize(title)

    async with Session() as s:
        purchases = await s.scalars(select(Item).where(Item.type == "purchase", visible_to(user)))
        same = [i for i in purchases if normalize(i.title) == key]

        open_item = next((i for i in same if not i.is_done), None)
        if open_item:
            return open_item, "exists"

        if same:
            item = same[0]
            item.is_done = False
            if quantity:
                item.quantity = quantity
            await s.commit()
            return item, "restored"

        item = Item(owner_id=user.id, type="purchase", title=title,
                    quantity=quantity, visibility="shared")
        s.add(item)
        await s.commit()
        return item, "added"


async def list_cart(user: User) -> list[Item]:
    async with Session() as s:
        rows = await s.scalars(
            select(Item)
            .where(Item.type == "purchase", visible_to(user))
            .order_by(Item.is_done, Item.created_at)
        )
        return list(rows)


async def set_done(user: User, item_id: int, done: bool) -> Item | None:
    async with Session() as s:
        item = await s.scalar(select(Item).where(Item.id == item_id, visible_to(user)))
        if item is None:
            return None
        item.is_done = done
        await s.commit()
    # Куплене автоматично потрапляє на склад
    if done and item.type == "purchase":
        await add_stock(user, item.title, item.quantity)
    return item


async def clear_done(user: User) -> int:
    async with Session() as s:
        result = await s.execute(
            delete(Item).where(Item.type == "purchase", Item.is_done.is_(True), visible_to(user))
        )
        await s.commit()
        return result.rowcount


async def complete_purchases(user: User, titles: list[str]) -> list[tuple[Item, Item, str]]:
    """Відмічає куплене і кладе на склад. Повертає (покупка, запис складу, статус складу)."""
    async with Session() as s:
        items = list(await s.scalars(
            select(Item).where(Item.type == "purchase", Item.is_done.is_(False), visible_to(user))
        ))
        done = []
        for title in titles:
            for item in items:
                if not item.is_done and same_product(title, item.title):
                    item.is_done = True
                    done.append(item)
                    break
        await s.commit()

    result = []
    for item in done:
        stock_item, status = await add_stock(user, item.title, item.quantity)
        result.append((item, stock_item, status))
    return result


# ---------- Склад ----------

async def add_stock(user: User, title: str, quantity: str | None = None) -> tuple[Item, str]:
    """Повертає (запис, статус): added — новий, exists — вже є, updated — оновлено кількість."""
    title = clean_title(title)
    key = normalize(title)

    async with Session() as s:
        stock = await s.scalars(select(Item).where(Item.type == "stock", visible_to(user)))
        existing = next((i for i in stock if normalize(i.title) == key), None)
        if existing:
            if quantity and quantity != existing.quantity:
                existing.quantity = quantity
                await s.commit()
                return existing, "updated"
            return existing, "exists"

        item = Item(owner_id=user.id, type="stock", title=title,
                    quantity=quantity, visibility="shared")
        s.add(item)
        await s.commit()
        return item, "added"


async def list_stock(user: User) -> list[Item]:
    async with Session() as s:
        rows = list(await s.scalars(select(Item).where(Item.type == "stock", visible_to(user))))
    return sorted(rows, key=lambda i: i.title.casefold())


async def stock_titles(user: User) -> list[str]:
    return [i.title for i in await list_stock(user)]


async def stock_to_cart(user: User, item_id: int) -> tuple[Item, str] | None:
    """«Закінчилось»: прибирає продукт зі складу і додає в покупки."""
    async with Session() as s:
        item = await s.scalar(
            select(Item).where(Item.id == item_id, Item.type == "stock", visible_to(user))
        )
        if item is None:
            return None
        title = item.title
        await s.delete(item)
        await s.commit()
    return await add_purchase(user, title)


async def finish_stock(user: User, titles: list[str], to_cart: bool) -> list[dict]:
    """Прибирає продукти зі складу; за потреби додає їх у покупки.

    Повертає для кожної назви: {"title", "removed": знімок або None, "cart": (пункт, статус) або None}.
    """
    results = []
    for title in titles:
        removed = None
        async with Session() as s:
            stock = list(await s.scalars(select(Item).where(Item.type == "stock", visible_to(user))))
            item = next((i for i in stock if same_product(title, i.title)), None)
            if item is not None:
                removed = snapshot(item)
                title = item.title
                await s.delete(item)
                await s.commit()
        cart = await add_purchase(user, title) if to_cart else None
        results.append({"title": clean_title(title), "removed": removed, "cart": cart})
    return results


# ---------- Рецепти ----------

def _positive_int(value) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def clean_recipe_data(data: dict) -> dict:
    ingredients = []
    for ing in data.get("ingredients") or []:
        if not isinstance(ing, dict) or not str(ing.get("name", "")).strip():
            continue
        name = clean_title(ing["name"])[:100]
        amount = str(ing["amount"]).strip()[:50] if ing.get("amount") else None
        ingredients.append({
            "name": name,
            "amount": amount,
            "staple": bool(ing.get("staple")) or is_staple(name),
        })
    steps = [str(step).strip() for step in (data.get("steps") or []) if str(step).strip()]
    return {
        "ingredients": ingredients[:60],
        "steps": steps[:40],
        "time_minutes": _positive_int(data.get("time_minutes")),
        "servings": _positive_int(data.get("servings")),
    }


def ingredients_status(ingredients: list[dict], stock: list[str]) -> dict:
    """Позначає кожен інгредієнт: є на складі, базовий (сіль, вода) чи бракує."""
    marked = []
    for ing in ingredients:
        have = bool(ing.get("staple")) or any(same_product(ing["name"], t) for t in stock)
        marked.append({**ing, "have": have})
    # Необов'язкові продукти («за бажанням») не вважаємо такими, що бракують
    missing = [i for i in marked if not i["have"] and not i.get("optional")]
    return {"ingredients": marked, "missing": missing}


def recipe_status(recipe: Item, stock: list[str]) -> dict:
    return ingredients_status((recipe.data or {}).get("ingredients", []), stock)


async def save_recipe(user: User, data: dict) -> tuple[Item, str]:
    """Зберігає рецепт, знайдений у Mini App. Повертає (рецепт, added | exists)."""
    key = normalize(clean_title(data.get("title") or ""))
    for recipe in await list_recipes(user):
        if normalize(recipe.title) == key:
            return recipe, "exists"
    return await save_item(user, {**data, "type": "recipe"})


async def list_recipes(user: User) -> list[Item]:
    async with Session() as s:
        rows = await s.scalars(
            select(Item)
            .where(Item.type == "recipe", visible_to(user))
            .order_by(Item.created_at.desc())
        )
        return list(rows)


async def suggest_recipes(user: User, limit: int = 3) -> list[tuple[Item, dict]]:
    """Рецепти, для яких бракує найменше продуктів; при рівності — швидші."""
    stock = await stock_titles(user)
    ranked = [(r, recipe_status(r, stock)) for r in await list_recipes(user)]
    ranked.sort(key=lambda rs: (len(rs[1]["missing"]), (rs[0].data or {}).get("time_minutes") or 999))
    return ranked[:limit]


_SEARCH_WORD = re.compile(r"[a-zа-яіїєґё'0-9]+")


def _search_words(text: str) -> list[str]:
    return _SEARCH_WORD.findall(text.casefold())


def _prefix(word: str) -> str:
    # Основа слова без закінчення: «яйця» -> «яйц», «куркою» -> «курк», «борщ» -> «борщ».
    # Коротке обрізання («бор») знаходило б і «борошно», тому відкидаємо саме закінчення.
    return stem(word)


def query_stems(query: str) -> list[str]:
    return [_prefix(w) for w in _search_words(query) if len(w) >= 2 and w not in STOPWORDS]


def text_matches(stems: list[str], text: str) -> bool:
    """Кожна основа слова запиту має бути на початку якогось слова тексту."""
    words = _search_words(text)
    return all(any(w.startswith(p) for w in words) for p in stems)


async def find_recipes(user: User, query: str, limit: int = 5,
                       allow_partial: bool = False) -> tuple[list[tuple[Item, dict]], bool]:
    """Рецепти, де кожне слово запиту є в назві, продуктах, категорії чи тегах.

    Спершу ті, де збіг у назві, далі ті, для яких бракує найменше продуктів.
    allow_partial: якщо повних збігів немає, повертає схожі (збіглась більшість слів).
    Повертає (рецепти, чи це лише схожі).
    """
    stems = query_stems(query)
    if not stems:
        return [], False
    stock = await stock_titles(user)
    scored = []
    for recipe in await list_recipes(user):
        data = recipe.data or {}
        title_words = _search_words(recipe.title)
        other = " ".join([*(i["name"] for i in data.get("ingredients", [])),
                          data.get("category") or "", *data.get("tags", [])])
        words = title_words + _search_words(other)
        hits = sum(any(w.startswith(p) for w in words) for p in stems)
        if not hits:
            continue
        title_hits = sum(any(w.startswith(p) for w in title_words) for p in stems)
        scored.append((recipe, hits, title_hits))

    full = [x for x in scored if x[1] == len(stems)]
    partial = False
    if not full and allow_partial:
        # Схожі: збіглась більшість слів (для двох слів — обидва), і хоча б одне — в назві страви
        need = len(stems) // 2 + 1
        full = [x for x in scored if x[1] >= need and x[2] > 0]
        partial = bool(full)

    ranked = [(recipe, recipe_status(recipe, stock), hits, title_hits) for recipe, hits, title_hits in full]
    ranked.sort(key=lambda r: (-r[2], -r[3], len(r[1]["missing"])))
    return [(recipe, status) for recipe, status, _, _ in ranked[:limit]], partial


async def add_missing_to_cart(user: User, recipe_id: int) -> list[tuple[Item, str]] | None:
    async with Session() as s:
        recipe = await s.scalar(
            select(Item).where(Item.id == recipe_id, Item.type == "recipe", visible_to(user))
        )
    if recipe is None:
        return None
    status = recipe_status(recipe, await stock_titles(user))
    return [await add_purchase(user, ing["name"]) for ing in status["missing"]]


# ---------- Дата, час і місце (події, місця, пересланий контент) ----------

_TIME = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
DETAIL_FIELDS = ("event_date", "event_time", "end_date", "end_time", "place", "address", "url",
                 "source", "source_link")


def _valid_date(value) -> str | None:
    try:
        return date.fromisoformat(str(value)).isoformat() if value else None
    except ValueError:
        return None


def _valid_time(value) -> str | None:
    m = _TIME.match(str(value or "").strip())
    return f"{int(m.group(1)):02d}:{m.group(2)}" if m else None


def clean_details(data: dict) -> dict | None:
    """Дата/час/місце від ШІ: перевіряємо формат, неправильне відкидаємо, а не вгадуємо."""
    details = {
        "event_date": _valid_date(data.get("event_date")),
        "event_time": _valid_time(data.get("event_time")),
        "end_date": _valid_date(data.get("end_date")),
        "end_time": _valid_time(data.get("end_time")),
        "place": " ".join(str(data.get("place") or "").split())[:150] or None,
        "address": " ".join(str(data.get("address") or "").split())[:200] or None,
        "url": str(data.get("url") or "").strip()[:500] or None,
        "source": " ".join(str(data.get("source") or "").split())[:150] or None,
        "source_link": str(data.get("source_link") or "").strip()[:300] or None,
    }
    if details["url"] and not details["url"].startswith(("http://", "https://")):
        details["url"] = None
    if not details["event_date"]:
        details["event_time"] = None  # час без дати нічого не означає
    details = {k: v for k, v in details.items() if v}
    return details or None


# ---------- Записи ----------

async def save_item(user: User, data: dict) -> tuple[Item, str]:
    # Не довіряємо ШІ сліпо: значення поза списками відкидаємо
    item_type = data.get("type") if data.get("type") in ITEM_TYPES else "note"
    if item_type == "purchase":
        return await add_purchase(user, str(data.get("title", "")), data.get("quantity"))
    if item_type == "stock":
        return await add_stock(user, str(data.get("title", "")), data.get("quantity"))

    category = data.get("category") if data.get("category") in CATEGORIES else None
    project = data.get("project") if data.get("project") in PROJECTS else None
    shared = item_type in SHARED_TYPES or project is not None

    async with Session() as s:
        item = Item(
            owner_id=user.id,
            type=item_type,
            title=clean_title(data.get("title") or "Без назви"),
            body=data.get("body"),
            category=category,
            project=project,
            is_important=bool(data.get("important")),
            visibility="shared" if shared else "private",
            data=clean_recipe_data(data) if item_type == "recipe" else clean_details(data),
        )
        s.add(item)
        await s.commit()
    if events.has_date(item):
        await events.join(item, user.id, "going")  # автор події — її учасник: календар і нагадування
    return item, "added"


async def get_item(user: User, item_id: int) -> Item | None:
    async with Session() as s:
        return await s.scalar(select(Item).where(Item.id == item_id, visible_to(user)))


async def update_item(user: User, item_id: int, **fields) -> Item | None:
    async with Session() as s:
        item = await s.scalar(select(Item).where(Item.id == item_id, visible_to(user)))
        if item is None:
            return None

        new_type = fields.get("type")
        if new_type in ITEM_TYPES and new_type != item.type:
            was_shared_type = item.type in SHARED_TYPES
            item.type = new_type
            item.is_done = False
            if new_type in SHARED_TYPES:
                item.visibility = "shared"
            elif was_shared_type:
                item.visibility = "shared" if item.project else "private"
            if new_type == "recipe" and not item.data:
                item.data = clean_recipe_data({})

        if fields.get("title"):
            item.title = clean_title(fields["title"])
        if "category" in fields:
            item.category = fields["category"] if fields["category"] in CATEGORIES else None
        if "project" in fields:
            item.project = fields["project"] if fields["project"] in PROJECTS else None
            if item.project:
                item.visibility = "shared"  # проєкти завжди спільні
        if "is_important" in fields:
            item.is_important = bool(fields["is_important"])

        await s.commit()
        return item


async def set_visibility(user: User, item_id: int, shared: bool) -> Item | None:
    # Змінити видимість може лише автор запису
    async with Session() as s:
        item = await s.scalar(select(Item).where(Item.id == item_id, Item.owner_id == user.id))
        if item is None:
            return None
        item.visibility = "shared" if shared else "private"
        await s.commit()
        return item


async def list_items(user: User, scope: str = "mine", item_type: str | None = None,
                     category: str | None = None, project: str | None = None,
                     important: bool | None = None, query: str | None = None) -> list[Item]:
    if scope == "shared":
        q = select(Item).where(Item.visibility == "shared")
    else:
        q = select(Item).where(Item.owner_id == user.id, Item.visibility != "shared")
    q = q.where(Item.type.not_in(LIST_TYPES))
    if item_type:
        q = q.where(Item.type == item_type)
    if category:
        q = q.where(Item.category == category)
    if project:
        q = q.where(Item.project == project)
    if important:
        q = q.where(Item.is_important.is_(True))
    q = q.order_by(Item.is_important.desc(), Item.created_at.desc())
    async with Session() as s:
        items = list(await s.scalars(q))
    stems = query_stems(query or "")
    if stems:
        # Пошук по тексту робимо в Python: SQLite не вміє в українську морфологію
        items = [i for i in items if text_matches(stems, _item_text(i))]
    if item_type == "event":
        items = sort_events(items)
    return items


def event_moment(item: Item) -> str | None:
    d = (item.data or {})
    return f"{d['event_date']} {d.get('event_time') or '00:00'}" if d.get("event_date") else None


def event_is_past(item: Item) -> bool:
    d = item.data or {}
    last_day = d.get("end_date") or d.get("event_date")
    return bool(last_day) and last_day < timeutil.today().isoformat()


def sort_events(items: list[Item]) -> list[Item]:
    """Спершу найближчі майбутні, далі без дати, внизу минулі (найсвіжіші першими)."""
    upcoming = sorted((i for i in items if event_moment(i) and not event_is_past(i)), key=event_moment)
    undated = [i for i in items if not event_moment(i)]
    past = sorted((i for i in items if event_moment(i) and event_is_past(i)), key=event_moment, reverse=True)
    return upcoming + undated + past


def _item_text(item: Item) -> str:
    details = item.data or {}
    return " ".join(filter(None, [item.title, item.body, item.category, item.project,
                                  details.get("place"), details.get("address"), details.get("source")]))


async def search_items(user: User, query: str, item_type: str | None = None,
                       limit: int = 8) -> tuple[list[Item], int]:
    """Пошук по нотатках, ідеях, фільмах, місцях тощо (свої + спільні).

    Повертає перші limit знахідок і загальну кількість. Спершу збіги в назві, далі важливі й нові.
    """
    stems = query_stems(query)
    if not stems and not item_type:
        return [], 0
    q = select(Item).where(visible_to(user), Item.type.not_in(LIST_TYPES))
    if item_type:
        q = q.where(Item.type == item_type)
    async with Session() as s:
        items = list(await s.scalars(q.order_by(Item.created_at.desc())))
    found = [i for i in items if text_matches(stems, _item_text(i))] if stems else items
    found.sort(key=lambda i: (not text_matches(stems, i.title), not i.is_important))
    return found[:limit], len(found)


async def delete_item(user: User, item_id: int) -> bool:
    async with Session() as s:
        item = await s.scalar(select(Item).where(Item.id == item_id, visible_to(user)))
        if item is None:
            return False
        if item.data and item.data.get("catalog"):
            # Рецепт з книги лише ховаємо, інакше він повернеться при наступному імпорті
            item.visibility = "hidden"
        else:
            await s.execute(events.forget_statement(item.id))
            await s.delete(item)
        await s.commit()
        return True


# ---------- Журнал дій для «Скасувати» ----------

async def create_log(user: User, ops: list[dict]) -> int:
    async with Session() as s:
        log = ActionLog(user_id=user.id, ops=ops)
        s.add(log)
        await s.commit()
        return log.id


async def undo_log(user: User, log_id: int) -> bool:
    async with Session() as s:
        log = await s.scalar(
            select(ActionLog).where(ActionLog.id == log_id, ActionLog.user_id == user.id)
        )
        if log is None or log.undone:
            return False
        # Відкочуємо у зворотному порядку
        for op in reversed(log.ops):
            if op["op"] == "removed":
                s.add(Item(**op["snapshot"]))
                continue
            if op["op"] == "tx_created":
                # Свою операцію або ту, яку користувач сам записав для партнера
                owners = {user.id, op.get("owner_id", user.id)}
                tx = await s.scalar(select(Transaction).where(
                    Transaction.id == op["tx_id"], Transaction.owner_id.in_(owners)))
                if tx is not None:
                    await s.delete(tx)
                continue
            item = await s.scalar(select(Item).where(Item.id == op["item_id"], visible_to(user)))
            if item is None:
                continue  # вже видалено вручну
            if op["op"] == "created":
                await s.execute(events.forget_statement(item.id))
                await s.delete(item)
            elif op["op"] == "restored":
                item.is_done = True
            elif op["op"] == "completed":
                item.is_done = False
        log.undone = True
        await s.commit()
        return True


LOG_KEEP_DAYS = 30  # кнопку «Скасувати» під місячним повідомленням ніхто не натискає


async def prune_logs(days: int = LOG_KEEP_DAYS) -> int:
    """Прибирає старі записи журналу дій, щоб таблиця не росла без меж. Повертає, скільки видалено."""
    async with Session() as s:
        result = await s.execute(delete(ActionLog).where(ActionLog.created_at < timeutil.now() - timedelta(days=days)))
        await s.commit()
        return result.rowcount


async def bought_titles(user: User, log_id: int) -> list[str]:
    """Назви покупок, відмічених купленими в цій дії: для кнопки «Записати витрату»."""
    async with Session() as s:
        log = await s.scalar(
            select(ActionLog).where(ActionLog.id == log_id, ActionLog.user_id == user.id)
        )
        if log is None:
            return []
        ids = [op["item_id"] for op in log.ops if op["op"] == "completed"]
        if not ids:
            return []
        items = await s.scalars(select(Item).where(Item.id.in_(ids)))
        return [i.title for i in items]
