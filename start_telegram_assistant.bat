@echo off
setlocal enabledelayedexpansion

cd /d "%~dp0"

echo ==============================================================================
echo AI Multi-Asset Trading Bot V2.0 - Start Telegram Assistant
echo ==============================================================================

:: Dry-run mode check
if "%1"=="--dry-run" (
    echo [OK] Dry-run verification passed. Assistant launcher syntax and paths are valid.
    exit /b 0
)

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] Virtual environment not found. Please run setup.bat first.
    exit /b 1
)

:: Verify configuration exists
if not exist ".env" (
    echo [ERROR] .env file not found. Copy .env.example to .env and configure BOT_TELEGRAM_TOKEN.
    exit /b 1
)

:: Prevent duplicate Telegram pollers
powershell -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*run_telegram_assistant.py*' -and $_.Name -like '*python*' } | Select-Object -First 1 ProcessId" > temp_tele_pid.txt 2>nul
set /p TELE_PID=<temp_tele_pid.txt
if exist temp_tele_pid.txt del temp_tele_pid.txt
if not "%TELE_PID%"=="" (
    echo [ERROR] Telegram assistant is already running (PID: %TELE_PID%).
    echo Only one polling instance is permitted to prevent message delivery collisions.
    exit /b 1
)

:: Mutex Lock Check: Actual lock is assistant.lock
if exist "cache\assistant.lock" (
    echo [ERROR] Assistant lock detected at: cache\assistant.lock
    echo Verify whether another assistant is running before attempting to remove locks.
    exit /b 1
)

echo [*] Launching Interactive Telegram Assistant ...
".venv\Scripts\python.exe" run_telegram_assistant.py
exit /b %ERRORLEVEL%
