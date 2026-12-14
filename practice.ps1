# PRACTICE TRADING - paper trades on the scanner's alerts. Browser mein http://localhost:8503 khulega.
#   Live tab   : aaj ke alerts (scanner_kite.ps1 saath mein chalta rahe)
#   Replay tab : koi bhi purana din, minute by minute
# Koi order nahi jaata. Scanner ka data sirf padha jaata hai; practice ka data: data\practice\
# Start: right-click > Run with PowerShell      Stop: Ctrl+C (ya window band)
Set-Location -Path $PSScriptRoot
& "$PSScriptRoot\.venv\Scripts\Activate.ps1"
$Host.UI.RawUI.WindowTitle = "PRACTICE TRADING"
python -c "import streamlit, plotly" *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Pehli baar: streamlit + plotly install ho rahe hain (1-2 min)..." -ForegroundColor Cyan
    python -m pip install "streamlit>=1.50" plotly
}
python -m streamlit run scripts\practice_app.py --server.port 8503 --browser.gatherUsageStats false
Read-Host "Press Enter to close"
