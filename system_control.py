"""Explicit session launcher. No global process killing or lock deletion."""
import argparse, json, os, subprocess, sys, time
from pathlib import Path
from datetime import datetime, timezone
from dotenv import load_dotenv
ROOT=Path(__file__).resolve().parent
load_dotenv(ROOT/'.env')
session_env = os.getenv('BOT_PAPER_SESSION_DIR', 'paper_sessions/local_v2')
SESSION=ROOT / session_env
CONTROL=ROOT/'local_control'
STOP=CONTROL/'stop.request'

def main():
    parser=argparse.ArgumentParser(); parser.add_argument('action',choices=['start','stop','status']); parser.add_argument('--session',default=str(SESSION)); args=parser.parse_args()
    session=Path(args.session).resolve(); CONTROL.mkdir(exist_ok=True)
    if args.action=='stop':
        STOP.touch(); print('Graceful stop requested. Wait for both consoles to exit; no locks removed.'); return 0
    if args.action=='status':
        f=session/'multi_status.json'; print(f.read_text() if f.exists() else 'No session status available'); return 0
    if not os.getenv('BOT_TELEGRAM_TOKEN') or not os.getenv('BOT_TELEGRAM_CHAT_ID','').isdigit(): raise SystemExit('Configure Telegram credentials in .env first.')
    # Windows-only supervisor: reject any existing bot process, including older releases.
    if os.name!='nt': raise SystemExit('Windows launcher only.')
    query=f"Get-CimInstance Win32_Process | Where-Object {{ $_.Name -match '^python(w)?\\.exe$' -and ($_.CommandLine -match 'run_multi_coin\\.py' -or $_.CommandLine -match 'run_telegram_assistant\\.py') -and ($_.CommandLine -match [regex]::Escape('{ROOT.name}') -or $_.CommandLine -match [regex]::Escape('{session.name}')) }} | Select-Object -ExpandProperty ProcessId"
    result=subprocess.run(['powershell','-NoProfile','-Command',query],capture_output=True,text=True,check=True)
    if result.stdout.strip(): raise SystemExit('Existing bot process detected. Stop it gracefully before starting.')
    if (session/'pilot_session.lock').exists() or (ROOT/'assistant_data'/'assistant.lock').exists(): raise SystemExit('Session lock exists. Inspect previous process; do not delete blindly.')
    resume=(session/'session_config.json').is_file()
    if session.exists() and any(session.iterdir()) and not resume: raise SystemExit('Nonempty session without configuration; refusing startup.')
    STOP.unlink(missing_ok=True)
    env=os.environ.copy(); env.update(BOT_ALLOW_SYNTHETIC_SELL='true',TRADING_MODE='PAPER',REAL_MONEY_TRADING='DISABLED',BOT_STOP_FILE=str(STOP),BOT_SESSION_DIR=str(session),BOT_WATCHLIST_PATH=str(ROOT/'assistant_data'/'watchlist.sqlite'),BOT_ENGINE_OWNS_OUTBOX='1',BOT_SHARED_MARKET_DIR=str(ROOT/'shared_market_data'))
    cmd=[sys.executable,'run_multi_coin.py','--paper','--paper-short','--symbols','BTCUSDT,ETHUSDT,SOLUSDT','--data-dir',str(session)]
    if resume: cmd.append('--resume')
    creation_flags = subprocess.CREATE_NEW_CONSOLE | 0x01000000
    started=time.time(); engine=subprocess.Popen(cmd,cwd=ROOT,env=env,creationflags=creation_flags)
    assistant=None
    try:
        deadline=time.monotonic()+180
        while time.monotonic()<deadline:
            if engine.poll() is not None: raise RuntimeError('Engine exited during startup')
            status=session/'multi_status.json'
            if status.exists() and status.stat().st_mtime>=started: break
            time.sleep(1)
        else: raise RuntimeError('Engine status not refreshed within 180 seconds')
        assistant=subprocess.Popen([sys.executable,'run_telegram_assistant.py'],cwd=ROOT,env=env,creationflags=creation_flags)
        time.sleep(5)
        if assistant.poll() is not None: raise RuntimeError('Assistant exited during startup')
        print('Engine status refreshed; assistant process running. Verify Telegram /status manually.')
        if os.getenv('BOT_SUPERVISOR_WAIT', '').strip().lower() in ('1', 'true', 'yes'):
            try:
                while engine.poll() is None and assistant.poll() is None:
                    if STOP.exists():
                        break
                    time.sleep(1)
            except KeyboardInterrupt:
                STOP.touch()
        return 0
    except BaseException:
        STOP.touch(); raise

if __name__=='__main__': sys.exit(main())
