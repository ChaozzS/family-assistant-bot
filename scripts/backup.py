"""Резервна копія бази: знімок stepbot.db у папку backups/ і копія тобі в Telegram.

Безпечно запускати, поки бот працює: використовується вбудований механізм резервного
копіювання SQLite, а не просте копіювання файлу.
Зберігає останні 14 копій. Запуск: python scripts/backup.py (з папки проєкту).
"""

import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import settings  # noqa: E402  (після sys.path)

DB = ROOT / "stepbot.db"
BACKUPS = ROOT / "backups"
KEEP = 14


def main() -> None:
    BACKUPS.mkdir(exist_ok=True)
    target = BACKUPS / f"stepbot-{datetime.now():%Y-%m-%d_%H%M}.db"
    with sqlite3.connect(DB) as src, sqlite3.connect(target) as dst:
        src.backup(dst)

    for old in sorted(BACKUPS.glob("stepbot-*.db"))[:-KEEP]:
        old.unlink()

    # Копія поза сервером: якщо з сервером щось станеться, база лишиться в Telegram
    with target.open("rb") as f:
        response = httpx.post(
            f"https://api.telegram.org/bot{settings.bot_token}/sendDocument",
            data={"chat_id": settings.allowed_user_ids[0], "caption": f"💾 Резервна копія бази {target.name}",
                  "disable_notification": "true"},
            files={"document": (target.name, f, "application/octet-stream")},
            timeout=60,
        )
    response.raise_for_status()
    print(f"Готово: {target}")


if __name__ == "__main__":
    main()
