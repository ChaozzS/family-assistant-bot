"""Облік фінансів: надходження і витрати в гривнях, підсумки за період."""

import re
from datetime import date, timedelta

from sqlalchemy import or_, select

from app import timeutil
import calendar

from app.db import Budget, Recurring, Session, Transaction, User
from app.taxonomy import EXPENSE_CATEGORIES, INCOME_CATEGORIES, PRODUCT_GROUPS

MAX_CENTS = 100_000_000_00  # 100 млн грн: більше — точно помилка розпізнавання

MONTHS = ["січень", "лютий", "березень", "квітень", "травень", "червень", "липень",
          "серпень", "вересень", "жовтень", "листопад", "грудень"]


def today() -> date:
    return timeutil.today()


def to_cents(value) -> int | None:
    """«1 234,50», 1234.5, "250 грн" -> копійки. None, якщо суму не вдалося прочитати."""
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        text = re.sub(r"[^\d,.\-]", "", str(value or "").replace(" ", ""))
        if text.count(",") == 1 and text.count(".") == 0:
            text = text.replace(",", ".")
        text = text.replace(",", "")
        try:
            number = float(text)
        except ValueError:
            return None
    cents = round(number * 100)
    return cents if 0 < cents <= MAX_CENTS else None


def fmt(cents: int, sign: str = "") -> str:
    """123450 -> «1 234,50 ₴», 25000 -> «250 ₴»."""
    whole, frac = divmod(abs(cents), 100)
    text = f"{whole:,}".replace(",", " ")
    if frac:
        text += f",{frac:02d}"
    return f"{sign}{text} ₴"


def parse_day(value) -> date:
    try:
        return date.fromisoformat(str(value)) if value else today()
    except ValueError:
        return today()


def month_range(year: int, month: int) -> tuple[date, date]:
    start = date(year, month, 1)
    end = date(year + (month == 12), month % 12 + 1, 1)
    return start, end


def period_range(period: str) -> tuple[date, date, str]:
    """Початок, кінець (не включно) і назва періоду."""
    now = today()
    if period == "today":
        return now, now + timedelta(days=1), "сьогодні"
    if period == "week":
        start = now - timedelta(days=now.weekday())
        return start, now + timedelta(days=1), "цей тиждень"
    if period == "last_month":
        first = now.replace(day=1)
        prev = first - timedelta(days=1)
        start, end = month_range(prev.year, prev.month)
        return start, end, MONTHS[prev.month - 1]
    if period == "year":
        return date(now.year, 1, 1), date(now.year + 1, 1, 1), f"{now.year} рік"
    start, end = month_range(now.year, now.month)
    return start, end, MONTHS[now.month - 1]


def clean_category(kind: str, category: str | None) -> str:
    allowed = EXPENSE_CATEGORIES if kind == "expense" else INCOME_CATEGORIES
    return category if category in allowed else "Інше"


def icon(tx: Transaction) -> str:
    table = EXPENSE_CATEGORIES if tx.kind == "expense" else INCOME_CATEGORIES
    return table.get(tx.category, "📦")


def describe(tx: Transaction) -> str:
    """«💸 −250 ₴ · Транспорт · Таксі» для відповіді бота."""
    money = fmt(tx.amount_cents, "−" if tx.kind == "expense" else "+")
    head = "💸" if tx.kind == "expense" else "💰"
    parts = [f"{head} {money}", tx.category]
    if tx.note:
        parts.append(tx.note)
    if tx.occurred_on != today():
        parts.append(tx.occurred_on.strftime("%d.%m"))
    if tx.shared:
        parts.append("👥")
    return " · ".join(parts)


# ---------- Робота з базою ----------

def clean_items(raw) -> list[dict] | None:
    """Товари з чека від ШІ → [{"name", "price_cents", "group"}]; без назви рядок пропускаємо."""
    items = []
    for i in raw if isinstance(raw, list) else []:
        name = " ".join(str(i.get("name") or "").split())[:100] if isinstance(i, dict) else ""
        if name:
            group = i.get("group") if i.get("group") in PRODUCT_GROUPS else "Інше"
            items.append({"name": name, "price_cents": to_cents(i.get("price")), "group": group})
    return items[:100] or None


def purchases(txs: list[Transaction]) -> list[dict]:
    """Товари з чеків цих операцій, від найновіших: що, коли, де і за скільки."""
    rows = []
    for tx in txs:
        if tx.kind != "expense":
            continue
        for item in tx.items or []:
            group = item.get("group") if item.get("group") in PRODUCT_GROUPS else "Інше"
            rows.append({"name": item.get("name", "?"), "price_cents": item.get("price_cents"),
                         "group": group, "icon": PRODUCT_GROUPS[group], "date": tx.occurred_on.isoformat(),
                         "store": tx.note, "tx_id": tx.id})
    return rows


