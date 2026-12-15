# Setup and user guide

This guide takes you from a fresh Windows PC to a running scanner, then explains the daily routine and how to read every output. It is written for anyone picking this project up, including future me.

> Research tool only. No orders are placed and nothing here is buy/sell advice.
> Market data comes from **your own** Zerodha Kite Connect subscription. No data is included in this repository.

---

## Part 1 – What you need

| Item | Notes |
|---|---|
| Windows 10/11 PC | Every launcher is a PowerShell `.ps1` file. On Linux or macOS, run the `python scripts/...` commands inside the `.ps1` files directly. |
| Python 3.11 or newer | Developed on 3.13–3.14. Tick "Add Python to PATH" when you install it. |
| Git (optional) | Only needed to clone the repository; you can also download the ZIP. |
| Zerodha account + **Kite Connect** app | Needed for live and historical data. It is a paid developer plan (Rs 500 per app per month in Oct 2026; check the current price). **Without it** you can still run the tests and the offline demo. |
| A PC that stays awake 09:00–15:35 | Charger on, sleep set to "Never". The scanner keeps Windows awake while it runs. |

---

## Part 2 – One-time setup (about 20 minutes)

### Step 1. Get the code
```powershell
git clone https://github.com/jatinarun2-stack/Stock-jump-intelligence-system.git
cd Stock-jump-intelligence-system
```
Or download the ZIP from GitHub, unzip it, and open PowerShell in that folder (Shift + right-click → "Open PowerShell window here").

### Step 2. Create the Python environment
The `.ps1` launchers expect the environment to be in a folder called `.venv`:
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```
If PowerShell refuses to run scripts, run this once: `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.

### Step 3. Check that it works, with no keys
```powershell
pytest -q
python scripts\replay.py --source synthetic --days 10 --step 1 --quiet
```
The tests use synthetic data and no network. The replay injects known jumps into fake markets and prints how many the detector found.

### Step 4. Create a Kite Connect app
1. Go to developers.kite.trade and log in with your Zerodha ID. Choose **Create new app**, type **Connect**.
2. Set the **Redirect URL** to exactly `http://127.0.0.1:5000/callback`.
3. Copy the **API key** and **API secret**.

### Step 5. Put the keys in `.env`
```powershell
copy .env.example .env
notepad .env
```
Fill in two lines and save:
```
KITE_API_KEY=your_key
KITE_API_SECRET=your_secret
```
`.env` is ignored by git. **Never commit it, paste it into a chat or screenshot it.**

### Step 6. First login
```powershell
python scripts\kite_login.py
```
A browser opens. Log in to Zerodha and the script saves a token to `data\kite_token.json`. The token expires at 06:00 every day, so you log in once each trading morning (the scanner launcher asks you automatically).

