"""Обробка повідомлення звичайною мовою: спільна для бота і Mini App."""

import logging
from dataclasses import dataclass, field
from datetime import date

from app import bugs, events, money, orders, repo, web
from app.ai import process
from app.db import Item, User
from app.taxonomy import TYPE_LABELS


@dataclass
class Result:
    lines: list[str] = field(default_factory=list)
    log_id: int | None = None                                # для кнопки «Скасувати»
    editable: list[Item] = field(default_factory=list)       # нові записи, які можна редагувати
    recipes_missing: list[Item] = field(default_factory=list)  # рецепти з відсутніми продуктами
    bought: list[str] = field(default_factory=list)            # щойно куплене: можна записати витрату
    finish_stock: list = field(default_factory=list)          # продукти, що могли закінчитись після готування
    money_recorded: bool = False

    @property
    def text(self) -> str:
        return "\n".join(self.lines) or "Нічого не зберіг 🤔"


WEEKDAYS = ["пн", "вт", "ср", "чт", "пт", "сб", "нд"]


def format_when(details: dict) -> str | None:
    """«сб, 12.10, 19:00» або «12.10–14.10»."""
    if not details.get("event_date"):
        return None
    start = date.fromisoformat(details["event_date"])
    text = f"{WEEKDAYS[start.weekday()]}, {start:%d.%m}"
    if details.get("end_date") and details["end_date"] != details["event_date"]:
        text += f"–{date.fromisoformat(details['end_date']):%d.%m}"
    if details.get("event_time"):
        text += f", {details['event_time']}"
        if details.get("end_time"):
            text += f"–{details['end_time']}"
    return text


def format_details(item: Item) -> str | None:
    if item.type == "recipe" or not item.data:
        return None
    parts = []
    when = format_when(item.data)
    if when:
        parts.append(f"🗓 {when}")
    where = ", ".join(filter(None, [item.data.get("place"), item.data.get("address")]))
    if where:
        parts.append(f"📍 {where}")
    return " · ".join(parts) or None


def format_item(item: Item) -> str:
    text = f"{TYPE_LABELS.get(item.type, item.type)}: {item.title}"
    if item.quantity:
        text += f" ({item.quantity})"
    if item.type == "recipe" and item.data:
        details = [f"{len(item.data.get('ingredients', []))} інгредієнтів"]
        if item.data.get("time_minutes"):
            details.append(f"{item.data['time_minutes']} хв")
        text += f" ({', '.join(details)})"
    tags = [t for t in (item.category, item.project) if t]
    if item.is_important:
        tags.append("⭐")
    if tags:
        text += " · " + " · ".join(tags)
    details = format_details(item)
    if details:
        text += f"\n   {details}"
    return text


def cart_ops(item: Item, status: str) -> list[dict]:
    if status == "added":
        return [{"op": "created", "item_id": item.id}]
    if status == "restored":
        return [{"op": "restored", "item_id": item.id}]
    return []


def recipes_text(title: str, ranked: list[tuple[Item, dict]]) -> tuple[str, list[Item]]:
    """Список рецептів з позначкою, чого бракує, і рецепти для кнопок «Відсутнє в покупки»."""
    lines = [title]
    with_missing = []
    for i, (recipe, status) in enumerate(ranked, 1):
        minutes = (recipe.data or {}).get("time_minutes")
        head = f"{i}. {recipe.title}" + (f" ({minutes} хв)" if minutes else "")
        missing = status["missing"]
        if not missing:
            lines.append(f"{head} — є все ✅")
        else:
            names = ", ".join(m["name"] for m in missing[:5]) + ("…" if len(missing) > 5 else "")
            lines.append(f"{head} — бракує: {names}")
            with_missing.append(recipe)
    lines.append("\nПовні рецепти — у вкладці «Кухня».")
    return "\n".join(lines), with_missing


async def suggestions(user: User) -> tuple[str, list[Item]]:
    """Текст «що приготувати» і рецепти, для яких чогось бракує."""
    ranked = await repo.suggest_recipes(user)
    if not ranked:
        return "Рецептів ще немає. Надішли рецепт або просто назву страви, і я його збережу.", []
    return recipes_text("🍳 Що можна приготувати:", ranked)


