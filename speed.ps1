# SPEED - live scan-speed chart for both scanners (opens in the browser, refreshes every 20 s)
# Start: right-click > Run with PowerShell. Read-only, does not slow the scanners. Ctrl+C to stop.
Set-Location -Path $PSScriptRoot
& "$PSScriptRoot\.venv\Scripts\Activate.ps1"
$Host.UI.RawUI.WindowTitle = "SPEED"
python scripts\speed_monitor.py @args
