import asyncio
import logging

from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart, StateFilter
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (BotCommand, BotCommandScopeAllPrivateChats, BotCommandScopeChat, CallbackQuery,
                           InlineKeyboardButton, InlineKeyboardMarkup, Message, MenuButtonWebApp, WebAppInfo)
from aiogram.utils.chat_action import ChatActionSender
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app import budget, bugs, deploy, events, money, orders, power, repo, timeutil, voice
from app.assistant import cart_ops, format_item, handle
from app.config import settings
from app.db import Item, User
from app.taxonomy import CATEGORIES, ITEM_TYPES, PROJECTS, TYPE_LABELS

bot = Bot(settings.bot_token)
dp = Dispatcher()
dp.message.filter(F.from_user.id.in_(settings.allowed_user_ids))
dp.callback_query.filter(F.from_user.id.in_(settings.allowed_user_ids))

TYPE_KEYS = list(ITEM_TYPES)
PROJECT_KEYS = list(PROJECTS)
SIMPLE_TYPES = {"purchase", "stock"}  # для них не показуємо категорію, проєкт, ⭐


# ---------- Дані кнопок ----------

class UndoCb(CallbackData, prefix="undo"):
    log_id: int


class EditCb(CallbackData, prefix="ed"):
    action: str
    item_id: int
    value: int = -1  # індекс у списку типів / категорій / проєктів, -1 = «без»


class RecipeCb(CallbackData, prefix="rc"):
    recipe_id: int


class EditTitle(StatesGroup):
    waiting = State()


class EventCb(CallbackData, prefix="ev"):
    action: str  # invite / going / decline / mute / unmute
    item_id: int


class CalendarCb(CallbackData, prefix="cal"):
    action: str  # rotate


class DeployCb(CallbackData, prefix="dp"):
    action: str  # update / rollback
    sha: str


class ExpenseCb(CallbackData, prefix="exp"):
    log_id: int


class AwaitExpense(StatesGroup):
    waiting = State()


# ---------- Оформлення ----------

def item_card(item: Item) -> str:
    visibility = "👥 Спільне" if item.visibility == "shared" else "🔒 Лише ти"
    return f"{format_item(item)}\n{visibility}\n\nЩо змінити?"


def summary_keyboard(log_id: int, items: list[Item], offer_expense: bool = False,
                     event_buttons: list[InlineKeyboardButton] | None = None):
    kb = InlineKeyboardBuilder()
    for item in items[:6]:
        kb.button(text=f"✏️ {item.title[:30]}", callback_data=EditCb(action="open", item_id=item.id))
    for button in event_buttons or []:
        kb.add(button)
    if offer_expense:
        kb.button(text="💸 Записати витрату", callback_data=ExpenseCb(log_id=log_id))
    kb.button(text="↩️ Скасувати", callback_data=UndoCb(log_id=log_id))
    kb.adjust(1)
    return kb.as_markup()


def edit_keyboard(item: Item, user: User):
    kb = InlineKeyboardBuilder()
    kb.button(text="✏️ Назва", callback_data=EditCb(action="title", item_id=item.id))
    kb.button(text="🏷 Тип", callback_data=EditCb(action="type", item_id=item.id))
    if item.type not in SIMPLE_TYPES:
        kb.button(text="📂 Категорія", callback_data=EditCb(action="cat", item_id=item.id))
        kb.button(text="📌 Проєкт", callback_data=EditCb(action="proj", item_id=item.id))
        kb.button(text="⭐ Прибрати" if item.is_important else "⭐ Важливе",
                  callback_data=EditCb(action="imp", item_id=item.id))
        if item.owner_id == user.id:
            kb.button(text="🔒 Зробити моїм" if item.visibility == "shared" else "👥 Зробити спільним",
                      callback_data=EditCb(action="vis", item_id=item.id))
    kb.button(text="🗑 Видалити", callback_data=EditCb(action="del", item_id=item.id))
    kb.button(text="✅ Готово", callback_data=EditCb(action="done", item_id=item.id))
    kb.adjust(2)
    return kb.as_markup()


def choice_keyboard(item_id: int, action: str, options: list[str], with_none: bool):
    kb = InlineKeyboardBuilder()
    for i, label in enumerate(options):
        kb.button(text=label, callback_data=EditCb(action=action, item_id=item_id, value=i))
    if with_none:
        kb.button(text="— Без", callback_data=EditCb(action=action, item_id=item_id, value=-1))
    kb.button(text="⬅️ Назад", callback_data=EditCb(action="menu", item_id=item_id))
    kb.adjust(2)
    return kb.as_markup()


def pick(options: list[str], index: int) -> str | None:
    return options[index] if 0 <= index < len(options) else None


