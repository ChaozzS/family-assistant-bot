"""Фонові задачі: регулярні платежі (зарплата, оренда) записуються самі, старий журнал дій прибирається."""

import asyncio
import logging

from app import money, repo

CHECK_EVERY_SECONDS = 30 * 60


async def recurring_loop() -> None:
    from app.bot import bot  # тут, а не вгорі: уникаємо циклічного імпорту

    while True:
        try:
            for telegram_id, tx in await money.run_recurring():
                try:
                    await bot.send_message(telegram_id, f"🔁 Записав регулярну операцію:\n{money.describe(tx)}")
                except Exception:
                    logging.exception("Не вдалося повідомити про регулярну операцію")
        except Exception:
            logging.exception("Помилка регулярних операцій")
        try:
            pruned = await repo.prune_logs()
            if pruned:
                logging.info("Прибрано старих записів журналу дій: %s", pruned)
        except Exception:
            logging.exception("Помилка чистки журналу дій")
        await asyncio.sleep(CHECK_EVERY_SECONDS)


EVENTS_CHECK_SECONDS = 5 * 60


async def events_loop() -> None:
    """Нагадування про події: перевірка кожні 5 хвилин, тож «за 3 години» не запізнюється."""
    from app import events

    while True:
        try:
            sent = await events.send_reminders()
            if sent:
                logging.info("Надіслано нагадувань про події: %s", sent)
        except Exception:
            logging.exception("Помилка нагадувань про події")
        await asyncio.sleep(EVENTS_CHECK_SECONDS)