async def found_items(user: User, query: str, item_type: str | None) -> str:
    items, total = await repo.search_items(user, query, item_type if item_type in TYPE_LABELS else None)
    what = f"«{query}»" if query else TYPE_LABELS.get(item_type, "записи")
    if not items:
        return f"🔎 Нічого не знайшов за запитом {what}."
    lines = [f"🔎 Знайшов за запитом {what}:"]
    for i, item in enumerate(items, 1):
        tags = [t for t in (item.project, item.created_at.strftime("%d.%m")) if t]
        line = f"{i}. {TYPE_LABELS.get(item.type, item.type)}: {item.title}"
        if item.is_important:
            line += " ⭐"
        lines.append(f"{line} · {' · '.join(tags)}")
        if item.body:
            lines.append(f"   {item.body[:120]}{'…' if len(item.body) > 120 else ''}")
    if total > len(items):
        lines.append(f"\nЩе {total - len(items)} — у вкладці «Записи» через пошук.")
    return "\n".join(lines)


async def found_recipes(user: User, query: str) -> tuple[str, list[Item]]:
    ranked, partial = await repo.find_recipes(user, query, allow_partial=True)
    if not ranked:
        return (f"🔎 У базі немає рецептів за запитом «{query}».\n"
                f"• Щоб я зберіг свій рецепт: «збережи рецепт {query}» і склад\n"
                f"• Щоб ШІ підібрав нові: «Кухня → Рецепти», введи «{query}» і натисни «✨ Підібрати через ШІ»"), []
    if partial:
        return recipes_text(f"🔎 Точно «{query}» немає. Схожі рецепти:", ranked)
    return recipes_text(f"🔎 Рецепти за запитом «{query}»:", ranked)


def page_block(page: web.Page) -> str:
    """Що бот прочитав зі сторінки: лише назва й опис, текст — тільки для рецептів."""
    block = f"[Page {page.url}]\nTitle: {page.title[:200]}\nDescription: {page.description[:300]}"
    if page.looks_like_recipe:
        block += f"\nText excerpt:\n{page.excerpt()}"
    return block


async def save_page_recipe(user: User, recipe: dict) -> Result:
    """Рецепт з розмітки сайту: зберігаємо одразу, без запиту до ШІ."""
    item, status = await repo.save_recipe(user, recipe)
    result = Result()
    if status == "exists":
        result.lines.append(f"🍳 Цей рецепт уже є: {item.title}")
        return result
    result.lines.append(format_item(item) + "\n📖 Прочитав зі сторінки")
    result.editable.append(item)
    result.log_id = await repo.create_log(user, [{"op": "created", "item_id": item.id}])
    return result


FORWARD_TEXT_LIMIT = 3000


def forward_block(text: str, source: dict) -> str:
    """Пересланий допис: звідки, коли опубліковано (для «завтра»/«в суботу») і посилання з тексту."""
    lines = ["[Forwarded post]"]
    if source.get("from"):
        lines.append(f"From: {source['from']}")
    if source.get("posted"):
        lines.append(f"Published: {source['posted']}")
    if source.get("urls"):
        lines.append(f"Links in the post: {', '.join(source['urls'][:5])}")
    body = text.strip()
    if len(body) > FORWARD_TEXT_LIMIT:
        body = body[:FORWARD_TEXT_LIMIT] + "…"
    lines += ["---", body or "(no text, see the image)", "---"]
    return "\n".join(lines)


