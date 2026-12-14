# F&O / MCX / CURRENCY DATA CHECK - kya Kite se futures, options (OI ke saath), commodities, USDINR ka data aata hai?
# Read-only, ~20 sec, scanner ke saath bhi chala sakte ho. Koi order nahi, koi database change nahi.
Set-Location -Path $PSScriptRoot
& "$PSScriptRoot\.venv\Scripts\Activate.ps1"
$Host.UI.RawUI.WindowTitle = "F&O CHECK"
python scripts\kite_login.py --check *> $null
if ($LASTEXITCODE -ne 0) { python scripts\kite_login.py }
python scripts\fno_check.py
Read-Host "`nPress Enter to close"
