param(
    [string]$Source = "C:\Projech 02\AI-Crypto-Trading-Bot-complete\AI-Crypto-Trading-Bot-complete"
)

$ErrorActionPreference = "Stop"
$Destination = $PSScriptRoot

if (-not (Test-Path $Source)) {
    throw "Source project not found: $Source"
}

$items = @(
    ".env",
    "data\market_data.db",
    "data\paper_state.json",
    "data\runtime_state.json",
    "data\validation_runtime.json",
    "data\runtime_status.json",
    "data\trading_journal.db",
    "data\trading_journal.db-wal",
    "data\trading_journal.db-shm",
    "data\signals.csv",
    "data\trades.csv",
    "data\advanced_signals.csv"
)

New-Item -ItemType Directory -Force -Path (Join-Path $Destination "data") | Out-Null

foreach ($relative in $items) {
    $src = Join-Path $Source $relative
    $dst = Join-Path $Destination $relative
    if (Test-Path $src) {
        $parent = Split-Path -Parent $dst
        if ($parent) { New-Item -ItemType Directory -Force -Path $parent | Out-Null }
        Copy-Item $src $dst -Force
        Write-Host "Copied $relative"
    }
}

Write-Host "Migration complete. Latest paper position/runtime/journal data were preserved where available."
