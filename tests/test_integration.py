"""Інтеграційні тести: справжня база, API і бот — без Telegram і без Claude.

Telegram підміняється підробленою сесією (запам'ятовує, що бот надіслав),
Claude — сценарієм: тест наперед каже, які інструменти «вибере ШІ».
Тести не витрачають токени і не чіпають вашу базу: усе відбувається в тимчасовій папці.

Запуск з папки проєкту:  python tests/test_integration.py
"""

import asyncio
import shutil
import subprocess
import hashlib
import hmac
import json
import os
import sys
import tempfile
import time
import traceback
import types
import urllib.parse
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="stepbot-test-"))
os.chdir(TMP)  # stepbot.db створиться тут, а не в проєкті

BOT_TOKEN = "123456789:TEST-token-for-integration-tests_AbCdEf"
A_TG, B_TG, OUTSIDER_TG = 111111, 222222, 999999
os.environ.update(
    BOT_TOKEN=BOT_TOKEN,
    ALLOWED_USER_IDS=f"[{A_TG},{B_TG}]",
    WEBAPP_URL="https://test.example",
    ANTHROPIC_API_KEY="test-key",
    AI_MONTHLY_BUDGET_USD="5",
    SHOW_BUGS_TAB="true",
)
sys.path.insert(0, str(ROOT))

try:  # справжній SDK не потрібен: відповіді ШІ підміняємо
    import anthropic  # noqa: F401
except ImportError:
    stub = types.ModuleType("anthropic")
    stub.AsyncAnthropic = lambda **kwargs: types.SimpleNamespace(messages=None)
    sys.modules["anthropic"] = stub

import httpx  # noqa: E402
from aiogram.exceptions import TelegramForbiddenError  # noqa: E402
from aiogram.client.session.base import BaseSession  # noqa: E402
from aiogram.types import File, Message, Update  # noqa: E402
from sqlalchemy import delete, select  # noqa: E402

from app import ai, budget, bugs, deploy, ecoflow, events, health, light_sensor, marstek, money, orders, power, repo, timeutil, voice  # noqa: E402
from app import bot as bot_module  # noqa: E402
from app.api import api  # noqa: E402
from app.catalog import import_catalog  # noqa: E402
from app.config import settings  # noqa: E402
from app.db import (ActionLog, AIUsage, EventParticipant, Item, PowerOutage, Recurring, Session, Transaction,  # noqa: E402
                    init_db)

bugs.IMAGES = TMP / "bug_screens"
bot_module.ALBUM_WAIT_SECONDS = 0.3


# ---------- Підроблений Claude ----------

class FakeClaude:
    """Повертає наперед задані виклики інструментів і запам'ятовує, що йому надіслали."""

    def __init__(self):
        self.script: list[list[tuple[str, dict]]] = []
        self.calls: list[dict] = []
        self.messages = self

    def expect(self, *actions: tuple[str, dict]):
        self.script.append(list(actions))

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        actions = self.script.pop(0) if self.script else [("reply", {"text": "ok"})]
        return types.SimpleNamespace(
            content=[types.SimpleNamespace(type="tool_use", name=n, input=i) for n, i in actions],
            usage=types.SimpleNamespace(input_tokens=1800, output_tokens=150),
        )

    def last_prompt_text(self) -> str:
        content = self.calls[-1]["messages"][0]["content"]
        return " ".join(c.get("text", "") for c in content if isinstance(c, dict))


claude = FakeClaude()
ai.client = claude


# ---------- Підроблений Telegram ----------

class FakeSession(BaseSession):
    def __init__(self):
        super().__init__()
        self.sent = []
        self.next_id = 5000

    async def make_request(self, bot, method, timeout=None):
        self.sent.append(method)
        name = type(method).__name__
        if name in ("SendMessage", "SendPhoto"):
            self.next_id += 1
            return Message.model_validate({
                "message_id": self.next_id, "date": int(time.time()),
                "chat": {"id": method.chat_id, "type": "private"},
                "from": {"id": 123456789, "is_bot": True, "first_name": "Bot"},
                "text": getattr(method, "text", None) or "",
            }, context={"bot": bot})
        if name == "GetFile":
            return File(file_id=method.file_id, file_unique_id="u-" + method.file_id, file_path="photos/p.jpg")
        return True

    async def stream_content(self, url, headers=None, timeout=30, chunk_size=65536, raise_for_status=True):
        yield b"\xff\xd8\xff fake jpeg"

    async def close(self):
        pass

    def texts_to(self, chat_id) -> list[str]:
        return [m.text for m in self.sent if type(m).__name__ == "SendMessage" and m.chat_id == chat_id]

    def reset(self):
        self.sent.clear()


tg = FakeSession()
bot = bot_module.bot
bot.session = tg
dp = bot_module.dp

_update_id = 0
_message_id = 0


def _next(counter: str) -> int:
    globals()[counter] += 1
    return globals()[counter]


def msg(tg_id: int, **fields) -> dict:
    return {
        "message_id": _next("_message_id"), "date": int(time.time()),
        "chat": {"id": tg_id, "type": "private"},
        "from": {"id": tg_id, "is_bot": False, "first_name": "Олег" if tg_id == A_TG else "Оля"},
        **fields,
    }


async def send(message: dict) -> None:
    update = Update.model_validate({"update_id": _next("_update_id"), "message": message}, context={"bot": bot})
    await dp.feed_update(bot, update)


async def press(tg_id: int, data: str, text: str = "відповідь бота") -> None:
    update = Update.model_validate({
        "update_id": _next("_update_id"),
        "callback_query": {
            "id": str(_next("_update_id")), "chat_instance": "1", "data": data,
            "from": {"id": tg_id, "is_bot": False, "first_name": "Олег"},
            "message": {"message_id": _next("_message_id"), "date": int(time.time()),
                        "chat": {"id": tg_id, "type": "private"}, "text": text,
                        "from": {"id": 123456789, "is_bot": True, "first_name": "Bot"}},
        },
    }, context={"bot": bot})
    await dp.feed_update(bot, update)


def buttons_of(method) -> list[tuple[str, str]]:
    markup = getattr(method, "reply_markup", None)
    if not markup:
        return []
    return [(b.text, b.callback_data) for row in markup.inline_keyboard for b in row]


# ---------- Mini App ----------

def init_data(tg_id: int, name: str, token: str = BOT_TOKEN) -> str:
    """initData, підписаний так само, як це робить Telegram."""
    fields = {
        "auth_date": str(int(time.time())), "query_id": "AAH",
        "user": json.dumps({"id": tg_id, "first_name": name}, separators=(",", ":"), ensure_ascii=False),
    }
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urllib.parse.urlencode(fields)


def client(tg_id: int | None = A_TG, name: str = "Олег") -> httpx.AsyncClient:
    headers = {"X-Init-Data": init_data(tg_id, name)} if tg_id else {}
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://t", headers=headers)


A = lambda: client(A_TG, "Олег")  # noqa: E731
B = lambda: client(B_TG, "Оля")  # noqa: E731


async def user(tg_id: int):
    return await repo.get_or_create_user(tg_id, "Олег" if tg_id == A_TG else "Оля")


# ======================================================================
#                                ТЕСТИ
# ======================================================================

async def test_mini_app_page_and_auth():
    async with client(None) as c:
        page = await c.get("/")
        assert page.status_code == 200 and "{{v}}" not in page.text, "сторінка без мітки версії"
        assert (await c.get("/static/js/core.js")).status_code == 200
        assert (await c.get("/api/me")).status_code == 422, "без initData має бути відмова"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://t",
                                 headers={"X-Init-Data": init_data(A_TG, "X", token="1:WRONG")}) as c:
        assert (await c.get("/api/me")).status_code == 401, "підроблений підпис"
    async with client(OUTSIDER_TG, "Чужий") as c:
        assert (await c.get("/api/me")).status_code == 403, "чужий Telegram ID"
    async with A() as c:
        assert (await c.get("/api/me")).json()["first_name"] == "Олег"


async def test_cart_duplicates_and_stock():
    async with A() as c:
        assert (await c.post("/api/cart", json={"title": "молоко"})).json()["status"] == "added"
        again = (await c.post("/api/cart", json={"title": "  Молоко "})).json()
        assert again["status"] == "exists", again
        item_id = again["item"]["id"]
        await c.patch(f"/api/cart/{item_id}", json={"done": True})
        stock = (await c.get("/api/stock")).json()
        assert any(s["title"] == "Молоко" for s in stock), "куплене має потрапити на склад"
        assert (await c.post("/api/cart", json={"title": "молоко"})).json()["status"] == "restored"
        stock_id = next(s["id"] for s in stock if s["title"] == "Молоко")
        moved = (await c.post(f"/api/stock/{stock_id}/to-cart")).json()
        assert moved["status"] == "exists", "молоко вже знову в покупках"
        assert not any(s["title"] == "Молоко" for s in (await c.get("/api/stock")).json())
    async with B() as c:
        assert any(i["title"] == "Молоко" for i in (await c.get("/api/cart")).json()), "покупки спільні"


async def test_privacy_between_users():
    a = await user(A_TG)
    note, _ = await repo.save_item(a, {"type": "note", "title": "Секретна нотатка"})
    async with B() as c:
        for scope in ("mine", "shared"):
            items = (await c.get(f"/api/items?scope={scope}")).json()
            assert not any(i["id"] == note.id for i in items), f"Оля бачить приватне ({scope})"
        assert (await c.patch(f"/api/items/{note.id}/visibility", json={"shared": True})).status_code == 404
        assert (await c.delete(f"/api/items/{note.id}")).status_code == 404, "чуже приватне не видалити"
    async with A() as c:
        await c.patch(f"/api/items/{note.id}/visibility", json={"shared": True})
    async with B() as c:
        assert any(i["id"] == note.id for i in (await c.get("/api/items?scope=shared")).json())


async def test_recipe_book_and_search():
    async with A() as c:
        recipes = (await c.get("/api/recipes")).json()
        assert len(recipes) >= 300, f"книга рецептів: {len(recipes)}"
        borshch = next(r for r in recipes if r["title"].startswith("Борщ"))
        full = (await c.get(f"/api/recipes/{borshch['id']}")).json()
        assert full["steps"] and full["ingredients"]
        added = (await c.post(f"/api/recipes/{borshch['id']}/add-missing")).json()
        assert added["added"], "відсутнє мало піти в покупки"
    a = await user(A_TG)
    found, partial = await repo.find_recipes(a, "рецепт борщу з грибами", allow_partial=True)
    assert found and not partial and "гриб" in found[0][0].title.lower(), [r.title for r, _ in found]
    found, partial = await repo.find_recipes(a, "сирники з лососем та авокадо", allow_partial=True)
    assert not found or partial, "точного збігу бути не може"


async def test_orders_between_partners():
    tg.reset()
    async with A() as c:
        recipes = (await c.get("/api/recipes")).json()
        syrnyky = next(r for r in recipes if "Сирники" in r["title"])
        order = (await c.post("/api/orders", json={"recipe_id": syrnyky["id"], "when": "на вечерю"})).json()
        assert order["cook"] == "Оля"
        assert (await c.post(f"/api/orders/{order['id']}/status", json={"status": "accepted"})).status_code == 400, \
            "замовник не може сам прийняти своє замовлення"
    assert any("замовляє" in t for t in tg.texts_to(B_TG)), "Оля мала отримати сповіщення"

    b = await user(B_TG)
    egg, _ = await repo.add_stock(b, "Яйця", "10")
    async with B() as c:
        assert (await c.post(f"/api/orders/{order['id']}/status", json={"status": "accepted"})).status_code == 200
        used = (await c.get(f"/api/recipes/{syrnyky['id']}/used-stock")).json()
        assert any(u["id"] == egg.id for u in used), used
        done = (await c.post(f"/api/recipes/{syrnyky['id']}/cooked",
                             json={"finished_ids": [egg.id], "to_cart": True, "order_id": order["id"]})).json()
        assert done["finished"] == ["Яйця"]
        assert any(i["title"] == "Яйця" for i in (await c.get("/api/cart")).json())
    async with A() as c:
        history = (await c.get("/api/orders")).json()["history"]
        assert history and history[0]["status"] == "cooked"
    assert any("Смачного" in t for t in tg.texts_to(A_TG))


