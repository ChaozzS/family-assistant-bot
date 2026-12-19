import sys

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    bot_token: str
    allowed_user_ids: list[int]
    webapp_url: str
    anthropic_api_key: str
    # Haiku 5.5: у 10 разів дешевша за Haiku 4.5 ($1 / $5). Повернутись: CLAUDE_MODEL=claude-haiku-4-5,
    # AI_PRICE_INPUT=1, AI_PRICE_OUTPUT=5
    claude_model: str = "claude-haiku-5-5"

    # Бюджет на ШІ: денний ліміт рахується з місячного автоматично
    ai_monthly_budget_usd: float = 5.0
    # Ціни моделі в $ за мільйон токенів (Haiku 5.5, запит до 100 тис. токенів). Змінити разом із моделлю,
    # інакше бюджет рахуватиметься неправильно
    ai_price_input: float = 0.1
    ai_price_output: float = 0.5

    # Тимчасова вкладка «Баги» в Mini App; false — сховати (команди /bug і /bugs працюють завжди)
    show_bugs_tab: bool = True

    # Голосові розпізнаються локально (faster-whisper), токени на це не йдуть.
    # large-v3-turbo (~1,6 ГБ) добре чує українську і російську; на слабкому сервері можна small (~0,5 ГБ):
    # вона швидша, але помітно гірше розбирає коротку розмовну мову
    voice_model: str = "large-v3-turbo"
    # Мови голосових через кому: бот сам визначає, якою з них говорять. Одна мова — завжди лише вона,
    # порожньо — будь-яка мова
    voice_languages: str = "uk,ru"
    # Потоки процесора для розпізнавання; 0 — на розсуд бібліотеки. На 2-ядерному процесорі з гіпертредінгом
    # 2 (за кількістю фізичних ядер) швидше, ніж 4
    voice_cpu_threads: int = 0

    # Кому писати «🟢 Сервер увімкнувся» / «🔴 Бот зупиняється»: Telegram ID через кому; порожньо — нікому
    notify_chat_ids: str = ""
    # Адреса для пінгу раз на 5 хвилин (наприклад, healthchecks.io); порожньо — не пінгуємо
    healthcheck_url: str = ""

    # Світло і зарядна станція, від якої живиться сервер (app/power.py). Без джерела даних стеження вимкнене
    # Як часто питати станцію. Марік — не частіше ніж раз на 5 хв: світло визначає датчик, зі станції — лише заряд
    power_poll_seconds: int = 300
    # Marstek Venus E («Марік»): адреса в локальній мережі для Local API (UDP). Порожньо — без станції
    marstek_host: str = ""
    marstek_port: int = 30000
    # Датчик світла: ESP32 у звичайній розетці (app/light_sensor.py), наприклад http://192.168.1.60/.
    # Порожньо — світло визначаємо лише за розрядом станції
    light_sensor_url: str = ""
    # Як часто питати датчик
    light_sensor_seconds: int = 20
    # Роутер, який живиться від станції: якщо сервер не досягає і його, мовчання датчика — збій мережі
    # самого сервера (Wi-Fi), а не відключення. auto — шлюз за замовчуванням (Linux), порожньо — не перевіряти
    router_host: str = "auto"
    # Попередження про заряд без світла, % через кому
    power_warn_levels: str = "30,15"
    # Критичний заряд: повідомлення і вимкнення сервера. Якщо станція сама вимикає вихід вище, беремо її поріг + 2 %
    power_critical_soc: int = 7
    # Чи вимикати сервер на критичному заряді. На ПК з тестовим ботом — false
    power_shutdown_enabled: bool = False
    power_shutdown_command: str = "sudo -n /usr/bin/systemctl poweroff"

    # Віджет на телефоні (/api/widget): секретний ключ у заголовку X-Widget-Key. Порожньо — адреса вимкнена.
    # Згенерувати: python -c "import secrets; print(secrets.token_urlsafe(32))"
    widget_token: str = ""
    # EcoFlow RIVER 2 Pro лише для віджета (app/ecoflow.py): заряд з хмари. Порожньо — без EcoFlow
    ecoflow_access_key: str = ""
    ecoflow_secret_key: str = ""
    ecoflow_sn: str = ""
    ecoflow_api_url: str = "https://api-e.ecoflow.com"

    # Оновлення з GitHub через Telegram (app/deploy.py, /deploy, /rollback). Лише на сервері (Linux):
    # тестовий бот на Windows-ПК не оновлює сам себе
    deploy_enabled: bool = sys.platform.startswith("linux")
    # Як часто перевіряти, чи є нове в master; 0 — не перевіряти (лише /deploy вручну)
    deploy_check_minutes: int = 10

    def is_admin(self, telegram_id: int) -> bool:
        """Технічне (баги, резервні копії, сповіщення сервера) — лише першому з ALLOWED_USER_IDS."""
        return bool(self.allowed_user_ids) and telegram_id == self.allowed_user_ids[0]

    @field_validator("webapp_url")
    @classmethod
    def strip_url(cls, value: str) -> str:
        # Прибирає випадкові пробіли й лапки навколо адреси
        return value.strip().strip("'\"").rstrip("/")


settings = Settings()