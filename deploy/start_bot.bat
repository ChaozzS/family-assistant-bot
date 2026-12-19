@echo off
chcp 65001 >nul
rem Запуск бота без PyCharm. Вікно: подвійний клік. Без вікна: start_hidden.vbs (пише лог у logs\bot.log).
rem Лежить у папці deploy, тож переходимо в корінь проєкту.
cd /d "%~dp0.."
title Family Assistant Bot
rem UTF-8 і без буферизації: інакше українські повідомлення ламають запис у файл
set PYTHONUTF8=1
set PYTHONUNBUFFERED=1
if not exist logs mkdir logs
:loop
if /i "%~1"=="log" (
    rem Лог більше 5 МБ — відкладаємо в bot.old.log, щоб файл не ріс безкінечно
    if exist logs\bot.log for %%F in (logs\bot.log) do if %%~zF GTR 5000000 move /y logs\bot.log logs\bot.old.log >nul
    echo ===== Старт %date% %time% ===== >> logs\bot.log
    ".venv\Scripts\python.exe" run.py >> logs\bot.log 2>&1
) else (
    ".venv\Scripts\python.exe" run.py
)
echo Бот зупинився, перезапуск через 10 секунд... (закрий вікно, щоб зупинити)
timeout /t 10 /nobreak >nul
goto loop