async def safe_edit(message, text: str, markup=None):
    try:
        await message.edit_text(text, reply_markup=markup)
    except TelegramBadRequest:
        pass  # повідомлення не змінилось або застаріле


def missing_keyboard(recipes: list[Item]):
    kb = InlineKeyboardBuilder()
    for recipe in recipes:
        kb.button(text=f"🛒 Відсутнє для «{recipe.title[:20]}»", callback_data=RecipeCb(recipe_id=recipe.id))
    kb.adjust(1)
    return kb.as_markup()


# ---------- Команди ----------

@dp.message(CommandStart())
async def start(message: Message):
    await message.answer("Привіт! Пиши що завгодно: покупки, що є вдома, рецепти, ідеї, нотатки, "
                         "витрати й надходження («кава 85», «зарплата 30000»). Можна й голосовим 🎙 "
                         "Кнопка «Відкрити» показує покупки, кухню, гроші і записи.")


# ---------- Зміна назви (чекаємо текст) ----------

def is_admin(message: Message) -> bool:
    return settings.is_admin(message.from_user.id)


def commands_help(message: Message) -> str:
    return COMMANDS_HELP_ADMIN if is_admin(message) else COMMANDS_HELP


HELP = ("Що можна писати боту:\n"
        "🛒 «молоко, хліб» — у покупки; «вдома є 2 авокадо» — на склад\n"
        "💸 «кава 85», «зарплата 30000» — гроші\n"
        "🧾 Фото чека — товари на склад і витрата з усіма товарами\n"
        "🍳 «що приготувати?», «рецепт сирників» — кухня\n"
        "🎙 Голосові, пересланий допис чи посилання — теж можна\n\n"
        "Кнопка «Відкрити» — покупки, кухня, гроші і записи. Команди — у меню «/» біля поля вводу.")


@dp.message(Command("help"))
async def help_command(message: Message):
    await message.answer(f"{HELP}\n\n{commands_help(message)}")


@dp.message(Command("usage"))
async def usage(message: Message):
    await message.answer(budget.status_text(await budget.status()))


# ---------- Збір багів (без ШІ, працює в будь-якому стані) ----------

BUG_HELP = ("Опиши проблему після команди, наприклад:\n"
            "/bug шукав тост з лососем, а бот додав продукти на склад\n\n"
            "Порада: надішли /bug відповіддю на повідомлення бота — я прикріплю його до звіту. "
            "Можна й скріншот з підписом /bug …")


async def save_bug(message: Message, text: str, image: bytes | None = None):
    user = await repo.get_or_create_user(message.from_user.id, message.from_user.first_name)
    replied = message.reply_to_message
    bot_reply = None
    if replied and replied.from_user and replied.from_user.is_bot:
        bot_reply = replied.text or replied.caption
    severity = "critical" if text.lstrip().startswith("!") else "major"
    bug = await bugs.create(user, text.lstrip("! "), severity, image, bot_reply)
    attached = []
    if bug.context:
        attached.append("останню розмову з ботом")
    if image:
        attached.append("скріншот")
    extra = f" Прикріпив: {', '.join(attached)}." if attached else ""
    if is_admin(message):
        await message.answer(f"🐞 Баг #{bug.id} записано.{extra}\nУсі відкриті: /bugs")
        return
    await message.answer(f"🐞 Баг #{bug.id} записано, дякую! Його подивляться й виправлять.{extra}")
    # Список багів бачить лише адміністратор: одразу пересилаємо йому
    try:
        await bot.send_message(settings.allowed_user_ids[0],
                               f"🐞 Новий баг #{bug.id} від {user.name}: {bug.text[:500]}{extra}\nУсі відкриті: /bugs")
    except Exception as e:
        logging.warning("Не вдалося переслати баг адміністратору: %s", type(e).__name__)


# Фото з підписом /bug — раніше за текстову команду: Command дивиться і в підпис
@dp.message(F.photo, F.caption.regexp(r"^/bug(@\w+)?(\s|$)"))
async def bug_photo(message: Message):
    photo = next((p for p in reversed(message.photo) if max(p.width, p.height) <= 1280), message.photo[0])
    image = (await bot.download(photo.file_id)).read()
    text = message.caption.split(maxsplit=1)[1] if len(message.caption.split(maxsplit=1)) > 1 else ""
    await save_bug(message, text, image)


@dp.message(Command("bug"))
async def bug_command(message: Message, command: CommandObject):
    if not (command.args or "").strip() and not message.reply_to_message:
        await message.answer(BUG_HELP)
        return
    await save_bug(message, command.args or "")


