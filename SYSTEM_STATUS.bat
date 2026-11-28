@echo off
cd /d "%~dp0"
.venv\Scripts\python.exe system_control.py status %*
exit /b %errorlevel%
