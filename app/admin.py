"""Вкладка «⚙️» у Mini App (лише адмін): версія, стан сервера, останні помилки з журналу."""

import shutil
import time
from datetime import datetime

from app import deploy, timeutil

STARTED = timeutil.now()
BACKUPS = deploy.ROOT / "backups"
ERROR_MARKS = ("WARNING", "ERROR", "CRITICAL", "Traceback", "Exception")


def _server_uptime_seconds() -> float | None:
    try:
        with open("/proc/uptime", encoding="ascii") as f:
            return float(f.read().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def _last_backup() -> str | None:
    files = sorted(BACKUPS.glob("stepbot-*.db"), key=lambda p: p.stat().st_mtime)
    if not files:
        return None
    return datetime.fromtimestamp(files[-1].stat().st_mtime).isoformat(timespec="minutes")


async def status() -> dict:
    version = None
    if (deploy.ROOT / ".git").exists():
        try:
            version = await deploy.git("log", "-1", "--format=%h %s (%cd)", "--date=format:%d.%m %H:%M")
        except deploy.DeployError:
            pass
    disk = shutil.disk_usage(deploy.ROOT)
    return {
        "version": version,
        "bot_started": STARTED.isoformat(timespec="minutes"),
        "bot_uptime_seconds": int((timeutil.now() - STARTED).total_seconds()),
        "server_uptime_seconds": _server_uptime_seconds(),
        "disk_free_gb": round(disk.free / 1e9, 1),
        "last_backup": _last_backup(),
        "can_manage": deploy.enabled(),
        "can_rollback": deploy.enabled() and bool(deploy.read("prev")),
        "checked_at": int(time.time()),
    }


async def recent_errors(limit: int = 30) -> list[str]:
    """Останні попередження й помилки бота з журналу systemd (без sudo: користувач читає свою службу)."""
    try:
        code, out = await deploy.run("journalctl", "-u", "stepbot", "-n", "3000", "--no-pager", "-o", "short-iso",
                                     timeout=20)
    except FileNotFoundError:
        return ["Журнал systemd є лише на сервері"]
    if code != 0:
        return [f"Журнал недоступний: {out[-200:] or code}"]
    lines = [line for line in out.splitlines() if any(mark in line for mark in ERROR_MARKS)]
    return lines[-limit:]