async def handle(user: User, text: str, image: bytes | None = None,
                 media_type: str = "image/jpeg", source: dict | None = None,
                 more_images: list[tuple[bytes, str]] | None = None) -> Result:
    """Розбирає повідомлення (текст, посилання, зображення або пересланий допис) і виконує дії.

    source — відомості про пересланий допис: from, posted (YYYY-MM-DD), link, urls.
    Помилки ШІ передаються вище.
    """
    text = text or ""
    original = ("[переслано] " if source else "") + text[:300] + (f" [+ зображення: {1 + len(more_images or [])}]" if image else "")
    if source:
        # Допис — це сам зміст: посилання з нього не відкриваємо, щоб не витрачати час і токени
        text = forward_block(text, source)
    url = None if (image or source) else web.find_url(text)
    if url:
        page = await web.fetch_page(url)
        rest = text.replace(url, "").strip()
        if page and page.recipe and len(rest) <= 40:
            result = await save_page_recipe(user, page.recipe)
            bugs.remember(user.id, original, [("page_recipe", {"url": url})], result.text)
            return result
        if page:
            text = f"{text}\n\n{page_block(page)}"
        else:
            text = f"{text}\n\n[Page {url}] could not be opened; save it as a link."

    open_titles = [i.title for i in await repo.list_cart(user) if not i.is_done]
    # Пересланий допис — окрема річ, контекст попередньої розмови йому не потрібен
    previous = None if source else bugs.previous_exchange(user.id)
    partner = await events.user_by_tg(events.partner_tg(user) or 0)
    actions = await process(text, user.name, open_titles, image, media_type, user.id, previous, more_images,
                            partner.name if partner else None)
    # Лише назви дій: зміст (суми, назви, тексти) особистий, а для розбору помилок його зберігає /bug
    logging.info("ШІ вирішив: %s", [name for name, _ in actions])
    raw_actions = list(actions)  # для звіту про баг — до будь-яких виправлень кодом

    if source:
        # Пересланий допис лише зберігаємо: жодних покупок, витрат, замовлень від чужого тексту
        actions = [(name, data) for name, data in actions if name in ("save_items", "reply")]
        for name, data in actions:
            if name == "save_items":
                data["items"] = [{**i, "source": source.get("from"), "source_link": source.get("link")}
                                 for i in data.get("items", []) if i.get("type") not in ("purchase", "stock")][:5]

    if image:
        # На фото (чек, покупки) продукти є, а не закінчились: «закінчилось» тут — помилка ШІ
        actions = [("save_items", {"items": [{"type": "stock", "title": t} for t in data.get("titles", [])]})
                   if name == "stock_finished" else (name, data) for name, data in actions]

    # Спершу зберігаємо нове, потім купуємо і списуємо: «купили 2 вина, одне вже випили»
    # має дати одне вино на складі, а не «на складі не було» і зайве вино
    order = {"save_items": 0, "complete_purchases": 1, "stock_finished": 2}
    actions.sort(key=lambda action: order.get(action[0], 3))

    # Пошук рецепта ніколи не означає, що продукти є вдома: не записуємо їх на склад
    if any(name in ("find_recipes", "search_items") for name, _ in actions):
        actions = [
            (name, {**data, "items": [i for i in data.get("items", []) if i.get("type") != "stock"]})
            if name == "save_items" else (name, data)
            for name, data in actions
        ]

    result = Result()
    ops: list[dict] = []

    for name, data in actions:
        if name == "save_items":
            for item_data in data.get("items", []):
                item, status = await repo.save_item(user, item_data)
                if item.type == "purchase" and status == "exists":
                    result.lines.append(f"🛒 Вже в покупках: {item.title}")
                    continue
                if item.type == "stock" and status in ("exists", "updated"):
                    qty = f" ({item.quantity})" if item.quantity else ""
                    result.lines.append(f"🏠 Вже на складі: {item.title}{qty}")
                    continue
                if status == "restored":
                    result.lines.append(f"🛒 Знову в покупках: {item.title}")
                else:
                    result.lines.append(format_item(item))
                ops += cart_ops(item, status)
                result.editable.append(item)

        elif name == "complete_purchases":
            done = await repo.complete_purchases(user, data.get("titles", []))
            for purchase, stock_item, stock_status in done:
                result.bought.append(purchase.title)
                result.lines.append(f"✅ Куплено: {purchase.title} → 🏠 на склад")
                ops.append({"op": "completed", "item_id": purchase.id})
                ops += cart_ops(stock_item, stock_status)
            if not done:
                result.lines.append("Не знайшов цього в покупках")

        elif name == "stock_finished":
            finished = await repo.finish_stock(user, data.get("titles", []), bool(data.get("add_to_cart", True)))
            for r in finished:
                if r["removed"]:
                    ops.append({"op": "removed", "snapshot": r["removed"]})
                line = f"🏠 Закінчилось: {r['title']}" if r["removed"] else f"🏠 {r['title']}: на складі не було"
                if r["cart"]:
                    cart_item, cart_status = r["cart"]
                    line += " → 🛒 вже в покупках" if cart_status == "exists" else " → 🛒 в покупки"
                    ops += cart_ops(cart_item, cart_status)
                result.lines.append(line)

        elif name == "record_money":
            entries = data.get("entries", [])
            # Чек без товарів у витраті: беремо їх із тих, що ШІ поклав на склад з того самого фото
            receipt_stock = [{"name": i.get("title")} for n, d in actions if n == "save_items"
                             for i in d.get("items", []) if i.get("type") == "stock" and i.get("title")]
            single_expense = image and sum(e.get("kind", "expense") == "expense" for e in entries) == 1
            for entry in entries:
                cents = money.to_cents(entry.get("amount"))
                if cents is None:
                    result.lines.append("💸 Не зрозумів суму, напиши її цифрами")
                    continue
                owner = user
                if entry.get("for_partner"):
                    if partner is None:
                        result.lines.append("💸 Партнер ще не писав боту: хай натисне /start, тоді зможу "
                                            "записувати його витрати")
                        continue
                    owner = partner
                items = money.clean_items(entry.get("items"))
                if not items and single_expense and entry.get("kind", "expense") == "expense":
                    items = money.clean_items(receipt_stock)
                tx = await money.add(owner, entry.get("kind", "expense"), cents, entry.get("category"),
                                     entry.get("note"), money.parse_day(entry.get("date")),
                                     bool(entry.get("shared")), items)
                line = money.describe(tx)
                if owner is not user:
                    line += f" · ✍️ записав для: {owner.name}"
                    # Партнер має знати, що в його гроші щось додали
                    await orders._send(owner.telegram_id, f"✍️ {user.name} записав(-ла) твою операцію:\n"
                                                          f"{money.describe(tx)}")
                result.lines.append(line)
                warning = await money.budget_warning(owner, tx)
                if warning:
                    result.lines.append(warning)
                ops.append({"op": "tx_created", "tx_id": tx.id, "owner_id": owner.id})
                result.money_recorded = True

        elif name == "money_summary":
            result.lines.append(await money.summary_text(
                user, data.get("period", "month"), data.get("scope", "mine"), data.get("category")))

        elif name == "search_items":
            result.lines.append(await found_items(user, str(data.get("query", "")).strip(), data.get("type")))

        elif name == "find_recipes":
            text_block, missing = await found_recipes(user, str(data.get("query", "")).strip())
            result.recipes_missing += missing
            result.lines.append(text_block)

        elif name == "order_dish":
            dish = str(data.get("dish", "")).strip()
            recipe = await orders.find_recipe(user, dish) if dish else None
            order = await orders.create(user, dish or "Страва", recipe, data.get("when"), data.get("note"))
            if order is None:
                result.lines.append("🍽 Немає кому надіслати замовлення: у боті лише один користувач.")
            else:
                cook = await orders.name_of(order.cook_tg)
                when = f" · {order.when_text}" if order.when_text else ""
                result.lines.append(f"🍽 Замовлення надіслано ({cook}): {order.title}{when}")

        elif name == "cooked":
            dish = str(data.get("dish", "")).strip()
            recipe = await orders.find_recipe(user, dish) if dish else None
            await orders.record_cooked(user, recipe, recipe.title if recipe else repo.clean_title(dish))
            result.lines.append(f"👨‍🍳 Записав: приготували {recipe.title if recipe else dish}")
            result.finish_stock = await orders.used_stock(user, recipe.id if recipe else None)
            if result.finish_stock:
                result.lines.append(orders.FINISH_PROMPT)

        elif name == "suggest_recipes":
            text_block, result.recipes_missing = await suggestions(user)
            result.lines.append(text_block)

        elif name == "reply":
            result.lines.append(data.get("text", ""))

    if ops:
        result.log_id = await repo.create_log(user, ops)
    # Запам'ятовуємо обмін: якщо щось пішло не так, /bug прикріпить його до звіту
    bugs.remember(user.id, original, raw_actions, result.text)
    return result
