# LAB DOWNLOAD - Strategy Lab ke liye lamba daily data (6 saal): Nifty 500 + indices + F&O futures (OI ke saath)
# 15:35 ke BAAD chalao. Read-only, ~10 min, dobara chalao toh sirf bacha hua/purana data aata hai.
Set-Location -Path $PSScriptRoot
& "$PSScriptRoot\.venv\Scripts\Activate.ps1"
$Host.UI.RawUI.WindowTitle = "LAB DOWNLOAD"
python scripts\kite_login.py --check *> $null
if ($LASTEXITCODE -ne 0) { python scripts\kite_login.py }
python scripts\lab_download.py @args
Read-Host "`nPress Enter to close"
