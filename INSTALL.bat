@echo off
setlocal enabledelayedexpansion

cd /d "%~dp0"

echo ==============================================================================
echo AI Multi-Asset Trading Bot V2.0 - Automated System Installation
echo ==============================================================================

echo [*] Checking Python installation...
where python >nul 2>&1
if %ERRORLEVEL% neq 0 (
    echo [ERROR] Python 3.10+ is required but was not found in PATH.
    echo Please install Python 3.10 or higher and check "Add Python to PATH".
    pause
    exit /b 1
)

python --version

if not exist ".venv\Scripts\python.exe" (
    echo [*] Creating isolated virtual environment in .venv...
    python -m venv .venv
    if !ERRORLEVEL! neq 0 (
        echo [ERROR] Failed to create virtual environment.
        pause
        exit /b 1
    )
    echo [OK] Virtual environment created.
) else (
    echo [OK] Virtual environment .venv already exists.
)

echo [*] Upgrading pip...
.venv\Scripts\python.exe -m pip install --upgrade pip --quiet

echo [*] Installing production dependencies from requirements.txt...
.venv\Scripts\python.exe -m pip install -r requirements.txt --quiet
if !ERRORLEVEL! neq 0 (
    echo [ERROR] Dependency installation failed.
    pause
    exit /b 1
)
echo [OK] Dependencies installed successfully.

if not exist ".env" (
    if exist ".env.example" (
        echo [*] Initializing .env configuration from .env.example...
        copy ".env.example" ".env" >nul
        echo [OK] Created .env template. Please configure your Telegram Bot Token and Chat ID.
    )
)

echo.
echo ==============================================================================
echo [SUCCESS] AI Multi-Asset Trading Bot V2.0 is installed and ready to run!
echo.
echo Next steps:
echo 1. Edit .env with your Telegram bot token and chat ID (if not already set).
echo 2. Run START_SYSTEM.bat to launch the trading engine and Telegram assistant.
echo 3. Run SYSTEM_STATUS.bat anytime to monitor telemetry and active positions.
echo 4. Run STOP_SYSTEM.bat to safely stop all background processes.
echo ==============================================================================
echo.
pause
exit /b 0