async def test_money_budgets_edit_recurring():
    today = timeutil.today()
    async with A() as c:
        tx = (await c.post("/api/money", json={"kind": "expense", "amount": 250, "category": "Транспорт",
                                               "note": "Таксі", "date": today.isoformat()})).json()
        await c.put("/api/money/budget", json={"category": "Транспорт", "amount": 300, "scope": "mine"})
        data = (await c.get("/api/money")).json()
        row = next(r for r in data["by_category"] if r["category"] == "Транспорт")
        assert row["amount_cents"] == 25000 and row["budget_cents"] == 30000
        edited = (await c.patch(f"/api/money/{tx['id']}", json={
            "kind": "expense", "amount": 320.5, "category": "Транспорт", "note": "Таксі нічне",
            "date": today.isoformat(), "shared": False})).json()
        assert edited["amount_cents"] == 32050
    async with B() as c:
        assert (await c.patch(f"/api/money/{tx['id']}", json={
            "kind": "expense", "amount": 1, "category": "Інше", "date": today.isoformat()})).status_code == 404, \
            "чужу операцію не можна редагувати"
    a = await user(A_TG)
    async with Session() as s:
        stored = await s.get(Transaction, tx["id"])
    warning = await money.budget_warning(a, stored)
    assert warning and "🚨" in warning, warning

    # Регулярна: записана сьогодні вручну — цього місяця не дублюється
    async with A() as c:
        await c.post("/api/money", json={"kind": "income", "amount": 30000, "category": "Зарплата",
                                         "date": today.isoformat(), "repeat": True})
    assert await money.run_recurring() == []
    # «Настав наступний місяць»: останній запуск — минулого місяця
    async with Session() as s:
        rule = (await s.scalars(select(Recurring))).first()
        rule.last_run = today.replace(day=1) - timedelta(days=1)
        await s.commit()
    created = await money.run_recurring()
    assert len(created) == 1 and created[0][1].amount_cents == 3_000_000
    assert await money.run_recurring() == [], "двічі за місяць не записується"


async def test_bot_start_and_outsider():
    tg.reset()
    await send(msg(OUTSIDER_TG, text="/start"))
    assert not tg.texts_to(OUTSIDER_TG), "чужому бот не відповідає"
    await send(msg(A_TG, text="/start"))
    assert tg.texts_to(A_TG) and "Привіт" in tg.texts_to(A_TG)[-1]


async def test_bot_text_and_undo():
    tg.reset()
    claude.expect(("save_items", {"items": [{"type": "purchase", "title": "Сир", "quantity": "2"},
                                            {"type": "idea", "title": "Маршрут на море", "project": "Відпустка"}]}))
    await send(msg(A_TG, text="купити два сири, ідея квест для табору"))
    reply = tg.sent[-1]
    assert "Сир" in reply.text and "Квест" in reply.text, reply.text
    undo = next(data for text, data in buttons_of(reply) if "Скасувати" in text)
    a = await user(A_TG)
    assert any(i.title == "Сир" for i in await repo.list_cart(a))
    await press(A_TG, undo, reply.text)
    assert not any(i.title == "Сир" for i in await repo.list_cart(a)), "«Скасувати» мало прибрати сир"


async def test_bot_bug_uses_no_ai_and_keeps_context():
    calls_before = len(claude.calls)
    tg.reset()
    await send(msg(A_TG, text="/bug бот записав не те"))
    assert len(claude.calls) == calls_before, "/bug не має йти до ШІ"
    assert "записано" in tg.texts_to(A_TG)[-1]
    bug = (await bugs.list_all())[0]
    assert bug.context and "квест" in bug.context["message"].lower(), bug.context
    assert any("save_items" in a for a in bug.context["actions"])

    await send(msg(A_TG, photo=[{"file_id": "ph1", "file_unique_id": "u1", "width": 800, "height": 600}],
                   caption="/bug кнопка не працює"))
    assert len(claude.calls) == calls_before, "скріншот з /bug не має йти до ШІ"
    shot = (await bugs.list_all())[0]
    assert shot.has_image and bugs.image_path(shot.id), "скріншот мав зберегтись"
    async with A() as c:
        assert (await c.get(f"/api/bugs/{shot.id}/image")).status_code == 200
        assert "#" in (await c.get("/api/bugs/export")).text
        assert (await c.get("/api/meta")).json()["show_bugs_tab"] is True

    # Оля може записати баг, але список бачить лише адміністратор (перший з ALLOWED_USER_IDS) —
    # йому бот одразу пересилає новий баг. Витрати на ШІ бачать обоє
    count = len(await bugs.list_all())
    tg.reset()
    await send(msg(B_TG, text="/bug не відкривається календар"))
    assert len(await bugs.list_all()) == count + 1 and "записано" in tg.texts_to(B_TG)[-1], tg.texts_to(B_TG)
    assert "/bugs" not in tg.texts_to(B_TG)[-1]
    assert any("Новий баг" in t and "не відкривається календар" in t for t in tg.texts_to(A_TG)), tg.texts_to(A_TG)
    await send(msg(B_TG, text="/bugs"))
    assert "#" not in tg.texts_to(B_TG)[-1] and "/calendar" in tg.texts_to(B_TG)[-1], "замість списку — підказка"
    await send(msg(B_TG, text="/usage"))
    assert "/calendar" not in tg.texts_to(B_TG)[-1], "витрати на ШІ, а не підказка"
    async with B() as c:
        assert (await c.get("/api/bugs")).status_code == 403
        assert (await c.get(f"/api/bugs/{shot.id}/image")).status_code == 403
        assert (await c.get("/api/meta")).json()["show_bugs_tab"] is False
        assert (await c.get("/api/usage")).status_code == 200


async def test_search_never_writes_stock():
    tg.reset()
    claude.expect(("find_recipes", {"query": "тост авокадо лосось"}),
                  ("save_items", {"items": [{"type": "stock", "title": "Авокадо"}, {"type": "stock", "title": "Лосось"}]}))
    await send(msg(A_TG, text="тост з авокадо та лососем"))
    a = await user(A_TG)
    titles = [i.title for i in await repo.list_stock(a)]
    assert "Авокадо" not in titles and "Лосось" not in titles, titles


async def test_forwarded_channel_post_becomes_event():
    tg.reset()
    post = ("ДахаБраха в Києві! 🎶\nЦієї суботи, 19:00, Палац «Україна», вул. Велика Васильківська, 103.\n"
            "Квитки тут")
    link_offset = len(post) - len("Квитки тут")
    published = timeutil.today()
    saturday = published + timedelta(days=(5 - published.weekday()) % 7)
    claude.expect(
        ("save_items", {"items": [{
            "type": "event", "title": "Концерт ДахаБраха", "category": "Відпочинок",
            "event_date": saturday.isoformat(), "event_time": "19:00", "place": "Палац «Україна»",
            "address": "вул. Велика Васильківська, 103", "url": "https://tickets.example/dakha",
            "body": "Квитки від 600 грн"}]}),
        ("record_money", {"entries": [{"kind": "expense", "amount": 600, "category": "Розваги"}]}),
    )
    await send(msg(A_TG, text=post,
                   entities=[{"type": "text_link", "offset": link_offset, "length": 10,
                              "url": "https://tickets.example/dakha"}],
                   forward_origin={"type": "channel", "date": int(time.time()), "message_id": 555,
                                   "chat": {"id": -1001, "type": "channel", "title": "Київ Афіша",
                                            "username": "kyiv_afisha"}}))
    prompt = claude.last_prompt_text()
    assert "[Forwarded post]" in prompt and f"Published: {published.isoformat()}" in prompt, prompt[:300]
    assert "https://tickets.example/dakha" in prompt, "приховане посилання з тексту мало потрапити до ШІ"

    a = await user(A_TG)
    events = await repo.list_items(a, "mine", "event")
    assert events, "подія не збереглась"
    data = events[0].data
    assert data["event_date"] == saturday.isoformat() and data["event_time"] == "19:00"
    assert data["place"] == "Палац «Україна»" and data["source"] == "канал «Київ Афіша»"
    assert data["source_link"] == "https://t.me/kyiv_afisha/555"
    async with Session() as s:
        assert not (await s.scalars(select(Transaction).where(Transaction.amount_cents == 60000))).first(), \
            "з пересланого допису не можна записувати витрати"
    reply = tg.texts_to(A_TG)[-1]
    assert "📨 З: канал «Київ Афіша»" in reply and "🗓" in reply and "📍 Палац" in reply, reply

    async with A() as c:
        card = next(i for i in (await c.get("/api/items?scope=mine&type=event")).json() if i["id"] == events[0].id)
        assert card["details"].startswith("🗓") and card["link"] == "https://tickets.example/dakha", card


async def test_invalid_dates_are_dropped():
    a = await user(A_TG)
    item, _ = await repo.save_item(a, {"type": "event", "title": "Щось", "event_date": "32.13.2026",
                                       "event_time": "25:99", "place": "Десь"})
    assert item.data == {"place": "Десь"}, item.data


async def test_forwarded_album_is_one_request():
    tg.reset()
    calls_before = len(claude.calls)
    claude.expect(("save_items", {"items": [{"type": "place", "title": "Кав'ярня «Зерно»",
                                             "address": "Київ, вул. Січових Стрільців, 5"}]}))
    origin = {"type": "channel", "date": int(time.time()), "message_id": 9,
              "chat": {"id": -1002, "type": "channel", "title": "Кава Київ"}}
    photo = lambda n: [{"file_id": f"alb{n}", "file_unique_id": f"ua{n}", "width": 1280, "height": 960}]  # noqa: E731
    await asyncio.gather(
        send(msg(A_TG, photo=photo(1), media_group_id="G1", forward_origin=origin)),
        send(msg(A_TG, photo=photo(2), media_group_id="G1", caption="Нова кав'ярня на Січових", forward_origin=origin)),
    )
    assert len(claude.calls) == calls_before + 1, "альбом має оброблятись одним запитом до ШІ"
    assert "Нова кав'ярня" in claude.last_prompt_text(), "підпис альбому мав потрапити до ШІ"
    images = [c for c in claude.calls[-1]["messages"][0]["content"] if c.get("type") == "image"]
    assert len(images) == 1, "у пересланому альбомі вистачає першого фото"


async def test_expense_for_partner():
    """«Оля заплатила 300 за таксі» з телефона Олега: витрата записується Олі, вона отримує сповіщення."""
    tg.reset()
    a, b = await user(A_TG), await user(B_TG)
    claude.expect(("record_money", {"entries": [{"kind": "expense", "amount": 300, "category": "Транспорт",
                                                 "note": "Таксі", "for_partner": True}]}))
    await send(msg(A_TG, text="добав витрату на Олю 300 таксі"))
    assert "Partner: Оля" in claude.calls[-1]["system"], "ШІ має знати ім'я партнера"
    reply = tg.texts_to(A_TG)[-1]
    assert "записав для: Оля" in reply, reply
    assert any("твою операцію" in t and "300" in t for t in tg.texts_to(B_TG)), "Оля має отримати сповіщення"
    async with Session() as s:
        tx = (await s.scalars(select(Transaction).where(Transaction.note == "Таксі")
                              .order_by(Transaction.id.desc()))).first()
    assert tx.owner_id == b.id and tx.owner_id != a.id, "витрата має бути Олиною"

    to_a = [m for m in tg.sent if type(m).__name__ == "SendMessage" and m.chat_id == A_TG][-1]
    undo = next(data for text, data in buttons_of(to_a) if "Скасувати" in text)
    await press(A_TG, undo)
    async with Session() as s:
        assert await s.get(Transaction, tx.id) is None, "«Скасувати» прибирає витрату, записану для партнера"


