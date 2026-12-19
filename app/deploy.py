"""Оновлення бота з GitHub через Telegram: без доступу до сервера.

Сервер сам ходить на GitHub (вхідний доступ не потрібен). Хід оновлення:
1. Раз на DEPLOY_CHECK_MINUTES бот робить `git fetch`; якщо в master є нове — пише адміну зі списком змін
   і кнопкою «Оновити». Те саме вручну: /deploy.
2. Кнопка: тести нової версії на окремій копії (працюючий бот не чіпаємо). Впали — нічого не змінюємо.
3. Пройшли — `git merge --ff-only`, і бот завершується; systemd (Restart=always) запускає вже новий код.
4. Нова версія протрималась CONFIRM_AFTER секунд — пишемо «✅ Оновлено».
5. Не запускається — запобіжник deploy/guard.sh (ExecStartPre служби) після трьох невдалих стартів
   повертає попередню версію; після старту бот про це повідомляє. Вручну назад: /rollback.

Стан між перезапусками — файли в .deploy/ (у .gitignore): простий текст, щоб його читав і guard.sh.
"""

import asyncio
import logging
import os
import signal
import sys
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path

from app.config import settings

ROOT = Path(__file__).resolve().parent.parent
BRANCH = "master"
TEST_TIMEOUT_SECONDS = 15 * 60
CONFIRM_AFTER_SECONDS = 60
MAX_COMMITS_SHOWN = 15

_lock = asyncio.Lock()


class DeployError(Exception):
    """Зрозуміла людині причина, чому оновлення не вийшло."""


# ---------- Стан у .deploy/ ----------

def state_dir() -> Path:
    return ROOT / ".deploy"


def read(name: str) -> str | None:
    try:
        return (state_dir() / name).read_text(encoding="utf-8").strip() or None
    except FileNotFoundError:
        return None


def write(name: str, value: str) -> None:
    state_dir().mkdir(exist_ok=True)
    (state_dir() / name).write_text(value + "\n", encoding="utf-8")


def remove(*names: str) -> None:
    for name in names:
        (state_dir() / name).unlink(missing_ok=True)


# ---------- git ----------

def enabled() -> bool:
    return settings.deploy_enabled and (ROOT / ".git").exists()


