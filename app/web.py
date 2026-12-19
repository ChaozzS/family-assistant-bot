"""Розбір посилань без ШІ: назва, опис, рецепт зі schema.org і уривок тексту сторінки."""

import asyncio
import ipaddress
import json
import re
import socket
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

import httpx

URL_RE = re.compile(r"https?://[^\s<>\"']+")
MAX_BYTES = 2_000_000          # не качаємо сторінки більші за 2 МБ
EXCERPT_CHARS = 3500           # стільки тексту максимум іде в ШІ (~1,5 тис. токенів)
RECIPE_WORDS = ("інгредієнт", "ингредиент", "ingredient", "приготування", "приготовлен")
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/130.0 Safari/537.36",
    "Accept-Language": "uk,ru;q=0.8,en;q=0.6",
}


@dataclass
class Page:
    url: str
    title: str = ""
    description: str = ""
    recipe: dict | None = None      # готовий рецепт, якщо сайт має розмітку schema.org
    text: str = ""                  # видимий текст сторінки

    @property
    def looks_like_recipe(self) -> bool:
        low = self.text.casefold()
        return any(w in low for w in RECIPE_WORDS)

    def excerpt(self) -> str:
        """Уривок навколо інгредієнтів, щоб ШІ не читав усю сторінку."""
        low = self.text.casefold()
        positions = [low.find(w) for w in RECIPE_WORDS if w in low]
        start = max(0, min(positions) - 300) if positions else 0
        return self.text[start:start + EXCERPT_CHARS]


def find_url(text: str) -> str | None:
    match = URL_RE.search(text or "")
    return match.group(0).rstrip(".,;:!?)»") if match else None


# ---------- Захист: не ходимо на адреси локальної мережі ----------

async def _is_public(host: str) -> bool:
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False
    return True


# ---------- Розбір HTML ----------

