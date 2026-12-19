"""Події: хто йде, пропозиції партнеру, нагадування і календар (ICS / Google)."""

import logging
import secrets
from datetime import date, datetime, time, timedelta
from urllib.parse import quote, urlencode, urlparse

from sqlalchemy import delete, or_, select

from app import timeutil
from app.config import settings
from app.db import EventParticipant, Item, Session, User

REMINDER_HOUR = 10                 # «за 2 дні» і «за день» — о 10:00
QUIET_FROM, QUIET_TO = 22, 8       # уночі не нагадуємо
DEFAULT_DURATION = timedelta(hours=2)
WEEKDAYS = ["пн", "вт", "ср", "чт", "пт", "сб", "нд"]


# ---------- Дати події ----------

def has_date(item: Item) -> bool:
    return bool((item.data or {}).get("event_date"))


def _parse_time(value: str | None) -> time | None:
    if not value:
        return None
    hours, minutes = value.split(":")
    return time(int(hours), int(minutes))


def start_of(item: Item) -> datetime | None:
    d = item.data or {}
    if not d.get("event_date"):
        return None
    return datetime.combine(date.fromisoformat(d["event_date"]), _parse_time(d.get("event_time")) or time(0))


def end_of(item: Item) -> datetime | None:
    """Кінець події: для подій «на весь день» — кінець останнього дня."""
    d = item.data or {}
    start = start_of(item)
    if start is None:
        return None
    if d.get("event_time"):
        if d.get("end_time"):
            end = datetime.combine(date.fromisoformat(d.get("end_date") or d["event_date"]), _parse_time(d["end_time"]))
            return end if end > start else start + DEFAULT_DURATION
        return start + DEFAULT_DURATION
    last_day = date.fromisoformat(d.get("end_date") or d["event_date"])
    return datetime.combine(last_day + timedelta(days=1), time(0))


def reminder_plan(item: Item) -> list[tuple[str, datetime]]:
    """Коли нагадувати: за 2 дні і за день о 10:00, і за 3 години, якщо відомий час."""
    start = start_of(item)
    if start is None:
        return []
    day = start.date()
    plan = [("2d", datetime.combine(day - timedelta(days=2), time(REMINDER_HOUR))),
            ("1d", datetime.combine(day - timedelta(days=1), time(REMINDER_HOUR)))]
    if (item.data or {}).get("event_time"):
        plan.append(("3h", start - timedelta(hours=3)))
    return plan


def already_due(item: Item) -> list[str]:
    """Нагадування, час яких уже минув: щойно доданій події їх не надсилаємо."""
    now = timeutil.now()
    return [kind for kind, at in reminder_plan(item) if at <= now]


# ---------- Учасники ----------

async def join(item: Item, user_id: int, status: str = "going", invited_by: int | None = None) -> EventParticipant:
    """Додає або оновлює учасника. Прострочені нагадування позначаємо надісланими одразу."""
    async with Session() as s:
        p = await s.scalar(select(EventParticipant).where(
            EventParticipant.item_id == item.id, EventParticipant.user_id == user_id))
        if p is None:
            p = EventParticipant(item_id=item.id, user_id=user_id, invited_by=invited_by,
                                 sent=already_due(item), created_at=timeutil.now())
            s.add(p)
        elif status == "going" and p.status != "going":
            p.sent = sorted(set(p.sent or []) | set(already_due(item)))
        p.status = status
        if status == "invited":
            p.invited_by = invited_by
            p.invite_reminded = False
            p.created_at = timeutil.now()
        await s.commit()
        return p


async def participants(item_id: int) -> list[EventParticipant]:
    async with Session() as s:
        return list(await s.scalars(select(EventParticipant).where(EventParticipant.item_id == item_id)))


async def participants_of(item_ids: list[int]) -> dict[int, list[EventParticipant]]:
    """Учасники кількох подій одним запитом: {id події: [учасники]}."""
    found: dict[int, list[EventParticipant]] = {item_id: [] for item_id in item_ids}
    if not item_ids:
        return found
    async with Session() as s:
        for p in await s.scalars(select(EventParticipant).where(EventParticipant.item_id.in_(item_ids))):
            found[p.item_id].append(p)
    return found


