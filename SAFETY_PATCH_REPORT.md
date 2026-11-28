# Safety patch verification

Based on Phase 07 archive SHA-256 81921fbd21490b95ce4c64fee0c934804bcca3bd273816d48bfbcefbe91483d1.

Changes: explicit session launcher, fresh/resume selection, cooperative stop request (no forced kill), explicit shared watchlist and market cache paths, single engine outbox sender in managed startup, dynamic OFF and paused/removed pending entry checks, rotating dynamic scan batches.

Validation: 11 targeted tests passed; Python compilation passed. Full regression attempt timed out before completion; previous 1079 passed is historical Phase 07 evidence, not a new result. Windows batch execution, live Telegram, clean dependency installation and full 50-asset load not verified. Existing portfolio assets describe Phase 07, not this patch.

Install with INSTALL.bat, configure .env locally, then start_system.bat. Default session is NEW local_v2; to preserve history, stop old engine and assistant gracefully, back up and copy session and assistant_data into the new project, then use start_system.bat --session paper_sessions/<copied-session>. Check copied watchlist and state before starting. Never run both versions concurrently. STOP_SYSTEM.bat requests shutdown; wait for both processes to exit. If a lock remains, inspect the process rather than deleting it. Open positions are not monitored offline. Dynamic execution defaults off for a fresh watchlist; use /autotrade status then /autotrade on only after startup verification.

PAPER only. Not certified ready for live money or proven profitable.
