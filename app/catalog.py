"""Книга рецептів з data/recipes.json: перетворення у формат бази та імпорт при старті."""

import json
import logging
from pathlib import Path

from sqlalchemy import select

from app.db import Item, Session, User

CATALOG_PATH = Path(__file__).resolve().parent.parent / "data" / "recipes.json"

# Службовий «користувач», якому належать рецепти з книги. Увійти під ним неможливо:
# його Telegram ID = 0 і він не входить у ALLOWED_USER_IDS.
CATALOG_TELEGRAM_ID = 0
CATALOG_USER_NAME = "Книга рецептів"

SOURCE_SHORT = {"delfa": "Delfa", "klopotenko": "Клопотенко", "tech": "Технологічні карти"}


def format_qty(qty: float) -> str:
    if float(qty).is_integer():
        return str(int(qty))
    return f"{qty:.2f}".rstrip("0").rstrip(".").replace(".", ",")


def convert(book: dict) -> list[dict]:
    """Перетворює формат книги на те, що зберігається в Item.data рецепта."""
    units = book.get("units", {})
    products = {p["id"]: p for p in book.get("ingredients", [])}
    titles = {r["id"]: r["name"] for r in book.get("recipes", [])}
    sources = book.get("sources", {})
    version = book.get("version", 1)

    recipes = []
    for r in book.get("recipes", []):
        ingredients = []
        for ing in r.get("ingredients", []):
            product = products.get(ing.get("ingredient"))
            if product is None:
                continue
            if ing.get("to_taste"):
                amount = "за смаком"
            elif ing.get("qty") is not None:
                amount = f"{format_qty(ing['qty'])} {units.get(product.get('unit'), '')}".strip()
            else:
                amount = None
            ingredients.append({
                "name": product["name"],
                "amount": amount,
                "staple": bool(product.get("staple")),
                "optional": bool(ing.get("optional")),
            })

        # Деякі страви використовують інші рецепти з книги (соуси, бульйони)
        uses = []
        for sub in r.get("uses_recipes", []):
            name = titles.get(sub.get("recipe"), sub.get("recipe"))
            qty = sub.get("qty")
            unit = units.get(sub.get("unit"), "")
            uses.append(f"{name} ({format_qty(qty)} {unit})".strip() if qty else name)

        recipes.append({
            "catalog_id": r["id"],
            "title": r["name"],
            "data": {
                "catalog": True,
                "catalog_id": r["id"],
                "catalog_version": version,
                "category": r.get("category"),
                "tags": r.get("tags", []),
                "source": SOURCE_SHORT.get(r.get("source"), r.get("source")),
                "source_full": sources.get(r.get("source")),
                "ingredients": ingredients,
                "steps": r.get("steps", []),
                "uses_recipes": uses,
                "time_minutes": r.get("time_min"),
                "servings": r.get("servings"),
            },
        })
    return recipes


async def _catalog_user() -> User:
    async with Session() as s:
        user = await s.scalar(select(User).where(User.telegram_id == CATALOG_TELEGRAM_ID))
        if user is None:
            user = User(telegram_id=CATALOG_TELEGRAM_ID, name=CATALOG_USER_NAME)
            s.add(user)
            await s.commit()
        return user


async def import_catalog() -> None:
    """Додає нові рецепти з книги і оновлює наявні, якщо версія книги новіша.

    Рецепти, які ви видалили в застосунку, лишаються прихованими і не повертаються.
    """
    if not CATALOG_PATH.exists():
        logging.info("Книга рецептів не знайдена: %s", CATALOG_PATH)
        return

    recipes = convert(json.loads(CATALOG_PATH.read_text(encoding="utf-8")))
    owner = await _catalog_user()

    added = updated = 0
    async with Session() as s:
        existing = {}
        for item in await s.scalars(select(Item).where(Item.type == "recipe", Item.owner_id == owner.id)):
            if item.data and item.data.get("catalog_id"):
                existing[item.data["catalog_id"]] = item

        for recipe in recipes:
            item = existing.get(recipe["catalog_id"])
            if item is None:
                s.add(Item(owner_id=owner.id, type="recipe", title=recipe["title"],
                           visibility="shared", data=recipe["data"]))
                added += 1
            elif (item.data or {}).get("catalog_version", 0) < recipe["data"]["catalog_version"]:
                item.title = recipe["title"]
                item.data = recipe["data"]
                updated += 1
        await s.commit()

    logging.info("Книга рецептів: %s у файлі, додано %s, оновлено %s", len(recipes), added, updated)
