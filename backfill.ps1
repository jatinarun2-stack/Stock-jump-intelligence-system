# Right-click > Run with PowerShell: pichhle 14 din check karke poochhta hai.
# BACKFILL - chhoota hua din (ya din ka chhoota hissa) data\kite.db mein bharo. MARKET BAND HONE KE BAAD chalao.
#   .\backfill.ps1 --since 2026-10-26          -> us din se sab din check karke jahan gap hai wahan bharo
#   .\backfill.ps1 --since 2026-10-26 --check  -> sirf dikhao kis din kitne minute chhoote (kuch nahi badalta)
#   .\backfill.ps1 --date 2026-11-02           -> sirf ek din
# Kite ~60 din tak ka minute data deta hai. Early warnings (live ticks) baad mein nahi bante.
# Har din ke baad us din ki report + alert ledger bhi ban jaate hain. Koi order nahi, koi signal nahi.
Set-Location -Path $PSScriptRoot
& "$PSScriptRoot\.venv\Scripts\Activate.ps1"
$Host.UI.RawUI.WindowTitle = "BACKFILL"
python scripts\kite_login.py --check *> $null
if ($LASTEXITCODE -ne 0) { python scripts\kite_login.py }
if ($args.Count -eq 0) {
    # right-click > Run with PowerShell: no arguments -> check the last 14 days, then ask before filling
    $since = (Get-Date).AddDays(-14).ToString("yyyy-MM-dd")
    Write-Host "Pichhle 14 din ($since se) check ho rahe hain..." -ForegroundColor Cyan
    python scripts\backfill.py --since $since --check
    $ans = Read-Host "`nJin dino mein gap hai unhe bharun? (y = haan, Enter = nahi)"
    if ($ans -match '^(y|yes|h|haan)$') { python scripts\backfill.py --since $since }
} else {
    python scripts\backfill.py @args
}
Read-Host "`nPress Enter to close"
