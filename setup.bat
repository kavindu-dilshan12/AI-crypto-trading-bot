@echo off
setlocal enabledelayedexpansion

echo ==============================================================================
echo AI Multi-Asset Trading Bot V2.0 - Environment Setup
echo ==============================================================================

cd /d "%~dp0"

:: 1. Verify Python Installation
python --version >nul 2>&1
if %ERRORLEVEL% neq 0 (
    echo [ERROR] Python is not installed or not in PATH.
    echo Please install Python 3.11, 3.12, or 3.13 and add it to PATH.
    exit /b 1
)

:: 2. Create Virtual Environment
if not exist ".venv\Scripts\python.exe" (
    echo [*] Creating virtual environment in .venv ...
    python -m venv .venv
    if %ERRORLEVEL% neq 0 (
        echo [ERROR] Failed to create virtual environment.
        exit /b 1
    )
    echo [OK] Virtual environment created.
) else (
    echo [OK] Existing virtual environment found.
)

:: 3. Upgrade pip and install requirements
echo [*] Installing compatible dependencies from requirements.txt ...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if %ERRORLEVEL% neq 0 (
    echo [ERROR] Failed to install dependencies.
    exit /b 1
)
echo [OK] Dependencies installed successfully.

:: 4. Prepare .env configuration template
if not exist ".env" (
    if exist ".env.example" (
        echo [*] Creating default .env configuration from template ...
        copy ".env.example" ".env" >nul
        echo [OK] .env created. Please review and update settings before launch.
    ) else (
        echo [WARN] .env.example template not found.
    )
) else (
    echo [OK] Existing .env configuration detected.
)

echo ==============================================================================
echo Setup complete. Run run_tests.bat to verify installation.
echo ==============================================================================
exit /b 0
