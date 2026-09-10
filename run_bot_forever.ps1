$ErrorActionPreference = "Continue"
Write-Host "Starting paper bot supervisor. CTRL+C stops it safely."
while ($true) {
    python main.py
    $code = $LASTEXITCODE
    if ($code -eq 0) {
        Write-Host "Bot exited normally. Supervisor stopped."
        break
    }
    Write-Warning "Bot exited with code $code. Restarting in 10 seconds..."
    Start-Sleep -Seconds 10
}
