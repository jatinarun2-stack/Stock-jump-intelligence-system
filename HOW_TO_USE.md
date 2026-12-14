# Roz ka kaam - sirf 5 files

Folder: the project folder (e.g. `C:\stock-jump-intelligence`). Har file par **right-click → Run with PowerShell**.

| Kab | File | Kya karta hai |
|---|---|---|
| 9:00 se pehle | `scanner_kite.ps1` | **Main scanner.** Kite ka live data. Pehli baar roz browser mein Zerodha login khulega. Kite ruk jaaye to Yahoo apne aap. |
| 9:00 se pehle (optional) | `scanner_yahoo.ps1` | Backup / tulna ke liye. Free Yahoo data, 1-2 min late. |
| Din mein kabhi bhi | `health.ps1` | Dono scanners theek chal rahe hain ya nahi. Scanners ko disturb nahi karta. |
| Din mein kabhi bhi | `speed.ps1` | Live graph: har scan kitne second le raha hai (Kite vs Yahoo). Browser mein khulta hai, 20 s mein refresh. |
| 3:30 ke baad | `report.ps1` | Aaj ki report, har scanner ki alag. |

## Kahan kya milega

| Cheez | Scanner Kite | Scanner Yahoo |
|---|---|---|
| Database | `data\kite.db` | `data\stock_intel.db` (7-Oct se poori history) |
| Alert files | `data\kite_alerts\` | `data\alerts\` |
| Daily report | `data\reports\validation_<date>_kite.csv` | `data\reports\validation_<date>_yahoo.csv` |
| Health check | `data\reports\health\` | `data\reports\health\` |

## Band karna
Scanner window mein **Ctrl+C**, phir 30 second ke andar dobara **Ctrl+C** (ya window band kar do).

## Dhyan rakhna
- Laptop charger par, **sleep = Never**, lid band karne par **Do nothing**.
- `.env` (Kite key/secret) kabhi share mat karna.
- Purani / ab use na hone wali files `_archive\` folder mein hain - zaroorat nahi.