async def test_receipt_album_sends_all_photos_in_one_request():
    """Баг #2 (15.10): довгий чек трьома фото — ШІ бачив лише перше."""
    tg.reset()
    calls_before = len(claude.calls)
    claude.expect(("save_items", {"items": [{"type": "stock", "title": "Огірки"},
                                            {"type": "stock", "title": "Йогурт"}]}))
    photo = lambda n: [{"file_id": f"chk{n}", "file_unique_id": f"uchk{n}", "width": 600, "height": 1280}]  # noqa: E731
    await asyncio.gather(*(send(msg(A_TG, photo=photo(n), media_group_id="CHK")) for n in (1, 2, 3)))
    assert len(claude.calls) == calls_before + 1, "один чек — один запит до ШІ"
    content = claude.calls[-1]["messages"][0]["content"]
    assert len([c for c in content if c.get("type") == "image"]) == 3, "ШІ має бачити всі три фото"
    assert "3 photos sent together" in claude.last_prompt_text()


async def test_ai_budget_blocks_requests():
    async with Session() as s:
        s.add(AIUsage(user_id=None, day=timeutil.today(), kind="message",
                      input_tokens=10_000_000, output_tokens=0, cost_micro=6_000_000))
        await s.commit()
    tg.reset()
    calls_before = len(claude.calls)
    await send(msg(A_TG, text="купити хліб"))
    assert len(claude.calls) == calls_before, "при вичерпаному ліміті ШІ не викликається"
    assert "⏸" in tg.texts_to(A_TG)[-1]
    async with A() as c:
        assert (await c.post("/api/assistant", json={"text": "купити хліб"})).status_code == 429
    async with Session() as s:
        await s.execute(delete(AIUsage))
        await s.commit()


async def test_old_action_log_is_pruned():
    a = await user(A_TG)
    fresh = await repo.create_log(a, [])
    old = await repo.create_log(a, [])
    async with Session() as s:
        (await s.get(ActionLog, old)).created_at = timeutil.now() - timedelta(days=repo.LOG_KEEP_DAYS + 1)
        await s.commit()
    assert await repo.prune_logs() >= 1
    async with Session() as s:
        assert await s.get(ActionLog, old) is None and await s.get(ActionLog, fresh) is not None


async def test_undo_restores_finished_stock():
    a = await user(A_TG)
    await repo.add_stock(a, "Кава")
    results = await repo.finish_stock(a, ["кава"], to_cart=False)
    assert results[0]["removed"]
    log_id = await repo.create_log(a, [{"op": "removed", "snapshot": results[0]["removed"]}])
    await repo.undo_log(a, log_id)
    assert any(i.title == "Кава" for i in await repo.list_stock(a)), "«Скасувати» мало повернути каву"


# ---------- Події, календар, нагадування ----------

_real_now, _real_today = timeutil.now, timeutil.today


def set_clock(moment: datetime | None) -> None:
    """Підміняє «зараз» для всього бота; None — повертає справжній час."""
    if moment is None:
        timeutil.now, timeutil.today = _real_now, _real_today
    else:
        timeutil.now, timeutil.today = (lambda: moment), (lambda: moment.date())


async def get_feed(token: str) -> httpx.Response:
    async with client(None) as c:
        return await c.get(f"/cal/{token}.ics")


def callbacks(method) -> dict[str, str]:
    return {text: data for text, data in buttons_of(method) if data}


async def test_event_invite_calendar_and_privacy():
    a, b = await user(A_TG), await user(B_TG)
    day = timeutil.today() + timedelta(days=5)
    event, _ = await repo.save_item(a, {"type": "event", "title": "Концерт у Палаці", "event_date": day.isoformat(),
                                        "event_time": "19:00", "place": "Палац «Україна»"})
    secret, _ = await repo.save_item(a, {"type": "event", "title": "Сюрприз для Олі",
                                         "event_date": day.isoformat()})
    a_token, b_token = await events.calendar_token(a), await events.calendar_token(b)

    a_feed = (await get_feed(a_token)).text
    assert a_feed.startswith("BEGIN:VCALENDAR") and "SUMMARY:Концерт у Палаці" in a_feed
    utc_start = datetime.combine(day, datetime.min.time().replace(hour=19)).replace(
        tzinfo=timeutil.KYIV).astimezone(timeutil.UTC).strftime("%Y%m%dT%H%M%SZ")
    assert f"DTSTART:{utc_start}" in a_feed, "час події має бути в UTC з урахуванням Києва"
    assert f"DTSTART;VALUE=DATE:{day:%Y%m%d}" in a_feed, "подія без часу — на весь день"
    assert "Концерт" not in (await get_feed(b_token)).text, "Оля ще не запрошена"

    tg.reset()
    async with A() as c:
        res = (await c.post(f"/api/events/{event.id}/invite")).json()
    assert res["status"] == "invited"
    invite = next(m for m in tg.sent if type(m).__name__ == "SendMessage" and m.chat_id == B_TG)
    assert "пропонує" in invite.text and "Палац" in invite.text, invite.text
    await press(B_TG, callbacks(invite)["✅ Йду теж"], invite.text)
    assert any("йде з тобою" in t for t in tg.texts_to(A_TG)), "Олег мав дізнатись, що Оля йде"

    b_feed = (await get_feed(b_token)).text
    assert "Концерт у Палаці" in b_feed and "Сюрприз" not in b_feed, "в Олин календар — лише прийняте"

    async with client(None) as c:
        iphone = await c.get(f"/cal/add/{event.id}?t={b_token}",
                             headers={"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)"})
        assert iphone.headers["content-type"].startswith("text/html"), "iPhone: сторінка з кнопкою, а не файл"
        assert "x-safari-https://" in iphone.text and f"/cal/ics/{event.id}?t=" in iphone.text
        ics = await c.get(f"/cal/ics/{event.id}?t={b_token}")
        assert ics.headers["content-type"].startswith("text/calendar") and "BEGIN:VEVENT" in ics.text
        assert "inline" in ics.headers["content-disposition"]
        assert (await c.get(f"/cal/ics/{event.id}?t=wrong")).status_code == 404
        assert (await c.get(f"/cal/ics/{secret.id}?t={b_token}")).status_code == 404, "чужа приватна подія"
        android = await c.get(f"/cal/add/{event.id}?t={a_token}", headers={"User-Agent": "Mozilla/5.0 (Linux; Android 14)"})
        assert android.status_code in (302, 307) and "calendar.google.com" in android.headers["location"]
        assert "ctz=Europe%2FKyiv" in android.headers["location"]
        assert (await c.get(f"/cal/add/{secret.id}?t={b_token}")).status_code == 404, "чужа приватна подія"
        page = await c.get(f"/cal/subscribe/{b_token}")
        assert page.status_code == 200 and "webcal://" in page.text

    new_token = await events.calendar_token(b, rotate=True)
    assert (await get_feed(b_token)).status_code == 404, "старе посилання має перестати працювати"
    assert (await get_feed(new_token)).status_code == 200

    async with B() as c:
        await c.post(f"/api/events/{event.id}/respond", json={"going": False})
    assert "Концерт у Палаці" not in (await get_feed(new_token)).text, "відмова прибирає з календаря"
    assert any("не зможе" in t for t in tg.texts_to(A_TG))

    async with A() as c:
        card = next(i for i in (await c.get("/api/items?scope=shared&type=event")).json() if i["id"] == event.id)
        assert card["event"]["me"] == "going" and card["event"]["partner"] == "declined", card["event"]
        await c.delete(f"/api/items/{event.id}")
    assert not await events.participants(event.id), "учасники видаляються разом з подією"
    assert "Концерт у Палаці" not in (await get_feed(a_token)).text, "видалена подія зникає з календаря"


async def test_event_reminders_timing():
    a, b = await user(A_TG), await user(B_TG)
    start = datetime(2030, 3, 9, 19, 0)  # субота
    try:
        set_clock(datetime(2030, 3, 5, 9, 0))
        event, _ = await repo.save_item(a, {"type": "event", "title": "Вистава", "event_date": "2030-03-09",
                                            "event_time": "19:00", "place": "Театр Франка"})
        await events.invite(event, a)

        async def tick(moment: datetime) -> list[str]:
            set_clock(moment)
            tg.reset()
            await events.send_reminders()
            return [m.text for m in tg.sent if type(m).__name__ == "SendMessage"]

        assert await tick(datetime(2030, 3, 7, 9, 59)) == [], "ще рано"
        sent = await tick(datetime(2030, 3, 7, 10, 0))
        assert any(t.startswith("🗓 Післязавтра") and "Вистава" in t for t in sent), sent
        assert any(t.startswith("📅 Нагадую") for t in sent), "разове нагадування Олі про пропозицію"
        assert await tick(datetime(2030, 3, 7, 12, 0)) == [], "без повторів"
        sent = await tick(datetime(2030, 3, 8, 10, 5))
        assert len(sent) == 1 and sent[0].startswith("🗓 Завтра о 19:00"), sent

        mute = next(m for m in tg.sent if type(m).__name__ == "SendMessage")
        await press(A_TG, callbacks(mute)["🔕 Не нагадувати"], mute.text)
        assert await tick(start - timedelta(hours=3)) == [], "після «Не нагадувати» тиша"

        # Тихі години: подія о 08:30, «за 3 години» припадає на ніч — надсилаємо о 08:00
        set_clock(datetime(2030, 3, 5, 9, 0))
        early, _ = await repo.save_item(a, {"type": "event", "title": "Ранкова пробіжка", "event_date": "2030-03-12",
                                            "event_time": "08:30"})
        await tick(datetime(2030, 3, 11, 10, 0))
        assert await tick(datetime(2030, 3, 12, 6, 0)) == [], "уночі не нагадуємо"
        sent = await tick(datetime(2030, 3, 12, 8, 0))
        assert sent and "через 1 год" in sent[0], sent

        # Подія, додана за дві години до початку: «прострочені» нагадування не сиплються одразу
        set_clock(datetime(2030, 3, 13, 18, 0))
        await repo.save_item(a, {"type": "event", "title": "Кіно", "event_date": "2030-03-13", "event_time": "20:00"})
        assert await tick(datetime(2030, 3, 13, 18, 5)) == []
    finally:
        set_clock(None)
        async with Session() as s:  # прибираємо події з 2030 року, щоб не заважали іншим тестам
            for item in await s.scalars(select(Item).where(Item.type == "event")):
                if (item.data or {}).get("event_date", "").startswith("2030"):
                    await s.execute(events.forget_statement(item.id))
                    await s.delete(item)
            await s.commit()


async def test_old_events_get_participants():
    a = await user(A_TG)
    async with Session() as s:
        item = Item(owner_id=a.id, type="event", title="Стара подія", visibility="private",
                    data={"event_date": (timeutil.today() + timedelta(days=3)).isoformat()})
        s.add(item)
        await s.commit()
    assert await events.backfill() >= 1
    assert (await events.status_of(item.id, a.id)).status == "going"


