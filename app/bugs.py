"""Збір багів: записи про помилки бота з автоматичним контекстом для виправлення."""

from datetime import timedelta
from pathlib import Path

from sqlalchemy import select

from app import timeutil
from app.db import Bug, Session, User

IMAGES = Path(__file__).resolve().parent.parent / "bug_screens"
CONTEXT_FRESH = timedelta(minutes=15)

SEVERITY = {"critical": "🔴 Ламає роботу", "major": "🟡 Заважає", "minor": "🟢 Дрібниця"}
STATUS = {"open": "Відкритий", "in_progress": "🔧 В роботі", "fixed": "✅ Виправлено"}

# Останній обмін з ботом для кожного користувача: що написали, що вирішив ШІ, що відповів бот.
# Живе в пам'яті: після перезапуску бота губиться, і це нормально — він потрібен лише «по гарячому».
_LAST: dict[int, dict] = {}


def remember(user_id: int, text: str, actions: list[tuple[str, dict]], reply: str) -> None:
    _LAST[user_id] = {
        "at": timeutil.now(),
        "message": (text or "")[:500],
        "actions": [_short_action(name, data) for name, data in actions][:10],
        "reply": (reply or "")[:800],
    }


def _short_action(name: str, data: dict) -> str:
    """save_items(Авокадо [stock], Тост [recipe]) — коротко, без довгих рецептів."""
    if name == "save_items":
        items = [f"{i.get('title', '?')} [{i.get('type', '?')}]" for i in data.get("items", [])]
        return f"save_items({', '.join(items)})"
    args = ", ".join(f"{k}={str(v)[:60]}" for k, v in data.items() if k != "items")
    return f"{name}({args})"


FOLLOW_UP_FRESH = timedelta(minutes=10)


def previous_exchange(user_id: int) -> dict | None:
    """Останній обмін для ШІ, якщо він був щойно: щоб бот розумів «ти забув», «додай їх»."""
    last = _LAST.get(user_id)
    if not last or timeutil.now() - last["at"] > FOLLOW_UP_FRESH:
        return None
    return {"message": last["message"], "reply": last["reply"]}


def recent_context(user_id: int) -> dict | None:
    last = _LAST.get(user_id)
    if not last or timeutil.now() - last["at"] > CONTEXT_FRESH:
        return None
    return {k: v for k, v in last.items() if k != "at"}


async def create(user: User, text: str, severity: str = "major", image: bytes | None = None,
                 bot_reply: str | None = None) -> Bug:
    context = recent_context(user.id) or {}
    if bot_reply:
        # /bug відповіддю на повідомлення бота: саме ця відповідь важливіша за останню
        context["replied_to"] = bot_reply[:800]
    async with Session() as s:
        bug = Bug(author_id=user.id, text=text.strip()[:3000] or "(без опису)",
                  severity=severity if severity in SEVERITY else "major",
                  context=context or None, has_image=bool(image))
        s.add(bug)
        await s.commit()
    if image:
        IMAGES.mkdir(exist_ok=True)
        (IMAGES / f"{bug.id}.jpg").write_bytes(image)
    return bug


async def list_all(status: str = "open") -> list[Bug]:
    """status=open — відкриті й у роботі; fixed — виправлені."""
    q = select(Bug)
    q = q.where(Bug.status == "fixed") if status == "fixed" else q.where(Bug.status != "fixed")
    severity_order = {"critical": 0, "major": 1, "minor": 2}
    async with Session() as s:
        rows = list(await s.scalars(q.order_by(Bug.created_at.desc())))
    if status != "fixed":
        rows.sort(key=lambda b: (b.status != "in_progress", severity_order.get(b.severity, 1)))
    return rows


async def get(bug_id: int) -> Bug | None:
    async with Session() as s:
        return await s.scalar(select(Bug).where(Bug.id == bug_id))


async def set_status(bug_id: int, status: str) -> Bug | None:
    if status not in STATUS:
        return None
    async with Session() as s:
        bug = await s.scalar(select(Bug).where(Bug.id == bug_id))
        if bug is None:
            return None
        bug.status = status
        bug.updated_at = timeutil.now()
        await s.commit()
        return bug


async def delete(bug_id: int) -> bool:
    async with Session() as s:
        bug = await s.scalar(select(Bug).where(Bug.id == bug_id))
        if bug is None:
            return False
        await s.delete(bug)
        await s.commit()
    (IMAGES / f"{bug_id}.jpg").unlink(missing_ok=True)
    return True


def image_path(bug_id: int) -> Path | None:
    path = IMAGES / f"{bug_id}.jpg"
    return path if path.exists() else None


def format_bug(bug: Bug, author: str) -> str:
    lines = [f"#{bug.id} {SEVERITY.get(bug.severity, bug.severity)} · {STATUS.get(bug.status, bug.status)} · "
             f"{author} · {bug.created_at:%d.%m %H:%M}" + (" · 📷 є скріншот" if bug.has_image else ""),
             bug.text]
    ctx = bug.context or {}
    if ctx.get("message"):
        lines.append(f"  Повідомлення боту: «{ctx['message']}»")
    if ctx.get("actions"):
        lines.append(f"  ШІ вирішив: {'; '.join(ctx['actions'])}")
    if ctx.get("reply"):
        lines.append(f"  Відповідь бота: «{ctx['reply']}»")
    if ctx.get("replied_to"):
        lines.append(f"  Про повідомлення бота: «{ctx['replied_to']}»")
    return "\n".join(lines)


async def export_text(status: str = "open") -> str:
    rows = await list_all(status)
    title = "Виправлені баги" if status == "fixed" else "Відкриті баги"
    if not rows:
        return f"🐞 {title}: немає"
    async with Session() as s:
        names = {u.id: u.name for u in await s.scalars(select(User))}
    blocks = [format_bug(b, names.get(b.author_id, "?")) for b in rows]
    return f"🐞 {title} ({len(rows)})\n\n" + "\n\n".join(blocks)
