from datetime import date, datetime

from sqlalchemy import JSON, ForeignKey, String, Text, UniqueConstraint, inspect, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app import timeutil

engine = create_async_engine("sqlite+aiosqlite:///stepbot.db")
Session = async_sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    telegram_id: Mapped[int] = mapped_column(unique=True)
    name: Mapped[str] = mapped_column(String(100))
    # Секрет для особистого посилання на календар (підписка в Google / Apple)
    calendar_token: Mapped[str | None] = mapped_column(String(64))


class Item(Base):
    __tablename__ = "items"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    type: Mapped[str] = mapped_column(String(20))  # purchase, stock, note, idea, recipe...
    title: Mapped[str] = mapped_column(String(300))
    quantity: Mapped[str | None] = mapped_column(String(50))
    is_done: Mapped[bool] = mapped_column(default=False)
    visibility: Mapped[str] = mapped_column(String(10), default="private")  # private / shared / secret
    created_at: Mapped[datetime] = mapped_column(default=timeutil.now)
    body: Mapped[str | None] = mapped_column(Text)
    category: Mapped[str | None] = mapped_column(String(50))
    project: Mapped[str | None] = mapped_column(String(50))
    is_important: Mapped[bool] = mapped_column(default=False)
    # Додаткові поля колекцій: для рецепта це інгредієнти, кроки, час, порції
    data: Mapped[dict | None] = mapped_column(JSON)


class ActionLog(Base):
    __tablename__ = "action_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    ops: Mapped[list] = mapped_column(JSON)  # [{"op": "created", "item_id": 5}, ...]
    undone: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(default=timeutil.now)


class Transaction(Base):
    """Надходження або витрата. Сума зберігається в копійках, щоб не було похибок округлення."""
    __tablename__ = "transactions"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    kind: Mapped[str] = mapped_column(String(10))  # expense / income
    amount_cents: Mapped[int]
    category: Mapped[str] = mapped_column(String(50))
    note: Mapped[str | None] = mapped_column(String(300))
    # Товари з чека: [{"name": "Хліб", "price_cents": 3200}] (ціна може бути None); None — не з чека
    items: Mapped[list | None] = mapped_column(JSON)
    occurred_on: Mapped[date]
    shared: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(default=timeutil.now)


class AIUsage(Base):
    """Кожен запит до ШІ: токени і вартість у мільйонних частках долара."""
    __tablename__ = "ai_usage"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    day: Mapped[date]
    kind: Mapped[str] = mapped_column(String(20))  # message / image / recipes
    input_tokens: Mapped[int]
    output_tokens: Mapped[int]
    cost_micro: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(default=timeutil.now)


class Order(Base):
    """Замовлення страви партнеру, а також історія «приготували» (коли замовник = кухар)."""
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    recipe_id: Mapped[int | None] = mapped_column(ForeignKey("items.id"))
    title: Mapped[str] = mapped_column(String(300))
    requester_tg: Mapped[int]
    cook_tg: Mapped[int]
    when_text: Mapped[str | None] = mapped_column(String(100))  # «на вечерю», «завтра»
    note: Mapped[str | None] = mapped_column(String(300))
    status: Mapped[str] = mapped_column(String(10), default="new")  # new/accepted/declined/cooked/cancelled
    created_at: Mapped[datetime] = mapped_column(default=timeutil.now)
    updated_at: Mapped[datetime] = mapped_column(default=timeutil.now)


class Recurring(Base):
    """Регулярна операція: щомісяця у вказаний день створюється транзакція."""
    __tablename__ = "recurring"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    kind: Mapped[str] = mapped_column(String(10))
    amount_cents: Mapped[int]
    category: Mapped[str] = mapped_column(String(50))
    note: Mapped[str | None] = mapped_column(String(300))
    day_of_month: Mapped[int]  # 1..31; у коротших місяцях — останній день
    shared: Mapped[bool] = mapped_column(default=False)
    last_run: Mapped[date | None]  # коли востаннє створено операцію
    created_at: Mapped[datetime] = mapped_column(default=timeutil.now)


class Budget(Base):
    """Місячний ліміт витрат на категорію: особистий (shared=False) або спільний."""
    __tablename__ = "budgets"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    category: Mapped[str] = mapped_column(String(50))
    amount_cents: Mapped[int]
    shared: Mapped[bool] = mapped_column(default=False)


class Bug(Base):
    """Помилка чи проблема бота, яку записали ви: для подальшого виправлення."""
    __tablename__ = "bugs"

    id: Mapped[int] = mapped_column(primary_key=True)
    author_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    text: Mapped[str] = mapped_column(Text)
    severity: Mapped[str] = mapped_column(String(10), default="major")  # critical / major / minor
    status: Mapped[str] = mapped_column(String(12), default="open")    # open / in_progress / fixed
    context: Mapped[dict | None] = mapped_column(JSON)  # останнє повідомлення боту, дії ШІ, відповідь
    has_image: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(default=timeutil.now)
    updated_at: Mapped[datetime] = mapped_column(default=timeutil.now)


class EventParticipant(Base):
    """Хто йде на подію: від цього залежать календар і нагадування конкретної людини."""
    __tablename__ = "event_participants"
    __table_args__ = (UniqueConstraint("item_id", "user_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("items.id"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    status: Mapped[str] = mapped_column(String(10), default="going")  # going / invited / declined
    invited_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    muted: Mapped[bool] = mapped_column(default=False)        # «🔕 Не нагадувати»
    sent: Mapped[list | None] = mapped_column(JSON)          # які нагадування вже надіслані: 2d / 1d / 3h
    invite_reminded: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(default=timeutil.now)


class PowerOutage(Base):
    """Відключення світла за даними станції: для сповіщень і майбутньої статистики."""
    __tablename__ = "power_outages"

    id: Mapped[int] = mapped_column(primary_key=True)
    started_at: Mapped[datetime]
    ended_at: Mapped[datetime | None]  # None — світла досі нема
    soc_start: Mapped[int | None]      # заряд станції на початку і в кінці, %
    soc_end: Mapped[int | None]
    warned: Mapped[list | None] = mapped_column(JSON)  # які попередження вже надіслані: 30, 15, "critical"


def _add_missing_columns(conn):
    """Проста міграція: додає в наявні таблиці нові колонки, не чіпаючи дані."""
    insp = inspect(conn)
    for table in Base.metadata.sorted_tables:
        existing = {c["name"] for c in insp.get_columns(table.name)}
        for column in table.columns:
            if column.name not in existing:
                col_type = column.type.compile(dialect=conn.dialect)
                conn.execute(text(f"ALTER TABLE {table.name} ADD COLUMN {column.name} {col_type}"))


async def init_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_add_missing_columns)