async def test_commands_never_reach_ai():
    tg.reset()
    calls_before = len(claude.calls)
    await send(msg(A_TG, text="/calendar"))
    await send(msg(A_TG, text="/щосьневідоме"))
    assert len(claude.calls) == calls_before, "команди не мають іти до ШІ"
    calendar_reply = tg.sent[-2]
    assert any("/cal/subscribe/" in (b.url or "") for row in calendar_reply.reply_markup.inline_keyboard for b in row)


async def test_saved_event_offers_calendar_and_invite():
    tg.reset()
    day = (timeutil.today() + timedelta(days=4)).isoformat()
    claude.expect(("save_items", {"items": [{"type": "event", "title": "Виставка", "event_date": day,
                                             "place": "Мистецький Арсенал"}]}))
    await send(msg(A_TG, text="виставка в Арсеналі через 4 дні"))
    texts = [text for text, _ in buttons_of(tg.sent[-1])]
    assert "📅 В календар" in texts and any(t.startswith("👥 Запропонувати") for t in texts), texts


def voice_msg(tg_id: int, duration: int = 4) -> dict:
    return msg(tg_id, voice={"file_id": f"voice-{_message_id}", "file_unique_id": f"uv-{_message_id}",
                             "duration": duration, "mime_type": "audio/ogg", "file_size": 9000})


def fake_voice(text: str | None):
    """Підміняє розпізнавання: тестам не потрібні ні faster-whisper, ні модель."""
    async def transcribe(audio: bytes) -> str:
        transcribe.heard.append(audio)
        return text
    transcribe.heard = []
    voice.available = lambda: text is not None
    voice.transcribe = transcribe
    return transcribe


async def test_voice_becomes_text_for_ai():
    tg.reset()
    heard = fake_voice("купити молоко і хліб")
    claude.expect(("save_items", {"items": [{"type": "purchase", "title": "Молоко"},
                                            {"type": "purchase", "title": "Хліб"}]}))
    await send(voice_msg(A_TG))
    assert heard.heard, "аудіо мало дійти до розпізнавання"
    assert "купити молоко і хліб" in claude.last_prompt_text(), claude.last_prompt_text()
    edits = [m.text for m in tg.sent if type(m).__name__ == "EditMessageText"]
    assert any("купити молоко і хліб" in t for t in edits), "користувач має бачити, що розчув бот"
    assert "Молоко" in tg.sent[-1].text, tg.sent[-1].text
    titles = [i.title for i in await repo.list_cart(await user(A_TG))]
    assert "Молоко" in titles and "Хліб" in titles, titles


async def test_receipt_photo_goes_to_stock_even_if_ai_says_finished():
    """Баг 15.10: чек з OK Wine — ШІ вибрав «закінчилось», і вино не потрапило на склад."""
    tg.reset()
    claude.expect(("stock_finished", {"titles": ["Вино Sweet As Moscato", "Банан"], "add_to_cart": False}),
                  ("record_money", {"entries": [{"kind": "expense", "amount": 1106, "category": "Продукти"}]}))
    await send(msg(A_TG, photo=[{"file_id": "rc1", "file_unique_id": "urc1", "width": 600, "height": 1280}]))
    stock = [i.title for i in await repo.list_stock(await user(A_TG))]
    assert "Вино Sweet As Moscato" in stock and "Банан" in stock, stock
    assert "на складі не було" not in tg.sent[-1].text, tg.sent[-1].text


async def last_tx(tg_id: int) -> Transaction:
    async with Session() as s:
        return await s.scalar(select(Transaction).where(Transaction.owner_id == (await user(tg_id)).id)
                              .order_by(Transaction.id.desc()))


async def test_receipt_expense_keeps_products():
    """Олег 18.12: у витраті з чека видно лише суму й магазин — хочу бачити, що купили."""
    tg.reset()
    claude.expect(("save_items", {"items": [{"type": "stock", "title": "Хліб"}]}),
                  ("record_money", {"entries": [{"kind": "expense", "amount": 153.03, "category": "Продукти",
                                                 "note": "Фора, вул. Черчилля 33/10",
                                                 "items": [{"name": "Хліб", "price": "32,50",
                                                            "group": "Хліб і випічка"},
                                                           {"name": "  Сир   кисломолочний "},
                                                           {"price": 5}]}]}))
    await send(msg(A_TG, photo=[{"file_id": "rc2", "file_unique_id": "urc2", "width": 600, "height": 1280}]))
    tx = receipt = await last_tx(A_TG)
    assert tx.items == [{"name": "Хліб", "price_cents": 3250, "group": "Хліб і випічка"},
                        {"name": "Сир кисломолочний", "price_cents": None, "group": "Інше"}], tx.items

    # ШІ забув товари у витраті — беремо ті, що з цього ж фото пішли на склад
    claude.expect(("save_items", {"items": [{"type": "stock", "title": "Молоко"},
                                            {"type": "purchase", "title": "Сіль"}]}),
                  ("record_money", {"entries": [{"kind": "expense", "amount": 60, "category": "Продукти"}]}))
    await send(msg(A_TG, photo=[{"file_id": "rc3", "file_unique_id": "urc3", "width": 600, "height": 1280}]))
    tx = await last_tx(A_TG)
    assert tx.items == [{"name": "Молоко", "price_cents": None, "group": "Інше"}], tx.items

    # Звичайна витрата текстом — без товарів, і в Mini App порожній список
    claude.expect(("save_items", {"items": [{"type": "stock", "title": "Кава"}]}),
                  ("record_money", {"entries": [{"kind": "expense", "amount": 85, "category": "Продукти"}]}))
    await send(msg(A_TG, text="купив каву 85"))
    tx = await last_tx(A_TG)
    assert tx.items is None
    month = tx.occurred_on.strftime("%Y-%m")
    async with A() as c:
        data = (await c.get(f"/api/money?scope=mine&month={month}")).json()
    by_id = {t["id"]: t for t in data["transactions"]}
    assert by_id[tx.id]["items"] == [] and len(by_id[receipt.id]["items"]) == 2, by_id

    # «Що купували»: групи з сумами і пошук товару за весь час
    groups = {g["group"]: g for g in data["purchase_groups"]}
    assert groups["Хліб і випічка"]["amount_cents"] >= 3250 and groups["Інше"]["count"] >= 2, groups
    bread = [p for p in data["purchases"] if p["name"] == "Хліб"][0]
    assert bread["store"] == "Фора, вул. Черчилля 33/10" and bread["icon"] == "🥖", bread
    async with A() as c:
        found = (await c.get("/api/purchases", params={"q": "ХЛІБ"})).json()
        assert [p["name"] for p in found] == ["Хліб"], found
        assert (await c.get("/api/purchases", params={"q": "ананас"})).json() == []
    async with B() as c:
        assert (await c.get("/api/purchases", params={"q": "хліб"})).json() == [], "чужі особисті чеки не видно"


async def test_follow_up_sees_previous_exchange_and_saves_before_finishing():
    """Баг 15.10: «ти забув додати вино, одну пляшку вже випили» — бот не знав, про яке вино мова,
    і спершу списував, а потім додавав: випите вино лишилось на складі й потрапило в покупки."""
    tg.reset()
    claude.expect(("reply", {"text": "Записав витрату в OK Wine"}))
    await send(msg(A_TG, text="чек з ок вайн 1106"))
    claude.expect(("stock_finished", {"titles": ["Вино Pinot Noir Rothschild"], "add_to_cart": False}),
                  ("save_items", {"items": [{"type": "stock", "title": "Вино Pinot Noir Rothschild"},
                                            {"type": "stock", "title": "Вино A Pasito Lento"}]}))
    await send(msg(A_TG, text="ти забув додати вино на склад, одну пляшку Pinot Noir вже випили"))
    prompt = claude.last_prompt_text()
    assert "[Previous exchange]" in prompt and "Записав витрату в OK Wine" in prompt, prompt
    a = await user(A_TG)
    stock = [i.title for i in await repo.list_stock(a)]
    assert "Вино A Pasito Lento" in stock and "Вино Pinot Noir Rothschild" not in stock, stock
    assert not any("Pinot" in i.title for i in await repo.list_cart(a)), "випите вино не купуємо"


async def test_voice_language_is_ukrainian_or_russian():
    assert voice.pick_language("uk", [("uk", 0.9), ("ru", 0.1)], ["uk", "ru"]) == "uk"
    assert voice.pick_language("be", [("be", 0.35), ("ru", 0.6)], ["uk", "ru"]) == "ru", "білоруська — найближча дозволена"
    assert voice.pick_language("bg", [("bg", 0.9)], ["uk", "ru"]) == "uk", "без даних — перша зі списку"
    assert voice.pick_language("ru", [("ru", 0.4), ("uk", 0.35)], ["uk", "ru"]) == "uk", "вагається — основна мова"
    assert voice.pick_language("ru", [("ru", 0.78)], ["uk", "ru"]) == "ru"


async def test_voice_without_speech_or_setup_uses_no_ai():
    calls_before = len(claude.calls)
    tg.reset()
    fake_voice("")  # тиша
    await send(voice_msg(A_TG))
    assert any("Не розчув" in m.text for m in tg.sent if type(m).__name__ == "EditMessageText")
    tg.reset()
    heard = fake_voice("щось")
    await send(voice_msg(A_TG, duration=voice.MAX_SECONDS + 1))
    assert not heard.heard and "Задовге" in tg.texts_to(A_TG)[-1]
    tg.reset()
    fake_voice(None)  # faster-whisper не встановлено
    await send(voice_msg(A_TG))
    assert "faster-whisper" in tg.texts_to(A_TG)[-1]
    assert len(claude.calls) == calls_before, "без тексту ШІ не викликаємо"


async def test_crash_marker_tells_power_loss_from_clean_stop():
    marker = TMP / "marker-test"
    assert health.previous_was_clean(marker), "перший запуск, маркера ще нема — не аварія"
    health.mark(health.RUNNING, marker)
    assert not health.previous_was_clean(marker), "бот працював і не встиг записати зупинку — зникло світло"
    health.mark(health.STOPPED, marker)
    assert health.previous_was_clean(marker), "systemctl stop/restart"
    assert "аварійного" in health.startup_text(False)
    assert "аварійного" not in health.startup_text(True) and health.startup_text(True).startswith("🟢 Сервер увімкнувся")


async def test_startup_and_shutdown_notify_and_move_marker():
    saved = settings.notify_chat_ids
    settings.notify_chat_ids = f" {A_TG}, не-id ,{B_TG},"
    health.MARKER.unlink(missing_ok=True)
    try:
        tg.reset()
        await health.on_startup(health.previous_was_clean())
        assert tg.texts_to(A_TG) == [health.startup_text(True)] and tg.texts_to(B_TG) == [health.startup_text(True)]
        assert not health.previous_was_clean(), "після старту маркер каже «працює»"
        tg.reset()
        await health.on_shutdown()
        assert tg.texts_to(A_TG) == ["🔴 Бот зупиняється"] and tg.texts_to(B_TG) == ["🔴 Бот зупиняється"]
        assert health.previous_was_clean()
        settings.notify_chat_ids = ""
        tg.reset()
        await health.on_startup(True)
        assert not tg.sent, "отримувачів нема — нікому не пишемо"
    finally:
        settings.notify_chat_ids = saved
        health.MARKER.unlink(missing_ok=True)


async def test_healthcheck_errors_never_crash_bot():
    def broken(request):
        raise httpx.ConnectError("нема інтернету")

    hits = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(broken)) as client:
        assert await health.ping(client, "https://hc.example/ping") is False
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(500))) as client:
        assert await health.ping(client, "https://hc.example/ping") is False
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: hits.append(r) or httpx.Response(200))) as client:
        assert await health.ping(client, "https://hc.example/ping") is True
    assert hits[0].method == "GET"
    saved = settings.healthcheck_url
    settings.healthcheck_url = ""
    try:
        await asyncio.wait_for(health.healthcheck_loop(), 1)  # порожня адреса — одразу виходить
    finally:
        settings.healthcheck_url = saved


