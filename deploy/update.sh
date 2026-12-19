#!/usr/bin/env bash
# Оновлення бота на сервері до останньої версії з GitHub.
# Запуск на сервері: bash /opt/stepbot/bot/deploy/update.sh
set -euo pipefail
cd /opt/stepbot/bot
OLD=$(sudo -u stepbot git rev-parse HEAD)
sudo -u stepbot git pull
sudo -u stepbot .venv/bin/pip install -q -r requirements.txt
# Тести на тимчасовій базі: якщо щось зламано, працюючий бот не чіпаємо
if ! sudo -u stepbot .venv/bin/python tests/test_integration.py; then
    sudo -u stepbot git reset -q --hard "$OLD"
    echo "❌ Тести не пройшли — код повернуто до попередньої версії, бот не перезапускався"
    exit 1
fi
systemctl restart stepbot
sleep 3
systemctl --no-pager --lines=15 status stepbot
