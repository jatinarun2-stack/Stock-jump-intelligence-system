# LOGS - scripts ka saved output baad mein padho. Har script ka screen output apne aap yahan save hota hai:
#   data\logs\<date>\<script>.log      (scanner = run_scanner, report = daily_report + alert_ledger + lab_paper ...)
#   .\logs.ps1                       -> aaj ki saari log files dikhao, phir naam likh kar kholo
#   .\logs.ps1 run_scanner           -> aaj ka scanner output Notepad mein
#   .\logs.ps1 lab_paper 2026-11-18  -> kisi aur din ka
param([string]$Name = "", [string]$Date = (Get-Date -Format "yyyy-MM-dd"))
Set-Location -Path $PSScriptRoot
$dir = "data\logs\$Date"
if (-not (Test-Path $dir)) {
    Write-Host "$Date ka koi log nahi mila. Jo din hain:"
    if (Test-Path "data\logs") { Get-ChildItem "data\logs" -Directory | Sort-Object Name -Descending | Select-Object -First 10 | ForEach-Object { "  " + $_.Name } }
    Read-Host "`nPress Enter to close"; exit
}
if ($Name -eq "") {
    Write-Host "`n$Date ki log files:" -ForegroundColor Cyan
    Get-ChildItem $dir -Filter *.log | Sort-Object LastWriteTime |
        ForEach-Object { "  {0,-20} {1,8:N0} KB   last write {2:HH:mm}" -f $_.BaseName, ($_.Length / 1KB), $_.LastWriteTime }
    $Name = Read-Host "`nKaunsi kholni hai? (naam likho, jaise run_scanner; Enter = band)"
    if ($Name -eq "") { exit }
}
$f = Get-ChildItem $dir -Filter "*$Name*.log" | Select-Object -First 1
if ($f) { notepad $f.FullName } else { Write-Host "'$Name' naam ki log $Date mein nahi mili."; Read-Host "Press Enter to close" }
