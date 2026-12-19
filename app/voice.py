"""Голосові повідомлення: розпізнавання мовлення локально, без ШІ і без токенів.

Працює faster-whisper (модель Whisper від OpenAI) прямо на комп'ютері з ботом.
Модель завантажується один раз у папку models/ і далі працює офлайн.
Розпізнаний текст обробляється так само, як набраний вручну.
"""

import asyncio
import io
import logging
from pathlib import Path

from app.config import settings

MODELS_DIR = Path(__file__).resolve().parent.parent / "models"
MAX_SECONDS = 5 * 60  # довші записи не розпізнаємо: на процесорі це займе забагато часу

# Підказка для моделі: правильне написання власних назв і пунктуація. Мовою запису,
# щоб українська підказка не «українізувала» російську мову і навпаки
PROMPTS = {
    "uk": "Покупки, рецепти, події, витрати. Оля, Олег.",
    "ru": "Покупки, рецепты, события, расходы. Оля, Олег.",
}


def languages() -> list[str]:
    return [lang.strip() for lang in settings.voice_languages.split(",") if lang.strip()]


# Нижче цієї впевненості модель фактично вгадує мову
MIN_CONFIDENCE = 0.5


class VoiceUnavailable(Exception):
    """faster-whisper не встановлено або модель не вдалося завантажити."""


_model = None
_load_lock = asyncio.Lock()
_run_lock = asyncio.Lock()  # одне розпізнавання за раз: процесор не ділимо


def available() -> bool:
    try:
        import faster_whisper  # noqa: F401
    except ImportError:
        return False
    return True


def _load():
    from faster_whisper import WhisperModel

    logging.info("Завантажую модель розпізнавання голосу «%s»…", settings.voice_model)
    model = WhisperModel(settings.voice_model, device="cpu", compute_type="int8",
                         cpu_threads=settings.voice_cpu_threads, download_root=str(MODELS_DIR))
    logging.info("Модель розпізнавання голосу готова")
    return model


async def _get_model():
    global _model
    if _model is None:
        if not available():
            raise VoiceUnavailable("faster-whisper не встановлено")
        async with _load_lock:
            if _model is None:
                try:
                    _model = await asyncio.to_thread(_load)
                except Exception as e:
                    logging.exception("Не вдалося завантажити модель голосу")
                    raise VoiceUnavailable(str(e)) from e
    return _model


SAMPLE_RATE = 16_000  # Whisper слухає моно 16 кГц


def _decode(audio: bytes):
    """ogg/opus, mp3, m4a, mp4 → моно 16 кГц у форматі, який чекає Whisper.

    Декодуємо самі, а не через faster-whisper: його декодер передає PyAV параметр metadata_errors,
    якого немає в PyAV 17+, і все падає з TypeError. Заодно аудіо декодується один раз,
    а не на кожен прохід розпізнавання.
    """
    import av
    import numpy as np

    resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
    chunks = []
    with av.open(io.BytesIO(audio), mode="r") as container:
        if not container.streams.audio:
            return np.zeros(0, dtype=np.float32)  # кружечок без звуку
        for frame in container.decode(audio=0):
            chunks += [f.to_ndarray() for f in resampler.resample(frame)]
        chunks += [f.to_ndarray() for f in resampler.resample(None)]  # залишок у ресемплері
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(chunks, axis=1).reshape(-1).astype(np.float32) / 32768.0


def _transcribe(model, audio, language: str | None):
    return model.transcribe(
        audio,
        language=language,  # None — модель визначає мову сама
        initial_prompt=PROMPTS.get(language or ""),
        vad_filter=True,  # пропускає тишу: швидше і без вигаданих фраз на паузах
        beam_size=1,  # жадібний пошук: на процесорі на 15–30% швидше, текст на тестах той самий, що з 5
    )


def pick_language(detected: str, probs: list[tuple[str, float]], allowed: list[str]) -> str:
    """Мова для розпізнавання: визначена моделлю, якщо вона дозволена, інакше найімовірніша з дозволених.

    На коротких записах модель іноді плутає українську чи російську з близькими мовами
    (білоруська, болгарська), тож обираємо лише серед дозволених.
    """
    scores = dict(probs or [])
    if detected in allowed and scores.get(detected, 1.0) >= MIN_CONFIDENCE:
        return detected
    best = max(allowed, key=lambda lang: scores.get(lang, 0.0))
    # На 2–3 секундах модель часто вагається: тоді беремо першу мову зі списку (основну)
    return best if scores.get(best, 0.0) >= MIN_CONFIDENCE else allowed[0]


def _run(model, audio: bytes) -> str:
    audio = _decode(audio)
    if len(audio) < SAMPLE_RATE // 4:  # менше чверті секунди — нема що слухати
        return ""
    allowed = languages()
    if len(allowed) == 1:
        language = allowed[0]
    else:
        # transcribe одразу визначає мову, а сам текст розпізнає лише під час перебору segments
        # (це генератор). Тож тут коштує тільки визначення мови, а текст — у другому виклику,
        # уже з підказкою потрібною мовою.
        segments, info = _transcribe(model, audio, None)
        if not allowed:
            return _join(segments)
        language = pick_language(info.language, info.all_language_probs, allowed)
        logging.info("Мова голосового: %s (модель почула %s, %.0f%%)",
                     language, info.language, info.language_probability * 100)
    segments, _ = _transcribe(model, audio, language)
    text = _join(segments)
    # Самий текст у журнал не пишемо: це особисте (покупки, гроші, плани). Повна розмова — у /bug
    logging.info("Розпізнано (%s): %d символів", language, len(text))
    return text


def _join(segments) -> str:
    return " ".join(s.text.strip() for s in segments).strip()


async def transcribe(audio: bytes) -> str:
    """Аудіо (ogg/opus з Telegram, mp3, m4a, mp4…) → текст. Порожній рядок, якщо мови не чути."""
    model = await _get_model()
    async with _run_lock:
        return await asyncio.to_thread(_run, model, audio)


async def warmup() -> None:
    """Завантажує модель під час старту, щоб перше голосове не чекало."""
    if not available():
        logging.info("Голосові вимкнені: встанови faster-whisper (pip install faster-whisper)")
        return
    try:
        await _get_model()
    except VoiceUnavailable:
        pass  # уже записано в лог; спробуємо ще раз при першому голосовому