@dp.message(Command("bugs"))
async def bugs_command(message: Message):
    if not is_admin(message):
        await message.answer(commands_help(message))
        return
    text = await bugs.export_text()
    # Telegram обмежує повідомлення 4096 символами
    for start in range(0, len(text), 4000):
        await message.answer(text[start:start + 4000])


@dp.message(Command("calendar"))
async def calendar_command(message: Message):
    user = await repo.get_or_create_user(message.from_user.id, message.from_user.first_name)
    text, markup = calendar_message(await events.calendar_token(user))
    await message.answer(text, reply_markup=markup)


@dp.message(Command("power"))
async def power_command(message: Message):
    await message.answer(await power.power_text(admin=is_admin(message)))


@dp.message(Command("outages"))
async def outages_command(message: Message):
    if not is_admin(message):
        await message.answer(commands_help(message))
        return
    await message.answer(await power.outages_text())


# ---------- Оновлення з GitHub (лише адмін) ----------

def deploy_keyboard(action: str, sha: str):
    label = "⬆️ Оновити" if action == "update" else "↩️ Повернути"
    kb = InlineKeyboardBuilder()
    kb.button(text=label, callback_data=DeployCb(action=action, sha=sha))
    return kb.as_markup()


@dp.message(Command("deploy"))
async def deploy_command(message: Message):
    if not is_admin(message):
        await message.answer(commands_help(message))
        return
    if not deploy.enabled():
        await message.answer("Оновлення через Telegram працює лише на сервері")
        return
    try:
        found = await deploy.check()
    except deploy.DeployError as e:
        await message.answer(f"❌ Не вдалося перевірити GitHub: {e}")
        return
    if not found.commits:
        await message.answer(f"✅ Версія актуальна: {await deploy.describe('HEAD')}")
        return
    await message.answer(deploy.offer_text(found), reply_markup=deploy_keyboard("update", found.sha))


@dp.message(Command("restart"))
async def restart_command(message: Message):
    if not is_admin(message):
        await message.answer(commands_help(message))
        return
    if not deploy.enabled():
        await message.answer("Перезапуск через Telegram працює лише на сервері")
        return
    await message.answer("🔄 Перезапускаюсь…")
    deploy.restart()


@dp.message(Command("rollback"))
async def rollback_command(message: Message):
    if not is_admin(message):
        await message.answer(commands_help(message))
        return
    if not deploy.enabled():
        await message.answer("Оновлення через Telegram працює лише на сервері")
        return
    target = await deploy.rollback_target()
    if not target:
        await message.answer("Попередньої версії не знаю: відкат можливий лише після оновлення через /deploy")
        return
    await message.answer(f"Зараз: {await deploy.describe('HEAD')}\nПовернути: {await deploy.describe(target)}?",
                         reply_markup=deploy_keyboard("rollback", target))


@dp.callback_query(DeployCb.filter())
async def on_deploy(cb: CallbackQuery, callback_data: DeployCb):
    if not settings.is_admin(cb.from_user.id) or not deploy.enabled():
        await cb.answer()
        return
    await cb.answer()

    async def progress(text: str):
        await safe_edit(cb.message, text)

    try:
        if callback_data.action == "update":
            text, restart = await deploy.update(callback_data.sha, progress)
        else:
            text, restart = await deploy.rollback(callback_data.sha), True
    except deploy.DeployError as e:
        await safe_edit(cb.message, f"❌ Не оновив: {e}")
        return
    except Exception as e:
        logging.exception("Оновлення не вдалося")
        await safe_edit(cb.message, f"❌ Не оновив: {type(e).__name__}: {e}")
        return
    await safe_edit(cb.message, text)
    if restart:
        deploy.restart()