# ---------- Світло ----------

def station(soc: int, grid: bool, at: datetime, remain: int | None = 300, min_dsg: int | None = 10,
            input_watts: int | None = None, battery_out: int | None = None):
    """Показ станції: без світла батарея віддає споживання (60 Вт)."""
    battery_out = (0 if grid else 60) if battery_out is None else battery_out
    return power.Status(soc=soc, input_watts=(120 if grid else 0) if input_watts is None else input_watts,
                        output_watts=60, grid_on=grid, discharging=battery_out >= 5, at=at,
                        remain_minutes=remain, min_dsg_soc=min_dsg)


async def blackout(m, soc: int, at: datetime, **kwargs) -> datetime:
    """Відключення з початком at: ознака тримається 5 хвилин. Повертає час останнього показу."""
    await m.handle(station(soc, False, at, **kwargs))
    await m.handle(station(soc, False, at + power.OUTAGE_CONFIRM, **kwargs))
    return at + power.OUTAGE_CONFIRM


class FakeSource:
    """Станція для тестів: віддає заданий показ або кидає виняток, як станція, що не відповідає."""
    name = "Тестова"

    def __init__(self, status=None):
        self.status = status

    async def fetch(self):
        if isinstance(self.status, Exception):
            raise self.status
        return self.status


class PowerSetup:
    """Тестова станція, налаштування і чиста таблиця відключень на час тесту."""

    def __init__(self, source=None, **overrides):
        self.source = source or FakeSource()
        # router_host="" — тести не ходять у справжню мережу; перевірку роутера тестуємо окремо
        self.overrides = {**dict(notify_chat_ids=str(A_TG), power_shutdown_enabled=False, router_host=""),
                          **overrides}

    async def __aenter__(self):
        self.saved_source, power.source = power.source, self.source
        self.saved = {k: getattr(settings, k) for k in self.overrides}
        for k, v in self.overrides.items():
            setattr(settings, k, v)
        async with Session() as s:
            await s.execute(delete(PowerOutage))
            await s.commit()
        tg.reset()

    async def __aexit__(self, *exc):
        power.source = self.saved_source
        for k, v in self.saved.items():
            setattr(settings, k, v)


async def outages() -> list[PowerOutage]:
    async with Session() as s:
        return list(await s.scalars(select(PowerOutage).order_by(PowerOutage.id)))


async def test_power_alerts_reach_partner_without_technical_details():
    """Олег 18.12: сповіщення про світло мають приходити й Олі, але без технічних подробиць."""
    t = datetime(2026, 10, 19, 14, 0)
    minute = timedelta(minutes=1)
    async with PowerSetup():
        m = power.Monitor()
        await m.handle(station(90, True, t))
        for i in range(1, 7):
            await m.handle(station(89, False, t + i * minute))
        assert tg.texts_to(A_TG) == tg.texts_to(B_TG) and tg.texts_to(B_TG)[0].startswith("⚡ Світло зникло")
        tg.reset()
        await m.handle(station(5, False, t + 60 * minute))
        assert tg.texts_to(B_TG) == ["🟥 Критичний заряд станції: 5%"], tg.texts_to(B_TG)
        assert "POWER_SHUTDOWN_ENABLED" in tg.texts_to(A_TG)[0], tg.texts_to(A_TG)
    async with PowerSetup(notify_chat_ids=""):
        m = power.Monitor()
        await m.handle(station(90, True, t))
        for i in range(1, 7):
            await m.handle(station(89, False, t + i * minute))
        assert not tg.sent, "NOTIFY_CHAT_IDS порожній (тестовий бот) — нікому не пишемо"


async def test_power_disabled_without_source():
    saved, power.source = power.source, None
    try:
        assert not power.enabled()
        await asyncio.wait_for(power.power_loop(), 1)  # без станції — одразу виходить
        tg.reset()
        await send(msg(A_TG, text="/power"))
        assert "не налаштовано" in tg.texts_to(A_TG)[-1]
    finally:
        power.source = saved


async def test_power_outage_warnings_and_return():
    t = datetime(2026, 10, 19, 14, 0)
    minute = timedelta(minutes=1)
    async with PowerSetup():
        m = power.Monitor()
        await m.handle(station(90, True, t))
        assert not tg.sent and not await outages(), "світло є — мовчимо"
        await m.handle(station(90, False, t + minute))
        assert not tg.sent, "одне опитування без світла — може бути мигання"
        await m.handle(station(90, True, t + 2 * minute))
        for i in range(3, 8):
            await m.handle(station(89, False, t + i * minute))
        assert not tg.sent, "4 хвилини без світла — ще рано"
        await m.handle(station(89, False, t + 8 * minute))
        texts = tg.texts_to(A_TG)
        assert texts == ["⚡ Світло зникло о 14:03\n🔋 Заряд 89%, вистачить приблизно на 5 год 0 хв"], texts
        [outage] = await outages()
        assert outage.started_at == t + 3 * minute and outage.ended_at is None and outage.soc_start == 89

        tg.reset()
        await m.handle(station(31, False, t + 60 * minute))
        await m.handle(station(30, False, t + 61 * minute))
        await m.handle(station(29, False, t + 62 * minute))
        assert tg.texts_to(A_TG) == ["🪫 Заряд станції 30%, вистачить приблизно на 5 год 0 хв"]

        # Бот перезапустився: попередження не повторюються, нового відключення нема
        tg.reset()
        m = power.Monitor()
        await m.handle(station(28, False, t + 63 * minute))
        await m.handle(station(14, False, t + 90 * minute))
        assert tg.texts_to(A_TG) == ["🪫 Заряд станції 14%, вистачить приблизно на 5 год 0 хв"]
        assert len(await outages()) == 1

        tg.reset()
        await m.handle(station(14, True, t + 130 * minute))
        await m.handle(station(15, True, t + 131 * minute))
        assert tg.texts_to(A_TG) == ["💡 Світло з'явилось, не було 2 год 7 хв\n🔋 Заряд 15%"]
        [outage] = await outages()
        assert outage.ended_at == t + 130 * minute and outage.soc_end == 15 and outage.warned == [30, 15]


async def test_power_flicker_is_not_outage():
    """Мале навантаження, світло є: вхід мигає між 0 і ~20 Вт, біля ліміту 90 % батарея то стоїть, то
    трохи віддає. Жодного «світло зникло»."""
    t = datetime(2026, 10, 20, 5, 0)
    half = timedelta(seconds=30)
    async with PowerSetup():
        m = power.Monitor()
        await m.handle(station(90, True, t, input_watts=20))
        # 0 Вт і розряд на 4,5 хвилини, потім знову 17 Вт — і так годину
        for cycle in range(6):
            start = t + cycle * 10 * timedelta(minutes=1)
            for i in range(1, 10):
                await m.handle(station(90, False, start + i * half))
            await m.handle(station(90, True, start + 10 * half, input_watts=17))
        # 0 Вт на вході, а батарея стоїть на ліміті (шум 0–2 Вт, як у діагностиці) — це не відключення
        for i in range(30):
            await m.handle(station(90, False, t + timedelta(hours=1) + i * half, battery_out=i % 3))
        # Ознака відключення 6 хвилин, але заряд зріс 88 → 89: станція заряджається, світло є
        late = t + timedelta(hours=2)
        for i in range(13):
            await m.handle(station(88 if i < 6 else 89, False, late + i * half))
        assert not tg.sent and not await outages() and m.grid is True


async def test_power_charge_rising_means_power_is_back():
    """Вхід застряг на 0 (наприклад, старий знімок), але заряд росте — світло є."""
    t = datetime(2026, 10, 21, 3, 0)
    async with PowerSetup():
        m = power.Monitor()
        t5 = await blackout(m, 50, t)
        await m.handle(station(49, False, t5 + timedelta(minutes=10)))
        tg.reset()
        await m.handle(station(50, False, t5 + timedelta(minutes=20)))
        await m.handle(station(51, False, t5 + timedelta(minutes=21)))
        assert tg.texts_to(A_TG)[0].startswith("💡 Світло з'явилось") and m.grid is True


async def test_power_jump_below_several_levels_warns_once():
    t = datetime(2026, 10, 19, 20, 0)
    async with PowerSetup():
        m = power.Monitor()
        await blackout(m, 20, t)  # бот стартував уже без світла
        await m.handle(station(13, False, t + timedelta(minutes=6)))
        texts = tg.texts_to(A_TG)
        assert texts[0].startswith("⚡ Світло зникло о 20:00") and texts[1].startswith("🪫 Заряд станції 20%")
        assert texts[2].startswith("🪫 Заряд станції 13%") and len(texts) == 3, texts


async def test_power_critical_shutdown_only_when_enabled():
    t = datetime(2026, 10, 19, 22, 0)
    calls = []

    async def fake_poweroff():
        calls.append(1)
        return None

    async with PowerSetup(power_shutdown_enabled=False):
        m = power.Monitor(shutdown=fake_poweroff)
        t5 = await blackout(m, 40, t)
        tg.reset()
        await m.handle(station(12, False, t5 + timedelta(minutes=1)))
        await m.handle(station(11, False, t5 + timedelta(minutes=2)))
        assert not calls, "POWER_SHUTDOWN_ENABLED=false — сервер не вимикаємо"
        texts = tg.texts_to(A_TG)
        assert len(texts) == 1 and "Критичний заряд станції: 12%" in texts[0] and "вимкнене" in texts[0]

    async with PowerSetup(power_shutdown_enabled=True, power_critical_soc=7):
        m = power.Monitor(shutdown=fake_poweroff)
        t5 = await blackout(m, 40, t, min_dsg=0)
        await m.handle(station(8, False, t5 + timedelta(minutes=1), min_dsg=0))
        assert not calls, "станція тримає до 0 % — критичний поріг 7 % з налаштувань"
        await m.handle(station(7, False, t5 + timedelta(minutes=2), min_dsg=0))
        await m.handle(station(6, False, t5 + timedelta(minutes=3), min_dsg=0))
        assert calls == [1], "вимикаємо один раз"
        assert tg.texts_to(A_TG)[-1] == "🟥 Критичний заряд станції: 7%. Вимикаю сервер"

    async def broken_poweroff():
        return "sudo: a password is required"

    async with PowerSetup(power_shutdown_enabled=True):
        m = power.Monitor(shutdown=broken_poweroff)
        t5 = await blackout(m, 40, t)
        await m.handle(station(10, False, t5 + timedelta(minutes=1)))
        assert tg.texts_to(A_TG)[-1] == "❗️ Не вдалося вимкнути сервер: sudo: a password is required"


async def test_power_estimates_charge_without_internet():
    t = datetime(2026, 10, 19, 23, 0)
    calls = []

    async def fake_poweroff():
        calls.append(1)

    async with PowerSetup(power_shutdown_enabled=True):
        m = power.Monitor(shutdown=fake_poweroff)
        # 50 % і 100 хвилин до вимкнення станції на 10 %: мінус 0,4 % за хвилину
        t5 = await blackout(m, 50, t, remain=100)
        await m.handle(None, t5 + timedelta(minutes=30))
        assert len(tg.texts_to(A_TG)) == 1, "за оцінкою 38 % — ще без попереджень"
        await m.handle(None, t5 + timedelta(minutes=60))
        assert tg.texts_to(A_TG)[-1] == "🪫 Заряд станції 26% (за оцінкою: зв'язку зі станцією нема)"
        await m.handle(None, t5 + timedelta(minutes=95))
        assert calls == [1], "за оцінкою 12 % — вимикаємо, хоч станція й не відповідає"
        assert "за оцінкою ~12%" in tg.texts_to(A_TG)[-1]

    async with PowerSetup(power_shutdown_enabled=True):
        m = power.Monitor(shutdown=fake_poweroff)
        await m.handle(station(50, True, t, remain=100))
        await m.handle(None, t + timedelta(hours=5))
        assert calls == [1] and not tg.sent, "світло є, просто нема інтернету — нічого не оцінюємо"


