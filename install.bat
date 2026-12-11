@echo off
title Bonchuk Sound Studio
setlocal
chcp 65001 >nul
cd /d "%~dp0"
py -3.10 -c "import sys; assert sys.version_info[:2] == (3,10) and sys.maxsize > 2**32" >nul 2>&1
if not errorlevel 1 (
  py -3.10 -m venv .venv
) else (
  python -c "import sys; assert sys.version_info[:2] == (3,10) and sys.maxsize > 2**32" >nul 2>&1
  if errorlevel 1 goto python_error
  python -m venv .venv
)
if errorlevel 1 goto fail
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto fail
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto fail
echo.
echo Установка завершена. Запустите run.bat.
pause
exit /b 0
:python_error
echo Нужен Python 3.10 x64. Установите его с python.org и включите Python Launcher.
pause
exit /b 1
:fail
echo Ошибка установки. Проверьте подключение к интернету и сообщения выше.
pause
exit /b 1
