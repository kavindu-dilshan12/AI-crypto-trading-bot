$ErrorActionPreference = "Stop"
python -m compileall -q advanced_analysis api bot collector config decision_engine execution indicators journal paper_trading risk_management strategy backtesting validation
python -m py_compile main.py
python -m pytest -q
Write-Host "All static checks/tests completed."
