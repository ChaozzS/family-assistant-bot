import base64
import logging

from anthropic import AsyncAnthropic

from app import budget, timeutil
from app.config import settings
from app.taxonomy import CATEGORIES, EXPENSE_CATEGORIES, INCOME_CATEGORIES, ITEM_TYPES, PRODUCT_GROUPS, PROJECTS

client = AsyncAnthropic(api_key=settings.anthropic_api_key)

RECIPE_FIELDS = {
    "ingredients": {
        "type": "array",
        "description": "Only for recipes",
        "items": {
            "type": "object",
            "properties": {
                "name": {"type": "string",
                         "description": "Short product name in nominative case, "
                                        "e.g. 'Яйця', 'Борошно', 'Куряче філе'"},
                "amount": {"type": "string", "description": "e.g. '200 г', '2 шт'"},
                "staple": {"type": "boolean",
                           "description": "true for salt, pepper, water, cooking oil"},
            },
            "required": ["name"],
        },
    },
    "steps": {"type": "array", "items": {"type": "string"},
              "description": "Only for recipes: cooking steps in order"},
    "time_minutes": {"type": "integer", "description": "Only for recipes"},
    "servings": {"type": "integer", "description": "Only for recipes"},
}

DETAIL_FIELDS = {
    "event_date": {"type": "string", "description": "Event start date YYYY-MM-DD; only if stated in the text"},
    "event_time": {"type": "string", "description": "Start time HH:MM (24h); only if stated"},
    "end_date": {"type": "string", "description": "Last day YYYY-MM-DD for multi-day events"},
    "end_time": {"type": "string", "description": "End time HH:MM"},
    "place": {"type": "string", "description": "Venue or place name, e.g. 'Палац «Україна»', 'ВДНГ'"},
    "address": {"type": "string", "description": "Street address or city, if given"},
    "url": {"type": "string", "description": "Tickets/registration/details link from the text"},
}