async def status_of(item_id: int, user_id: int) -> EventParticipant | None:
    async with Session() as s:
        return await s.scalar(select(EventParticipant).where(
            EventParticipant.item_id == item_id, EventParticipant.user_id == user_id))


async def set_muted(item_id: int, user_id: int, muted: bool) -> bool:
    async with Session() as s:
        p = await s.scalar(select(EventParticipant).where(
            EventParticipant.item_id == item_id, EventParticipant.user_id == user_id))
        if p is None:
            return False
        p.muted = muted
        await s.commit()
        return True


def forget_statement(item_id: int):
    """Видалення учасників разом із подією (викликається в тій самій сесії, що й видалення запису)."""
    return delete(EventParticipant).where(EventParticipant.item_id == item_id)


async def backfill() -> int:
    """Події, збережені до появи учасників: автор стає учасником. Запускається при старті."""
    added = 0
    async with Session() as s:
        known = set(await s.scalars(select(EventParticipant.item_id)))
        for item in await s.scalars(select(Item).where(Item.type == "event")):
            if item.id not in known and has_date(item):
                s.add(EventParticipant(item_id=item.id, user_id=item.owner_id, sent=already_due(item)))
                added += 1
        await s.commit()
    return added


# ---------- Пропозиція партнеру ----------

def partner_tg(user: User) -> int | None:
    others = [tid for tid in settings.allowed_user_ids if tid != user.telegram_id]
    return others[0] if others else None


async def user_by_tg(telegram_id: int) -> User | None:
    async with Session() as s:
        return await s.scalar(select(User).where(User.telegram_id == telegram_id))


async def user_by_id(user_id: int) -> User | None:
    async with Session() as s:
        return await s.get(User, user_id)


async def invite(item: Item, inviter: User) -> tuple[User | None, str]:
    """Пропонує подію партнеру. Повертає (партнер, статус): invited / already_going / no_partner."""
    tg = partner_tg(inviter)
    partner = await user_by_tg(tg) if tg else None
    if partner is None:
        # Партнер ще жодного разу не писав боту: не знаємо його в базі і не можемо надіслати повідомлення
        return None, "no_partner"
    current = await status_of(item.id, partner.id)
    if current and current.status == "going":
        return partner, "already_going"
    async with Session() as s:
        stored = await s.get(Item, item.id)
        stored.visibility = "shared"  # запропонована подія видна обом
        await s.commit()
    await join(item, partner.id, "invited", invited_by=inviter.id)
    if await status_of(item.id, inviter.id) is None:
        await join(item, inviter.id, "going")  # хто пропонує, той і сам іде
    return partner, "invited"


async def notify_invite(item: Item, inviter: User, partner: User) -> None:
    from app.assistant import format_details
    from app.bot import bot, invite_keyboard  # тут: bot.py імпортує цей модуль

    text = f"📅 {inviter.name} пропонує: {item.title}"
    details = format_details(item)
    if details:
        text += f"\n{details}"
    try:
        await bot.send_message(partner.telegram_id, text, reply_markup=invite_keyboard(item.id))
    except Exception:
        logging.exception("Не вдалося надіслати пропозицію")


async def notify_response(item: Item, responder: User, going: bool) -> None:
    from app.bot import bot

    others = [p for p in await participants(item.id) if p.user_id != responder.id and p.status == "going"]
    for p in others:
        other = await user_by_id(p.user_id)
        if other is None:
            continue
        text = (f"💛 {responder.name} йде з тобою: {item.title}" if going
                else f"😔 {responder.name} не зможе: {item.title}")
        try:
            await bot.send_message(other.telegram_id, text)
        except Exception:
            logging.exception("Не вдалося повідомити про відповідь")


# ---------- Посилання ----------

def base_url() -> str:
    return settings.webapp_url.rstrip("/")


async def calendar_token(user: User, rotate: bool = False) -> str:
    async with Session() as s:
        stored = await s.get(User, user.id)
        if rotate or not stored.calendar_token:
            stored.calendar_token = secrets.token_urlsafe(24)
            await s.commit()
        user.calendar_token = stored.calendar_token
        return stored.calendar_token


async def user_by_token(token: str) -> User | None:
    if not token or len(token) < 16:
        return None
    async with Session() as s:
        return await s.scalar(select(User).where(User.calendar_token == token))


