# Перенесення бота на сервер

Після цього бот і Mini App працюють 24/7 за постійною адресою, незалежно від твого комп'ютера.
Усі команди з блоків `powershell` виконуються на твоєму комп'ютері (Windows), з блоків `bash` — на сервері.

## Що знадобиться

- **VPS** з Ubuntu 24.04. Наприклад, Hetzner Cloud, найменший сервер (CX23, близько €5,5/міс).
- **Безкоштовний піддомен** на [duckdns.org](https://www.duckdns.org) — постійна адреса для Mini App.
- Близько години часу.

## 1. SSH-ключ на комп'ютері

Ключ потрібен, щоб заходити на сервер без пароля. Якщо ключа ще немає:

```powershell
ssh-keygen -t ed25519
# тричі Enter
Get-Content $env:USERPROFILE\.ssh\id_ed25519.pub
```

Скопіюй рядок, який почнеться з `ssh-ed25519`.

## 2. Сервер

1. Зареєструйся на hetzner.com → Cloud → створи проєкт → **Add Server**.
2. Локація: Helsinki або Nuremberg. Образ: **Ubuntu 24.04**. Тип: найменший **CX** (shared vCPU).
3. У розділі **SSH keys** додай скопійований ключ.
4. Створи сервер і запиши його **IPv4-адресу**.

## 3. Постійна адреса (DuckDNS)

1. Увійди на [duckdns.org](https://www.duckdns.org) через Google або GitHub.
2. Створи піддомен, наприклад `stepbot-example`.
3. У поле **current ip** впиши IP сервера → **update ip**.

Адреса Mini App буде `https://stepbot-example.duckdns.org`.

## 4. Підготовка сервера

```powershell
ssh root@IP_СЕРВЕРА
```

```bash
apt update && apt upgrade -y
apt install -y python3-venv git sqlite3 caddy

# Фаєрвол: відкриті лише SSH і веб
ufw allow OpenSSH && ufw allow 80 && ufw allow 443 && ufw --force enable

# Окремий користувач для бота, без права входу
adduser --system --group --home /opt/stepbot stepbot
```

## 5. Код з GitHub

Репозиторій приватний, тож серверу потрібен свій ключ лише на читання (deploy key):

```bash
sudo -u stepbot mkdir -p -m 700 /opt/stepbot/.ssh
sudo -u stepbot ssh-keygen -t ed25519 -N "" -f /opt/stepbot/.ssh/id_ed25519
cat /opt/stepbot/.ssh/id_ed25519.pub
```

На GitHub: репозиторій → **Settings → Deploy keys → Add deploy key**, встав ключ, «Allow write access» **не** вмикай.

```bash
sudo -u stepbot git clone git@github.com:ChaozzS/My_Telegram_Bot.git /opt/stepbot/bot
# на запитання про fingerprint відповісти yes

cd /opt/stepbot/bot
sudo -u stepbot python3 -m venv .venv
sudo -u stepbot .venv/bin/pip install -r requirements.txt
```

## 6. Перенесення налаштувань і бази

**Спершу зупини бота на комп'ютері** (Stop у PyCharm) і закрий вікно з cloudflared.
Два запущені боти з одним токеном заважатимуть один одному.

У PowerShell, у папці проєкту на комп'ютері:

```powershell
scp .env stepbot.db root@IP_СЕРВЕРА:/opt/stepbot/bot/
```

На сервері:

```bash
cd /opt/stepbot/bot
chown stepbot:stepbot .env stepbot.db
chmod 600 .env
nano .env
```

У `.env` заміни адресу Mini App на постійну і збережи (Ctrl+O, Enter, Ctrl+X):

```
WEBAPP_URL=https://stepbot-example.duckdns.org
```

## 7. Запуск бота як служби

```bash
cp /opt/stepbot/bot/deploy/stepbot.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now stepbot
journalctl -u stepbot -f
```

У журналі мають з'явитися `Книга рецептів: …`, `Mini App URL: https://…` і `Uvicorn running`.
Вийти з перегляду журналу: Ctrl+C (бот при цьому працює далі).

## 8. HTTPS через Caddy

```bash
cp /opt/stepbot/bot/deploy/Caddyfile /etc/caddy/Caddyfile
nano /etc/caddy/Caddyfile      # заміни ВАША-НАЗВА на свій піддомен
systemctl reload caddy
```

За хвилину відкрий `https://stepbot-example.duckdns.org` у браузері: має бути сторінка Mini App
з помилкою підпису — це нормально, браузер не Telegram.

## 9. Перевірка

1. У Telegram надішли боту `/start` — кнопка «Відкрити» оновиться на нову адресу.
2. Відкрий Mini App, перевір покупки, кухню, гроші.
3. Вимкни комп'ютер — бот має працювати далі.

## 10. Щоденна резервна копія

```bash
crontab -u stepbot -e
```

Додай рядок (копія щодня о 03:30, файл приходить тобі в Telegram без звуку):

```
30 3 * * * cd /opt/stepbot/bot && mkdir -p backups && .venv/bin/python scripts/backup.py >> backups/backup.log 2>&1
```

Перевірити одразу: `sudo -u stepbot bash -c "cd /opt/stepbot/bot && .venv/bin/python scripts/backup.py"`.

## Щоденна робота

| Що | Команда на сервері |
| --- | --- |
| Оновити бота після змін на GitHub | `/deploy` у Telegram (див. нижче) або `bash /opt/stepbot/bot/deploy/update.sh` |
| Подивитися журнал | `journalctl -u stepbot -f` |
| Перезапустити | `systemctl restart stepbot` |
| Зупинити | `systemctl stop stepbot` |
| Змінити налаштування | `nano /opt/stepbot/bot/.env`, потім `systemctl restart stepbot` |

## Відновлення з резервної копії

```bash
systemctl stop stepbot
cp /opt/stepbot/bot/backups/stepbot-ДАТА.db /opt/stepbot/bot/stepbot.db
chown stepbot:stepbot /opt/stepbot/bot/stepbot.db
systemctl start stepbot
```

Або завантаж файл копії з Telegram і перешли його на сервер через `scp`.

## Розробка далі

Код пишеш і тестуєш як і раніше на комп'ютері (з cloudflared), але **з окремим тестовим ботом**:
створи другого бота в @BotFather і вкажи його токен у `.env` на комп'ютері. Інакше бот на сервері
і бот на комп'ютері конфліктуватимуть. Після комміту на GitHub — `update.sh` на сервері.

## Оновлення через Telegram

Бот сам оновлюється з GitHub, тож доступ до сервера для цього не потрібен (`app/deploy.py`).

- Раз на `DEPLOY_CHECK_MINUTES` (10 хв; `0` — не перевіряти) бот робить `git fetch` і, якщо в `master` є нове,
  пише адміну список змін з кнопкою **«⬆️ Оновити»**. Про ту саму версію нагадує один раз. Вручну: `/deploy`.
- Кнопка: тести нової версії на окремій копії (нові пакети з `requirements.txt` ставляться перед ними).
  Впали — бот лишається на старій версії й показує кінець виводу тестів. Пройшли — `git merge --ff-only`
  і штатна зупинка; systemd (`Restart=always`) запускає новий код. Протрималась хвилину — «✅ Бот оновлено».
- `/rollback` — повернути версію, що була до останнього оновлення.
- Запобіжник: якщо нова версія тричі поспіль не протрималась хвилину, `deploy/guard.sh` (перед стартом служби)
  повертає попередню, а бот пише «❌ Нова версія … не запустилась».
- Оновлює лише чисту копію: правки просто на сервері треба спершу закомітити або прибрати.
- Працює лише на Linux (`DEPLOY_ENABLED`, за замовчуванням true лише там): тестовий бот на ПК сам не оновлюється.
- Доступно лише адміну (перший з `ALLOWED_USER_IDS`).

Запобіжник встановлюється один раз (потрібен sudo):

```bash
cd ~/stepbot
sudo mkdir -p /etc/systemd/system/stepbot.service.d
sudo cp deploy/stepbot-guard.conf /etc/systemd/system/stepbot.service.d/guard.conf
sudo systemctl daemon-reload && sudo systemctl restart stepbot
```

## Голосові повідомлення

Голосові розпізнаються локально через faster-whisper, без ШІ і без токенів. Окремо ставити нічого
не треба: `pip install -r requirements.txt` підтягує бібліотеку. На першому старті бот один раз
завантажує модель (~1,6 ГБ) у папку `models/`, і далі розпізнавання працює офлайн. На найменшому
сервері Hetzner (2 ядра) модель `large-v3-turbo` розпізнаватиме повільно, тож або візьми сервер
на 4 ядра (CX33), або вистав у `.env` швидшу, але менш точну `small`.

Модель і мову можна змінити в `.env`:

```
VOICE_MODEL=small          # на найменшому сервері: швидше, але гірше чує (за замовчуванням large-v3-turbo)
VOICE_LANGUAGES=uk,ru      # бот сам визначає, яка з них; одна мова — лише вона
VOICE_CPU_THREADS=2        # потоки для розпізнавання; на 2-ядерному процесорі 2 швидше, ніж 4 (за замовчуванням 0 — сама бібліотека)
```

## Сповіщення про стан сервера

Бот сам пише в Telegram, коли сервер вмикається і коли бот зупиняється:

- `🟢 Сервер увімкнувся 18.10.2026 о 14:05` — після кожного старту (і після `systemctl restart`).
- `… після аварійного вимкнення` — якщо минулого разу бот не зупинився штатно: зникло світло, сервер
  завис або бот упав. Для цього бот веде файл `shutdown.marker` у своїй папці: після старту пише туди
  `running`, при штатній зупинці (`systemctl stop`/`restart`, Ctrl+C) — `stopped`. Файл не видаляй.
- `🔴 Бот зупиняється` — при штатній зупинці. Під час аварії його, звісно, не буде.

Кому писати і куди пінгувати — у `.env`:

```
NOTIFY_CHAT_IDS=111111111,222222222   # Telegram ID через кому; порожньо — сповіщень нема
HEALTHCHECK_URL=https://hc-ping.com/… # GET раз на 5 хвилин; порожньо — не пінгуємо
```

Свій Telegram ID можна дізнатися в @userinfobot. Отримувач має хоч раз написати боту `/start`,
інакше Telegram не дасть боту написати першим.

**Health-check** потрібен, бо коли світла нема, бот не може повідомити про це сам. На
[healthchecks.io](https://healthchecks.io) створи перевірку з періодом 5 хвилин і запасом (grace) 5–10 хвилин,
підключи сповіщення в Telegram і встав її адресу пінгу в `HEALTHCHECK_URL`. Пінги зникли — healthchecks.io
напише сам. Помилки пінгу бот лише записує в журнал і працює далі.

## Світло і зарядна станція

Бот стежить за станцією, від якої живиться сервер (`app/power.py`), і пише в `NOTIFY_CHAT_IDS`:

- `⚡ Світло зникло о 14:05` із зарядом і прогнозом, на скільки вистачить;
- `🪫 Заряд станції 30%` і `15%` — без світла, по одному разу за відключення;
- `🟥 Критичний заряд` — і штатно вимикає сервер (лише з `POWER_SHUTDOWN_ENABLED=true`);
- `💡 Світло з'явилось, не було 2 год 10 хв`.

«Світло зникло» бот пише, лише коли ознака відключення (світла нема і батарея віддає енергію) тримається
5 хвилин поспіль і заряд за цей час не зріс. «Світло з'явилось» — після двох опитувань поспіль з ознакою
світла або коли заряд пішов угору. Команда `/power` і плашка в шапці Mini App показують стан і історію
відключень за 7 і 30 днів. Без джерела даних станції все це вимкнене, бот працює як звичайно.

Станція зараз — Marstek Venus E 3.0, джерело для неї ще пишеться ([docs/marstek-local-api.md](docs/marstek-local-api.md)).
EcoFlow прибраний з коду, останній стан із ним — у тезі `archive/ecoflow`.

Налаштування в `.env`:

```
POWER_POLL_SECONDS=300         # Марік — не частіше ніж раз на 5 хв
MARSTEK_HOST=192.168.1.50      # Marstek Venus E у локальній мережі; порожньо — без станції
LIGHT_SENSOR_URL=http://192.168.1.60/  # датчик світла ESP32 (esp32/main.py); порожньо — світло за розрядом станції
LIGHT_SENSOR_SECONDS=20
POWER_WARN_LEVELS=30,15
POWER_CRITICAL_SOC=7
POWER_SHUTDOWN_ENABLED=false   # true лише на сервері, що живиться від станції
POWER_SHUTDOWN_COMMAND=sudo -n /usr/bin/systemctl poweroff
```

**Віджет на телефоні** (`/api/widget`). Окремий застосунок для Android раз на 15 хв бере звідси: чи є світло
(і з якого часу нема), заряд Маріка та EcoFlow. Маріка ця адреса не питає ніколи — віддає останній показ
стеження з його часом; для великих розмірів віджета — ще історію відключень за тиждень, споживання і прогнози. EcoFlow бот питає в хмари сам, не частіше ніж раз на 5 хв (`app/ecoflow.py`).
Адреса відкрита в інтернет через Funnel, тому захищена ключем у заголовку `X-Widget-Key`; без ключа — 404.

```
WIDGET_TOKEN=...               # python -c "import secrets; print(secrets.token_urlsafe(32))"; порожньо — вимкнено
ECOFLOW_ACCESS_KEY=...         # лише для віджета; порожньо — EcoFlow на віджеті нема
ECOFLOW_SECRET_KEY=...
ECOFLOW_SN=...
```

Перевірити: `curl -H "X-Widget-Key: $WIDGET_TOKEN" https://<адреса Funnel>/api/widget`.

**Критичний поріг.** Якщо станція сама вимикає вихід на якомусь заряді і `POWER_CRITICAL_SOC` нижчий, бот
бере поріг станції + 2 %, інакше сервер знеструмився б раніше, ніж бот встиг би його вимкнути.

**Без зв'язку зі станцією.** Під час відключення бот оцінює заряд за останнім прогнозом і вимикає сервер
за оцінкою. Сповіщення, які не пішли, бот досилає, щойно інтернет повернеться.

**Дозвіл на вимкнення.** Бот працює не від root, тож йому треба дозволити рівно одну команду:

```bash
echo 'youruser ALL=(root) NOPASSWD: /usr/bin/systemctl poweroff' | sudo tee /etc/sudoers.d/stepbot-poweroff
sudo chmod 440 /etc/sudoers.d/stepbot-poweroff
sudo visudo -c                                   # перевірка синтаксису
```

Якщо дозволу нема, бот напише `❗️ Не вдалося вимкнути сервер: …`.

**Увімкнення після світла.** Після штатного вимкнення сервер сам не ввімкнеться, коли світло повернеться:
станція весь час тримала вихід, тож пункт BIOS «Restore on AC power loss → Power On» не спрацює.
Увімкнути кнопкою або через Wake-on-LAN з іншого пристрою. BIOS-пункт допоможе лише, якщо станція
таки знеструмила вихід. Після старту бот закриє відкрите відключення і напише, скільки не було світла
(кінець приблизний, бо сервер у цей час не працював).
