# S6.3 source-only handoff — Phase 3 HOLD

**Status:** safety-remediation candidate, **not** a completed or signed-off trading system. No paper pilot or real-money trading is authorized. No Git commits were made.

## Source ZIP and privacy

The original owner-supplied ZIP is unchanged. This deliverable intentionally excludes `.env`, `full finish project.txt`, `.git/`, `.venv/`, caches, and canonical financial artifacts including `data/paper_state.json`, `data/trading_journal.db`, `data/signals.csv`, `data/trades.csv`, and any WAL/SHM files. **Never overwrite the owner's existing `data/` directory with the source-only ZIP.** Preserve and back up the original financial state separately.

## Implemented in the sandbox copy

- `main.py`: replaced PID-file check/unlink and unsafe stale-lock stealing with OS-held nonblocking cross-process byte-range file locks (`msvcrt.locking` on Windows, `fcntl.flock` on POSIX). The lock file remains on disk; only the OS lock indicates ownership. Pilot and emergency-close use the same lock. Ownership is held across the entire financial close.
- `main.py` and `lifecycle/operator_console.py`: interactive pilot terminal accepts the explicit local command `CLOSE <trade_id> CONFIRM`. The monitor handles it under its existing lock, using a fresh market price, existing paper close and mirror synchronization. A failed request freezes new entries and retains monitoring. No unauthenticated network/file-trigger command channel was introduced.
- `main.py`: CLI now distinguishes a synchronized close (exit **0**), rejected close (exit **1**), and JSON-closed but mirror-incomplete `PARTIAL_SYNC` (exit **2**). Journal constructor failures after a JSON close are reported as `PARTIAL_SYNC` rather than being silently masked.
- `api/binance_client.py`: lazy public client initialization avoids import-time exchange connections; the authenticated TESTNET client is created only if explicitly requested with credentials. Main trading remains paper-only.
- `tests/test_pilot_lifecycle_safety.py`: updated old tests to validate OS-lock semantics instead of PID-file contents and added tests for in-process operator close, CLI statuses, crash release, cross-process contention, and journal constructor failures.
- `README.md`, `START_HERE.txt`, `PROJECT_CURRENT_STATUS.md`: clarified safety hold and source-only packaging.

## Verification actually performed

- Linux/Python isolated focused test run: **50 passed in 5.88 seconds** (`python -m pytest -q tests/test_pilot_lifecycle_safety.py`).
- Python compilation: `compileall` succeeded.
- Test working directory contains no canonical financial state/database files; tests used temporary financial paths. No exchange orders or pilot were run.
- **Not performed:** Windows `msvcrt.locking` verification; full regression; real Binance network integration; supervised pilot; independent review of all financial edge cases.
- `python-binance` was unavailable in this sandbox, so Windows/production dependency and network behavior remain unverified. Install from `requirements.txt` on the owner's Windows environment before running isolated tests.

## Unresolved sign-off gates

1. **Owner-approved SQLite baseline decision:** prior accepted `08EFCB04744C3B4130DFB0A8744EDB3FF098D59B41FDB9A8504D2F7F6243CFBD` versus incident-era current `A95489EFD6166B5B69ACF2BD33F2A6AC3FE4C4A30B7FFCA79AC79D35D48D2A2C`. This copy contains neither DB. No baseline was changed, repaired or accepted.
2. **Legacy test isolation and full regression:** hardcoded accepted-hash assertions and unmocked reconciliation/network paths in older tests need owner-reviewed isolation. The full suite was deliberately **not run**.
3. **Windows-only tests:** verify `msvcrt.locking`, subprocess crash release, interactive terminal input and partial-sync CLI exit status on Windows. Do not use a pilot as the verification method.
4. **Operational limits:** stop protection is software-local and not active during downtime; hardware power-loss durability is not guaranteed by atomic rename alone. In-process terminal emergency close requires a responsive monitor and interactive local console.
5. **Separate final safety sign-off and explicit owner pilot approval.** Multi-coin analysis/selection and live trading are not implemented or approved in this S6.3 handoff.

## Safe application workflow

1. Back up the original project and its canonical financial files, retaining the original ZIP unchanged.
2. Extract this **source-only** ZIP into a separate folder. Review the changed files; do not overwrite original `.env`, `full finish project.txt`, `.git` or `data` runtime files.
3. Install requirements into a fresh Windows virtual environment. Do not reuse the bundled Windows `.venv` from the original ZIP.
4. Run `python -m compileall -q main.py api lifecycle journal paper_trading` and the isolated focused test `python -m pytest -q tests/test_pilot_lifecycle_safety.py` in a **copy** with no canonical trading artifacts.
5. Report Windows results and make a separate explicit decision on the SQLite baseline and full-suite authorization. **STOP** before any continuous mode, pilot or real-money trading.

**Rule 12: ZERO Git commits. Fundamental strictly OBSERVE-only. Policy A Spot BUY + Cash, no new synthetic SELL. Maximum one global open position.**