def feed_url(token: str) -> str:
    return f"{base_url()}/cal/{token}.ics"


def webcal_url(token: str) -> str:
    return "webcal://" + feed_url(token).split("://", 1)[1]


def subscribe_url(token: str) -> str:
    return f"{base_url()}/cal/subscribe/{token}"


def add_url(item: Item, token: str) -> str:
    """Одне посилання для обох телефонів: сервер сам вирішить — Google чи файл для iPhone."""
    return f"{base_url()}/cal/add/{item.id}?t={token}"


def maps_url(item: Item) -> str | None:
    d = item.data or {}
    query = ", ".join(filter(None, [d.get("place"), d.get("address")]))
    return f"https://www.google.com/maps/search/?api=1&query={quote(query)}" if query else None


def google_template_url(item: Item) -> str:
    d = item.data or {}
    start, end = start_of(item), end_of(item)
    if d.get("event_time"):
        dates = f"{start:%Y%m%dT%H%M%S}/{end:%Y%m%dT%H%M%S}"
    else:
        dates = f"{start:%Y%m%d}/{end:%Y%m%d}"
    params = {"action": "TEMPLATE", "text": item.title, "dates": dates, "ctz": "Europe/Kyiv",
              "details": description(item), "location": location(item)}
    return "https://calendar.google.com/calendar/render?" + urlencode({k: v for k, v in params.items() if v})


def location(item: Item) -> str:
    d = item.data or {}
    return ", ".join(filter(None, [d.get("place"), d.get("address")]))


def description(item: Item) -> str:
    d = item.data or {}
    parts = [item.body or ""]
    if d.get("url"):
        parts.append(f"🔗 {d['url']}")
    if d.get("source"):
        parts.append(f"📨 {d['source']}" + (f" — {d['source_link']}" if d.get("source_link") else ""))
    return "\n".join(p for p in parts if p).strip()


# ---------- ICS ----------

def _esc(value: str) -> str:
    return (value or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _fold(line: str) -> str:
    """Рядки ICS — не довші за 75 байтів; продовження починається з пробілу."""
    raw = line.encode("utf-8")
    if len(raw) <= 75:
        return line
    parts, chunk = [], b""
    for ch in line:
        b = ch.encode("utf-8")
        if len(chunk) + len(b) > (75 if not parts else 74):
            parts.append(chunk.decode("utf-8"))
            chunk = b""
        chunk += b
    parts.append(chunk.decode("utf-8"))
    return "\r\n ".join(parts)


def _utc(moment: datetime) -> str:
    return moment.replace(tzinfo=timeutil.KYIV).astimezone(timeutil.UTC).strftime("%Y%m%dT%H%M%SZ")


def vevent(item: Item) -> list[str]:
    d = item.data or {}
    start, end = start_of(item), end_of(item)
    host = urlparse(base_url()).hostname or "stepbot"
    lines = ["BEGIN:VEVENT", f"UID:stepbot-{item.id}@{host}", f"DTSTAMP:{_utc(timeutil.now())}"]
    if d.get("event_time"):
        lines += [f"DTSTART:{_utc(start)}", f"DTEND:{_utc(end)}"]
    else:
        lines += [f"DTSTART;VALUE=DATE:{start:%Y%m%d}", f"DTEND;VALUE=DATE:{end:%Y%m%d}"]
    lines.append(f"SUMMARY:{_esc(item.title)}")
    if location(item):
        lines.append(f"LOCATION:{_esc(location(item))}")
    if description(item):
        lines.append(f"DESCRIPTION:{_esc(description(item))}")
    if d.get("url"):
        lines.append(f"URL:{d['url']}")
    lines.append("END:VEVENT")
    return lines


def calendar(items: list[Item], name: str) -> str:
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//FamilyAssistantBot//UA", "CALSCALE:GREGORIAN",
             "METHOD:PUBLISH", f"X-WR-CALNAME:{_esc(name)}", "X-WR-TIMEZONE:Europe/Kyiv",
             "REFRESH-INTERVAL;VALUE=DURATION:PT1H", "X-PUBLISHED-TTL:PT1H"]
    for item in items:
        if has_date(item):
            lines += vevent(item)
    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold(line) for line in lines) + "\r\n"