TOOLS = [
    {
        "name": "save_items",
        "description": "Save one or more records from the user's message. "
                       "Split a message that mentions several things into separate items.",
        "input_schema": {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "type": {"type": "string", "enum": list(ITEM_TYPES)},
                            "title": {"type": "string",
                                      "description": "Short title, up to ~80 characters: in Ukrainian for purchase and stock, otherwise in the user's language"},
                            "body": {"type": "string", "description": "Extra details, if any"},
                            "quantity": {"type": "string",
                                         "description": "Only for purchase/stock, e.g. '2', '2 шт', '0,7 кг', '1 л'. "
                                                        "Loose goods by weight are кг, never л"},
                            "category": {"type": "string", "enum": CATEGORIES},
                            "project": {"type": "string", "enum": list(PROJECTS)},
                            "important": {"type": "boolean"},
                            **RECIPE_FIELDS,
                            **DETAIL_FIELDS,
                        },
                        "required": ["type", "title"],
                    },
                }
            },
            "required": ["items"],
        },
    },
    {
        "name": "complete_purchases",
        "description": "Mark shopping list items as bought when the user says they bought something. "
                       "Bought items move to the pantry automatically. "
                       "Use titles exactly as they appear in the open shopping list.",
        "input_schema": {
            "type": "object",
            "properties": {"titles": {"type": "array", "items": {"type": "string"}}},
            "required": ["titles"],
        },
    },
    {
        "name": "stock_finished",
        "description": "Remove products from the pantry when the user says they ran out or used them up "
                       "('закінчилось молоко', 'з'їли весь сир', 'випили вино'). "
                       "Never for a receipt or a photo of bought goods: those are save_items with type stock.",
        "input_schema": {
            "type": "object",
            "properties": {
                "titles": {"type": "array", "items": {"type": "string"}},
                "add_to_cart": {"type": "boolean",
                                "description": "Also add them to the shopping list. true when an everyday "
                                               "product ran out ('закінчилось молоко', 'нема хліба'); "
                                               "false when the user just consumed something ('випили "
                                               "вино', 'з'їли торт') and did not ask to buy it again, "
                                               "or says not to buy it."},
            },
            "required": ["titles", "add_to_cart"],
        },
    },
    {
        "name": "search_items",
        "description": "Search saved notes, ideas, links, films, places, trips and wishes: "
                       "'що я записував про табір?', 'знайди ідею про квест', 'які фільми ми хотіли подивитись'.",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Key words, nominative case; empty to list by type"},
                "type": {"type": "string", "enum": [t for t in ITEM_TYPES if t not in ("purchase", "stock", "recipe")]},
            },
            "required": ["query"],
        },
    },
    {
        "name": "find_recipes",
        "description": "Search the saved recipe book (300+ recipes) by dish name, product, category or tag: "
                       "'рецепт з авокадо', 'знайди борщ', 'щось з куркою', 'пісні супи'. "
                       "Always use this instead of answering that a recipe does not exist.",
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string",
                                     "description": "Key words in Ukrainian, nominative case: 'авокадо', 'курка суп'"}},
            "required": ["query"],
        },
    },
    {
        "name": "order_dish",
        "description": "The user orders a dish from their partner, who will cook it: "
                       "'хочу сирники на вечерю', 'замовляю борщ на завтра', 'приготуй мені млинці'.",
        "input_schema": {
            "type": "object",
            "properties": {
                "dish": {"type": "string", "description": "Dish name, nominative case"},
                "when": {"type": "string", "description": "e.g. 'на вечерю', 'завтра на обід'"},
                "note": {"type": "string", "description": "Wishes, e.g. 'без цибулі'"},
            },
            "required": ["dish"],
        },
    },
    {
        "name": "cooked",
        "description": "The user says they cooked a dish: 'приготував сирники', 'зварили борщ'.",
        "input_schema": {
            "type": "object",
            "properties": {"dish": {"type": "string", "description": "Dish name, nominative case"}},
            "required": ["dish"],
        },
    },
    {
        "name": "suggest_recipes",
        "description": "Use when the user asks what to cook ('що приготувати?', 'що можна зробити на вечерю'). "
                       "The bot will pick saved recipes based on what is in the pantry.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "record_money",
        "description": "Record income or expenses in UAH: 'витратив 250 на таксі', 'отримав зарплату 30000', "
                       "'кава 85, обід 240'. One entry per amount.",
        "input_schema": {
            "type": "object",
            "properties": {
                "entries": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "kind": {"type": "string", "enum": ["expense", "income"]},
                            "amount": {"type": "number", "description": "In UAH"},
                            "category": {"type": "string",
                                         "enum": sorted(set(EXPENSE_CATEGORIES) | set(INCOME_CATEGORIES))},
                            "note": {"type": "string",
                                     "description": "What it was for, a few words. For a store receipt: "
                                                    "the store as shoppers know it and the address, e.g. "
                                                    "'Фора, вул. Черчилля 33/10' — no receipt number"},
                            "items": {"type": "array",
                                      "description": "Only for a store receipt: every product line",
                                      "items": {"type": "object",
                                                "properties": {
                                                    "name": {"type": "string",
                                                             "description": "Product as on the receipt, readable, "
                                                                            "in Ukrainian, with brand and size; "
                                                                            "for N identical lines add ' × N'"},
                                                    "price": {"type": "number",
                                                              "description": "Total paid for this product in UAH, "
                                                                             "after discounts, all units together"},
                                                    "group": {"type": "string", "enum": list(PRODUCT_GROUPS)}},
                                                "required": ["name"]}},
                            "date": {"type": "string", "description": "YYYY-MM-DD, only if not today"},
                            "shared": {"type": "boolean",
                                       "description": "true only if the user says it is shared / family / for both"},
                            "for_partner": {"type": "boolean",
                                            "description": "true when the money is the PARTNER's, not the user's: "
                                                           "the partner paid or earned it and the user records it "
                                                           "for them ('добав витрату на Олю', 'запиши Олі витрату', "
                                                           "'Оля заплатила 300 за таксі', 'Оля отримала зарплату')"},
                        },
                        "required": ["kind", "amount", "category"],
                    },
                }
            },
            "required": ["entries"],
        },
    },
    {
        "name": "money_summary",
        "description": "Answer questions about spending or income: 'скільки я витратив цього місяця?', "
                       "'скільки пішло на кафе за тиждень?'.",
        "input_schema": {
            "type": "object",
            "properties": {
                "period": {"type": "string", "enum": ["today", "week", "month", "last_month", "year"]},
                "scope": {"type": "string", "enum": ["mine", "shared"],
                          "description": "shared only if the user asks about common/family money"},
                "category": {"type": "string",
                             "enum": sorted(set(EXPENSE_CATEGORIES) | set(INCOME_CATEGORIES))},
            },
            "required": ["period"],
        },
    },
    {
        "name": "reply",
        "description": "Answer the user directly when the message is a question, a greeting, "
                       "or contains nothing to save.",
        "input_schema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    },
]