class _Parser(HTMLParser):
    SKIP = {"script", "style", "noscript", "nav", "header", "footer", "aside", "form", "svg", "button"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.title = ""
        self.ld_json: list[str] = []
        self.parts: list[str] = []
        self._skip = 0
        self._in_title = False
        self._in_ld = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta":
            key = (a.get("property") or a.get("name") or "").lower()
            if key in ("og:title", "og:description", "description", "twitter:title") and a.get("content"):
                self.meta.setdefault(key, a["content"].strip())
        elif tag == "title":
            self._in_title = True
        elif tag == "script" and (a.get("type") or "").lower() == "application/ld+json":
            self._in_ld = True
            self.ld_json.append("")
        if tag in self.SKIP:
            self._skip += 1
        elif tag in ("p", "li", "br", "div", "h1", "h2", "h3", "h4", "tr"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if tag == "script":
            self._in_ld = False
        if tag in self.SKIP and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if self._in_ld:
            self.ld_json[-1] += data
        elif self._in_title:
            self.title += data
        elif not self._skip:
            self.parts.append(data)


def _clean_text(parts: list[str]) -> str:
    text = "".join(parts)
    lines = [" ".join(line.split()) for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


# ---------- Рецепт зі schema.org ----------

def _iter_ld_objects(raw: str):
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return
    stack = [data]
    while stack:
        obj = stack.pop()
        if isinstance(obj, list):
            stack.extend(obj)
        elif isinstance(obj, dict):
            yield obj
            if "@graph" in obj:
                stack.append(obj["@graph"])


def _is_recipe(obj: dict) -> bool:
    kind = obj.get("@type")
    kinds = kind if isinstance(kind, list) else [kind]
    return "Recipe" in kinds


def _minutes(duration) -> int | None:
    # ISO 8601: PT1H30M -> 90
    if not isinstance(duration, str):
        return None
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:\d+S)?", duration.strip())
    if not m or not any(m.groups()):
        return None
    days, hours, mins = (int(g) if g else 0 for g in m.groups())
    return days * 1440 + hours * 60 + mins or None


def _first_int(value) -> int | None:
    if isinstance(value, list):
        value = value[0] if value else None
    m = re.search(r"\d+", str(value or ""))
    return int(m.group(0)) if m else None


def _steps(instructions) -> list[str]:
    steps = []
    if isinstance(instructions, str):
        return [s.strip() for s in re.split(r"\n+|(?<=\.)\s+(?=\d+\.)", instructions) if s.strip()]
    for item in instructions or []:
        if isinstance(item, str):
            steps.append(item)
        elif isinstance(item, dict):
            if item.get("itemListElement"):
                steps += _steps(item["itemListElement"])
            elif item.get("text"):
                steps.append(item["text"])
    cleaned = (" ".join(re.sub(r"<[^>]+>", " ", s).split()) for s in steps if s and s.strip())
    return [re.sub(r"\s+([.,!?;:])", r"\1", s) for s in cleaned]


_QTY = r"[\d½¼¾⅓⅔]+(?:[.,/]\d+)?(?:\s*-\s*[\d.,]+)?"
_UNIT = (r"(?:кг|г|гр|мг|мл|л|шт|ст\.?\s*л\.?|ч\.?\s*л\.?|ст\.?|склянк\w*|чашк\w*|зубч\w*|пучк?\w*|"
         r"щіпк\w*|щепот\w*|kg|g|ml|l|tbsp|tsp|cups?|pcs)\.?")
_LEADING = re.compile(rf"^\s*({_QTY}(?:\s*{_UNIT}(?=\s))?)\s+(.+)$", re.IGNORECASE)
_TRAILING = re.compile(r"^(.+?)\s*[—–:-]\s*(.+)$")


def parse_ingredient(line: str) -> dict:
    """«200 г борошна» / «Борошно — 200 г» -> {"name": "Борошно", "amount": "200 г"}."""
    line = " ".join(re.sub(r"<[^>]+>", " ", line).split())
    name, amount = line, None
    m = _LEADING.match(line)
    if m:
        amount, name = m.group(1), m.group(2)
    else:
        m = _TRAILING.match(line)
        if m and re.search(r"\d|смак|бажан", m.group(2), re.IGNORECASE):
            name, amount = m.group(1), m.group(2)
    name = name.strip(" ,.;")
    return {"name": (name[:1].upper() + name[1:])[:100], "amount": amount.strip()[:50] if amount else None}


def _recipe_from_ld(obj: dict, url: str) -> dict | None:
    ingredients = [parse_ingredient(i) for i in obj.get("recipeIngredient") or [] if isinstance(i, str)]
    steps = _steps(obj.get("recipeInstructions"))
    if not obj.get("name") or not ingredients:
        return None
    return {
        "title": " ".join(str(obj["name"]).split())[:300],
        "body": f"Джерело: {url}",
        "ingredients": [i for i in ingredients if i["name"]],
        "steps": steps[:40],
        "time_minutes": _minutes(obj.get("totalTime")) or _minutes(obj.get("cookTime")),
        "servings": _first_int(obj.get("recipeYield")),
    }


# ---------- Головна функція ----------

MAX_REDIRECTS = 5


async def _safe_url(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme in ("http", "https") and bool(parsed.hostname) and await _is_public(parsed.hostname)


async def fetch_page(url: str) -> Page | None:
    """Завантажує сторінку і розбирає її. None, якщо сторінка недоступна.

    Перенаправлення обробляємо вручну і перевіряємо кожну адресу: інакше зовнішній сайт
    міг би перенаправити бота на пристрій у вашій домашній мережі.
    """
    try:
        async with httpx.AsyncClient(follow_redirects=False, timeout=10, headers=HEADERS) as client:
            current = url
            for _ in range(MAX_REDIRECTS + 1):
                if not await _safe_url(current):
                    return None
                async with client.stream("GET", current) as response:
                    if response.is_redirect:
                        location = response.headers.get("location")
                        if not location:
                            return None
                        current = urljoin(current, location)
                        continue
                    if response.status_code >= 400:
                        return None
                    if "html" not in response.headers.get("content-type", "html"):
                        return Page(url=url, title=urlparse(current).hostname or url)
                    chunks, size = [], 0
                    async for chunk in response.aiter_bytes():
                        chunks.append(chunk)
                        size += len(chunk)
                        if size > MAX_BYTES:
                            break
                    html = b"".join(chunks).decode(response.encoding or "utf-8", errors="replace")
                    break
            else:
                return None  # забагато перенаправлень
    except httpx.HTTPError:
        return None

    parser = _Parser()
    parser.feed(html)
    page = Page(
        url=url,
        title=parser.meta.get("og:title") or parser.meta.get("twitter:title") or " ".join(parser.title.split()),
        description=parser.meta.get("og:description") or parser.meta.get("description", ""),
        text=_clean_text(parser.parts),
    )
    for raw in parser.ld_json:
        for obj in _iter_ld_objects(raw):
            if _is_recipe(obj):
                page.recipe = _recipe_from_ld(obj, url)
                if page.recipe:
                    return page
    return page
