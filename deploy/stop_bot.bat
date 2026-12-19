@echo off
rem Зупиняє бота, запущеного через start_bot.bat або start_hidden.vbs
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0stop_bot.ps1"
timeout /t 3 >nul
