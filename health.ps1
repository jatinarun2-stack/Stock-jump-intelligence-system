# HEALTH CHECK - safe to run while the scanners are running (read-only)
#   .\health.ps1            -> one check of both scanners
#   .\health.ps1 15         -> repeat every 15 minutes
param([int]$Every = 0)
Set-Location -Path $PSScriptRoot
& "$PSScriptRoot\.venv\Scripts\Activate.ps1"
$Host.UI.RawUI.WindowTitle = "HEALTH CHECK"
do {
    if (Test-Path data\kite.db) { python scripts\health_check.py --db data\kite.db --name kite; Write-Host "" }
    python scripts\health_check.py --name yahoo
    if ($Every -gt 0) { Write-Host "`nnext check in $Every min (Ctrl+C to stop)`n"; Start-Sleep -Seconds ($Every * 60) }
} while ($Every -gt 0)
Read-Host "Press Enter to close"