async def feed_items(user: User) -> list[Item]:
    """Події, на які людина йде і які їй видно (свої або спільні)."""
    async with Session() as s:
        rows = await s.scalars(
            select(Item)
            .join(EventParticipant, EventParticipant.item_id == Item.id)
            .where(EventParticipant.user_id == user.id, EventParticipant.status == "going",
                   or_(Item.owner_id == user.id, Item.visibility == "shared"))
        )
        return list(rows)


async def visible_item(user: User, item_id: int) -> Item | None:
    async with Session() as s:
        return await s.scalar(select(Item).where(
            Item.id == item_id, or_(Item.owner_id == user.id, Item.visibility == "shared")))


# ---------- Нагадування ----------

def when_text(item: Item) -> str:
    """«Завтра о 19:00», «Післязавтра, сб 10.10», «Сьогодні о 19:00 (через 3 год)»."""
    start = start_of(item)
    now = timeutil.now()
    days = (start.date() - now.date()).days
    has_time = bool((item.data or {}).get("event_time"))
    if days == 0:
        label = "Сьогодні"
    elif days == 1:
        label = "Завтра"
    elif days == 2:
        label = f"Післязавтра, {WEEKDAYS[start.weekday()]} {start:%d.%m}"
    else:
        label = f"{WEEKDAYS[start.weekday()]}, {start:%d.%m}"
    if has_time:
        label += f" о {start:%H:%M}"
        if days == 0 and start > now:
            hours = max(1, round((start - now).total_seconds() / 3600))
            label += f" (через {hours} год)"
    return label


def quiet_now() -> bool:
    hour = timeutil.now().hour
    return hour >= QUIET_FROM or hour < QUIET_TO


async def due_reminders() -> list[tuple[EventParticipant, Item, str]]:
    """Що надіслати зараз: (учасник, подія, вид). Позначає надісланим одразу, щоб не дублювати."""
    if quiet_now():
        return []
    now = timeutil.now()
    out = []
    async with Session() as s:
        rows = (await s.execute(
            select(EventParticipant, Item).join(Item, Item.id == EventParticipant.item_id)
            .where(EventParticipant.status.in_(("going", "invited")))
        )).all()
        for p, item in rows:
            start, end = start_of(item), end_of(item)
            if start is None or now >= (start if (item.data or {}).get("event_time") else end):
                continue
            plan = reminder_plan(item)
            if p.status == "invited":
                # Разове нагадування про пропозицію, разом із першим нагадуванням після запрошення
                if not p.invite_reminded and any(p.created_at < at <= now for _, at in plan):
                    p.invite_reminded = True
                    out.append((p, item, "invite"))
                continue
            if p.muted:
                continue
            sent = set(p.sent or [])
            due = [kind for kind, at in plan if at <= now and kind not in sent]
            if due:
                p.sent = sorted(sent | set(due))
                out.append((p, item, due[-1]))  # лише найсвіжіше, без серії повідомлень
        await s.commit()
    return out


async def send_reminders() -> int:
    from app.bot import bot, event_reminder_keyboard, invite_keyboard  # тут: bot.py імпортує цей модуль

    sent = 0
    for p, item, kind in await due_reminders():
        user = await user_by_id(p.user_id)
        if user is None:
            continue
        where = location(item)
        if kind == "invite":
            inviter = await user_by_id(p.invited_by) if p.invited_by else None
            text = (f"📅 Нагадую: {inviter.name if inviter else 'тобі'} пропонує «{item.title}»\n"
                    f"🗓 {when_text(item)}" + (f"\n📍 {where}" if where else ""))
            markup = invite_keyboard(item.id)
        else:
            text = f"🗓 {when_text(item)} — {item.title}" + (f"\n📍 {where}" if where else "")
            together = [q for q in await participants(item.id) if q.user_id != p.user_id and q.status == "going"]
            if together:
                partner = await user_by_id(together[0].user_id)
                text += f"\n👥 Разом з: {partner.name}" if partner else ""
            token = await calendar_token(user)
            markup = event_reminder_keyboard(item, token)
        try:
            await bot.send_message(user.telegram_id, text, reply_markup=markup)
            sent += 1
        except Exception:
            logging.exception("Не вдалося надіслати нагадування")
    return sent