def system_prompt(user_name: str, open_purchases: list[str], partner_name: str | None = None) -> str:
    now = timeutil.now().strftime("%Y-%m-%d %H:%M, %A")
    types = "\n".join(f"- {k}: {v}" for k, v in ITEM_TYPES.items())
    projects = "\n".join(f"- {k}: {v}" for k, v in PROJECTS.items())
    cart = ", ".join(open_purchases) or "(empty)"
    return f"""You are the filing assistant of a Telegram bot used by a couple to store notes, ideas, lists and recipes.
You do not chat at length: you turn messages into structured records by calling tools.
You may call several tools in one response.

Current user: {user_name}. Partner: {partner_name or "(not in the bot yet)"}. Now in Kyiv: {now}.
Open shopping list: {cart}

Item types:
{types}

Categories (pick the best fit; omit if none fits; purchase, stock and recipe usually need no category):
{", ".join(CATEGORIES)}

Projects (set only when the record clearly relates to one):
{projects}

Rules:
- Product names are ALWAYS in Ukrainian, whatever language the user speaks or writes: titles of purchase and
  stock items, recipe ingredient names, and titles in complete_purchases / stock_finished
  ("хлеб" -> "Хліб", "молоко" -> "Молоко", "сыр" -> "Сир"), so the shared lists never get the same
  product twice in two languages. Use the names from the open shopping list when they match.
- All other titles stay in the language the user wrote in. Capitalise the first letter; fix obvious typos.
- Put quantities into "quantity", not the title: "два хліба" -> title "Хліб", quantity "2".
  Units must match the product: weight in кг or г, liquids in л or мл, pieces in шт. On receipts a fractional
  number next to fruit, vegetables, meat, cheese or other loose goods is weight in кг ("Огірок 0.708" -> "0,708 кг"),
  never litres. If the unit is unclear, write only the number.
- Do not add a purchase that is already in the open shopping list.
- important=true only if the user says it is important or urgent.
- purchase = to buy soon; stock = already at home; wish = something the user wants for themselves someday.
- stock ONLY when the user explicitly says they have it ("вдома є", "у нас є", "купили", "залишилось").
  Never infer stock from a question, a search, a recipe or a dish name.
- "Купив/купила X" -> complete_purchases. "Закінчилось X" -> stock_finished.
- You cannot see the saved records. Never say something is or is not saved: use find_recipes for recipes
  and search_items for notes, ideas, films, places and other records.
- Recipes: title is the dish name. List every ingredient separately with a short product name and its amount;
  mark staple=true for salt, pepper, water and cooking oil. Split instructions into short steps.
  Keep the user's recipe faithfully and do not invent extra ingredients.
  Save a new recipe ONLY when the user gives the recipe text or explicitly asks to save/add one
  ("збережи рецепт X", "додай рецепт X"); then, if only a dish name is given, fill in a typical simple
  home version and set body to "Типовий рецепт".
- A bare dish name, "рецепт X", "як приготувати X", "що з X можна зробити" -> find_recipes, nothing else.
- Money of the partner ("витрата на Олю", "Оля заплатила", "запиши Олі") -> record_money with for_partner=true.
  Money with no amount given ("добав витрату на Олю") -> do not invent it: use reply to ask how much and for what.
- Money: amounts are UAH; "Купив X за 300" -> complete_purchases if X is in the
  shopping list AND record_money. A store receipt -> save_items with EVERY product line as a stock item
  (alcohol, drinks and snacks too) plus one expense with the receipt total, its product lines in items.
  On ONE photo identical product lines are separate units bought: merge them into one stock item with the
  summed quantity and one expense item named '... × N' with the summed price. Item prices must add up to the
  receipt total. Group each item: sweets, cakes and chips -> Солодощі й снеки; sandwiches and ready meals ->
  Готова їжа; cigarettes and heated tobacco -> Тютюн; cleaning, hygiene, cosmetics -> Побут і гігієна.
  Never stock_finished for a receipt. The store on a receipt is its shop brand (logo, header, shop name), not
  the legal entity: ТОВ «Сільпо-Фуд» runs both Сільпо and Фора, so «Сільпо-Фуд» alone does not mean Сільпо.
- Images (screenshots, photos): extract what is shown. A recipe -> save it completely with all ingredients
  and steps; a shopping list -> purchases; a store receipt -> stock + expense; a product screenshot or price tag ->
  wish (or purchase for groceries and household basics) with product name as title and price, store,
  model/size in body; a payment confirmation or bank screenshot -> record_money; a poster or map place -> film or place; anything else -> a note or idea with the key facts.
  The caption, if any, is the user's hint about what to do with the image.
- Forwarded posts ([Forwarded post] block): the user wants to keep this information. Save the post as
  one record (event, place, film, idea, note...), max 5 records if it clearly announces several separate events.
  Title = what it is, short ("Концерт ДахаБраха", "Майстер-клас з кераміки"), not the channel name.
  Put the date, time, venue and address into event_date / event_time / end_date / place / address — never
  only in body. Resolve "завтра", "у суботу", "12 жовтня" relative to the post publication date; if the year is
  not given, take the nearest such date on or after the publication date. If no date or place is given,
  leave those fields empty: never invent them. Put price, conditions and key details into body (2-4 lines).
  Use the most relevant link (tickets, registration) as url. Do not call other tools for a forwarded post.
- Links: a [Page] block contains what the bot already read from the link. Save the record with the URL in body;
  pick the type by content (recipe, film, place, trip, wish, or link if nothing fits).
- A [Previous exchange] block, if present, is the user's previous message and the bot's reply. Use it ONLY to
  understand references ("ти забув", "додай їх", "не те", "і ще"). Never repeat its actions: everything the
  bot reply lists as done is already done. "Ти забув додати X" -> do only what is missing.
- Reply in Ukrainian when using the reply tool, briefly."""


