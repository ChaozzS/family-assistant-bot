# Датчик світла для Family Assistant Bot: ESP32 у звичайній розетці (НЕ від Маріка).
# Світло є — плата живе і відповідає на HTTP; світла нема — плата знеструмлена і мовчить.
# Сервер питає GET http://192.168.1.60/ і отримує JSON:
#   {"uptime": секунд з увімкнення, "boot": причина старту, "rssi": сила Wi-Fi}
# uptime менший, ніж минулого разу, — плата перезапускалась (коротке «блимання» світла).
#
# Firebase (необов'язково): якщо в secrets.py є FIREBASE — адреса вузла датчика в Realtime Database,
# напр. "https://<проєкт>-default-rtdb.europe-west1.firebasedatabase.app/sensors/<довгий-випадковий-id>",
# плата щохвилини пише туди state = {"at": час сервера в мс, "uptime", "boot"}. Коли світло зникає,
# записи припиняються: state.at — останній раз, коли світло точно було. Після увімкнення від живлення
# плата спершу читає старий state і додає в outages запис {"start": старий state.at,
# "written": час сервера, "uptime"}; світло повернулось о written − uptime.
# Так відключення видно, навіть коли комп'ютер і бот вимкнені.
# Пароль Wi-Fi і FIREBASE — у secrets.py лише на платі (у git не потрапляє).
import gc
import json
import machine
import network
import socket
import time

from secrets import PASSWORD, SSID

try:
    from secrets import FIREBASE
except ImportError:
    FIREBASE = ""
try:
    import requests
except ImportError:
    import urequests as requests

IP, MASK, GATEWAY = "192.168.1.60", "255.255.255.0", "192.168.1.1"
REASONS = {machine.PWRON_RESET: "power", machine.HARD_RESET: "hard", machine.WDT_RESET: "watchdog",
           machine.DEEPSLEEP_RESET: "sleep", machine.SOFT_RESET: "soft"}
CLOUD_EVERY = 60000  # мс між записами в Firebase
CLOUD_TIMEOUT = 5    # с на запит до Firebase: поки він іде, плата не відповідає боту
# мс: без інтернету пробуємо щораз рідше, але не рідше раз на 5 хв — state.at для My_Assistant лишається точним
CLOUD_BACKOFF_MAX = 5 * 60000
SERVER_TIME = {".sv": "timestamp"}

led = machine.Pin(2, machine.Pin.OUT)  # синій світлодіод: горить — є Wi-Fi
boot = REASONS.get(machine.reset_cause(), str(machine.reset_cause()))
started = time.ticks_ms()
wdt = machine.WDT(timeout=60000)  # зависла — сама перезапуститься за хвилину
# відключення записуємо лише після справжнього увімкнення (watchdog чи soft reset про світло не кажуть):
# "read" — ще треба прочитати старий state, "post" — додати запис у outages, None — нічого
outage_step = "read" if boot == "power" else None
outage_start = None  # state.at зі старого state: коли світло ще точно було

network.hostname("stepbot-light")
wlan = network.WLAN(network.STA_IF)
wlan.active(True)
wlan.config(pm=wlan.PM_NONE)  # без енергозбереження: швидко відповідає
wlan.ifconfig((IP, MASK, GATEWAY, GATEWAY))


def uptime():
    return time.ticks_diff(time.ticks_ms(), started) // 1000


def connect():
    if wlan.isconnected():
        return
    led.off()
    try:
        wlan.connect(SSID, PASSWORD)
    except OSError:
        pass
    for _ in range(40):  # до 20 с
        if wlan.isconnected():
            break
        wdt.feed()
        time.sleep_ms(500)
    led.value(wlan.isconnected())


def answer(client):
    try:
        client.settimeout(3)
        client.recv(512)
        body = json.dumps({"uptime": uptime(), "boot": boot, "rssi": wlan.status("rssi")})
        client.send("HTTP/1.0 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n\r\n" + body)
    except OSError:
        pass
    finally:
        client.close()


def cloud(method, path, data=None):
    """Запит до Firebase REST; повертає JSON відповіді або кидає виняток."""
    gc.collect()
    wdt.feed()
    url = FIREBASE + path + ".json"
    try:
        reply = requests.request(method, url, json=data, timeout=CLOUD_TIMEOUT)
    except TypeError:  # старий urequests без timeout
        reply = requests.request(method, url, json=data)
    try:
        if reply.status_code != 200:
            raise OSError("firebase %d" % reply.status_code)
        return reply.json()
    finally:
        reply.close()
        wdt.feed()


def cloud_step():
    """Один запит до Firebase за раз: між запитами плата встигає відповісти боту, тож бот не сприйме
    повільний Firebase за відключення. True — цикл запису закінчено (state оновлено)."""
    global outage_step, outage_start
    if outage_step == "read":
        # спершу старий state: доки його не прочитали, не перезаписуємо (інакше початок відключення загубиться)
        previous = cloud("GET", "/state")
        outage_start = previous.get("at") if previous else None
        outage_step = "post" if outage_start else None
        return False
    if outage_step == "post":
        cloud("POST", "/outages", {"start": outage_start, "written": SERVER_TIME, "uptime": uptime()})
        outage_step = None
        return False
    cloud("PUT", "/state", {"at": SERVER_TIME, "uptime": uptime(), "boot": boot})
    return True


connect()
server = socket.socket()
server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
server.bind(("0.0.0.0", 80))
server.listen(2)
server.settimeout(1)
checked = time.ticks_ms()
cloud_due = time.ticks_ms()  # перший запис у Firebase — одразу після старту
failures = 0                 # невдалих спроб поспіль: від них залежить пауза до наступної
while True:
    wdt.feed()
    try:
        client, _ = server.accept()
        answer(client)
    except OSError:
        pass
    if time.ticks_diff(time.ticks_ms(), checked) > 5000:
        checked = time.ticks_ms()
        if not wlan.isconnected():
            connect()
    if FIREBASE and wlan.isconnected() and time.ticks_diff(time.ticks_ms(), cloud_due) >= 0:
        try:
            if cloud_step():
                failures = 0
                cloud_due = time.ticks_add(time.ticks_ms(), CLOUD_EVERY)
            # інакше наступний крок — на наступному проході циклу, після відповіді боту
        except Exception:
            # немає інтернету чи Firebase не відповів: пауза 1, 2, 4, 5, 5… хв, щоб не зависати щохвилини
            failures += 1
            cloud_due = time.ticks_add(time.ticks_ms(), min(CLOUD_EVERY << min(failures - 1, 3), CLOUD_BACKOFF_MAX))