def purchase_groups(rows: list[dict]) -> list[dict]:
    """Суми за групами товарів, від найбільшої. Товари без ціни лише рахуються."""
    groups: dict[str, dict] = {}
    for r in rows:
        g = groups.setdefault(r["group"], {"group": r["group"], "icon": r["icon"], "amount_cents": 0, "count": 0})
        g["amount_cents"] += r["price_cents"] or 0
        g["count"] += 1
    return sorted(groups.values(), key=lambda g: (-g["amount_cents"], -g["count"]))


async def search_purchases(user: User, scope: str, query: str, limit: int = 100) -> list[dict]:
    """Пошук товару в усіх чеках за весь час: «кабаноси» → коли, де і за скільки."""
    words = query.lower().split()
    q = select(Transaction).where(Transaction.items.is_not(None), Transaction.kind == "expense")
    q = q.where(Transaction.shared.is_(True)) if scope == "shared" else q.where(Transaction.owner_id == user.id)
    q = q.order_by(Transaction.occurred_on.desc(), Transaction.created_at.desc())
    async with Session() as s:
        txs = list(await s.scalars(q))
    return [r for r in purchases(txs) if all(w in r["name"].lower() for w in words)][:limit]


async def add(user: User, kind: str, amount_cents: int, category: str | None,
              note: str | None = None, day: date | None = None, shared: bool = False,
              items: list[dict] | None = None) -> Transaction:
    kind = "income" if kind == "income" else "expense"
    async with Session() as s:
        tx = Transaction(
            owner_id=user.id,
            kind=kind,
            amount_cents=amount_cents,
            category=clean_category(kind, category),
            note=(" ".join(str(note).split())[:300] or None) if note else None,
            occurred_on=day or today(),
            shared=shared,
            items=items or None,
        )
        s.add(tx)
        await s.commit()
        return tx


async def delete(user: User, tx_id: int) -> bool:
    # Видалити може лише автор запису
    async with Session() as s:
        tx = await s.scalar(select(Transaction).where(Transaction.id == tx_id, Transaction.owner_id == user.id))
        if tx is None:
            return False
        await s.delete(tx)
        await s.commit()
        return True


async def set_shared(user: User, tx_id: int, shared: bool) -> Transaction | None:
    async with Session() as s:
        tx = await s.scalar(select(Transaction).where(Transaction.id == tx_id, Transaction.owner_id == user.id))
        if tx is None:
            return None
        tx.shared = shared
        await s.commit()
        return tx


async def list_for(user: User, scope: str, start: date, end: date) -> list[Transaction]:
    """scope=mine — усі мої операції; shared — спільні операції обох."""
    q = select(Transaction).where(Transaction.occurred_on >= start, Transaction.occurred_on < end)
    if scope == "shared":
        q = q.where(Transaction.shared.is_(True))
    else:
        q = q.where(Transaction.owner_id == user.id)
    q = q.order_by(Transaction.occurred_on.desc(), Transaction.created_at.desc())
    async with Session() as s:
        return list(await s.scalars(q))


def summarize(txs: list[Transaction]) -> dict:
    income = sum(t.amount_cents for t in txs if t.kind == "income")
    expense = sum(t.amount_cents for t in txs if t.kind == "expense")
    by_category: dict[str, int] = {}
    for t in txs:
        if t.kind == "expense":
            by_category[t.category] = by_category.get(t.category, 0) + t.amount_cents
    ranked = sorted(by_category.items(), key=lambda kv: kv[1], reverse=True)
    return {"income": income, "expense": expense, "balance": income - expense, "by_category": ranked}


async def summary_text(user: User, period: str, scope: str = "mine",
                       category: str | None = None) -> str:
    start, end, label = period_range(period)
    txs = await list_for(user, scope, start, end)
    if category:
        txs = [t for t in txs if t.category == category]
    if not txs:
        return f"За {label} записів немає."

    totals = summarize(txs)
    who = "спільні" if scope == "shared" else "твої"
    lines = [f"📊 {label.capitalize()}, {who}:"]
    if category:
        lines.append(f"{category}: {fmt(totals['expense'] or totals['income'])}")
        return "\n".join(lines)
    lines.append(f"💸 Витрати: {fmt(totals['expense'])}")
    if totals["income"]:
        lines.append(f"💰 Надходження: {fmt(totals['income'])}")
        lines.append(f"Баланс: {fmt(totals['balance'], '−' if totals['balance'] < 0 else '+')}")
    if totals["by_category"]:
        top = ", ".join(f"{cat} {fmt(cents)}" for cat, cents in totals["by_category"][:4])
        lines.append(f"Найбільше: {top}")
    return "\n".join(lines)


def visible(user: User):
    return or_(Transaction.owner_id == user.id, Transaction.shared.is_(True))


# ---------- Редагування ----------

async def update(user: User, tx_id: int, kind: str, amount_cents: int, category: str | None,
                 note: str | None, day: date, shared: bool) -> Transaction | None:
    kind = "income" if kind == "income" else "expense"
    async with Session() as s:
        tx = await s.scalar(select(Transaction).where(Transaction.id == tx_id, Transaction.owner_id == user.id))
        if tx is None:
            return None
        tx.kind = kind
        tx.amount_cents = amount_cents
        tx.category = clean_category(kind, category)
        tx.note = (" ".join(str(note).split())[:300] or None) if note else None
        tx.occurred_on = day
        tx.shared = shared
        await s.commit()
        return tx


