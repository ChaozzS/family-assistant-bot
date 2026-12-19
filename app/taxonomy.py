CATEGORIES = ["Робота", "Побут", "Відпочинок", "Здоров'я", "Фінанси", "Навчання"]

PROJECTS = {
    "Ремонт": "home renovation. Signals: repairs, contractors, materials, furniture, rooms.",
    "Відпустка": "planning a family vacation. Signals: trip, tickets, hotel, route, packing."
}

ITEM_TYPES = {
    "purchase": "groceries or household goods to buy soon (shared shopping list)",
    "stock": "food or household goods the couple already HAS at home right now (pantry): "
             "'вдома є', 'у нас є', 'залишилось', 'поклали в холодильник'",
    "note": "a fact or piece of information to remember",
    "idea": "an idea, plan or thought to develop later",
    "link": "a saved link or article that fits no better type",
    "wish": "something the user wants to get for themselves someday (wishlist)",
    "recipe": "a recipe or dish to cook; fill ingredients and steps",
    "event": "something happening at a specific date/time: concert, workshop, exhibition, meetup, "
             "performance, festival, sale, webinar",
    "film": "a movie or series to watch",
    "place": "a place to visit: cafe, park, museum, shop",
    "trip": "a travel idea or destination",
}

# Типи, які за замовчуванням бачать обоє
SHARED_TYPES = {"purchase", "stock", "recipe"}

# Типи з окремими вкладками в Mini App: у «Записах» їх не показуємо
LIST_TYPES = {"purchase", "stock", "recipe"}

TYPE_LABELS = {
    "purchase": "🛒 Покупки",
    "stock": "🏠 Склад",
    "note": "📝 Нотатка",
    "idea": "💡 Ідея",
    "link": "🔗 Посилання",
    "wish": "🎁 Забаганка",
    "recipe": "🍳 Рецепт",
    "event": "📅 Подія",
    "film": "🎬 Фільм",
    "place": "📍 Місце",
    "trip": "✈️ Подорож",
}


# ---------- Фінанси ----------

EXPENSE_CATEGORIES = {
    "Продукти": "🛒",
    "Кафе й доставка": "☕",
    "Транспорт": "🚕",
    "Житло й комуналка": "🏠",
    "Дім і побут": "🧺",
    "Здоров'я": "💊",
    "Одяг і взуття": "👕",
    "Краса й догляд": "💅",
    "Розваги": "🎬",
    "Подорожі": "✈️",
    "Подарунки": "🎁",
    "Зв'язок і підписки": "📱",
    "Навчання": "📚",
    "Робота й проєкти": "💼",
    "Інше": "📦",
}

# Групи товарів з чека (усередині однієї витрати): на що саме йдуть гроші в магазині
PRODUCT_GROUPS = {
    "Овочі й фрукти": "🥦",
    "М'ясо й риба": "🥩",
    "Молочне й яйця": "🧀",
    "Хліб і випічка": "🥖",
    "Бакалія": "🍝",
    "Готова їжа": "🥪",
    "Солодощі й снеки": "🍫",
    "Напої": "🥤",
    "Алкоголь": "🍷",
    "Тютюн": "🚬",
    "Побут і гігієна": "🧴",
    "Інше": "📦",
}

INCOME_CATEGORIES = {
    "Зарплата": "💰",
    "Підробіток": "🧰",
    "Подарунок": "🎁",
    "Повернення": "↩️",
    "Інше": "📦",
}
