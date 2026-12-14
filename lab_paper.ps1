# LAB PAPER BOOK - 6-saal Lab test mein paas hua combo (momentum + futures OI short + jump reversal), sirf PAPER.
#   .\lab_paper.ps1              -> naya data laao + book update (15:35 ke baad)
#   .\lab_paper.ps1 --restart    -> aaj se naya book (purana history mein rahega)
# Koi order nahi, koi buy/sell salah nahi. Report: data\lab\paper_report_<date>.txt
Set-Location -Path $PSScriptRoot
& "$PSScriptRoot\.venv\Scripts\Activate.ps1"
$Host.UI.RawUI.WindowTitle = "LAB PAPER BOOK"
python scripts\kite_login.py --check *> $null
if ($LASTEXITCODE -ne 0) { python scripts\kite_login.py }
python scripts\lab_download.py
python scripts\lab_paper.py @args
Write-Host ""
Write-Host "=== REALISTIC version (futures lots + margin + expiry, whole shares) ===" -ForegroundColor Cyan
python scripts\lab_paper_real.py
Read-Host "`nPress Enter to close"