@dp.message(StateFilter(EditTitle.waiting, AwaitExpense.waiting), Command("cancel"))
async def cancel_title(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Скасовано")


@dp.message(EditTitle.waiting, F.text)
async def set_title(message: Message, state: FSMContext):
    data = await state.get_data()
    await state.clear()
    user = await repo.get_or_create_user(message.from_user.id, message.from_user.first_name)
    item = await repo.update_item(user, data["item_id"], title=message.text.strip())
    if item is None:
        await message.answer("Запис не знайдено")
        return
    try:
        await bot.edit_message_text(item_card(item), chat_id=data["chat_id"],
                                    message_id=data["card_id"], reply_markup=edit_keyboard(item, user))
    except TelegramBadRequest:
        pass
    await message.answer(f"✅ Нова назва: {item.title}")


# ---------- Основний обробник ----------

# ---------- Переслані дописи й альбоми ----------

def message_urls(message: Message) -> list[str]:
    """Посилання з тексту, зокрема сховані під словами («Квитки тут»)."""
    text = message.text or message.caption or ""
    urls = []
    for entity in message.entities or message.caption_entities or []:
        if entity.type == "text_link" and entity.url:
            urls.append(entity.url)
        elif entity.type == "url":
            urls.append(entity.extract_from(text))
    return list(dict.fromkeys(urls))[:5]


def forward_source(message: Message) -> dict | None:
    """Звідки пересланий допис і коли його опубліковано (від цього рахуємо «завтра», «в суботу»)."""
    origin = message.forward_origin
    if origin is None:
        return None
    source = {"posted": origin.date.astimezone(timeutil.KYIV).date().isoformat(), "urls": message_urls(message)}
    if origin.type == "channel":
        source["from"] = f"канал «{origin.chat.title}»"
        if origin.chat.username:
            source["link"] = f"https://t.me/{origin.chat.username}/{origin.message_id}"
    elif origin.type == "chat":
        source["from"] = f"група «{origin.sender_chat.title}»"
    elif origin.type == "user":
        source["from"] = origin.sender_user.full_name
    elif origin.type == "hidden_user":
        source["from"] = origin.sender_user_name
    return source


ALBUM_WAIT_SECONDS = 1.5
_albums: dict[str, list[Message]] = {}


async def collect_album(message: Message) -> list[Message] | None:
    """Альбом приходить кількома повідомленнями. Збираємо їх і обробляємо один раз.

    Повертає всі частини для першого повідомлення альбому і None для решти.
    """
    key = message.media_group_id
    if key in _albums:
        _albums[key].append(message)
        return None
    _albums[key] = [message]
    await asyncio.sleep(ALBUM_WAIT_SECONDS)
    return sorted(_albums.pop(key), key=lambda m: m.message_id)


async def reply_with(message: Message, text: str, image: bytes | None = None,
                     media_type: str = "image/jpeg", source: dict | None = None,
                     more_images: list[tuple[bytes, str]] | None = None):
    """Спільна логіка для тексту, посилань, зображень і пересланих дописів."""
    user = await repo.get_or_create_user(message.from_user.id, message.from_user.first_name)
    await bot.send_chat_action(message.chat.id, "typing")
    try:
        result = await handle(user, text, image, media_type, source, more_images)
    except budget.BudgetExceeded as e:
        await message.answer(f"⏸ {e}")
        return
    except Exception:
        logging.exception("Помилка запиту до Claude")
        await message.answer("Не вдалося обробити повідомлення, спробуй трохи пізніше.")
        return

    markup = None
    if result.log_id:
        offer = bool(result.bought) and not result.money_recorded
        markup = summary_keyboard(result.log_id, result.editable, offer_expense=offer,
                                  event_buttons=await new_event_buttons(user, result.editable))
    elif result.finish_stock:
        markup = orders.finish_keyboard(result.finish_stock)
    elif result.recipes_missing:
        markup = missing_keyboard(result.recipes_missing)
    text_out = result.text
    if source and source.get("from"):
        text_out = f"📨 З: {source['from']}\n{text_out}"
    st = await budget.status()
    if st["daily_limit"] and st["spent_today"] >= st["daily_limit"] * 0.8:
        text_out += f"\n\n⚠️ Використано {st['spent_today'] * 100 // st['daily_limit']}% денного ліміту ШІ"
    await message.answer(text_out, reply_markup=markup)


COMMANDS_HELP = ("Команди: /bug — повідомити про баг, /calendar — календар подій, /power — світло і заряд станції, "
                 "/usage — витрати на ШІ, /help — що вміє бот")
COMMANDS_HELP_ADMIN = ("Команди: /bug — записати баг, /bugs — список багів, /calendar — календар подій, "
                       "/outages — відключення за тиждень, /power — світло і заряд станції, /usage — витрати на ШІ, "
                       "/deploy — оновити бота з GitHub, /rollback — повернути попередню версію, "
                       "/restart — перезапустити бота, /help — що вміє бот")


@dp.message(StateFilter(None), F.text)
async def handle_text(message: Message):
    if message.text.startswith("/") and not message.forward_origin:
        # Невідома команда — не витрачаємо на неї ШІ
        await message.answer(commands_help(message))
        return
    await reply_with(message, message.text, source=forward_source(message))


VOICE_FILTER = F.voice | F.audio | F.video_note | F.document.mime_type.startswith("audio/")
MAX_AUDIO_BYTES = 20_000_000  # більше Telegram боту не віддає
VOICE_HINT = "[Voice message, transcribed automatically: words may be misheard, read by meaning]\n"


@dp.message(StateFilter(None), VOICE_FILTER)
async def handle_voice(message: Message):
    """Голосове, аудіо або кружечок: розпізнаємо локально (без токенів), далі — як звичайний текст."""
    media = message.voice or message.audio or message.video_note or message.document
    if (getattr(media, "duration", 0) or 0) > voice.MAX_SECONDS:
        await message.answer(f"🎙 Задовге: розпізнаю записи до {voice.MAX_SECONDS // 60} хв.")
        return
    if (media.file_size or 0) > MAX_AUDIO_BYTES:
        await message.answer("🎙 Файл завеликий: Telegram дає боту файли до 20 МБ.")
        return
    if not voice.available():
        await message.answer("🎙 Голосові ще не налаштовані: на комп'ютері з ботом треба виконати "
                             "pip install faster-whisper і перезапустити бота.")
        return

    status = await message.answer("🎙 Розпізнаю…")
    try:
        # «друкує…» гасне за 5 с, а розпізнавання триває довше: оновлюємо, поки не закінчимо
        async with ChatActionSender.typing(chat_id=message.chat.id, bot=bot):
            audio = (await bot.download(media.file_id)).read()
            text = await voice.transcribe(audio)
    except Exception:
        logging.exception("Помилка розпізнавання голосу")
        await safe_edit(status, "🎙 Не вдалося розпізнати, спробуй ще раз або напиши текстом.")
        return
    if not text:
        await safe_edit(status, "🎙 Не розчув 🤷 Спробуй ще раз або напиши текстом.")
        return

    shown = text if len(text) <= 3500 else text[:3500] + "…"  # ліміт повідомлення в Telegram — 4096
    await safe_edit(status, f"🎙 «{shown}»")
    if message.caption:
        text = f"{message.caption}\n{text}"
    await reply_with(message, VOICE_HINT + text, source=forward_source(message))


IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}


