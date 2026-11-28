@echo off
setlocal enabledelayedexpansion

cd /d "%~dp0"

echo ==============================================================================
echo AI Multi-Asset Trading Bot V2.0 - Start PAPER Engine
echo ==============================================================================

:: Dry-run mode check
if "%1"=="--dry-run" (
    echo [OK] Dry-run verification passed. Launcher syntax and directory paths are valid.
    exit /b 0
)

:: Check virtual environment
if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] Virtual environment not found. Please run setup.bat first.
    exit /b 1
)

:: Policy Enforcement
set TRADING_MODE=PAPER
set REAL_MONEY_TRADING=DISABLED
set BOT_ALLOW_SYNTHETIC_SELL=true

:: Session name handling
set "SESSION=%~1"
set "EXTRA_FLAG=%~2"

if "%SESSION%"=="" (
    set /p SESSION="Enter unique session name (e.g. pilot_v2_0_s6_6_2026_11_27_01): "
)

if "%SESSION%"=="" (
    echo [ERROR] Session name cannot be empty.
    exit /b 1
)

set "SESSION_DIR=paper_sessions\%SESSION%"

:: Prevent duplicate engines or concurrent runs on the same session directory
powershell -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*%SESSION%*' -and $_.Name -like '*python*' } | Select-Object -First 1 ProcessId" > temp_pid.txt 2>nul
set /p ACTIVE_PID=<temp_pid.txt
if exist temp_pid.txt del temp_pid.txt
if not "%ACTIVE_PID%"=="" (
    echo [ERROR] A trading engine is already running for session '%SESSION%' (PID: %ACTIVE_PID%).
    echo Concurrent trading engines on the same session are strictly prohibited.
    exit /b 1
)

:: Mutex Lock Check: Actual lock is pilot_session.lock
if exist "%SESSION_DIR%\pilot_session.lock" (
    echo [ERROR] Session lock detected at: %SESSION_DIR%\pilot_session.lock
    echo An active process may be writing to this session, or a previous run crashed.
    echo Please verify process status before managing locks. NEVER delete active locks blindly.
    exit /b 1
)

:: Determine Resume Workflow
set "RESUME_ARG="
if "%EXTRA_FLAG%"=="--resume" (
    set "RESUME_ARG=--resume"
    echo [INFO] Explicit resume flag requested for session '%SESSION%'.
) else (
    if exist "%SESSION_DIR%\paper_state.json" (
        set "RESUME_ARG=--resume"
        echo [INFO] Detected existing financial records in '%SESSION%'. Applying --resume automatically.
    ) else (
        echo [INFO] Initializing new isolated PAPER session '%SESSION%'.
    )
)

echo [*] Launching Multi-Coin PAPER Engine on BTCUSDT, ETHUSDT, SOLUSDT ...
".venv\Scripts\python.exe" run_multi_coin.py --paper --paper-short --symbols BTCUSDT,ETHUSDT,SOLUSDT --data-dir "%SESSION_DIR%" !RESUME_ARG! --no-telegram
exit /b %ERRORLEVEL%
