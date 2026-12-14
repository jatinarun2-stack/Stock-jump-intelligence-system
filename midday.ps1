# MID-DAY MARKET REVIEW - "aaj market abhi tak kaisa chal raha hai?"  Kabhi bhi chalao (market ke dauraan ya baad).
#   .\midday.ps1          -> ek baar review
#   .\midday.ps1 30       -> har 30 minute mein dobara (Ctrl+C se band)
# Read-only: scanner ko disturb nahi karta. Live prices Kite se (scanner_kite.ps1 ka login use hota hai).
# Report save hoti hai: data\reports\midday_<date>_<time>.txt     Koi buy/sell signal nahi.
param([int]$Every = 0)
Set-Location -Path $PSScriptRoot
& "$PSScriptRoot\.venv\Scripts\Activate.ps1"
$Host.UI.RawUI.WindowTitle = "MID-DAY REVIEW"
do {
    python scripts\midday_review.py
    if ($Every -gt 0) { Write-Host "`nagla review $Every min mein (Ctrl+C se band)`n"; Start-Sleep -Seconds ($Every * 60) }
} while ($Every -gt 0)
Read-Host "Press Enter to close"