MAX_ALBUM_IMAGES = 5  # кожне фото — ~1,5 тис. токенів; довгий чек зазвичай вміщається в 2–4 фото


def image_file(message: Message) -> tuple[str, str] | str | None:
    """(file_id, media_type) зображення з повідомлення; "too_big" для завеликого файлу; None — не зображення."""
    if message.photo:
        # Telegram дає кілька розмірів фото. Беремо найбільший до 1280 px:
        # текст на скріншоті читається, а токенів іде мінімум.
        photo = next((p for p in reversed(message.photo) if max(p.width, p.height) <= 1280),
                     message.photo[0])
        return photo.file_id, "image/jpeg"
    if message.document and message.document.mime_type in IMAGE_TYPES:
        if (message.document.file_size or 0) > 5_000_000:
            return "too_big"
        return message.document.file_id, message.document.mime_type
    return None


@dp.message(StateFilter(None), F.photo | F.document)
async def handle_image(message: Message):
    caption = message.caption or ""
    parts = [message]
    if message.media_group_id:
        parts = await collect_album(message)
        if parts is None:
            return  # частина альбому: її обробить перше повідомлення
        # Текст альбому зазвичай у підписі одного з фото
        caption = next((m.caption for m in parts if m.caption), "")
        if message.forward_origin:
            # Пересланий допис: фото там зазвичай ілюстрації, для змісту вистачає першого — так дешевше
            parts = parts[:1]
        message = parts[0]

    files = [image_file(m) for m in parts]
    if "too_big" in files:
        await message.answer("Файл завеликий. Надішли зображення як фото, а не файлом.")
        return
    files = [f for f in files if f][:MAX_ALBUM_IMAGES]
    if not files:
        await message.answer("Поки що вмію читати текст, посилання, зображення і голосові.")
        return

    # Фото альбому качаємо одночасно, а не по черзі: чек на 4 фото розбираємо помітно раніше
    data = await asyncio.gather(*(bot.download(file_id) for file_id, _ in files))
    images = [(d.read(), media_type) for d, (_, media_type) in zip(data, files)]
    if len(parts) > MAX_ALBUM_IMAGES:
        await message.answer(f"Розберу перші {MAX_ALBUM_IMAGES} фото з {len(parts)}.")
    (image, media_type), more = images[0], images[1:]
    await reply_with(message, caption, image, media_type, forward_source(message), more_images=more)


@dp.message(StateFilter(None), F.forward_origin, F.caption)
async def handle_forwarded_media(message: Message):
    """Пересланий допис з відео чи іншим вкладенням: зберігаємо за текстом підпису."""
    await reply_with(message, message.caption, source=forward_source(message))


# ---------- Події: календар, пропозиції, нагадування ----------

