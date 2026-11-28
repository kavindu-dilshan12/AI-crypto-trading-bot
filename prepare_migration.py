import shutil
import sqlite3
import os
from pathlib import Path
from dotenv import dotenv_values

src_cand = Path(r"C:\Projech 02\AI_MULTI_ASSET_TRADING_BOT_V2.0_CANDIDATE\AI_MULTI_ASSET_TRADING_BOT_V2.0")
dst_final = Path(__file__).resolve().parent

# 1. Copy session
src_session = src_cand / "paper_sessions" / "pilot_v2_0_s6_6_2026_11_27_01"
dst_session = dst_final / "paper_sessions" / "pilot_v2_0_s6_6_2026_11_27_01"
dst_session.parent.mkdir(parents=True, exist_ok=True)
if dst_session.exists():
    shutil.rmtree(dst_session)
shutil.copytree(src_session, dst_session, ignore=shutil.ignore_patterns("*.lock", "*.shm", "*.wal"))
print("Copied session to:", dst_session)

# 2. Copy assistant data (watchlist)
src_asst = src_cand / "assistant_data"
dst_asst = dst_final / "assistant_data"
dst_asst.mkdir(parents=True, exist_ok=True)
for f in src_asst.glob("watchlist.sqlite*"):
    if not f.name.endswith((".shm", ".wal", ".lock")):
        shutil.copy2(f, dst_asst / f.name)
print("Copied watchlist database.")

# 3. Ensure dynamic autotrade is DISABLED by default
wl_db = dst_asst / "watchlist.sqlite"
if wl_db.exists():
    conn = sqlite3.connect(str(wl_db))
    conn.execute("CREATE TABLE IF NOT EXISTS config (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.execute("INSERT OR REPLACE INTO config (key, value) VALUES ('autotrade_enabled', '0')")
    conn.commit()
    conn.close()
    print("Set autotrade_enabled = '0' in watchlist.sqlite (DISABLED by default)")

# 4. Copy credentials from candidate .env to final .env securely
cand_env = dotenv_values(src_cand / ".env")
token = cand_env.get("BOT_TELEGRAM_TOKEN", "")
chat_id = cand_env.get("BOT_TELEGRAM_CHAT_ID", "")
final_env_path = dst_final / ".env"

env_content = f"""# AI Multi-Asset Trading Bot V2.0 Final Operational Environment
BOT_TELEGRAM_TOKEN={token}
BOT_TELEGRAM_CHAT_ID={chat_id}
TRADING_MODE=PAPER
REAL_MONEY_TRADING=DISABLED
BOT_ALLOW_SYNTHETIC_SELL=true
BOT_ENGINE_OWNS_OUTBOX=1
BOT_PAPER_SESSION_DIR=paper_sessions/pilot_v2_0_s6_6_2026_11_27_01
"""
final_env_path.write_text(env_content, encoding="utf-8")
print("Configured .env securely with credentials from candidate.")

# 5. Clean up stale lock files in target directories
for lock_candidate in [dst_session / "pilot_session.lock", dst_asst / "assistant.lock"]:
    if lock_candidate.exists():
        lock_candidate.unlink()
        print(f"Removed stale lock: {lock_candidate}")

print("MIGRATION SETUP COMPLETED SUCCESSFULLY!")