### Step 7. Download history (first time only, after 15:35 or on a holiday)
```powershell
.\lab_download.ps1
```
This fetches about 6 years of daily candles for the Nifty 500 and the futures (with open interest) into `data\history\`. It takes about 10 minutes. The scanner builds its own minute-level history as it runs.

---

## Part 3 – Daily routine

Right-click a file → **Run with PowerShell**.

| When | File | What it does |
|---|---|---|
| Before 09:15 | `scanner_kite.ps1` | Logs in if needed, then scans about 490 stocks every minute until 15:30. Leave the window open. Stop it with Ctrl+C twice. |
| Any time in the day | `midday.ps1` | Market mood, breadth, sectors, top gainers and losers. |
| Any time in the day | `health.ps1` | Is the scanner running and on time? |
| After 15:35 | `report.ps1` | Daily report, then the alert ledger, then the Lab data download and both paper books. |
| If you missed time | `backfill.ps1` | Checks the last 14 days for missing scan minutes and offers to fill them from Kite history. Run it after market hours. |
| Any time | `logs.ps1` | Opens a day's saved screen output from `data\logs\<date>\`. |

To look at a past day: `.\report.ps1 2026-12-04`. Run without a date on a holiday or weekend, it simply reports "no data".

---

## Part 4 – Reading the outputs

### The scanner window
Example screenshots of every item below are in the [README](README.md#screenshots-live-run-14-dec-2026).

- **Startup lines** end with `ready: 489/495 stocks eligible`. If the `kite:` line shows an error, run `python scripts\kite_login.py` again.
- **One line per minute**, for example `[09:16] scanned 489 in 5161 ms; alerts 0; top: IIFL -4.2% J57`. The scan should take well under 60 s. `J57` is the Jump Score out of 100. An alert needs about 70 plus several other conditions.
- **⚡ EARLY** lines are tick-based heads-ups (≥2% in 3 minutes on ≥3× volume). They are right about half the time; treat them as "look at this", not a signal.
- **Alert box.** Read it from top to bottom:
  - price, day % and the abnormal move;
  - VWAP and ATR context;
  - volume multiple against the normal volume *at that minute of the day*;
  - Jump Score;
  - the market / sector / company split (an alert needs the company share to be at least 50%);
  - historical behaviour of similar alerts;
  - filings and news;
  - "Why is it moving?" with a LOW, MEDIUM or HIGH confidence.

### Daily report (`data\reports\validation_<date>_kite.csv` and the screen)
- One row per stock: day move, best score, whether it was alerted, the price at the alert, and the move from the alert to the close (`after_alert_%`, measured in the alert's direction).
- **Outcome:** how the day closed in the alert's direction. HELD is ≥3%, PARTLY 1–3%, FADED within ±1%, REVERSED is the other way.
- **Summary:** how many ≥3% movers were flagged, and the median result after the alert.

### Alert ledger (`data\ledger\alert_ledger.csv`, summary via `ledger.ps1`)
Every alert from every day, with results at +5/15/30/60 minutes and at the close, plus several test rules (breakout entry, VWAP fade, stops and targets). **Always read the "all days" block.** A single day is noise.

### Strategy Lab and paper books (`data\lab\`)
- `strategy_lab.ps1` re-runs the 6-year back-test with a design/test split. It is slow and only needed occasionally.
- `paper_report_<date>.txt` is the **ideal** forward book: 3 sleeves (momentum, futures open-interest short, jump reversal) in fractional sizes.
- `real\real_report_<date>.txt` is the **realistic** book: the same signals in a Rs 10 lakh account, with whole futures lots, 25% margin, closing at expiry and whole shares. It also lists the signals the account could not afford. Change the assumptions with `.\lab_paper_real.ps1 --capital 2500000 --margin 30`.

What the numbers have shown so far: [RESULTS.md](RESULTS.md).

---

## Part 5 – Changing settings
Every threshold and weight is in `config\config.yaml`; no code changes are needed. The main ones:
- `alert_thresholds`: `jump_score` (70), `min_abs_move_pct` (2%), `volume_multiple` (3×), `min_company_share` (0.5)
- `jump_score.weights` and `ramps`: how the 0–100 score is built
- `suppression`: cooldown and escalation rules

The stock list is `config\universe\nifty500.csv`. Keep the same columns if you replace it.

---

## Part 6 – Troubleshooting

| Problem | Fix |
|---|---|
| `kite login: NOT valid` | Run `python scripts\kite_login.py`. Tokens expire at 06:00 daily. |
| Login page says the redirect URL is wrong | The app's redirect URL must be exactly `http://127.0.0.1:5000/callback`. |
| `Activate.ps1 cannot be loaded` | `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` |
| Scan time over 60 s, or `STALE` warnings | Close heavy programs; check the internet. Missing minutes are caught up automatically; run `backfill.ps1` after the close for anything left. |
| Internet dropped during the day | The scanner restarts itself. After 15:35 run `backfill.ps1`; it shows the day as "bharna hai" (to fill) and fills it. |
| Lab paper book says "data till" an old date | It was run during market hours. Run `report.ps1` or `lab_paper.ps1` after 15:35. |
| `lot size list nahi mili` (lot-size list not found) | Run `lab_download.ps1` once; it saves `data\lab\fno_lots.csv`. |

---

## Part 7 – Rules this project keeps
1. API keys live only in `.env`. Never hard-code them; never commit them.
2. No order-placement code. The system is read-only.
3. Kite data is for personal use. Do not publish or sell it.
4. The system never invents a reason for a move. A catalyst is always a stored filing or news item, with its time and source.
5. Respect websites' robots.txt, rate limits and terms of service.