# ---------- Бюджети ----------

async def budgets_for(user: User, scope: str) -> dict[str, int]:
    """Ліміти на місяць за категоріями: мої особисті або спільні."""
    q = select(Budget)
    q = q.where(Budget.shared.is_(True)) if scope == "shared" else q.where(
        Budget.owner_id == user.id, Budget.shared.is_(False))
    async with Session() as s:
        return {b.category: b.amount_cents for b in await s.scalars(q)}


async def set_budget(user: User, category: str, amount_cents: int, scope: str) -> None:
    """amount_cents = 0 прибирає ліміт. Спільний ліміт на категорію один на двох."""
    shared = scope == "shared"
    category = clean_category("expense", category)
    async with Session() as s:
        q = select(Budget).where(Budget.category == category, Budget.shared.is_(shared))
        if not shared:
            q = q.where(Budget.owner_id == user.id)
        existing = await s.scalar(q)
        if amount_cents <= 0:
            if existing:
                await s.delete(existing)
        elif existing:
            existing.amount_cents = amount_cents
        else:
            s.add(Budget(owner_id=user.id, category=category, amount_cents=amount_cents, shared=shared))
        await s.commit()


async def budget_warning(user: User, tx: Transaction) -> str | None:
    """Попередження, якщо після цієї витрати категорія перевищила місячний ліміт (або 90% від нього)."""
    if tx.kind != "expense":
        return None
    start, end = month_range(tx.occurred_on.year, tx.occurred_on.month)
    warnings = []
    for scope in (["mine", "shared"] if tx.shared else ["mine"]):
        limit = (await budgets_for(user, scope)).get(tx.category)
        if not limit:
            continue
        spent = sum(t.amount_cents for t in await list_for(user, scope, start, end)
                    if t.kind == "expense" and t.category == tx.category)
        if spent >= limit * 0.9:
            label = "спільний ліміт" if scope == "shared" else "ліміт"
            mark = "🚨" if spent > limit else "⚠️"
            warnings.append(f"{mark} {tx.category}: {fmt(spent)} з {fmt(limit)} ({label} на місяць)")
    return "\n".join(warnings) or None


# ---------- Регулярні операції ----------

def due_day(year: int, month: int, day_of_month: int) -> date:
    """День спрацювання: 31 число в лютому стає останнім днем місяця."""
    return date(year, month, min(day_of_month, calendar.monthrange(year, month)[1]))


async def add_recurring(user: User, kind: str, amount_cents: int, category: str | None,
                        note: str | None, day_of_month: int, shared: bool,
                        already_recorded: date | None = None) -> Recurring:
    """already_recorded: дата операції, яку щойно записали вручну, щоб цього місяця не дублювати."""
    kind = "income" if kind == "income" else "expense"
    today_ = today()
    last_run = already_recorded
    if last_run is None and due_day(today_.year, today_.month, day_of_month) < today_:
        # День цього місяця вже минув: заднім числом не записуємо, почнемо з наступного
        last_run = today_
    async with Session() as s:
        rule = Recurring(owner_id=user.id, kind=kind, amount_cents=amount_cents,
                         category=clean_category(kind, category),
                         note=(" ".join(str(note).split())[:300] or None) if note else None,
                         day_of_month=max(1, min(31, day_of_month)), shared=shared, last_run=last_run)
        s.add(rule)
        await s.commit()
        return rule


async def list_recurring(user: User) -> list[Recurring]:
    async with Session() as s:
        rows = await s.scalars(
            select(Recurring)
            .where(or_(Recurring.owner_id == user.id, Recurring.shared.is_(True)))
            .order_by(Recurring.day_of_month)
        )
        return list(rows)


async def delete_recurring(user: User, rule_id: int) -> bool:
    async with Session() as s:
        rule = await s.scalar(select(Recurring).where(Recurring.id == rule_id, Recurring.owner_id == user.id))
        if rule is None:
            return False
        await s.delete(rule)
        await s.commit()
        return True


async def run_recurring() -> list[tuple[int, Transaction]]:
    """Створює операції, день яких настав цього місяця. Повертає (Telegram ID власника, операція)."""
    today_ = today()
    month_start = today_.replace(day=1)
    created = []
    async with Session() as s:
        rules = list(await s.scalars(select(Recurring)))
        for rule in rules:
            day = due_day(today_.year, today_.month, rule.day_of_month)
            if day > today_ or (rule.last_run and rule.last_run >= month_start):
                continue
            tx = Transaction(owner_id=rule.owner_id, kind=rule.kind, amount_cents=rule.amount_cents,
                             category=rule.category, note=rule.note, occurred_on=day, shared=rule.shared)
            s.add(tx)
            rule.last_run = today_
            owner = await s.scalar(select(User).where(User.id == rule.owner_id))
            created.append((owner.telegram_id if owner else None, tx))
        await s.commit()
    return [(tg, tx) for tg, tx in created if tg]