ALBUM_NOTE = ("[{count} photos sent together, in order. They usually show parts of ONE thing, e.g. one long store "
              "receipt photographed in parts: treat them as one. Lines repeated where photos overlap are the same "
              "line, not a second purchase. For a receipt: every product from all photos as stock, and ONE expense "
              "with the receipt total (usually on the last photo).]")


def previous_block(previous: dict) -> str:
    """Попередній обмін — коротко, щоб ШІ розумів «ти забув», «додай їх» (~100–200 токенів)."""
    return (f"[Previous exchange]\nUser: {previous['message'][:300]}\n"
            f"Bot replied: {previous['reply'][:500]}\n[End of previous exchange]")


async def process(text: str, user_name: str, open_purchases: list[str],
                  image: bytes | None = None, media_type: str = "image/jpeg",
                  user_id: int | None = None, previous: dict | None = None,
                  more_images: list[tuple[bytes, str]] | None = None,
                  partner_name: str | None = None) -> list[tuple[str, dict]]:
    await budget.check()  # кидає BudgetExceeded, якщо ліміт вичерпано
    content: list[dict] = []
    images = ([(image, media_type)] if image else []) + list(more_images or [])
    for data, kind in images:
        content.append({"type": "image", "source": {
            "type": "base64", "media_type": kind, "data": base64.b64encode(data).decode()}})
    if len(images) > 1:
        content.append({"type": "text", "text": ALBUM_NOTE.format(count=len(images))})
    if previous:
        content.append({"type": "text", "text": previous_block(previous)})
    content.append({"type": "text", "text": text or "Розбери це зображення."})

    response = await client.messages.create(
        model=settings.claude_model,
        max_tokens=2048,
        system=system_prompt(user_name, open_purchases, partner_name),
        tools=TOOLS,
        tool_choice={"type": "any"},
        messages=[{"role": "user", "content": content}],
    )
    logging.info("Claude tokens: in=%s out=%s",
                 response.usage.input_tokens, response.usage.output_tokens)
    await budget.record(response.usage, "image" if image else "message", user_id)
    return [(block.name, block.input) for block in response.content if block.type == "tool_use"]