async def test_power_restart_after_shutdown_closes_outage():
    t = datetime(2026, 10, 20, 1, 0)
    async with PowerSetup():
        async with Session() as s:
            s.add(PowerOutage(started_at=t, soc_start=60, warned=[30, 15, "critical"]))
            await s.commit()
        m = power.Monitor()
        await m.handle(station(12, True, t + timedelta(hours=5, minutes=20)))
        assert tg.texts_to(A_TG) == ["💡 Світло з'явилось, не було 5 год 20 хв (бот у цей час не працював, "
                                     "кінець приблизний)\n🔋 Заряд 12%"]
        assert (await outages())[0].ended_at == t + timedelta(hours=5, minutes=20)


async def test_power_notifications_retry_when_internet_is_back():
    t = datetime(2026, 10, 20, 2, 0)
    async with PowerSetup():
        m = power.Monitor()
        original = tg.make_request

        async def offline(bot_, method, timeout=None):
            raise httpx.ConnectError("нема інтернету")

        tg.make_request = offline
        try:
            await blackout(m, 80, t)
            await m.flush()
        finally:
            tg.make_request = original
        assert not tg.sent and len(m.pending) == 2, "тобі й Олі"

        async def partner_blocked_bot(bot_, method, timeout=None):
            if getattr(method, "chat_id", None) == B_TG:
                raise TelegramForbiddenError(method=method, message="Forbidden: bot was blocked by the user")
            return await original(bot_, method, timeout)

        tg.make_request = partner_blocked_bot
        try:
            await m.flush()
        finally:
            tg.make_request = original
        assert tg.texts_to(A_TG)[0].startswith("⚡ Світло зникло о 02:00") and not m.pending, \
            "людина, яка заблокувала бота, не тримає чергу"


async def test_marstek_drop_means_outage():
    """Покази Маріка 02.12: при світлі повна батарея стоїть на 5120, без світла перші хвилини теж 5120,
    далі залишок падає приблизно на навантаження × час. Світло повернулось — батарея заряджається."""
    t = datetime(2026, 12, 2, 23, 0)
    minute = timedelta(minutes=1)
    src = marstek.Source(client=None)

    def show(i: int, capacity: float, load: int = 70, grid_energy: int = 8315) -> power.Status:
        battery = {"soc": round(capacity / 51.2), "bat_capacity": capacity, "rated_capacity": 5120.0}
        station = {"bat_soc": 99, "bat_cap": 5120, "ongrid_power": 0, "offgrid_power": load,
                   "total_grid_input_energy": grid_energy}
        return src.status(battery, station, t + i * minute)

    for i in range(10):  # світло є, батарея повна, навантаження скаче
        status = show(i, 5120, load=60 + 10 * (i % 4))
        assert not status.grid_off, i
    assert status.remain_minutes == round((5120 - 5120 * 0.12) / 70 * 60)  # останній показ: 70 Вт
    # 23:10 вилку вийняли: 3 хвилини «плато», далі ~1,2 Вт·год за хвилину
    caps = [5120, 5120, 5120, 5119, 5118, 5116, 5115, 5114, 5113, 5112, 5111, 5109]
    off = [show(10 + k, c).grid_off for k, c in enumerate(caps)]
    assert not any(off[:5]), off
    assert all(off[8:]), off
    # Мале навантаження (25 Вт): падіння повільніше, але теж видно
    src2 = marstek.Source(client=None)
    small = [src2.status({"soc": 99, "bat_capacity": 5000 - k * 0.42, "rated_capacity": 5120.0},
                         {"offgrid_power": 25, "total_grid_input_energy": 8315}, t + k * minute).grid_off
             for k in range(16)]
    assert not small[5] and small[-1], small
    # Світло повернулось: залишок і лічильник з мережі ростуть — одразу ознака світла
    back = show(30, 5115, grid_energy=8316)
    assert back.grid_on and not back.grid_off
    assert show(31, 5140, grid_energy=8320).grid_on
    # Перший же показ після повернення: заряд з мережі −1390 Вт, лічильник ще не встиг змінитись
    src3 = marstek.Source(client=None)
    first = src3.status({"soc": 99, "bat_capacity": 5109.0, "rated_capacity": 5120.0},
                        {"ongrid_power": -1390, "offgrid_power": 88, "total_grid_input_energy": 8315}, t)
    assert first.grid_on and first.input_watts == 1390


async def test_marstek_restart_during_outage_closes_it_when_battery_is_full():
    """Бот лежав, поки світло повернулось і батарея знову зарядилась: повна батарея довго стоїть при
    навантаженні — це світло, відкрите відключення закривається."""
    t = datetime(2026, 12, 3, 8, 0)
    src = marstek.Source(client=None)
    async with PowerSetup():
        async with Session() as s:
            s.add(PowerOutage(started_at=t - timedelta(hours=3), soc_start=90, warned=[]))
            await s.commit()
        m = power.Monitor()
        shows = [src.status({"soc": 100, "bat_capacity": 5120.0, "rated_capacity": 5120.0},
                            {"ongrid_power": 0, "offgrid_power": 30, "total_grid_input_energy": 9000},
                            t + i * timedelta(minutes=1)) for i in range(26)]
        assert not shows[3].grid_on, "кілька хвилин на повному залишку — ще може бути початок відключення"
        assert shows[20].grid_on and not shows[20].grid_off, "30 Вт × 20 хв = 10 Вт·год, а залишок стоїть"
        for status in shows:
            await m.handle(status)
        assert m.grid is True and tg.texts_to(A_TG)[0].startswith("💡 Світло з'явилось, не було"), tg.texts_to(A_TG)
        assert (await outages())[0].ended_at is not None


async def test_weekly_outage_report():
    now = datetime(2026, 12, 7, 9, 0)  # понеділок
    async with PowerSetup():
        assert (await power.outages_text(now)).endswith("Відключень не було")
        async with Session() as s:
            s.add_all([
                PowerOutage(started_at=now - timedelta(days=7, hours=1), ended_at=now - timedelta(days=6, hours=23),
                            soc_start=100, soc_end=80),  # почалось до тижня: рахуємо лише 1 год усередині
                PowerOutage(started_at=datetime(2026, 12, 3, 14, 5), ended_at=datetime(2026, 12, 3, 18, 15),
                            soc_start=100, soc_end=71),
                PowerOutage(started_at=datetime(2026, 12, 5, 20, 0), ended_at=datetime(2026, 12, 5, 21, 30),
                            soc_start=90, soc_end=78),
                PowerOutage(started_at=now - timedelta(days=20), ended_at=now - timedelta(days=19)),  # давно
            ])
            await s.commit()
        text = await power.outages_text(now)
        assert text.splitlines() == [
            "📊 Світло за 30.11–07.12",
            "⚡ Відключень: 3, без світла 6 год 40 хв (4% часу)",
            "⏱ Найдовше: 4 год 10 хв (чт 03.12 14:05–18:15), заряд 100 → 71%",
            "🔋 Найнижчий заряд після відключення: 71%",
        ], text

    # Коли надсилати: понеділок з 9:00, раз на тиждень; пропущений — у будь-який наступний день того ж тижня
    assert power.report_due(datetime(2026, 12, 7, 8, 59), "") is None
    assert power.report_due(datetime(2026, 12, 7, 9, 0), "") == "2026-W50"
    assert power.report_due(datetime(2026, 12, 9, 13, 0), "2026-W49") == "2026-W50"
    assert power.report_due(datetime(2026, 12, 9, 13, 0), "2026-W50") is None

    tg.reset()
    await send(msg(B_TG, text="/outages"))
    assert "Відключень" not in tg.texts_to(B_TG)[-1], "звіт лише адміністратору"
    await send(msg(A_TG, text="/outages"))
    assert tg.texts_to(A_TG)[-1].startswith("📊 Світло за"), tg.texts_to(A_TG)


async def test_marstek_battery_only_every_two_minutes():
    """Бот питає лише Bat.GetStatus раз на 2 хв: навантаження невідоме, розряд видно зі швидкості падіння."""
    t = datetime(2026, 12, 3, 1, 0)
    step = timedelta(minutes=2)

    def run(caps: list[float]) -> list[power.Status]:
        src = marstek.Source(client=None)
        return [src.status({"soc": 99, "bat_capacity": c, "rated_capacity": 5120.0}, at=t + i * step)
                for i, c in enumerate(caps)]

    # Світло є: залишок стоїть — ні розряду, ні споживання; за 45 хв — ознака світла
    calm = run([5120] * 24)
    assert not any(s.grid_off for s in calm) and calm[0].output_watts == 0
    assert not calm[10].grid_on and calm[23].grid_on
    # 70 Вт: 3 хв «плато», далі −2,3 Вт·год за 2 хв
    caps = [5120, 5120, 5120] + [5120 - 2.33 * k for k in range(1, 8)]
    shows = run(caps)
    assert not any(s.grid_off for s in shows[:4]) and shows[5].grid_off, [s.grid_off for s in shows]
    assert 60 <= shows[-1].output_watts <= 80 and shows[-1].remain_minutes, shows[-1]
    # 25 Вт: −0,83 Вт·год за 2 хв — видно, щойно набереться 3 Вт·год
    slow = run([5000 - 0.83 * k for k in range(10)])
    assert not slow[3].grid_off and slow[4].grid_off, [s.grid_off for s in slow]
    # Світло повернулось: залишок росте — одразу ознака світла
    src = marstek.Source(client=None)
    for i, c in enumerate([5000, 4997, 4994, 4991, 5010]):
        last = src.status({"soc": 98, "bat_capacity": c, "rated_capacity": 5120.0}, at=t + i * step)
    assert last.grid_on and not last.grid_off
    # Споживання — свіже, а не середнє за годину: 10 хв по 1500 Вт (чайник), далі 20 хв по 94 Вт
    caps, c = [], 4400.0
    for watts in [1500] * 5 + [94] * 10:
        caps.append(c)
        c -= watts * 2 / 60
    now = run(caps)[-1]
    assert now.grid_off and 80 <= now.output_watts <= 110, now
    assert now.remain_minutes > 30 * 60, now  # ~39 год, а не ~9


class FakeSensor:
    name = "Тестовий"

    def __init__(self):
        self.on = True

    async def alive(self):
        return self.on


