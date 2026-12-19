"""EcoFlow RIVER 2 Pro: заряд, вхід/вихід і прогноз, для віджета на телефоні (/api/widget).

Стеження за світлом EcoFlow більше не веде (воно в app/power.py через Маріка і датчик; старий модуль —
у тезі git `archive/ecoflow`). Тут один запит REST `quota/all` до хмари EcoFlow, не частіше ніж раз
на CACHE: віджет питає раз на 15 хв, а кілька телефонів не мають множити запити. Якщо хмара не
відповіла, віддаємо останній відомий заряд з його часом, щоб віджет показав, що дані старі.

Ключі — ECOFLOW_ACCESS_KEY, ECOFLOW_SECRET_KEY, ECOFLOW_SN у .env. Без них EcoFlow на віджеті нема.
"""

import asyncio
import hashlib
import hmac
import logging
import secrets
import time
from datetime import datetime, timedelta

import httpx

from app import timeutil
from app.config import settings

CACHE = timedelta(minutes=5)
TIMEOUT_SECONDS = 10

_lock = asyncio.Lock()
UNKNOWN_MINUTES = 5999           # так станція каже «невідомо» (без навантаження чи заряду)

_last: dict | None = None        # останній вдалий показ
_checked: datetime | None = None # коли востаннє питали хмару (вдало чи ні)


def enabled() -> bool:
    return bool(settings.ecoflow_access_key and settings.ecoflow_secret_key and settings.ecoflow_sn)


def sign_headers(params: dict, access_key: str, secret_key: str,
                 nonce: str | None = None, timestamp: str | None = None) -> dict:
    """Підпис запиту EcoFlow: HMAC-SHA256 від відсортованих параметрів + accessKey, nonce, timestamp."""
    nonce = nonce or f"{secrets.randbelow(900000) + 100000}"
    timestamp = timestamp or str(int(time.time() * 1000))
    pairs = sorted((k, str(v)) for k, v in params.items())
    pairs += [("accessKey", access_key), ("nonce", nonce), ("timestamp", timestamp)]
    message = "&".join(f"{k}={v}" for k, v in pairs)
    sign = hmac.new(secret_key.encode(), message.encode(), hashlib.sha256).hexdigest()
    return {"accessKey": access_key, "nonce": nonce, "timestamp": timestamp, "sign": sign}


def _number(data: dict, key: str) -> int | None:
    value = data.get(key)
    return None if isinstance(value, bool) or not isinstance(value, (int, float)) else round(value)


def _minutes(data: dict, key: str) -> int | None:
    value = _number(data, key)
    return value if value and value < UNKNOWN_MINUTES else None


def parse(data: dict) -> dict:
    """Показ з quota/all: заряд, вхід і вихід (Вт), скільки протягне від батареї і скільки до повного."""
    soc = _number(data, "pd.soc")
    if soc is None:
        raise ValueError("EcoFlow: немає pd.soc")
    in_watts = _number(data, "pd.wattsInSum") or _number(data, "inv.inputWatts") or 0
    out_watts = _number(data, "pd.wattsOutSum") or _number(data, "inv.outputWatts") or 0
    return {
        "soc": soc, "in_watts": in_watts, "out_watts": out_watts,
        "remain_minutes": _minutes(data, "bms_emsStatus.dsgRemainTime") if out_watts > in_watts else None,
        "full_minutes": _minutes(data, "bms_bmsStatus.remainTime") if in_watts > out_watts and soc < 100 else None,
    }


async def fetch(client: httpx.AsyncClient) -> dict:
    params = {"sn": settings.ecoflow_sn}
    response = await client.get(
        settings.ecoflow_api_url.rstrip("/") + "/iot-open/sign/device/quota/all", params=params,
        headers=sign_headers(params, settings.ecoflow_access_key, settings.ecoflow_secret_key))
    response.raise_for_status()
    body = response.json()
    if not isinstance(body, dict) or str(body.get("code")) != "0" or not isinstance(body.get("data"), dict):
        raise ValueError(f"EcoFlow: код {body.get('code') if isinstance(body, dict) else '?'}")
    return parse(body["data"])


async def status(transport: httpx.AsyncBaseTransport | None = None) -> dict | None:
    """Останній показ з часом отримання ("at"); None — EcoFlow не налаштовано або ще жодного разу не відповів."""
    global _last, _checked
    if not enabled():
        return None
    async with _lock:
        now = timeutil.now()
        if _checked is None or now - _checked >= CACHE:
            _checked = now
            try:
                async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS, transport=transport) as client:
                    _last = {**await fetch(client), "at": now}
            except Exception as e:
                # Адресу запиту не пишемо: у ній серійний номер станції
                logging.warning("EcoFlow недоступний: %s", type(e).__name__)
        return dict(_last) if _last else None


def reset() -> None:
    """Для тестів: забути кеш."""
    global _last, _checked
    _last = _checked = None
