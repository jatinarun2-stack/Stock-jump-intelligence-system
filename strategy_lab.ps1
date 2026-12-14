# STRATEGY LAB - saari strategies ka test (design period + untouched test period), costs ke saath.
# Pehle lab_download.ps1 chalao (6 saal ka data). Report: data\lab\lab_report_<date>.txt   Research only.
Set-Location -Path $PSScriptRoot
& "$PSScriptRoot\.venv\Scripts\Activate.ps1"
$Host.UI.RawUI.WindowTitle = "STRATEGY LAB"
python scripts\strategy_lab.py @args
Read-Host "`nPress Enter to close"
