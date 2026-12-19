import asyncio
import contextlib
import logging
import signal

import uvicorn

from app import deploy, health, light_sensor, marstek, power
from app.api import api
from app.bot import bot, dp, setup_menu_button
from app.catalog import import_catalog
from app.db import init_db
from app.events import backfill
from app.scheduler import events_loop, recurring_loop
from app.voice import warmup as voice_warmup


class Server(uvicorn.Server):
    # Сигнали зупинки ловимо самі (handle_stop_signals), щоб встигнути попрощатися.
    # Інакше uvicorn перехоплює SIGTERM і після своєї зупинки добиває весь процес
    @contextlib.contextmanager
    def capture_signals(self):
        yield


def handle_stop_signals(stop: asyncio.Event) -> None:
    """SIGTERM (systemctl stop/restart) і Ctrl+C → штатна зупинка."""
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # Windows
            signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))


async def wait_for_stop(stop: asyncio.Event, tasks: list[asyncio.Task]) -> None:
    """Чекає сигналу зупинки. Якщо якась задача впала — падаємо й ми: systemd перезапустить бота."""
    stopping = asyncio.create_task(stop.wait())
    pending = {stopping, *tasks}
    while not stopping.done():
        done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
        for task in done - {stopping}:
            task.result()  # задача, що просто завершилась (як прогрів голосу), нічого не кидає


async def main():
    logging.basicConfig(level=logging.INFO)
    # httpx пише кожен запит з адресою, а в ній секрети: HEALTHCHECK_URL
    logging.getLogger("httpx").setLevel(logging.WARNING)
    clean = health.previous_was_clean()
    await init_db()
    await import_catalog()
    await backfill()
    await setup_menu_button()
    await health.on_startup(clean)
    power.source = marstek.from_settings()
    power.sensor = light_sensor.from_settings()

    stop = asyncio.Event()
    handle_stop_signals(stop)
    server = Server(uvicorn.Config(api, host="127.0.0.1", port=8000))
    serving = asyncio.create_task(server.serve())
    workers = [asyncio.create_task(c) for c in (dp.start_polling(bot, handle_signals=False), recurring_loop(),
                                                events_loop(), voice_warmup(), health.healthcheck_loop(),
                                                power.power_loop(), power.weekly_report_loop(),
                                                deploy.deploy_loop())]
    await wait_for_stop(stop, [serving, *workers])

    logging.info("Штатна зупинка")
    await health.on_shutdown()
    server.should_exit = True
    for task in workers:
        task.cancel()
    await asyncio.gather(serving, *workers, return_exceptions=True)
    await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
