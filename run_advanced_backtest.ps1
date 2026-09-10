param(
    [ValidateSet("GATE", "WEIGHT")]
    [string]$Mode = "GATE",
    [int]$Limit = 5000
)

$ErrorActionPreference = "Stop"
$oldMode = $env:BOT_ADVANCED_MODE
try {
    $env:BOT_ADVANCED_MODE = $Mode
    Write-Host "Running causal backtest with advanced mode: $Mode"
    python -m backtesting.engine --limit $Limit
}
finally {
    if ($null -eq $oldMode) {
        Remove-Item Env:BOT_ADVANCED_MODE -ErrorAction SilentlyContinue
    }
    else {
        $env:BOT_ADVANCED_MODE = $oldMode
    }
}