async def test_light_sensor_decides_outage():
    """З датчиком світла (ESP32) ознаку світла дає він: хвилина мовчання — відключення, навіть коли повна
    батарея станції ще «тримає» залишок. Станція дає лише заряд."""
    t = datetime(2026, 12, 3, 18, 0)
    step = timedelta(seconds=20)
    sensor = FakeSensor()
    async with PowerSetup():
        saved, power.sensor = power.sensor, sensor
        try:
            m = power.Monitor()
            m.outage_confirm = power.SENSOR_CONFIRM

            async def tick(i: int, on: bool):
                sensor.on = on
                full = station(100, True, t + i * step)  # станція думає, що світло є: повна батарея стоїть
                await m.handle(await power.with_sensor(full, t + i * step))

            await tick(0, True)
            await tick(1, False)  # одне мовчання — не відключення
            await tick(2, True)
            for i in range(3, 6):
                await tick(i, False)
            assert not tg.sent, "40 с мовчання — ще рано"
            await tick(6, False)
            assert tg.texts_to(A_TG) == ["⚡ Світло зникло о 18:01\n🔋 Заряд 100%, вистачить приблизно на 5 год 0 хв"]
            [outage] = await outages()
            assert outage.started_at == t + 3 * step

            tg.reset()
            await tick(30, True)
            await tick(31, True)
            assert tg.texts_to(A_TG) == ["💡 Світло з'явилось, не було 9 хв\n🔋 Заряд 100%"], tg.texts_to(A_TG)
            # Станція давно мовчить — заряд невідомий (Monitor оцінює його сам), а світло однаково від датчика
            sensor.on = False
            late = await power.with_sensor(station(100, True, t), t + timedelta(hours=1))
            assert not late.soc_known and late.known_soc is None and late.grid_off
        finally:
            power.sensor = saved


async def test_light_sensor_works_while_station_is_silent():
    """Марік мовчить від старту бота: відключення однаково визначає датчик, без заряду і без хибних
    попереджень про заряд «0 %»."""
    t = datetime(2026, 12, 3, 20, 0)
    step = timedelta(seconds=20)
    sensor = FakeSensor()
    async with PowerSetup(power_shutdown_enabled=True):
        saved, power.sensor = power.sensor, sensor
        try:
            async def no_shutdown():
                raise AssertionError("невідомий заряд — не привід вимикати сервер")

            m = power.Monitor(shutdown=no_shutdown)
            m.outage_confirm = power.SENSOR_CONFIRM
            for i in range(5):
                sensor.on = i < 1
                await m.handle(await power.with_sensor(None, t + i * step), t + i * step)
            assert tg.texts_to(A_TG) == ["⚡ Світло зникло о 20:00\n🔋 Заряд невідомий: станція не відповідає"], \
                tg.texts_to(A_TG)
            [outage] = await outages()
            assert outage.soc_start is None and outage.warned == []
            # Марік озвався посеред відключення: заряд з'являється, далі як звичайно
            tg.reset()
            await m.handle(await power.with_sensor(station(40, True, t + 5 * step), t + 6 * step))
            assert m.last.soc == 40 and not tg.sent
            sensor.on = True
            for i in (7, 8):
                await m.handle(await power.with_sensor(None, t + i * step), t + i * step)
            assert tg.texts_to(A_TG) == ["💡 Світло з'явилось, не було 2 хв"], tg.texts_to(A_TG)
            [outage] = await outages()
            assert outage.ended_at == t + 7 * step and outage.soc_end is None
        finally:
            power.sensor = saved

    esp = light_sensor.EspSensor("http://127.0.0.1:9/")  # тут ніхто не слухає
    assert not await esp.alive() and esp.misses == 1
    esp.seen({"uptime": 500, "boot": "power"})
    esp.seen({"uptime": 5, "boot": "power"})  # перезапуск між опитуваннями — лише запис у журнал
    assert esp.misses == 0 and esp.uptime == 5


async def test_server_network_glitch_is_not_outage():
    """Датчик мовчить, але сервер не досягає й роутера (збій Wi-Fi сервера, 10.12 22:40): це не відключення.
    Коли мережа повертається, мовчання рахується з нуля."""
    t = datetime(2026, 12, 10, 22, 40)
    step = timedelta(seconds=20)
    sensor = FakeSensor()
    async with PowerSetup():
        saved_sensor, saved_up, power.sensor = power.sensor, light_sensor.network_up, sensor
        network = {"up": True}

        async def fake_up():
            return network["up"]

        light_sensor.network_up = fake_up
        try:
            m = power.Monitor()
            m.outage_confirm = power.SENSOR_CONFIRM

            async def tick(i: int, on: bool, up: bool):
                sensor.on, network["up"] = on, up
                await m.handle(await power.sensor_reading(m, station(100, True, t + i * step), t + i * step),
                               t + i * step)

            await tick(0, True, True)
            await tick(1, False, True)  # 20 с мовчання при живій мережі
            for i in range(2, 8):
                await tick(i, False, False)  # 2 хв без роутера — це сервер, а не світло
            assert not tg.sent and not await outages() and m.grid is True
            await tick(8, False, True)  # мережа повернулась, датчик ще мовчить: відлік з нуля
            await tick(9, False, True)
            assert not tg.sent, "40 с мовчання після збою мережі — ще не відключення"
            for i in range(10, 12):
                await tick(i, False, True)
            assert [o.started_at for o in await outages()] == [t + 8 * step], "справжнє мовчання — так"
        finally:
            power.sensor, light_sensor.network_up = saved_sensor, saved_up

    route = TMP / "route"
    route.write_text("Iface\tDestination\tGateway \tFlags\n"
                     "wlp2s0\t0000A8C0\t00000000\t0001\n"
                     "wlp2s0\t00000000\t0101A8C0\t0003\n")
    assert light_sensor.default_gateway(route) == "192.168.1.1"
    assert light_sensor.default_gateway(TMP / "no-such-file") is None


async def test_power_command():
    t = timeutil.now() - timedelta(minutes=75)
    source = FakeSource()
    async with PowerSetup(source):
        saved_monitor = power.monitor
        power.monitor = power.Monitor()
        try:
            await blackout(power.monitor, 90, t)
            power.monitor.last.at = t  # показ стеження застарів — /power питає станцію сам
            source.status = station(82, False, timeutil.now(), remain=277)
            text = await power.power_text()
            assert text == ("⚡ Світла немає з " + f"{t:%H:%M}" + " (1 год 15 хв)\n🔋 Заряд: 82%\n"
                            "📤 Споживання: 60 Вт\n⏳ Залишок часу: 4 год 37 хв"), text
            power.monitor.last.at = t
            source.status = TimeoutError()
            text = await power.power_text()
            assert text.startswith("⚡ Світла немає") and "не відповідає, дані на" in text

            power.monitor = power.Monitor()
            source.status = station(82, True, timeutil.now(), remain=277)
            text = await power.power_text()
            assert "🔌 Заряджається з мережі: 120 Вт" in text, text
            assert text.startswith("💡 Світло є") and "Без світла вистачить на: 4 год 37 хв" in text
            assert "🔌 Заряджається з мережі: 120 Вт" in text

            # Свіжий показ стеження не заважає: /power щоразу питає станцію й датчик
            power.monitor.last = station(50, True, timeutil.now())
            source.status = station(81, True, timeutil.now())
            saved_sensor, power.sensor = power.sensor, FakeSensor()
            power.sensor.on = False
            try:
                text = await power.power_text(admin=True)
                assert "🔋 Заряд: 81%" in text and text.endswith(
                    "🔎 Перевірено щойно:\n• Тестова: відповів, заряд 81%\n"
                    "• Датчик Тестовий: мовчить — світла нема"), text
                assert "Перевірено" not in await power.power_text(), "Олі — без технічного"
            finally:
                power.sensor = saved_sensor

            power.monitor = power.Monitor()
            source.status = TimeoutError()
            assert await power.power_text() == "Не вдалося зв'язатися зі станцією Тестова. Спробуй за хвилину"
        finally:
            power.monitor = saved_monitor


async def test_power_in_mini_app():
    saved, power.source = power.source, None
    try:
        async with A() as c:
            assert (await c.get("/api/power")).json() == {"enabled": False}, "без станції плашку не показуємо"
            assert (await c.get("/api/power/history")).json()["outages"] == []
    finally:
        power.source = saved
    async with client(OUTSIDER_TG, "Чужий") as c:
        assert (await c.get("/api/power")).status_code == 403

    now = timeutil.now().replace(second=0, microsecond=0)
    async with PowerSetup():
        async with Session() as s:
            s.add_all([
                PowerOutage(started_at=now - timedelta(days=20), ended_at=now - timedelta(days=20) + timedelta(hours=4),
                            soc_start=90, soc_end=30),
                PowerOutage(started_at=now - timedelta(days=2), ended_at=now - timedelta(days=2, minutes=-130),
                            soc_start=85, soc_end=60),
                PowerOutage(started_at=now - timedelta(days=40), ended_at=now - timedelta(days=40, hours=-1)),
            ])
            await s.commit()
        saved_monitor = power.monitor
        power.monitor = power.Monitor()
        try:
            await blackout(power.monitor, 64, now - timedelta(minutes=50))  # відкрите відключення
            # Свіжий показ стеження: станцію не питаємо (тестова й так нічого не має)
            power.monitor.last = station(61, False, timeutil.now(), remain=200)
            async with A() as c:
                info = (await c.get("/api/power")).json()
                h = (await c.get("/api/power/history")).json()
            assert info["enabled"] and info["available"] and not info["stale"] and info["grid"] is False
            assert (info["soc"], info["remain_minutes"], info["critical_soc"]) == (61, 200, 12)
            assert info["shutdown_enabled"] is False
            assert info["outage_since"] == (now - timedelta(minutes=50)).isoformat()
            assert info["outage_minutes"] in (50, 51), "now обрізано до хвилини: у другій її половині вже 51"
            assert h["week"]["count"] == 2 and h["week"]["minutes"] in (180, 181), h["week"]  # 130 хв і поточні 50
            assert h["month"]["count"] == 3 and h["month"]["minutes"] in (420, 421), h["month"]
            assert [o["ended_at"] is None for o in h["outages"]] == [True, False, False], "нові зверху, 40 днів тому — ні"
            assert h["outages"][1]["soc_start"] == 85 and h["outages"][1]["soc_end"] == 60

            # Показ застарів: Mini App показує старі дані з позначкою, а станцію сам не питає ніколи
            power.monitor.last = station(61, False, timeutil.now() - timedelta(hours=1), remain=200)
            power.source.status = AssertionError("Mini App не має питати станцію")
            async with A() as c:
                info = (await c.get("/api/power")).json()
            assert info["available"] and info["stale"] and info["soc"] == 61 and info["grid"] is False
            power.monitor.last = None  # станція не відповіла жодного разу, світло відоме від датчика
            async with A() as c:
                info = (await c.get("/api/power")).json()
            assert info == {"enabled": True, "available": False, "station": "Тестова", "grid": False}, info
        finally:
            power.monitor = saved_monitor



async def test_widget():
    """Віджет на телефоні: лише з ключем, станцію не питає, світло з часом відключення, заряди."""
    def widget_client(key: str | None):
        headers = {"X-Widget-Key": key} if key is not None else {}
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://t", headers=headers)

    now = timeutil.now().replace(second=0, microsecond=0)
    async with PowerSetup(widget_token="secret-widget-key", ecoflow_access_key=""):
        for key in (None, "", "wrong"):
            async with widget_client(key) as c:
                assert (await c.get("/api/widget")).status_code == 404, key
        saved_monitor = power.monitor
        power.monitor = power.Monitor()
        try:
            power.source.status = AssertionError("віджет не має питати станцію")
            async with widget_client("secret-widget-key") as c:
                info = (await c.get("/api/widget")).json()
            assert (info["light"], info["marstek"], info["ecoflow"]) == (None, None, None), info

            await blackout(power.monitor, 64, now - timedelta(minutes=50))
            power.monitor.last = station(61, False, now, remain=200)
            async with widget_client("secret-widget-key") as c:
                info = (await c.get("/api/widget")).json()
            assert info["light"] is False and info["light_off_since"] == (now - timedelta(minutes=50)).isoformat(), info
            assert info["marstek"] == 61 and info["marstek_at"] == now.isoformat()
            assert info["marstek_info"] == {"soc": 61, "at": now.isoformat(), "watts": 60, "remain_minutes": 200}
            assert info["light_on_since"] is None and info["week"]["count"] == 1
            assert [o["end"] for o in info["outages"]] == [None] and info["outages"][0]["minutes"] in (50, 51)

            # Світло повернулось: з якого часу є, відключення в історії закрите
            back = now - timedelta(minutes=5)
            async with Session() as s:
                outage = await s.scalar(select(PowerOutage).where(PowerOutage.ended_at.is_(None)))
                outage.ended_at = back
                await s.commit()
            power.monitor.grid = True
            power.monitor.last = station(62, True, now)
            async with widget_client("secret-widget-key") as c:
                info = (await c.get("/api/widget")).json()
            assert info["light"] is True and info["light_off_since"] is None, info
            assert info["light_on_since"] == back.isoformat()
            assert info["marstek_info"]["watts"] is None and info["marstek_info"]["remain_minutes"] is None
            assert info["outages"][0]["end"] == back.isoformat() and info["ecoflow_info"] is None
        finally:
            power.monitor = saved_monitor
    async with PowerSetup(widget_token=""):
        async with widget_client("") as c:
            assert (await c.get("/api/widget")).status_code == 404, "без WIDGET_TOKEN адреса вимкнена"


