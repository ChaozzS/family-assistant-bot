@echo off
chcp 65001 >nul
rem Показує останні рядки логу і нові в реальному часі. Закрий вікно, щоб вийти (бот при цьому працює далі).
cd /d "%~dp0.."
title StepBot log
powershell -NoProfile -Command "Get-Content logs\bot.log -Tail 60 -Wait -Encoding UTF8"
