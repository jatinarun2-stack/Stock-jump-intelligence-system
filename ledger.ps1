# ALERT LEDGER - sab live dino ke alerts ka hisaab (research, koi signal nahi)
#   .\ledger.ps1               -> running totals
#   .\ledger.ps1 2026-10-28    -> us din ka ledger dobara banao (Kite login chahiye)
param([string]$Date = "")
Set-Location -Path $PSScriptRoot
& "$PSScriptRoot\.venv\Scripts\Activate.ps1"
if ($Date -eq "") { python scripts\alert_ledger.py --summary } else { python scripts\alert_ledger.py --date $Date }
Read-Host "Press Enter to close"
