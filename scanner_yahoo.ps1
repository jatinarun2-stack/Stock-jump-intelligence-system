# SCANNER YAHOO - free Yahoo Finance data (slower, 1-2 min delay). Use it as backup / for comparison.
# Database: data\stock_intel.db (all history since 7-Oct)     Alert files: data\alerts
# Start: right-click > Run with PowerShell   (or in PowerShell:  .\scanner_yahoo.ps1)
# Stop:  Ctrl+C twice (or close the window)
Set-Location -Path $PSScriptRoot
& "$PSScriptRoot\.venv\Scripts\Activate.ps1"
$Host.UI.RawUI.WindowTitle = "SCANNER YAHOO"
$env:SCANNER_AUTORESTART = "1"
while ($true) {
    python scripts\run_scanner.py --providers yahoo
    Write-Host ""
    Write-Host "SCANNER YAHOO stopped ($(Get-Date -Format HH:mm:ss)). Restarting in 30 s - Ctrl+C now to stop for good."
    Start-Sleep -Seconds 30
}
