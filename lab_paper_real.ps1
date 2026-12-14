# LAB PAPER BOOK - REALISTIC: wahi 3 sleeves, par sirf utna jitna Rs.10 lakh ka asli account pakad sake
#   futures poore LOT mein (Kite NFO lot size), margin 25% of notional, expiry par band; shares poore number mein
#   .\lab_paper_real.ps1                      -> report (pehle lab_paper.ps1 / report.ps1 data update karte hain)
#   .\lab_paper_real.ps1 --capital 2500000    -> doosra account size try karo
#   .\lab_paper_real.ps1 --margin 30          -> margin % badlo
# Koi order nahi, koi buy/sell salah nahi. Report: data\lab\real\real_report_<date>.txt
Set-Location -Path $PSScriptRoot
& "$PSScriptRoot\.venv\Scripts\Activate.ps1"
$Host.UI.RawUI.WindowTitle = "LAB PAPER BOOK - REALISTIC"
python scripts\lab_paper_real.py @args
Read-Host "`nPress Enter to close"
