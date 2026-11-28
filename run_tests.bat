@echo off
setlocal enabledelayedexpansion

cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] Virtual environment not found. Please run setup.bat first.
    exit /b 1
)

echo ==============================================================================
echo Executing Complete Automated Regression Test Suite
echo ==============================================================================

".venv\Scripts\python.exe" -m pytest --disable-warnings -q -rs %*
set TEST_EXIT=%ERRORLEVEL%

if %TEST_EXIT% equ 0 (
    echo [OK] All automated tests passed successfully.
) else (
    echo [FAIL] Test suite completed with exit code %TEST_EXIT%.
)

exit /b %TEST_EXIT%
