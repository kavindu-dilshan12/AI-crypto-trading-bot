# Installation & Setup Guide
**System:** AI-Assisted Multi-Asset Algorithmic Trading & Interactive Market Intelligence System V2.0  
**Version:** 2.0.0  
**Date:** 2026-11-27  

---

## 1. System Requirements

- **Operating System:** Windows 10, Windows 11, or Windows Server 2019/2022 (Linux and macOS compatible).
- **Python Version:** Python 3.11, 3.12, or 3.13 (64-bit required).
- **Disk Space:** Minimum 500 MB free space for code, virtual environment, and SQLite databases.
- **Memory (RAM):** 2 GB minimum (4 GB recommended).
- **Network:** Internet access to `api.binance.com` for public market data.

---

## 2. Step-by-Step Installation

### Step 1: Extract the Archive
Extract `AI_MULTI_ASSET_TRADING_BOT_V2.0.zip` into your desired working directory (e.g. `C:\TradingBot_V2.0`). Ensure the path does not contain restricted symbols. Spaces in directory paths are fully supported.

### Step 2: Automated Environment Setup
Open Command Prompt (`cmd.exe`) or PowerShell in the extracted folder and run:
```cmd
setup.bat
```
This script will:
1. Verify that Python is installed and accessible in your system PATH.
2. Create an isolated virtual environment in the `.venv` directory.
3. Upgrade `pip` to the latest version.
4. Install all required dependencies from `requirements.txt`.
5. Create a local `.env` configuration file from `.env.example` if not already present.

### Step 3: Run Automated Verification Tests
Run the test suite to verify that all modules are working properly in your environment:
```cmd
run_tests.bat
```
Expected output:
```text
1049 passed, 3 skipped in ~95s
[OK] All automated tests passed successfully.
```

### Step 4: Configure Telegram (Optional)
If you wish to use the Interactive Telegram Assistant:
1. Open `@BotFather` on Telegram and create a new bot to receive an API token.
2. Open `.env` in a text editor and fill in your token:
   ```env
   BOT_TELEGRAM_TOKEN=123456789:ABCdefGHIjklMNOpqrSTUvwxYZ
   BOT_TELEGRAM_CHAT_ID=your_numeric_chat_id
   ```
3. Save the file. Never share or commit your `.env` file.

---

## 3. Starting the Application

### Dry-Run Pre-Flight Check
Verify configuration and directory readiness without starting processes:
```cmd
start_system.bat --dry-run
```

### Starting the Multi-Coin PAPER Engine
```cmd
start_paper_bot.bat my_first_paper_session
```
This creates an isolated session directory in `paper_sessions/my_first_paper_session` and begins monitoring `BTCUSDT`, `ETHUSDT`, and `SOLUSDT` in paper simulation mode.

### Starting the Interactive Telegram Assistant
In a separate terminal window:
```cmd
start_telegram_assistant.bat
```
The assistant will connect via long-polling and respond to your Telegram queries immediately.