async def new_event_buttons(user: User, items: list[Item]) -> list[InlineKeyboardButton]:
    """Під щойно збереженою подією: «📅 В календар» і «👥 Запропонувати …»."""
    dated = [i for i in items if events.has_date(i)]
    if not dated:
        return []
    item = dated[0]
    token = await events.calendar_token(user)
    buttons = [InlineKeyboardButton(text="📅 В календар", url=events.add_url(item, token))]
    partner = await events.user_by_tg(events.partner_tg(user) or 0)
    if partner:
        buttons.append(InlineKeyboardButton(text=f"👥 Запропонувати: {partner.name}"[:60],
                                            callback_data=EventCb(action="invite", item_id=item.id).pack()))
    return buttons


def invite_keyboard(item_id: int):
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Йду теж", callback_data=EventCb(action="going", item_id=item_id))
    kb.button(text="❌ Не цього разу", callback_data=EventCb(action="decline", item_id=item_id))
    kb.adjust(2)
    return kb.as_markup()


def event_reminder_keyboard(item: Item, token: str):
    kb = InlineKeyboardBuilder()
    maps = events.maps_url(item)
    if maps:
        kb.button(text="🗺 Маршрут", url=maps)
    if (item.data or {}).get("url"):
        kb.button(text="🔗 Квитки / деталі", url=item.data["url"])
    kb.button(text="📅 В календар", url=events.add_url(item, token))
    kb.button(text="🔕 Не нагадувати", callback_data=EventCb(action="mute", item_id=item.id))
    kb.adjust(2)
    return kb.as_markup()


@dp.callback_query(EventCb.filter())
async def on_event(cb: CallbackQuery, callback_data: EventCb):
    user = await repo.get_or_create_user(cb.from_user.id, cb.from_user.first_name)
    item = await events.visible_item(user, callback_data.item_id)
    if item is None or not events.has_date(item):
        await cb.answer("Подію не знайдено або видалено", show_alert=True)
        return
    action = callback_data.action

    if action == "invite":
        partner, status = await events.invite(item, user)
        if status == "no_partner":
            await cb.answer("Партнер ще не писав боту: хай натисне /start", show_alert=True)
        elif status == "already_going":
            await cb.answer(f"{partner.name} вже йде 💛", show_alert=True)
        else:
            await events.notify_invite(item, user, partner)
            await cb.answer(f"Запропоновано: {partner.name}")
        return

    if action in ("going", "decline"):
        going = action == "going"
        await events.join(item, user.id, "going" if going else "declined")
        await events.notify_response(item, user, going)
        token = await events.calendar_token(user)
        if going:
            kb = InlineKeyboardBuilder()
            kb.button(text="📅 Додати в календар зараз", url=events.add_url(item, token))
            await safe_edit(cb.message, f"{cb.message.text}\n\n✅ Ти йдеш. Нагадаю заздалегідь.", kb.as_markup())
        else:
            await safe_edit(cb.message, f"{cb.message.text}\n\n❌ Не цього разу")
        await cb.answer()
        return

    if action in ("mute", "unmute"):
        muted = action == "mute"
        if not await events.set_muted(item.id, user.id, muted):
            await cb.answer("Ти не учасник цієї події", show_alert=True)
            return
        kb = InlineKeyboardBuilder()
        kb.button(text="🔔 Нагадувати знову" if muted else "🔕 Не нагадувати",
                  callback_data=EventCb(action="unmute" if muted else "mute", item_id=item.id))
        try:
            await cb.message.edit_reply_markup(reply_markup=kb.as_markup())
        except TelegramBadRequest:
            pass
        await cb.answer("Більше не нагадаю про цю подію" if muted else "Нагадування увімкнено")


def calendar_message(token: str):
    kb = InlineKeyboardBuilder()
    kb.button(text="📅 Підписатися на календар", url=events.subscribe_url(token))
    kb.button(text="🔁 Нове посилання", callback_data=CalendarCb(action="rotate"))
    kb.adjust(1)
    text = ("📅 Твій календар подій: усе, на що ти йдеш, з'являтиметься в Google чи Apple Календарі.\n\n"
            "• iPhone: натисни кнопку і підтверди підписку.\n"
            "• Xiaomi / Google: відкрий кнопку на комп'ютері й додай календар «За URL».\n\n"
            "Посилання особисте, нікому його не пересилай.")
    return text, kb.as_markup()


@dp.callback_query(CalendarCb.filter())
async def on_calendar(cb: CallbackQuery, callback_data: CalendarCb):
    user = await repo.get_or_create_user(cb.from_user.id, cb.from_user.first_name)
    token = await events.calendar_token(user, rotate=True)
    text, markup = calendar_message(token)
    await safe_edit(cb.message, text + "\n\n🔁 Старе посилання більше не працює: підпишись наново.", markup)
    await cb.answer("Нове посилання готове")


# ---------- Витрата за щойно куплене ----------

