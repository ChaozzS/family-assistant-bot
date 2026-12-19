#!/usr/bin/env bash
# Запобіжник для оновлень через Telegram (app/deploy.py). Запускається перед кожним стартом бота
# (ExecStartPre у deploy/stepbot-guard.conf). Якщо нова версія вже тричі не протрималась хвилину
# (.deploy/pending досі лежить), повертає попередню (.deploy/prev); бот після старту про це повідомить.
# Будь-яка помилка тут не заважає старту: у службі шлях з «-».
cd "$(dirname "$0")/.." || exit 0
D=.deploy
[ -f "$D/pending" ] || exit 0
n=$(( $(cat "$D/attempts" 2>/dev/null || echo 0) + 1 ))
echo "$n" > "$D/attempts"
if [ "$n" -gt 3 ] && [ -f "$D/prev" ]; then
    git reset -q --hard "$(cat "$D/prev")" && mv "$D/pending" "$D/failed" && rm -f "$D/attempts" "$D/prev"
fi
exit 0
