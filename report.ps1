# DAILY REPORT - run after 15:30. Makes one report per scanner in data\reports
#   .\report.ps1                  -> today
#   .\report.ps1 2026-10-14       -> a past day
param([string]$Date = (Get-Date -Format "yyyy-MM-dd"))
Set-Location -Path $PSScriptRoot
& "$PSScriptRoot\.venv\Scripts\Activate.ps1"
Write-Host "=== YAHOO report $Date ===" -ForegroundColor Cyan
python scripts\daily_report.py --date $Date --tag yahoo
if (Test-Path data\kite.db) {
    Write-Host ""
    Write-Host "=== KITE report $Date ===" -ForegroundColor Cyan
    python scripts\daily_report.py --date $Date --db data\kite.db --tag kite
    Write-Host ""
    Write-Host "=== ALERT LEDGER $Date (har alert ke baad kya hua - research) ===" -ForegroundColor Cyan
    python scripts\alert_ledger.py --date $Date
}
if ($Date -eq (Get-Date -Format "yyyy-MM-dd")) {
    Write-Host ""
    Write-Host "=== LAB PAPER BOOK (6-saal test wala combo, sirf paper) ===" -ForegroundColor Cyan
    python scripts\lab_download.py
    python scripts\lab_paper.py
    Write-Host ""
    Write-Host "=== LAB PAPER BOOK - REALISTIC (Rs.10 lakh account: futures lots, margin, expiry) ===" -ForegroundColor Cyan
    python scripts\lab_paper_real.py
}
Write-Host ""
Write-Host "Saved in data\reports:  validation_${Date}_yahoo.csv  and  validation_${Date}_kite.csv"
Write-Host "Ledger (sab din): data\ledger\alert_ledger.csv   -   sirf totals dekhne ke liye: .\ledger.ps1"
Write-Host "Lab paper book: data\lab\paper_report_<date>.txt   -   sirf book dekhne ke liye: .\lab_paper.ps1"
Read-Host "Press Enter to close"