async def test_ecoflow_status_cached():
    hits = []
    data = {"pd.soc": 77.4, "pd.wattsInSum": 0, "pd.wattsOutSum": 45,
            "bms_emsStatus.dsgRemainTime": 300, "bms_bmsStatus.remainTime": 5999}

    def answer(request):
        hits.append(request)
        assert request.headers["accessKey"] == "ak" and request.url.params["sn"] == "SN1"
        if len(hits) == 2:
            return httpx.Response(500)
        return httpx.Response(200, json={"code": "0", "data": data})

    transport = httpx.MockTransport(answer)
    async with PowerSetup(ecoflow_access_key="ak", ecoflow_secret_key="sk", ecoflow_sn="SN1"):
        ecoflow.reset()
        try:
            first = await ecoflow.status(transport)
            assert first["soc"] == 77 and (first["in_watts"], first["out_watts"]) == (0, 45)
            assert first["remain_minutes"] == 300 and first["full_minutes"] is None and first["at"]
            assert await ecoflow.status(transport) == first and len(hits) == 1, "у межах 5 хв хмару не питаємо"
            ecoflow._checked -= ecoflow.CACHE
            assert await ecoflow.status(transport) == first and len(hits) == 2, "хмара впала — старий показ з його часом"
        finally:
            ecoflow.reset()
    async with PowerSetup(ecoflow_access_key=""):
        assert await ecoflow.status(transport) is None and len(hits) == 2
    charging = ecoflow.parse({"pd.soc": 50, "pd.wattsInSum": 300, "pd.wattsOutSum": 20,
                              "bms_emsStatus.dsgRemainTime": 5999, "bms_bmsStatus.remainTime": 80})
    assert (charging["remain_minutes"], charging["full_minutes"]) == (None, 80)

# ---------- Оновлення через Telegram ----------

def sh(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


def commit(repo_dir: Path, name: str, text: str) -> str:
    (repo_dir / name).write_text(text, encoding="utf-8")
    sh(repo_dir, "add", name)
    sh(repo_dir, "commit", "-q", "-m", f"Зміна {name}")
    return sh(repo_dir, "rev-parse", "HEAD")


class DeploySetup:
    """GitHub (голий репозиторій), «сервер» (клон) і робоча копія розробника — у тимчасовій папці."""

    def __init__(self, tests_pass: bool = True):
        self.tests_pass = tests_pass
        self.restarts = 0

    async def __aenter__(self):
        base = Path(tempfile.mkdtemp(prefix="stepbot-deploy-test-"))
        self.base = base
        self.origin, self.server, self.dev = base / "origin.git", base / "server", base / "dev"
        sh(base, "init", "-q", "--bare", "-b", "master", str(self.origin))
        sh(base, "clone", "-q", str(self.origin), str(self.dev))
        sh(self.dev, "checkout", "-q", "-b", "master")
        self.first = commit(self.dev, "a.txt", "1")
        sh(self.dev, "push", "-q", "origin", "master")
        sh(base, "clone", "-q", str(self.origin), str(self.server))
        self.saved = (deploy.ROOT, deploy.run_tests, deploy.restart, deploy.CONFIRM_AFTER_SECONDS,
                      settings.deploy_enabled)
        deploy.ROOT, deploy.CONFIRM_AFTER_SECONDS, settings.deploy_enabled = self.server, 0, True

        async def fake_tests(sha):
            return self.tests_pass, "❌ test_щось\nAssertionError"

        def fake_restart():
            self.restarts += 1

        deploy.run_tests, deploy.restart = fake_tests, fake_restart
        tg.reset()
        return self

    def push(self, name: str, text: str) -> str:
        sha = commit(self.dev, name, text)
        sh(self.dev, "push", "-q", "origin", "master")
        return sha

    def server_head(self) -> str:
        return sh(self.server, "rev-parse", "HEAD")

    async def __aexit__(self, *exc):
        (deploy.ROOT, deploy.run_tests, deploy.restart, deploy.CONFIRM_AFTER_SECONDS,
         settings.deploy_enabled) = self.saved
        shutil.rmtree(self.base, ignore_errors=True)


async def test_deploy_from_telegram():
    """Олег 18.12: оновлювати бота з будь-якого комп'ютера, без доступу до сервера."""
    async with DeploySetup() as d:
        await send(msg(A_TG, text="/deploy"))
        assert tg.texts_to(A_TG)[-1].startswith("✅ Версія актуальна"), tg.texts_to(A_TG)
        await send(msg(B_TG, text="/deploy"))
        assert "Команди:" in tg.texts_to(B_TG)[-1], "Олі оновлення недоступне"

        new = d.push("b.txt", "2")
        tg.reset()
        await send(msg(A_TG, text="/deploy"))
        offer = tg.sent[-1]
        assert "1 змін" in offer.text and "Зміна b.txt" in offer.text, offer.text
        [(label, data)] = buttons_of(offer)
        assert label == "⬆️ Оновити" and new in data

        await press(B_TG, data)
        assert d.server_head() == d.first and not d.restarts, "кнопку натиснула Оля — нічого не робимо"
        await press(A_TG, data)
        assert d.server_head() == new and d.restarts == 1
        assert deploy.read("prev") == d.first and deploy.read("pending") == new

        # Після перезапуску нова версія протрималась — повідомляємо
        assert (await deploy.startup_report()).startswith("✅ Бот оновлено")
        assert deploy.read("pending") is None and deploy.read("prev") == d.first

        # /rollback повертає попередню версію
        tg.reset()
        await send(msg(A_TG, text="/rollback"))
        [(label, data)] = buttons_of(tg.sent[-1])
        await press(A_TG, data)
        assert d.server_head() == d.first and d.restarts == 2
        tg.reset()
        await send(msg(A_TG, text="/rollback"))
        assert "Попередньої версії не знаю" in tg.texts_to(A_TG)[-1]


async def test_deploy_refuses_failed_tests_and_dirty_tree():
    async with DeploySetup(tests_pass=False) as d:
        new = d.push("b.txt", "2")
        progress = []

        async def note(text):
            progress.append(text)

        try:
            await deploy.update(new, note)
            raise AssertionError("тести впали — оновлювати не можна")
        except deploy.DeployError as e:
            assert "тести не пройшли" in str(e) and "AssertionError" in str(e), e
        assert d.server_head() == d.first and deploy.read("pending") is None and progress

        d.tests_pass = True
        (d.server / "a.txt").write_text("правка просто на сервері", encoding="utf-8")
        try:
            await deploy.update(new, note)
            raise AssertionError("незакомічені зміни на сервері — не оновлюємо")
        except deploy.DeployError as e:
            assert "незакомічені" in str(e), e
        assert d.server_head() == d.first


async def test_deploy_check_notifies_once():
    async with DeploySetup() as d:
        found = await deploy.check()
        assert not found.commits
        new = d.push("b.txt", "2")
        d.push("c.txt", "3")
        found = await deploy.check()
        assert len(found.commits) == 2 and found.commits[0].endswith("Зміна c.txt") and found.sha != new
        assert "2 змін" in deploy.offer_text(found)


async def test_deploy_guard_rolls_back_version_that_does_not_start():
    if not shutil.which("bash"):
        print("   (bash нема — пропускаю)")
        return
    async with DeploySetup() as d:
        new = d.push("b.txt", "2")
        await deploy.update(new, lambda text: asyncio.sleep(0))
        guard = d.server / "deploy" / "guard.sh"
        guard.parent.mkdir()
        shutil.copy(ROOT / "deploy" / "guard.sh", guard)
        for _ in range(3):  # три старти, що впали
            subprocess.run(["bash", str(guard)], check=True)
            assert d.server_head() == new
        subprocess.run(["bash", str(guard)], check=True)  # четвертий — вже зі старою версією
        assert d.server_head() == d.first and deploy.read("pending") is None
        report = await deploy.startup_report()
        assert report.startswith("❌ Нова версія") and new[:7] in report, report
        assert await deploy.startup_report() is None, "повідомляємо один раз"


async def test_admin_tab_and_command_menu():
    """Олег 18.12: меню команд у Telegram і кнопки керування в Mini App — лише для нього."""
    async with B() as c:
        assert (await c.get("/api/meta")).json()["is_admin"] is False
        assert (await c.get("/api/admin/status")).status_code == 403
        assert (await c.post("/api/admin/restart")).status_code == 403
    async with A() as c:
        assert (await c.get("/api/meta")).json()["is_admin"] is True
        status = (await c.get("/api/admin/status")).json()
        assert status["bot_uptime_seconds"] >= 0 and status["disk_free_gb"] > 0, status
        assert isinstance((await c.get("/api/admin/errors")).json()["lines"], list)
    async with DeploySetup() as d:
        new = d.push("b.txt", "2")
        async with A() as c:
            found = (await c.post("/api/admin/check")).json()
            assert found["sha"] == new and len(found["commits"]) == 1, found
            r = (await c.post("/api/admin/update", json={"sha": new})).json()
            assert r["restarting"] and d.server_head() == new, r
            assert (await c.get("/api/admin/status")).json()["can_rollback"] is True
            await asyncio.sleep(1.2)
            assert d.restarts == 1, "перезапуск — уже після відповіді"
            assert (await c.post("/api/admin/restart")).json()["restarting"]
            await asyncio.sleep(1.2)
            assert d.restarts == 2

    tg.reset()
    await bot_module.setup_menu_button()
    menus = [m for m in tg.sent if type(m).__name__ == "SetMyCommands"]
    assert len(menus) == 2, menus
    everyone, admin_menu = menus
    assert "deploy" not in [c.command for c in everyone.commands], "Олі технічних команд не показуємо"
    assert admin_menu.scope.chat_id == A_TG and "deploy" in [c.command for c in admin_menu.commands]

    tg.reset()
    await send(msg(B_TG, text="/help"))
    assert "Фото чека" in tg.texts_to(B_TG)[-1] and "/deploy" not in tg.texts_to(B_TG)[-1]
    await send(msg(B_TG, text="/restart"))
    assert "Команди:" in tg.texts_to(B_TG)[-1]


TESTS = [v for k, v in list(globals().items()) if k.startswith("test_") and asyncio.iscoroutinefunction(v)]


async def main() -> int:
    await init_db()
    await import_catalog()
    failed = 0
    for test in TESTS:
        try:
            await test()
            print(f"✅ {test.__name__}")
        except Exception:
            failed += 1
            print(f"❌ {test.__name__}")
            traceback.print_exc(limit=4)
    print(f"\n{len(TESTS) - failed} з {len(TESTS)} тестів пройдено. Тимчасова база: {TMP}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
