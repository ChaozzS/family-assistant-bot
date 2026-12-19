"""Зіставлення назв продуктів: «яйця» = «Яйце», «цибулі» = «Цибуля», «молоко 2.5%» = «Молоко»."""

import re
from functools import lru_cache

# Найчастіші закінчення українських (і російських) слів, від довших до коротших
_ENDINGS = sorted(
    ["ями", "ами", "ові", "еві", "ого", "ому", "ими", "ій", "ий", "ої", "ою", "ею", "ям", "ам",
     "ах", "ях", "ів", "ей", "ем", "ом", "і", "и", "а", "я", "у", "ю", "е", "о",
     "ь", "й", "ы"],
    key=len, reverse=True,
)

# Те, що зазвичай є вдома і не варто додавати в покупки
_STAPLES = {"сіл", "сол", "вод", "перец", "перц", "олі"}
# Уточнення, які не роблять продукт «небазовим»: «чорний мелений перець», «соняшникова олія»
_STAPLE_WORDS = {"чорн", "мелен", "кухонн", "морськ", "морсь", "соняшников", "рослинн", "питн"}

_WORD = re.compile(r"[a-zа-яіїєґё']+")

# Службові слова не несуть змісту для пошуку: «тост з авокадо та лососем»
STOPWORDS = {"з", "із", "зі", "та", "і", "й", "а", "або", "в", "у", "на", "до", "для", "без", "по", "під",
             "від", "що", "як", "це", "мені", "нам", "рецепт", "рецепти", "рецепта", "страва", "страву",
             "знайди", "покажи", "дай", "хочу", "щось", "якийсь", "якусь", "и", "с", "со", "для"}


def stem(word: str) -> str:
    word = word.casefold().replace("ё", "е")
    for ending in _ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            return word[: -len(ending)]
    return word


@lru_cache(maxsize=4096)
def stems(text: str) -> frozenset[str]:
    # Кешуємо: ті самі назви продуктів порівнюються сотні разів на один запит
    return frozenset(stem(w) for w in _WORD.findall(text.casefold()) if len(w) >= 3)


def same_product(a: str, b: str) -> bool:
    """Продукти вважаються однаковими, якщо всі значущі слова однієї назви є в іншій."""
    sa, sb = stems(a), stems(b)
    if not sa or not sb:
        return False
    return sa <= sb or sb <= sa


def is_staple(name: str) -> bool:
    s = stems(name)
    return bool(s & _STAPLES) and s <= _STAPLES | _STAPLE_WORDS