@dp.callback_query(ExpenseCb.filter())
async def on_expense(cb: CallbackQuery, callback_data: ExpenseCb, state: FSMContext):
    user = await repo.get_or_create_user(cb.from_user.id, cb.from_user.first_name)
    titles = await repo.bought_titles(user, callback_data.log_id)
    await state.set_state(AwaitExpense.waiting)
    await state.update_data(note=", ".join(titles)[:300])
    what = f" за: {', '.join(titles)}" if titles else ""
    await cb.message.answer(f"Скільки заплатив{what}? Напиши суму, наприклад 340 (або /cancel)")
    await cb.answer()


@dp.message(AwaitExpense.waiting, F.text)
async def set_expense(message: Message, state: FSMContext):
    cents = money.to_cents(message.text)
    if cents is None:
        await message.answer("Не бачу суми. Напиши число, наприклад 340, або /cancel")
        return
    data = await state.get_data()
    await state.clear()
    user = await repo.get_or_create_user(message.from_user.id, message.from_user.first_name)
    # Покупки спільні, тож і витрата на них за замовчуванням спільна
    tx = await money.add(user, "expense", cents, "Продукти", data.get("note"), shared=True)
    log_id = await repo.create_log(user, [{"op": "tx_created", "tx_id": tx.id}])
    warning = await money.budget_warning(user, tx)
    text = money.describe(tx) + (f"\n{warning}" if warning else "")
    await message.answer(text, reply_markup=summary_keyboard(log_id, []))


# ---------- Замовлення страв ----------

ORDER_STATUS = {"accept": "accepted", "decline": "declined", "cooked": "cooked", "cancel": "cancelled"}


@dp.callback_query(orders.OrderCb.filter())
async def on_order(cb: CallbackQuery, callback_data: orders.OrderCb):
    user = await repo.get_or_create_user(cb.from_user.id, cb.from_user.first_name)
    order = await orders.get(callback_data.order_id)
    if order is None:
        await cb.answer("Замовлення не знайдено", show_alert=True)
        return

    if callback_data.action == "missing":
        results = await repo.add_missing_to_cart(user, order.recipe_id) if order.recipe_id else None
        added = [i.title for i, status in results or [] if status != "exists"]
        await cb.answer("У покупки: " + ", ".join(added) if added else "Усе вже є в покупках", show_alert=True)
        return

    updated = await orders.set_status(user, order.id, ORDER_STATUS.get(callback_data.action, ""))
    if updated is None:
        await cb.answer("Цю дію вже не можна виконати", show_alert=True)
        return

    requester = await orders.name_of(updated.requester_tg)
    missing = await orders.missing_for(updated, user) if updated.status == "accepted" else []
    await safe_edit(cb.message, orders.order_text(updated, requester, missing),
                    orders.cook_keyboard(updated, bool(missing)))
    await cb.answer()

    if updated.status == "cooked":
        used = await orders.used_stock(user, updated.recipe_id)
        if used:
            await cb.message.answer(orders.FINISH_PROMPT, reply_markup=orders.finish_keyboard(used))


@dp.callback_query(orders.FinishCb.filter())
async def on_finish(cb: CallbackQuery, callback_data: orders.FinishCb):
    user = await repo.get_or_create_user(cb.from_user.id, cb.from_user.first_name)
    result = await repo.stock_to_cart(user, callback_data.stock_id)
    if result is None:
        await cb.answer("Вже прибрано", show_alert=False)
        return
    item, _ = result
    await cb.answer(f"{item.title} → у покупки")
    # Прибираємо натиснуту кнопку з повідомлення
    markup = cb.message.reply_markup
    if markup:
        rows = [[b for b in row if b.callback_data != cb.data] for row in markup.inline_keyboard]
        rows = [row for row in rows if row]
        try:
            await cb.message.edit_reply_markup(reply_markup=InlineKeyboardMarkup(inline_keyboard=rows) if rows else None)
        except TelegramBadRequest:
            pass


# ---------- Кнопка «Скасувати» ----------

@dp.callback_query(UndoCb.filter())
async def on_undo(cb: CallbackQuery, callback_data: UndoCb):
    user = await repo.get_or_create_user(cb.from_user.id, cb.from_user.first_name)
    if await repo.undo_log(user, callback_data.log_id):
        await safe_edit(cb.message, f"{cb.message.text}\n\n↩️ Скасовано")
        await cb.answer("Скасовано")
    else:
        await cb.answer("Вже скасовано", show_alert=True)


# ---------- Кнопка «Відсутнє в покупки» ----------

