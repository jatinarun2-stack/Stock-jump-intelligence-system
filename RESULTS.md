# Results: what worked and what did not

Live period: **14 Oct – 11 Dec 2026**, about 490 NSE stocks (Nifty 500, liquid names only).
All numbers come from the system's own daily reports and alert ledger. "Live" means rules were judged on alerts they had never seen. Costs are included.

## 1. Detection: works

| Measure | Result |
|---|---|
| Days with a validation report | 38 |
| Stocks that moved ≥ 3% in a day | 2,801 |
| Flagged by the scanner (alert or candidate) | 2,078 (**74%**) |
| Alert timing | often within 1–3 minutes on opening moves; some 10–15 minutes late (e.g. onset 09:16, alert 09:30) |

Misses we inspected were mostly **slow drifts**: 5% spread over an hour never trips a 5- or 15-minute window. Late alerts come from gap-downs that first have to climb back above the previous close.

## 2. Trading the alerts: no edge

Ledger: **2,462 alerts over 35 live days**. Returns are measured in the alert's direction.

| Entry | n | Win % | Avg | Median |
|---|---|---|---|---|
| At the alert, exit after 60 min | 2,453 | 45% | −0.04% | −0.15% |
| At the alert, exit at the close | 2,453 | 44% | −0.09% | −0.21% |
| Alerts with a HIGH/MEDIUM catalyst, 60 min | 367 | 41% | −0.20% | −0.23% |

By the time an alert fires, most of the move has usually happened. A confirmed catalyst did **not** make a move more likely to continue.

## 3. Back-test vs live: rules that faded

| Rule | Back-test (Aug–Oct 2026) | Live (Oct–Dec 2026) | Verdict |
|---|---|---|---|
| High-volume alert (≥ 10×): wait for a 5-min breakout, 0.5 ATR stop, trailing stop | n=151, win 65%, avg +0.22% | n=260, win 62%, avg **+0.06%** | Win rate held; profit after costs ≈ 0 |
| Fade the alert when price fails at VWAP (all alerts, exit at close) | n=899, win 54%, avg +0.15% | n=999, win 52%, avg **−0.07%** | Failed |
| EARLY warning (tick-based), 60 min | n=302, 51% still ahead | alerts preceded by an EARLY warning: n=587, win 47%, avg +0.06% | Heads-up only, no edge |

A 65% back-test win rate on 151 trades looked convincing. Live, the average profit shrank to almost nothing. Small samples and in-sample tuning flatter results.

## 4. Strategy Lab (daily bars, 2020–2026, walk-forward)

Design period before 11 Jun 2024, untouched test period after it. A deflated-Sharpe threshold was applied for the number of variants tried.

| Strategy | Test-period result | Status |
|---|---|---|
| 12-1 momentum, top 20, monthly, only when Nifty > 200-DMA | Sharpe 0.59 | Passed |
| Futures short build-up (price ≤ −1.5σ, OI ≥ +10%), 5-day hold | Sharpe 0.61–0.68, beta −0.2 | Passed |
| Jump reversal (≥ 3σ fall on low volume), 5-day hold | positive but parameter-sensitive | Fragile |
| Combination (1/3 each) | CAGR 7.3%, Sharpe 1.07, max DD −5.5%, beta 0.18 | Paper-traded |

Caveat: the universe is today's Nifty 500, so stocks that were dropped from the index are missing (**survivorship bias**).

## 5. Paper books: ideal vs a real ₹10 lakh account (6 Nov – 9 Dec 2026, 23 trading days)

| Sleeve | Ideal (fractional) | Realistic (lots, margin, expiry) |
|---|---|---|
| Momentum | +10.6% | +9.7% |
| Futures OI short | +0.9% (14 closed, 78% win) | **−29.7%** (6 closed, −₹1.0 lakh; 13 signals skipped for margin) |
| Jump reversal | +0.8% | +0.7% |
| **Book** | **+4.0%** (Nifty +5.6%) | **−6.4%**, max drawdown −10.4% |

One futures lot (₹4–7 lakh notional) is bigger than a ₹3.3 lakh sleeve. A rule that is fine at 1/10 position size becomes a leveraged bet with only one or two positions. **Momentum survives the move to a real account; the futures sleeve does not at this account size.** Twenty-three days is far too short to judge any of these numbers.

## 6. Lessons
1. **Detection is not prediction.** Finding unusual moves is the easy part; by the time a move is unusual, most of it is priced in.
2. **Test live before you trust.** Every rule that looked good in back-tests lost most of its edge on unseen alerts.
3. **Model the account, not just the signal.** Lot sizes, margin and expiry turned +4% into −6%.
4. **Write down what failed.** The ledger and this file are the most useful outputs of the project.
