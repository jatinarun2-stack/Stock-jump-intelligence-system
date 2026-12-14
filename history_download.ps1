# HISTORY DOWNLOAD - Kite 1-minute candles (3 months) + daily (1 year) for the back-test
# Run AFTER 15:35. Read-only, ~15 min, resumable (run again to continue / retry).
Set-Location -Path $PSScriptRoot
& "$PSScriptRoot\.venv\Scripts\Activate.ps1"
$Host.UI.RawUI.WindowTitle = "HISTORY DOWNLOAD"
python scripts\kite_login.py --check *> $null
if ($LASTEXITCODE -ne 0) { python scripts\kite_login.py }
python scripts\history_download.py @args
Read-Host "Press Enter to close"