@dp.callback_query(RecipeCb.filter())
async def on_recipe_missing(cb: CallbackQuery, callback_data: RecipeCb):
    user = await repo.get_or_create_user(cb.from_user.id, cb.from_user.first_name)
    results = await repo.add_missing_to_cart(user, callback_data.recipe_id)
    if results is None:
        await cb.answer("Рецепт не знайдено", show_alert=True)
        return
    if not results:
        await cb.answer("Усе вже є на складі ✅", show_alert=True)
        return

    ops = []
    added = []
    for item, status in results:
        ops += cart_ops(item, status)
        added.append(item.title if status != "exists" else f"{item.title} (вже було)")
    markup = summary_keyboard(await repo.create_log(user, ops), []) if ops else None
    await cb.message.answer("🛒 Додано в покупки: " + ", ".join(added), reply_markup=markup)
    await cb.answer()


# ---------- Кнопки редагування ----------

@dp.callback_query(EditCb.filter())
async def on_edit(cb: CallbackQuery, callback_data: EditCb, state: FSMContext):
    user = await repo.get_or_create_user(cb.from_user.id, cb.from_user.first_name)
    action, item_id, value = callback_data.action, callback_data.item_id, callback_data.value

    item = await repo.get_item(user, item_id)
    if item is None:
        await cb.answer("Запис не знайдено або видалено", show_alert=True)
        return

    # Відкрити картку окремим повідомленням
    if action == "open":
        await cb.message.answer(item_card(item), reply_markup=edit_keyboard(item, user))
        await cb.answer()
        return

    if action == "done":
        await safe_edit(cb.message, format_item(item) + "\n✅ Збережено")
        await cb.answer()
        return

    if action == "del":
        await repo.delete_item(user, item_id)
        await safe_edit(cb.message, f"🗑 Видалено: {item.title}")
        await cb.answer("Видалено")
        return

    if action == "title":
        await state.set_state(EditTitle.waiting)
        await state.update_data(item_id=item_id, chat_id=cb.message.chat.id, card_id=cb.message.message_id)
        await cb.message.answer("Напиши нову назву (або /cancel):")
        await cb.answer()
        return

    # Показати варіанти вибору
    choices = {
        "type": ("set_type", [TYPE_LABELS[k] for k in TYPE_KEYS], False),
        "cat": ("set_cat", CATEGORIES, True),
        "proj": ("set_proj", PROJECT_KEYS, True),
    }
    if action in choices:
        set_action, options, with_none = choices[action]
        await cb.message.edit_reply_markup(reply_markup=choice_keyboard(item_id, set_action, options, with_none))
        await cb.answer()
        return

    # Застосувати зміну
    if action == "set_type" and pick(TYPE_KEYS, value):
        item = await repo.update_item(user, item_id, type=pick(TYPE_KEYS, value))
    elif action == "set_cat":
        item = await repo.update_item(user, item_id, category=pick(CATEGORIES, value))
    elif action == "set_proj":
        item = await repo.update_item(user, item_id, project=pick(PROJECT_KEYS, value))
    elif action == "imp":
        item = await repo.update_item(user, item_id, is_important=not item.is_important)
    elif action == "vis":
        item = await repo.set_visibility(user, item_id, item.visibility != "shared") or item

    # "menu" і всі зміни повертають до картки
    await safe_edit(cb.message, item_card(item), edit_keyboard(item, user))
    await cb.answer()


# Меню команд у Telegram («/» або кнопка біля поля вводу): Олі — звичайні, адміну — ще й технічні
COMMANDS = [
    BotCommand(command="power", description="💡 Світло і заряд станції"),
    BotCommand(command="calendar", description="📅 Календар подій"),
    BotCommand(command="usage", description="🤖 Витрати на ШІ"),
    BotCommand(command="bug", description="🐞 Повідомити про баг"),
    BotCommand(command="help", description="❓ Що вміє бот"),
]
ADMIN_COMMANDS = COMMANDS + [
    BotCommand(command="outages", description="⚡ Відключення за тиждень"),
    BotCommand(command="bugs", description="🐞 Список багів"),
    BotCommand(command="deploy", description="⬆️ Оновити бота з GitHub"),
    BotCommand(command="rollback", description="↩️ Повернути попередню версію"),
    BotCommand(command="restart", description="🔄 Перезапустити бота"),
]


async def setup_menu_button():
    logging.info("Mini App URL: %s", settings.webapp_url)
    await bot.set_chat_menu_button(
        menu_button=MenuButtonWebApp(text="Відкрити", web_app=WebAppInfo(url=settings.webapp_url))
    )
    try:
        await bot.set_my_commands(COMMANDS, scope=BotCommandScopeAllPrivateChats())
        if settings.allowed_user_ids:
            await bot.set_my_commands(ADMIN_COMMANDS, scope=BotCommandScopeChat(chat_id=settings.allowed_user_ids[0]))
    except Exception:
        logging.exception("Не вдалося задати меню команд")
