# SCANNER KITE - live data from Zerodha Kite (Yahoo takes over automatically if Kite stops)
# Database: data\kite.db     Alert files: data\kite_alerts
# Start: right-click > Run with PowerShell   (or in PowerShell:  .\scanner_kite.ps1)
# Stop:  Ctrl+C twice (or close the window)
Set-Location -Path $PSScriptRoot
& "$PSScriptRoot\.venv\Scripts\Activate.ps1"
$Host.UI.RawUI.WindowTitle = "SCANNER KITE"
$env:SCANNER_AUTORESTART = "1"     # restarts itself if the Kite stream dies (e.g. after the PC slept)
python scripts\kite_login.py --check *> $null
if ($LASTEXITCODE -ne 0) { python scripts\kite_login.py }     # once a day: browser login
while ($true) {
    python scripts\run_scanner.py --db data\kite.db --providers kite,yahoo
    Write-Host ""
    Write-Host "SCANNER KITE stopped ($(Get-Date -Format HH:mm:ss)). Restarting in 30 s - Ctrl+C now to stop for good."
    Start-Sleep -Seconds 30
}