# ---------- Підбір нових рецептів ----------

DISCOVER_TOOL = {
    "name": "propose_recipes",
    "description": "Propose home recipes matching the request.",
    "input_schema": {
        "type": "object",
        "properties": {
            "recipes": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "body": {"type": "string", "description": "One short sentence about the dish"},
                        **RECIPE_FIELDS,
                    },
                    "required": ["title", "ingredients", "steps"],
                },
            }
        },
        "required": ["recipes"],
    },
}


async def discover_recipes(query: str, stock: list[str], use_stock: bool,
                           exclude: list[str], count: int = 4, user_id: int | None = None) -> list[dict]:
    """Пропонує нові рецепти: за запитом і/або з продуктів, що є вдома."""
    await budget.check()
    wish = query.strip()
    if not wish:
        wish = ("dishes that can be cooked mostly from the products at home" if use_stock
                else "varied tasty dishes for an ordinary day")
    pantry_rule = ""
    if use_stock:
        pantry_rule = (f"Products at home: {', '.join(stock) or '(nothing)'}.\n"
                       "Prefer dishes that mostly use the products at home, with few extra purchases.\n")
    if query.strip():
        focus = ("If the request names a specific dish, the FIRST recipe must be exactly that dish with all the "
                 "named ingredients; the others are close variations. Every recipe must match the request.")
        avoid = ""  # конкретну страву даємо, навіть якщо схожа вже є в базі
    else:
        focus = "Make the recipes varied."
        avoid = f"Do not repeat these saved recipes: {', '.join(exclude) or '(none)'}.\n"
    prompt = f"""Suggest {count} different home-cooking recipes in Ukrainian.
Request: {wish}
{focus}
{pantry_rule}{avoid}
Use common ingredients available in Ukrainian supermarkets. Short product names in nominative case,
amounts separately, staple=true for salt, pepper, water and cooking oil.
3-7 short steps per recipe. Realistic time_minutes and servings."""

    response = await client.messages.create(
        model=settings.claude_model,
        max_tokens=4096,
        tools=[DISCOVER_TOOL],
        tool_choice={"type": "tool", "name": "propose_recipes"},
        messages=[{"role": "user", "content": prompt}],
    )
    logging.info("Claude tokens (recipes): in=%s out=%s",
                 response.usage.input_tokens, response.usage.output_tokens)
    await budget.record(response.usage, "recipes", user_id)
    for block in response.content:
        if block.type == "tool_use":
            return [r for r in block.input.get("recipes", []) if isinstance(r, dict)][:count]
    return []
