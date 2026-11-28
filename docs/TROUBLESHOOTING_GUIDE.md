# Operational Troubleshooting & Diagnostics Guide
**System:** AI-Assisted Multi-Asset Algorithmic Trading & Interactive Market Intelligence System V2.0  
**Version:** 2.0.0  
**Date:** 2026-11-27  

---

## 1. Common Issues & Solutions

### 1.1 Python Not Found or Wrong Version
- **Symptom:** `setup.bat` fails with `[ERROR] Python is not installed or not in PATH.`
- **Cause:** Python is either not installed or was installed without the "Add python.exe to PATH" checkbox enabled.
- **Solution:** Reinstall Python 3.11–3.13 from python.org, ensuring "Add to PATH" is checked, or specify the full path in `setup.bat`.

### 1.2 Telegram Bot Not Responding
- **Symptom:** `start_telegram_assistant.bat` starts, but the bot does not respond to `/help` or `Analyze BTC`.
- **Cause:** Incorrect `BOT_TELEGRAM_TOKEN` or `BOT_TELEGRAM_CHAT_ID` in `.env`.
- **Solution:**
  1. Verify your bot token with `@BotFather`.
  2. Send `/start` to your bot from your Telegram account.
  3. Ensure `.env` has no quotes or extra spaces around the token.

### 1.3 HTTP 429 / HTTP 418 Rate-Limiting Warnings
- **Symptom:** Log entries reporting `HTTP 429 Too Many Requests` or `HTTP 418 IP Ban Backoff`.
- **Cause:** Upstream Binance rate limit triggered on the public IP (often caused by running multiple external scrapers or bots on the same network).
- **Solution:**
  1. The V2.0 `SharedRateLimitCoordinator` automatically backs off and respects the exchange's `Retry-After` header.
  2. Ensure the global budget in `.env` (`BOT_SHARED_RATE_LIMIT`) is set to `600` or lower.
  3. Check if other uncoordinated processes on your network are making excessive Binance calls.

### 1.4 Session Lock File (`session.lock`) Error
- **Symptom:** `[ERROR] Session 'pilot_01' is currently active or locked.`
- **Cause:** A previous engine instance using that session name crashed or was terminated abruptly.
- **Solution:**
  1. Verify with Windows Task Manager that no existing `python.exe` process is running that session.
  2. If no process is running, delete `paper_sessions/pilot_01/session.lock`.
  3. Re-run `start_paper_bot.bat pilot_01` to resume the session safely.

### 1.5 Database Contention or Busy Timeouts
- **Symptom:** Log messages mentioning `sqlite3.OperationalError: database is locked`.
- **Cause:** Multiple workers attempting simultaneous write operations during high disk I/O.
- **Solution:**
  1. The V2.0 cache and rate limiter use SQLite Write-Ahead Logging (`WAL`) mode and 5,000ms busy timeouts.
  2. Position monitoring automatically fails open after 250ms to ensure risk monitoring is never blocked.
  3. Avoid placing session databases on slow network-attached storage (NAS) or cloud-sync folders (e.g. OneDrive, Dropbox).

---

## 2. Emergency Stop & Recovery

To stop the system cleanly:
1. Press `Ctrl + C` in the running terminal windows.
2. The engine will complete the current iteration and flush pending state atomically.
3. Do **not** use `taskkill /f /im python.exe` unless a process is completely unresponsive, as forceful termination can leave orphaned lock files.
