@echo off
title Bonchuk Sound Studio
setlocal
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Сначала запустите install.bat.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" main.py
if errorlevel 1 (
  echo Не удалось запустить приложение. Скопируйте ошибку выше.
  pause
)