async def run(*args: str, cwd: Path | None = None, timeout: float = 120) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(*args, cwd=cwd or ROOT, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return -1, f"не завершилось за {timeout:.0f} с"
    return proc.returncode, out.decode(errors="replace").strip()


async def git(*args: str, timeout: float = 120) -> str:
    code, out = await run("git", *args, timeout=timeout)
    if code != 0:
        raise DeployError(f"git {args[0]}: {out[-500:] or f'код {code}'}")
    return out


async def head() -> str:
    return await git("rev-parse", "HEAD")


async def describe(sha: str) -> str:
    """«a1b2c3d Світло для Олі»."""
    return await git("log", "-1", "--format=%h %s", sha)


@dataclass
class Update:
    sha: str             # остання версія в master на GitHub
    commits: list[str]   # «a1b2c3d Назва» від найновішої; порожньо — оновлювати нічого


async def check() -> Update:
    await git("fetch", "-q", "origin", BRANCH, timeout=60)
    sha = await git("rev-parse", f"origin/{BRANCH}")
    log = await git("log", "--format=%h %s", f"HEAD..{sha}")
    return Update(sha, [line for line in log.splitlines() if line])


def offer_text(update: Update) -> str:
    shown = update.commits[:MAX_COMMITS_SHOWN]
    lines = [f"⬆️ Є оновлення бота: {len(update.commits)} змін(и)"] + [f"• {c}" for c in shown]
    if len(update.commits) > len(shown):
        lines.append(f"… і ще {len(update.commits) - len(shown)}")
    lines.append("\nПеред оновленням прожену тести; якщо впадуть — нічого не зміню.")
    return "\n".join(lines)


# ---------- Оновлення і відкат ----------

async def ensure_clean() -> None:
    if await git("status", "--porcelain", "--untracked-files=no"):
        raise DeployError("на сервері є незакомічені зміни в коді — оновлюю лише чисту копію")


async def run_tests(sha: str) -> tuple[bool, str]:
    """Тести версії sha на окремій копії: тимчасова база, без Telegram і ШІ."""
    with tempfile.TemporaryDirectory(prefix="stepbot-deploy-") as tmp:
        archive = Path(tmp) / "code.tar"
        await git("archive", "--format=tar", f"--output={archive}", sha)
        with tarfile.open(archive) as tar:
            tar.extractall(tmp, filter="data")
        archive.unlink()
        code, out = await run(sys.executable, "tests/test_integration.py", cwd=Path(tmp),
                              timeout=TEST_TIMEOUT_SECONDS)
    return code == 0, out


async def install_requirements(sha: str) -> None:
    """Нова версія змінила requirements.txt — доставляємо пакети до тестів (інакше тести впадуть на імпорті)."""
    code, _ = await run("git", "diff", "--quiet", "HEAD", sha, "--", "requirements.txt")
    if code == 0:
        return
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
        f.write(await git("show", f"{sha}:requirements.txt"))
    try:
        code, out = await run(sys.executable, "-m", "pip", "install", "-q", "-r", f.name, timeout=15 * 60)
    finally:
        os.unlink(f.name)
    if code != 0:
        raise DeployError(f"не вдалося встановити пакети: {out[-500:]}")


def restart() -> None:
    """Штатна зупинка (як systemctl restart): systemd з Restart=always одразу запускає новий код."""
    os.kill(os.getpid(), signal.SIGTERM)


async def update(sha: str, progress) -> tuple[str, bool]:
    """Оновлює до sha. progress(text) — показати хід. Повертає (текст для користувача, чи перезапускатись)."""
    if _lock.locked():
        raise DeployError("оновлення вже йде")
    async with _lock:
        await ensure_clean()
        await git("fetch", "-q", "origin", BRANCH, timeout=60)  # кнопка могла лежати з давнього повідомлення
        current = await head()
        if current == sha:
            return "✅ Ця версія вже працює", False
        code, _ = await run("git", "merge-base", "--is-ancestor", current, sha)
        if code != 0:
            raise DeployError("версія на сервері не є частиною master на GitHub — потрібне ручне злиття")
        await install_requirements(sha)
        await progress("⏳ Проганяю тести нової версії (кілька хвилин)…")
        ok, out = await run_tests(sha)
        if not ok:
            tail = "\n".join(out.splitlines()[-15:])[-1500:]
            raise DeployError(f"тести не пройшли, бот працює на старій версії.\n\n{tail}")
        write("prev", current)
        write("pending", sha)
        remove("attempts", "failed")
        await git("merge", "-q", "--ff-only", sha)
        return f"✅ Тести пройшли. Перезапускаюсь на {await describe(sha)}…", True


async def rollback_target() -> str | None:
    return read("prev")


async def rollback(sha: str) -> str:
    if _lock.locked():
        raise DeployError("оновлення вже йде")
    async with _lock:
        await ensure_clean()
        if sha != read("prev"):
            raise DeployError("попередня версія вже інша — надішли /rollback ще раз")
        write("pending", sha)
        remove("prev", "attempts", "failed")  # відкат не відкочуємо: попередня версія вже працювала
        await git("reset", "-q", "--hard", sha)
        return f"↩️ Повертаю {await describe(sha)}, перезапускаюсь…"


# ---------- Після старту і фонова перевірка ----------

async def startup_report() -> str | None:
    """Що сказати адміну після старту: відкат запобіжником або вдале оновлення. Чекає CONFIRM_AFTER."""
    failed = read("failed")
    if failed:
        remove("failed")
        current = await describe(await head())
        return (f"❌ Нова версія {failed[:7]} не запустилась тричі поспіль — повернув {current}.\n"
                "Подробиці: journalctl -u stepbot")
    pending = read("pending")
    if not pending:
        return None
    await asyncio.sleep(CONFIRM_AFTER_SECONDS)
    if await head() != pending:
        return None
    remove("pending", "attempts")
    return f"✅ Бот оновлено: {await describe(pending)}"


async def tell_admin(text: str, markup=None) -> None:
    from app.bot import bot  # тут, а не вгорі: уникаємо циклічного імпорту

    if not settings.allowed_user_ids:
        return
    try:
        await bot.send_message(settings.allowed_user_ids[0], text, reply_markup=markup)
    except Exception:
        logging.exception("Оновлення: не вдалося написати адміну")


async def deploy_loop() -> None:
    if not enabled():
        return
    try:
        report = await startup_report()
        if report:
            await tell_admin(report)
    except Exception:
        logging.exception("Оновлення: помилка перевірки після старту")
    if settings.deploy_check_minutes <= 0:
        return
    from app.bot import deploy_keyboard

    while True:
        try:
            found = await check()
            # Про ту саму версію нагадуємо один раз; /deploy покаже її знову
            if found.commits and read("notified") != found.sha:
                write("notified", found.sha)
                await tell_admin(offer_text(found), deploy_keyboard("update", found.sha))
        except Exception as e:
            logging.warning("Оновлення: не вдалося перевірити GitHub: %s", e)
        await asyncio.sleep(settings.deploy_check_minutes * 60)
