"""PRACTICE TRADING - paper trades on the scanner's alerts.   Start:  .\\practice.ps1

  Live      : today's alerts as the scanner prints them; take / skip, paper positions track live prices
  Replay    : any past day, minute by minute - you only see what was known at that minute
  Report    : every alert of a day tested with one standard plan -> which alerts were worth it
  Journal   : your paper trades, win rate / average R / expectancy, split by grade, catalyst, time ...
  Portfolios: several practice books (own capital, settings and strategy rules) compared side by side

Paper only. Reads the scanner databases read-only; writes only data/practice/. Places no orders.
"""
import _bootstrap  # noqa: F401
import json
import os
from dataclasses import asdict, replace
from datetime import date, datetime
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from app.practice import engine as E
from app.practice import feed as F
from app.practice import service as S
from app.practice.prices import PriceSource, now_ist, session_bounds
from app.practice.store import MAIN, PracticeStore

st.set_page_config(page_title="Practice Trading", page_icon="🎯", layout="wide")

SETUPS = ["Breakout continuation", "VWAP pullback", "Catalyst / news", "Fade (ulta)", "Other"]
SKIP_REASONS = ["Move already bahut ho chuka (late)", "Volume weak", "Market/sector against", "Koi catalyst nahi",
                "Chart choppy", "Stop bahut door", "Illiquid", "Daily limit / already enough trades", "Other"]


@st.cache_resource
def get_store():
    return PracticeStore()


@st.cache_resource
def get_prices():
    return PriceSource()


store, prices = get_store(), get_prices()


# =========================================================================== helpers
def fmt_rs(x):
    try:
        return f"Rs.{float(x):,.0f}"
    except (TypeError, ValueError):
        return "-"


def chart(bars, a, clock=None, entry=None, sl=None, target=None, height=360):
    fig = go.Figure()
    if bars is not None and not bars.empty:
        x = bars.index.tz_localize(None)
        fig.add_trace(go.Candlestick(x=x, open=bars["open"], high=bars["high"], low=bars["low"],
                                     close=bars["close"], name=a["ticker"], showlegend=False,
                                     increasing=dict(line=dict(color="#15803d", width=1.4), fillcolor="#22c55e"),
                                     decreasing=dict(line=dict(color="#b91c1c", width=1.4), fillcolor="#ef4444")))
        tp = (bars["high"] + bars["low"] + bars["close"]) / 3
        vw = (tp * bars["volume"]).cumsum() / bars["volume"].cumsum().replace(0, pd.NA)
        fig.add_trace(go.Scatter(x=x, y=vw, name="VWAP", line=dict(width=1.8, dash="dot", color="#1f2937")))
    t0 = a["first_ts"].tz_localize(None).to_pydatetime()
    fig.add_shape(type="line", x0=t0, x1=t0, yref="paper", y0=0, y1=1, line=dict(color="#b45309", width=2))
    fig.add_annotation(x=t0, yref="paper", y=1.02, text="ALERT", showarrow=False, font=dict(color="#b45309", size=12))
    for val, name, col in ((entry, "Entry", "#1d4ed8"), (sl, "SL", "#b91c1c"), (target, "Target", "#15803d")):
        if val:
            fig.add_hline(y=val, line=dict(color=col, width=1.6, dash="dash"),
                          annotation_text=f"{name} {val:,.2f}", annotation_position="right")
    fig.update_layout(template="plotly_white", paper_bgcolor="#ffffff", plot_bgcolor="#ffffff",
                      font=dict(color="#111827", size=13))
    fig.update_xaxes(gridcolor="#e5e7eb", linecolor="#9ca3af")
    fig.update_yaxes(gridcolor="#e5e7eb", linecolor="#9ca3af")
    fig.update_layout(height=height, margin=dict(l=10, r=105, t=25, b=10), xaxis_rangeslider_visible=False,
                      legend=dict(orientation="h", y=1.08, x=0))
    return fig


def alert_info(a, state=None):
    up = a["direction"] > 0
    arrow = "🟢 UP" if up else "🔴 DOWN"
    sc = state["score"] if state else a["first_score"]
    mv = state["move_pct"] if state else a["first_move_pct"]
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric(f"{a['ticker']}  {arrow}", f"{a['first_ts']:%H:%M}", help=a["name"])
    c2.metric("Jump score", f"{sc}" if sc is not None else "-")
    c3.metric("Day move %", f"{mv:+.2f}" if mv is not None else "-")
    c4.metric("Quality grade", a["grade"])
    c5.metric("Company-specific", f"{a['company_share'] * 100:.0f}%" if a.get("company_share") is not None else "-")
    st.caption(f"**Sector:** {a['sector']}  ·  **Trigger:** {a['triggers'] or '-'}  ·  "
               f"**Avg traded value:** {a['adv_value_cr'] or 0:,.0f} Cr/day")
    st.caption(f"**Catalyst:** {a['catalyst']}" + (f" — {a['catalyst_detail'][:160]}" if a['catalyst_detail'] else ""))
    if a["quality_checks"]:
        st.caption(f"**Quality checks:** {a['quality_checks']}")


def decision_map(session):
    d = store.decisions(session=session, portfolio=PF)
    return dict(zip(d["alert_id"], d["decision"])) if not d.empty else {}


# =========================================================================== the desk (live + replay)
def positions_panel(mode, session, clock):
    before = store.trades(mode=mode, session=session if mode == "replay" else None, status="open", portfolio=PF)
    open_df = S.refresh_open(store, prices, settings, mode, session, as_of=clock, portfolio=PF)
    closed_now = set(before["id"]) - set(open_df["id"] if not open_df.empty else [])
    for tid in closed_now:
        t = store.trades(mode=mode, portfolio=PF).set_index("id").loc[tid]
        icon = "✅" if (t["net_pnl"] or 0) > 0 else "❌"
        st.toast(f"{icon} {t['ticker']}: {t['exit_reason']} @ {t['exit_price']:,.2f}  ->  {fmt_rs(t['net_pnl'])} "
                 f"({t['r_mult']:+.2f}R)")
    day = clock.date().isoformat()
    realised = store.realised_today(mode, session, day, PF)
    unreal = float(open_df["unreal_pnl"].sum()) if not open_df.empty else 0.0
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Open trades", f"{len(open_df)} / {settings.max_open_trades}")
    m2.metric("Unrealised", fmt_rs(unreal))
    m3.metric("Aaj realised (net)", fmt_rs(realised))
    limit = settings.capital * settings.daily_loss_limit_pct / 100
    m4.metric("Daily loss limit", fmt_rs(limit), f"{fmt_rs(limit + min(realised, 0))} bacha", delta_color="off")
    if open_df.empty:
        st.caption("Koi open paper trade nahi.")
        return
    show = open_df.assign(
        side=open_df["direction"].map({1: "LONG", -1: "SHORT"}),
        entry=open_df["entry_ts"].dt.strftime("%H:%M"),
    )[["id", "ticker", "side", "entry", "qty", "entry_price", "mark", "sl", "target", "unreal_pnl", "r_now"]]
    st.dataframe(show, hide_index=True, width="stretch",
                 column_config={"unreal_pnl": st.column_config.NumberColumn("P&L (gross)", format="%.0f"),
                                "r_now": st.column_config.NumberColumn("R", format="%+.2f"),
                                "mark": st.column_config.NumberColumn("Abhi", format="%.2f")})
    c1, c2 = st.columns([3, 1])
    pick = c1.selectbox("Haath se exit", open_df["id"].tolist(), key=f"exit_pick_{PF}_{mode}",
                        format_func=lambda i: f"#{i} {open_df.set_index('id').loc[i, 'ticker']}")
    if c2.button("Exit at current price", key=f"exit_btn_{PF}_{mode}", width="stretch"):
        t = open_df.set_index("id").loc[pick].to_dict()
        t["id"] = pick
        px = t["mark"]
        if mode == "live":
            px = prices.ltp([t["ticker"]]).get(t["ticker"], px)
        S.exit_now(store, settings, t, px, clock if mode == "replay" else now_ist())
        st.rerun()


def alerts_table(alerts, session, clock):
    dec = decision_map(session)
    vis = alerts[alerts["first_ts"] <= clock].copy()
    if vis.empty:
        st.info("Is time tak koi alert nahi aaya." + (" Clock aage badhao ⏩" if clock.hour < 15 else ""))
        return vis
    vis["time"] = vis["first_ts"].dt.strftime("%H:%M")
    vis["meri choice"] = vis["alert_id"].map(dec).fillna("— pending")
    if "vol_mult" not in vis:
        vis["vol_mult"] = None
    vis["vol"] = vis["vol_mult"].map(lambda v: "-" if v is None or pd.isna(v) else
                                     (f"🔥 {v:.0f}x" if v >= 10 else f"{v:.1f}x"))
    show = vis[["time", "ticker", "dir", "first_score", "first_move_pct", "price_at_alert", "vol", "catalyst",
                "meri choice"]].iloc[::-1]
    st.dataframe(show, hide_index=True, width="stretch", height=min(38 * (len(show) + 1), 330),
                 column_config={"first_score": "Score", "first_move_pct": st.column_config.NumberColumn(
                     "Move % (alert pe)", format="%+.2f"), "price_at_alert": "Price @ alert",
                     "vol": st.column_config.TextColumn("Volume (alert pe)", help="🔥 = 10x ya zyada: back-test "
                                                        "mein sirf yahi group tika (research, signal nahi)")})
    return vis


def focus_panel(mode, session, scanner, day, clock, vis, db):
    if vis.empty:
        return
    dec = decision_map(session)
    pending = vis[~vis["alert_id"].isin(dec)]
    ids = vis["alert_id"].tolist()[::-1]
    default = pending["alert_id"].iloc[-1] if not pending.empty else ids[0]
    label = {r.alert_id: f"{r.first_ts:%H:%M}  {r.ticker}  {r.dir}  (grade {r.grade})"
                         + ("" if r.alert_id in dec else "  ⬅ pending") for r in vis.itertuples()}
    aid = st.selectbox("Alert dekho / decide karo", ids, index=ids.index(default), format_func=label.get,
                       key=f"focus_{PF}_{mode}_{session}")
    a = vis.set_index("alert_id").loc[aid].to_dict()
    a["alert_id"] = aid
    hist = F.alert_history(db, aid)
    state = F.state_at(hist, clock)
    alert_info(a, state)

    bars_all, src = prices.day_bars(a["ticker"], clock.date())
    bars = E.upto(bars_all, clock)
    if bars is None or bars.empty:
        st.warning(f"{a['ticker']} ke price bars nahi mile ({prices.kite_message}).")
        return
    px_now = E.price_at(bars_all, clock) or float(bars["close"].iloc[-1])
    if mode == "live":
        px_now = prices.ltp([a["ticker"]]).get(a["ticker"], px_now)
    lv = E.suggest_levels(px_now, a["direction"], bars, settings)

    outside = E.rule_problems(rules, a, clock, None, store.trades_count(mode, session, day, PF))
    if outside:
        st.warning(f"⛔ **{PF}** ki strategy ke bahar: " + " ".join(outside) + "  →  is portfolio mein ye trade "
                   "nahi le sakte (Skip karo, ya sahi portfolio chuno).")
    else:
        st.success(f"✅ **{PF}** ki strategy rules ke andar ({rules.describe()})")
    already = dec.get(aid)
    if already:
        st.info(f"Is alert pe tumhara decision: **{already}**. (Dobara decide karoge to purana replace hoga.)")

    side = st.radio("Side", ["Alert ki direction mein", "Ulta (fade)"], horizontal=True,
                    key=f"side_{PF}_{mode}_{session}_{aid}")
    d = a["direction"] if side.startswith("Alert") else -a["direction"]
    if d != a["direction"]:
        lv = E.suggest_levels(px_now, d, bars, settings)
    with st.form(key=f"form_{PF}_{mode}_{session}_{aid}_{d}"):
        st.markdown(f"**Trade plan**  ·  abhi ka price **{px_now:,.2f}**  ·  VWAP {lv['vwap'] or 0:,.2f}  ·  "
                    f"suggested stop: {lv['method']} ({lv['stop_pct']}%)")
        c1, c2, c3, c4 = st.columns(4)
        c1.markdown(f"**Side:** {'LONG 🟢' if d > 0 else 'SHORT 🔴'}")
        entry = c2.number_input("Entry", value=float(round(px_now, 2)), step=0.05, format="%.2f",
                                disabled=True, help="Paper entry = abhi ka price (practice mein limit order nahi)")
        sl = c3.number_input("Stop loss", value=float(lv["sl"]), step=0.05, format="%.2f")
        tgt = c4.number_input("Target", value=float(lv["target"]), step=0.05, format="%.2f")
        sz = E.size_position(entry, sl, settings)
        c5, c6, c7 = st.columns([1, 2, 3])
        qty = c5.number_input("Qty", value=int(sz["qty"]), min_value=0, step=1)
        setup = c6.selectbox("Setup", SETUPS)
        reason = c7.text_input("Kyun le rahe ho? (1 line)")
        rr = abs(tgt - entry) / abs(entry - sl) if entry != sl else 0
        st.caption(f"Risk {fmt_rs(qty * abs(entry - sl))} ({sz['note']}) · position {fmt_rs(qty * entry)} · "
                   f"R:R {rr:.1f} · breakeven at +{settings.breakeven_at_r:g}R · square-off {settings.squareoff}")
        b1, b2, b3 = st.columns([1, 1, 2])
        take = b1.form_submit_button("✅ Trade lo", type="primary", width="stretch")
        skip = b2.form_submit_button("⏭️ Skip", width="stretch")
        skip_reason = b3.selectbox("Skip reason", SKIP_REASONS, label_visibility="collapsed")
    if take:
        wrong = (sl >= entry) if d > 0 else (sl <= entry)
        problems = S.pre_trade_check(store, settings, mode, session, day, int(qty), portfolio=PF, rules=rules,
                                     alert=a, when=clock, side=int(d))
        if wrong:
            problems.append("Stop galat side pe hai.")
        if problems:
            for p in problems:
                st.error(p)
        else:
            store.add_trade(portfolio=PF, mode=mode, session=session, scanner=scanner, day=day, alert_id=aid, ticker=a["ticker"],
                            direction=int(d), entry_ts=clock if mode == "replay" else now_ist(),
                            entry_price=float(entry), qty=int(qty), sl_initial=float(sl), target=float(tgt),
                            grade=a["grade"], catalyst_status=a["catalyst_status"],
                            score_at_entry=state["score"] if state else a["first_score"],
                            move_at_entry=state["move_pct"] if state else a["first_move_pct"],
                            setup=setup, reason=reason)
            store.decide(mode, session, scanner, day, aid, a["ticker"], "TAKE" if d == a["direction"] else "TAKE-FADE",
                         reason, clock, portfolio=PF)
            st.success(f"Paper trade liya ({PF}): {a['ticker']} {qty} @ {entry:,.2f}")
            st.rerun()
    if skip:
        store.decide(mode, session, scanner, day, aid, a["ticker"], "SKIP", skip_reason, clock, portfolio=PF)
        st.rerun()
    st.plotly_chart(chart(bars, a, clock, entry, sl, tgt), width="stretch", theme=None,
                    key=f"ch_{PF}_{mode}_{aid}_{clock:%H%M}")
    st.caption(f"Bars: {src} · chart mein sirf {clock:%H:%M} tak ka data")


# =========================================================================== sidebar
with st.sidebar:
    st.title("🎯 Practice Trading")
    PF_NAMES = store.portfolio_names()
    if "_switch_pf" in st.session_state:                    # set by "create portfolio" before a rerun
        st.session_state["portfolio_pick"] = st.session_state.pop("_switch_pf")
    if st.session_state.get("portfolio_pick") not in PF_NAMES:
        saved = store.get("portfolio", MAIN)
        st.session_state["portfolio_pick"] = saved if saved in PF_NAMES else MAIN
    PF = st.selectbox("📁 Portfolio", PF_NAMES, key="portfolio_pick",
                      help="Har portfolio ka apna capital, settings, strategy rules aur trades. "
                           "Naya portfolio: 🗂 Portfolios tab.")
    if store.get("portfolio", MAIN) != PF:
        store.put("portfolio", PF)
    settings = store.load_settings(PF)
    rules = store.load_rules(PF)
    PF_INFO = store.portfolio_info(PF)
    if PF_INFO.get("strategy"):
        st.caption(f"**Strategy:** {PF_INFO['strategy']}")
    st.caption(f"**Rules:** {rules.describe()}")
    st.divider()
    scanner = st.radio("Kis scanner ke alerts?", list(F.SCANNER_DBS), key="scanner",
                       index=list(F.SCANNER_DBS).index(store.get("scanner", "Scanner Kite")))
    store.put("scanner", scanner)
    DB = F.db_path(scanner)
    prices.kite()
    st.caption(prices.kite_message)
    st.divider()
    st.markdown(f"**Capital** {fmt_rs(settings.capital)}  \n**Risk/trade** {settings.risk_per_trade_pct:g}% "
                f"= {fmt_rs(settings.risk_amount())}  \n**Max open** {settings.max_open_trades} · "
                f"**R:R** {settings.reward_risk:g}  \n**Daily loss limit** {settings.daily_loss_limit_pct:g}%")
    st.caption("Sirf paper trading. Koi order nahi jaata. Scanner ka data sirf padha jaata hai.")

tab_live, tab_replay, tab_report, tab_journal, tab_pf, tab_set = st.tabs(
    ["🔴 Live (aaj)", "⏪ Replay", "📊 Alert report card", "📒 Journal & stats", "🗂 Portfolios (compare)",
     "⚙️ Settings"])

# =========================================================================== LIVE
with tab_live:
    today = now_ist().date().isoformat()
    live_session = f"live-{today}"
    auto = st.toggle("Har 60 second mein refresh", value=True, key="auto_live")

    def live_desk():
        clock = now_ist()
        st.caption(f"Portfolio **{PF}** · abhi {clock:%H:%M:%S} · alerts: {scanner} · paper trades market prices se track hote hain "
                   f"(stop/target minute-high/low se check)")
        positions_panel("live", live_session, clock)
        st.divider()
        alerts = F.load_alerts(DB, today)
        if alerts.empty:
            o, c = session_bounds(now_ist().date())
            msg = ("Market abhi khula nahi." if clock < o else "Market band ho chuka." if clock > c
                   else "Aaj abhi tak koi alert nahi.")
            st.info(f"{msg} Scanner chalu hai? (scanner_kite.ps1). Purane din ki practice ke liye **Replay** tab.")
            return
        vis = alerts_table(alerts, live_session, clock)
        focus_panel("live", live_session, scanner, today, clock, vis, DB)

    st.fragment(run_every=60 if auto else None)(live_desk)()

# =========================================================================== REPLAY
with tab_replay:
    days = F.available_days(DB)
    if not days:
        st.info("Is scanner ki database mein abhi koi alert nahi.")
    else:
        RKEY = "replay_state" if PF == MAIN else f"replay_state::{PF}"     # Main keeps the old saved replay
        rs = store.get(RKEY) or {}
        c1, c2, c3 = st.columns([2, 2, 3])
        rday = c1.selectbox("Kaunsa din replay karna hai?", days,
                            index=days.index(rs["day"]) if rs.get("day") in days else 0)
        sessions = store.trades(mode="replay", day=rday, portfolio=PF)["session"].dropna().unique().tolist()
        if c2.button("▶️ Naya replay shuru (09:15 se)", width="stretch") or rs.get("day") != rday:
            rs = {"day": rday, "session": store.new_session_id("replay", rday), "clock": f"{rday}T09:15:00+05:30",
                  "scanner": scanner}
            store.put(RKEY, rs)
            st.rerun()
        c3.caption(f"Portfolio **{PF}** · session `{rs['session']}` · har replay alag gina jaata hai. "
                   f"Iss din ke pichle sessions: {len(set(sessions) - {rs['session']})}")
        clock = pd.Timestamp(rs["clock"]).tz_convert(F.IST)
        alerts = F.load_alerts(DB, rday)
        _, close_ts = session_bounds(clock.date())

        def move(minutes=None, to=None):
            new = to if to is not None else clock + pd.Timedelta(minutes=minutes)
            rs["clock"] = min(new, close_ts).isoformat()
            store.put(RKEY, rs)

        st.markdown(f"### 🕒 {clock:%d %b %Y  %H:%M}")
        b = st.columns(6)
        if b[0].button("+1 min"):
            move(1); st.rerun()
        if b[1].button("+5 min"):
            move(5); st.rerun()
        if b[2].button("+15 min"):
            move(15); st.rerun()
        if b[3].button("+1 ghanta"):
            move(60); st.rerun()
        nxt = alerts[alerts["first_ts"] > clock]["first_ts"]
        if b[4].button("⏭ Agla alert", disabled=nxt.empty, type="primary"):
            move(to=nxt.iloc[0] + pd.Timedelta(minutes=1)); st.rerun()
        if b[5].button("🏁 Din khatam"):
            move(to=close_ts); st.rerun()
        st.caption(f"{len(alerts[alerts['first_ts'] <= clock])}/{len(alerts)} alerts aa chuke · "
                   "chart aur score sirf clock tak ka (future nahi dikhta). Quality grade/catalyst scanner ka "
                   "aakhri snapshot hai.")
        positions_panel("replay", rs["session"], clock)
        st.divider()
        vis = alerts_table(alerts, rs["session"], clock)
        focus_panel("replay", rs["session"], scanner, rday, clock, vis, DB)
        if clock >= close_ts:
            done = store.trades(mode="replay", session=rs["session"], status="closed", portfolio=PF)
            if not done.empty:
                s = E.summarize(done)
                st.success(f"Din khatam! {s['trades']} trades · win {s['win_rate_pct']}% · "
                           f"{s['total_R']:+.2f}R · net {fmt_rs(s['net_pnl'])}. Ab **Alert report card** tab mein "
                           f"dekho baaki alerts ka kya hua.")

# =========================================================================== REPORT CARD
with tab_report:
    st.markdown("Har alert ko **ek hi standard plan** se test karo: alert wale minute pe entry, VWAP-based stop "
                f"({settings.min_stop_pct:g}-{settings.max_stop_pct:g}%), target {settings.reward_risk:g}R, "
                f"+{settings.breakeven_at_r:g}R pe breakeven, {settings.squareoff} square-off. "
                "Isse pata chalta hai **kaunse type ke alerts kaam ke hain**.  \n"
                f"Settings portfolio **{PF}** ki hain.")
    days = F.available_days(DB)
    pick_days = st.multiselect("Din", days, default=days[:1])
    only_rules = st.checkbox(f"Sirf woh alerts jo **{PF}** ki strategy rules mein aate ({rules.describe()})",
                             value=False, help="Strategy ka mechanical backtest: rules wale alerts, standard plan se.")
    if st.button("📊 Report card banao", type="primary", disabled=not pick_days):
        rows = []
        prog = st.progress(0.0, "shuru...")
        all_alerts = pd.concat([F.load_alerts(DB, d) for d in pick_days], ignore_index=True)
        if only_rules and not all_alerts.empty:
            all_alerts = all_alerts[[not E.rule_problems(rules, a, a["first_ts"])
                                     for a in all_alerts.to_dict("records")]].reset_index(drop=True)
            if all_alerts.empty:
                st.warning("In dino mein is strategy ke rules wala koi alert nahi.")
        for d in pick_days:
            prices.prefetch(all_alerts[all_alerts["first_ts"].dt.date.astype(str) == d]["ticker"].tolist(),
                            date.fromisoformat(d))
        for i, a in enumerate(all_alerts.to_dict("records")):
            prog.progress((i + 1) / len(all_alerts), f"{a['ticker']} ({i + 1}/{len(all_alerts)})")
            o = S.alert_outcome(store, prices, scanner, a, settings)
            rows.append({**{k: a[k] for k in ("alert_id", "first_ts", "ticker", "dir", "first_score", "first_move_pct",
                                               "grade", "catalyst_status", "catalyst", "vol_mult") if k in a},
                         **(o or {}), "verdict": S.verdict(o)})
        prog.empty()
        st.session_state[f"report_{PF}"] = pd.DataFrame(rows)
    rep = st.session_state.get(f"report_{PF}")
    if rep is not None and not rep.empty:
        ok = rep[rep["verdict"].isin(["KAAM KA", "neutral", "BEKAAR"])].copy()
        ok["time_bucket"] = ok["first_ts"].map(E.time_bucket)
        ok["score_bucket"] = ok["first_score"].map(E.score_bucket)
        ok["volume_bucket"] = ok["vol_mult"].map(lambda v: "-" if v is None or pd.isna(v) else
                                                 "10x+" if v >= 10 else "5-10x" if v >= 5 else "<5x") \
            if "vol_mult" in ok else "-"
        s = E.summarize(ok, "r", None)
        if s["trades"]:
            m = st.columns(5)
            m[0].metric("Alerts tested", s["trades"])
            m[1].metric("Kaam ke (≥ +1R)", f"{(ok['r'] >= 1).mean() * 100:.0f}%")
            m[2].metric("Win rate", f"{s['win_rate_pct']}%")
            m[3].metric("Avg R / alert", f"{s['expectancy_R']:+.2f}")
            m[4].metric("Total R", f"{s['total_R']:+.1f}")
            st.markdown("#### Kaunse alerts kaam ke? (expectancy R ke hisaab se sorted)")
            g1, g2 = st.columns(2)
            for col, (by, title) in zip([g1, g2, g1, g2, g1, g2], [("volume_bucket", "Volume at alert"),
                                                                ("catalyst_status", "Catalyst"),
                                                                ("time_bucket", "Time of day"),
                                                                ("score_bucket", "Jump score"),
                                                                ("dir", "Direction"),
                                                                ("grade", "Quality grade (purana)")]):
                with col:
                    st.caption(f"**{title}**")
                    st.dataframe(E.group_table(ok, by, "r", None), hide_index=True, width="stretch")
            dec = store.decisions(portfolio=PF)
            if not dec.empty:
                last = dec.sort_values("id").drop_duplicates("alert_id", keep="last")
                j = ok.merge(last[["alert_id", "decision", "reason"]], on="alert_id", how="inner")
                if not j.empty:
                    st.markdown("#### Tumhare decisions vs asli result")
                    j["mera"] = j["decision"].str.startswith("TAKE").map({True: "Liya", False: "Skip kiya"})
                    st.dataframe(pd.crosstab(j["mera"], j["verdict"]), width="stretch")
                    missed = j[(j["mera"] == "Skip kiya") & (j["verdict"] == "KAAM KA")]
                    if not missed.empty:
                        st.caption("Skip kiye par kaam ke nikle: " + ", ".join(
                            f"{r.ticker} ({r.reason})" for r in missed.itertuples()))
        st.markdown("#### Har alert")
        show = rep.assign(time=rep["first_ts"].dt.strftime("%m-%d %H:%M"))
        cols = [c for c in ["time", "ticker", "dir", "first_score", "grade", "catalyst", "entry", "stop_pct", "result",
                            "r", "mfe_pct", "mae_pct", "eod_move_pct", "verdict", "bars"] if c in show]
        st.dataframe(show[cols], hide_index=True, width="stretch",
                     column_config={"r": st.column_config.NumberColumn("R", format="%+.2f"),
                                    "mfe_pct": st.column_config.NumberColumn("Best % (MFE)", format="%+.2f"),
                                    "mae_pct": st.column_config.NumberColumn("Worst % (MAE)", format="%+.2f"),
                                    "eod_move_pct": st.column_config.NumberColumn("Close tak %", format="%+.2f")})
        st.download_button("CSV download", rep.to_csv(index=False).encode(), "alert_report_card.csv", "text/csv")

# =========================================================================== JOURNAL
with tab_journal:
    c1, c2 = st.columns([1, 2])
    jm = c1.radio("Kaunse trades", ["Sab", "Live", "Replay"], horizontal=True)
    jp = c2.radio("Portfolio", [f"Sirf {PF}", "Saare portfolios"], horizontal=True)
    tr = store.trades(mode=None if jm == "Sab" else jm.lower(), status="closed",
                      portfolio=PF if jp.startswith("Sirf") else None)
    if tr.empty:
        st.info("Abhi koi closed paper trade nahi. Live ya Replay tab mein trade lo.")
    else:
        tr["time_bucket"] = tr["entry_ts"].map(E.time_bucket)
        tr["side"] = tr["direction"].map({1: "LONG", -1: "SHORT"})
        s = E.summarize(tr)
        m = st.columns(6)
        m[0].metric("Trades", s["trades"])
        m[1].metric("Win rate", f"{s['win_rate_pct']}%")
        m[2].metric("Avg win / loss (R)", f"{s['avg_win_R']:+.1f} / {s['avg_loss_R']:+.1f}")
        m[3].metric("Expectancy", f"{s['expectancy_R']:+.2f}R")
        m[4].metric("Net P&L", fmt_rs(s["net_pnl"]))
        pf = s["profit_factor"]
        m[5].metric("Profit factor", "∞" if pf == float("inf") else f"{pf:.2f}")
        eq = tr.sort_values("exit_ts").assign(cum=lambda x: x["net_pnl"].cumsum())
        fig = go.Figure(go.Scatter(x=list(range(1, len(eq) + 1)), y=eq["cum"], mode="lines+markers",
                                   line=dict(color="#1d4ed8", width=2), marker=dict(color="#1d4ed8", size=7),
                                   text=eq["ticker"], hovertemplate="#%{x} %{text}<br>Rs.%{y:,.0f}<extra></extra>"))
        fig.update_layout(template="plotly_white", paper_bgcolor="#ffffff", plot_bgcolor="#ffffff",
                          font=dict(color="#111827", size=13))
        fig.update_layout(height=260, margin=dict(l=10, r=10, t=30, b=10), title="Equity curve (net, trade by trade)",
                          xaxis_title="trade #", yaxis_title="Rs.")
        st.plotly_chart(fig, width="stretch", theme=None)
        g1, g2 = st.columns(2)
        for col, (by, title) in zip([g1, g2, g1, g2, g1, g2], [("grade", "Quality grade"), ("catalyst_status", "Catalyst"),
                                                               ("setup", "Mera setup"), ("time_bucket", "Time of day"),
                                                               ("exit_reason", "Exit kaise hua"), ("side", "Long / short")]):
            with col:
                st.caption(f"**{title}**")
                st.dataframe(E.group_table(tr, by), hide_index=True, width="stretch")
        st.markdown("#### Saare trades")
        show = tr.assign(date=tr["entry_ts"].dt.strftime("%d-%m"), entry=tr["entry_ts"].dt.strftime("%H:%M"),
                         exit=tr["exit_ts"].dt.strftime("%H:%M"))
        st.dataframe(show[["id", "portfolio", "mode", "date", "ticker", "side", "entry", "entry_price", "exit", "exit_price",
                           "exit_reason", "qty", "net_pnl", "r_mult", "mfe_pct", "grade", "setup", "reason", "lesson"]],
                     hide_index=True, width="stretch")
        with st.expander("✍️ Kisi trade pe seekh (lesson) likho / galat trade delete karo"):
            tid = st.selectbox("Trade", tr["id"].tolist()[::-1],
                               format_func=lambda i: f"#{i} {tr.set_index('id').loc[i, 'ticker']} "
                                                     f"{tr.set_index('id').loc[i, 'r_mult']:+.2f}R")
            cur = tr.set_index("id").loc[tid, "lesson"]
            txt = st.text_area("Kya seekha?", value=cur if isinstance(cur, str) else "")
            a1, a2 = st.columns(2)
            if a1.button("Save lesson"):
                store.update_trade(int(tid), lesson=txt)
                st.rerun()
            if a2.button("🗑 Ye trade delete karo"):
                store.delete_trade(int(tid))
                st.rerun()
        st.download_button("Journal CSV", tr.to_csv(index=False).encode(), "practice_journal.csv", "text/csv")

# =========================================================================== PORTFOLIOS
with tab_pf:
    st.markdown("Har portfolio = alag capital + alag strategy. **Return %** aur **drawdown %** se compare karo, "
                "kyunki capital alag-alag hai (Rs. mein P&L bade capital pe hamesha bada dikhega).")
    pm = st.radio("Kaunse trades gino", ["Sab", "Live", "Replay"], horizontal=True, key="pf_mode")
    try:
        S.refresh_all_live(store, prices)
    except Exception as exc:                                   # never block the comparison
        st.caption(f"Live trades refresh nahi hue: {exc}")
    allp = store.portfolios(include_archived=True)
    rows, curves = [], []
    for p in allp.to_dict("records"):
        ps = store.load_settings(p["name"])
        tr_p = store.trades(mode=None if pm == "Sab" else pm.lower(), portfolio=p["name"])
        closed = tr_p[tr_p["status"] == "closed"] if not tr_p.empty else tr_p
        s_p = E.portfolio_stats(closed, ps.capital)
        rows.append({"portfolio": p["name"] + (" (hidden)" if p["archived"] else ""),
                     "strategy rules": store.load_rules(p["name"]).describe(),
                     "capital": ps.capital, "risk/trade %": ps.risk_per_trade_pct, "R:R": ps.reward_risk,
                     "trades": s_p["trades"], "open": int((tr_p["status"] == "open").sum()) if not tr_p.empty else 0,
                     "win %": s_p.get("win_rate_pct"), "expectancy R": s_p.get("expectancy_R"),
                     "total R": s_p.get("total_R"), "net P&L": s_p["net_pnl"], "return %": s_p["return_pct"],
                     "max drawdown %": s_p["dd_pct"], "profit factor": s_p.get("profit_factor")})
        if s_p["trades"]:
            c = closed.sort_values("exit_ts")
            curves.append((p["name"], (c["net_pnl"].astype(float).cumsum() / ps.capital * 100).tolist()))
    cmp_df = pd.DataFrame(rows)
    if not cmp_df.empty:
        cmp_df["profit factor"] = cmp_df["profit factor"].map(
            lambda x: "-" if x is None or pd.isna(x) else ("∞" if x == float("inf") else f"{x:.2f}"))
        st.dataframe(cmp_df.sort_values("return %", ascending=False), hide_index=True, width="stretch",
                     column_config={"capital": st.column_config.NumberColumn(format="%.0f"),
                                    "net P&L": st.column_config.NumberColumn(format="%.0f"),
                                    "return %": st.column_config.NumberColumn(format="%+.2f"),
                                    "max drawdown %": st.column_config.NumberColumn(format="%.2f"),
                                    "expectancy R": st.column_config.NumberColumn(format="%+.2f")})
        st.caption("Kam trades (< 30) pe numbers bharose layak nahi. Expectancy R strategy ki quality batata hai, "
                   "return % aur drawdown % capital/risk size ka asar.")
    if curves:
        fig = go.Figure()
        for name, ys in curves:
            fig.add_trace(go.Scatter(x=list(range(1, len(ys) + 1)), y=ys, mode="lines+markers", name=name))
        fig.update_layout(template="plotly_white", paper_bgcolor="#ffffff", plot_bgcolor="#ffffff",
                          font=dict(color="#111827", size=13), height=300, margin=dict(l=10, r=10, t=35, b=10),
                          title="Equity curves (return % of capital, trade by trade)", xaxis_title="trade #",
                          yaxis_title="return %", legend=dict(orientation="h", y=-0.25))
        st.plotly_chart(fig, width="stretch", theme=None)

    st.markdown("#### ➕ Naya portfolio")
    with st.form("new_pf", clear_on_submit=True):
        n1, n2, n3 = st.columns([2, 1, 2])
        new_name = n1.text_input("Naam", placeholder="jaise: Catalyst only 5L")
        new_cap = n2.number_input("Capital (Rs.)", value=100000.0, step=25000.0, min_value=1000.0)
        base = n3.selectbox("Baaki settings kahan se copy karein", allp["name"].tolist(),
                            help="Risk %, R:R, stop limits, square-off... yahan se aayenge. Baad mein Settings tab "
                                 "mein badal sakte ho.")
        new_strat = st.text_input("Strategy (apne shabdon mein)",
                                  placeholder="jaise: sirf HIGH/MED catalyst, 09:30 ke baad, R:R 2")
        q1, q2, q3, q4 = st.columns(4)
        dkeys, ckeys = list(E.DIRECTION_RULES), list(E.CATALYST_RULES)
        nr_dir = q1.selectbox("Direction", dkeys, format_func=E.DIRECTION_RULES.get)
        nr_cat = q2.selectbox("Catalyst", ckeys, format_func=E.CATALYST_RULES.get)
        nr_st = q3.text_input("Trade start", value="09:15")
        nr_en = q4.text_input("Trade end", value="15:20")
        nr_vm = st.number_input("Min volume at alert (x normal, 0 = off)", value=0.0, step=1.0, min_value=0.0,
                                help="Back-test (29-Oct): 10x+ volume wale alerts hi tike. Test ke liye 10 daalo.")
        if st.form_submit_button("Portfolio banao", type="primary"):
            try:
                if datetime.strptime(nr_en, "%H:%M") <= datetime.strptime(nr_st, "%H:%M"):
                    raise ValueError("End time start se baad hona chahiye")
                name = store.create_portfolio(new_name, new_strat, replace(store.load_settings(base), capital=new_cap),
                                              E.PortfolioRules(direction=nr_dir, catalyst=nr_cat, start=nr_st, end=nr_en,
                                                               min_volume_multiple=float(nr_vm)))
                st.session_state["_switch_pf"] = name
                st.success(f"'{name}' ban gaya aur select ho gaya.")
                st.rerun()
            except ValueError as exc:
                st.error(str(exc))

    with st.expander("👁 Portfolio hide / wapas dikhao"):
        st.caption("Hide karne se kuch delete nahi hota: trades comparison mein rehte hain, bas sidebar se hat jaata hai.")
        others = [n for n in allp["name"].tolist() if n != MAIN]
        if not others:
            st.caption("Abhi sirf Main portfolio hai.")
        else:
            h1, h2 = st.columns([3, 1])
            hp = h1.selectbox("Portfolio", others, format_func=lambda n: n + (
                " (hidden)" if int(allp.set_index("name").loc[n, "archived"]) else ""))
            hidden = bool(int(allp.set_index("name").loc[hp, "archived"]))
            if h2.button("Wapas dikhao" if hidden else "Hide karo", width="stretch"):
                store.update_portfolio(hp, archived=not hidden)
                st.rerun()

# =========================================================================== SETTINGS
with tab_set:
    st.markdown(f"### Settings: portfolio **{PF}**\n"
                "Practice book ke rules. Intraday trading ke liye hain - asli investments wale risk engine se alag. "
                "Dusre portfolio ki settings ke liye sidebar mein portfolio badlo.")
    rp = Path(os.environ.get("RISK_ENGINE_DATA") or Path.home() / "RiskEngineData") / "practice" / "risk_policy.json"
    if rp.exists() and st.button("Risk engine ki practice policy se capital / risk % / daily limit lo"):
        try:
            pol = json.loads(rp.read_text(encoding="utf-8"))
            settings = replace(settings, capital=float(pol.get("total_capital", settings.capital)),
                               risk_per_trade_pct=float(pol.get("max_risk_per_trade_pct", settings.risk_per_trade_pct)),
                               daily_loss_limit_pct=float(pol.get("daily_loss_limit_pct", settings.daily_loss_limit_pct)),
                               reward_risk=float(pol.get("min_risk_reward_ratio", settings.reward_risk)))
            store.save_settings(settings, PF)
            st.success(f"Le liya: {rp}")
            st.rerun()
        except Exception as exc:
            st.error(f"Nahi padh paaya: {exc}")
    with st.form("settings"):
        c1, c2, c3 = st.columns(3)
        cap = c1.number_input("Practice capital (Rs.)", value=float(settings.capital), step=10000.0, min_value=1000.0)
        risk = c2.number_input("Risk per trade (% of capital)", value=float(settings.risk_per_trade_pct), step=0.1,
                               min_value=0.05, max_value=5.0)
        maxpos = c3.number_input("Max position (% of capital)", value=float(settings.max_position_pct), step=5.0,
                                 min_value=1.0, max_value=500.0)
        c4, c5, c6 = st.columns(3)
        dll = c4.number_input("Daily loss limit (% of capital, 0 = off)", value=float(settings.daily_loss_limit_pct),
                              step=0.5, min_value=0.0)
        mot = c5.number_input("Max open trades", value=int(settings.max_open_trades), step=1, min_value=1)
        rr = c6.number_input("Default target (R:R)", value=float(settings.reward_risk), step=0.5, min_value=0.5)
        c7, c8, c9 = st.columns(3)
        mn = c7.number_input("Min stop %", value=float(settings.min_stop_pct), step=0.1, min_value=0.1)
        mx = c8.number_input("Max stop %", value=float(settings.max_stop_pct), step=0.1, min_value=0.2)
        be = c9.number_input("Breakeven at +R (0 = off)", value=float(settings.breakeven_at_r), step=0.5, min_value=0.0)
        c10, c11 = st.columns(3)[:2]
        sq = c10.text_input("Square-off time (HH:MM)", value=settings.squareoff)
        ch = c11.checkbox("Charges (brokerage, STT, GST...) minus karo", value=settings.include_charges)
        if st.form_submit_button("Save", type="primary"):
            try:
                datetime.strptime(sq, "%H:%M")
                if mx < mn:
                    raise ValueError("Max stop % min se kam nahi ho sakta")
                store.save_settings(E.PracticeSettings(cap, risk, maxpos, dll, int(mot), rr, mn, mx, be, sq, ch), PF)
                st.success("Saved")
                st.rerun()
            except ValueError as exc:
                st.error(str(exc))
    st.markdown(f"#### Strategy rules: **{PF}**  \nKaunse alerts is portfolio mein trade ho sakte hain. Rules ke bahar "
                "wala trade 'Trade lo' pe ruk jaata hai.")
    with st.form("rules"):
        r1, r2, r3 = st.columns(3)
        dkeys, ckeys = list(E.DIRECTION_RULES), list(E.CATALYST_RULES)
        r_dir = r1.selectbox("Direction", dkeys, index=dkeys.index(rules.direction) if rules.direction in dkeys else 0,
                             format_func=E.DIRECTION_RULES.get)
        r_cat = r2.selectbox("Catalyst", ckeys, index=ckeys.index(rules.catalyst) if rules.catalyst in ckeys else 0,
                             format_func=E.CATALYST_RULES.get)
        r_ms = r3.number_input("Min jump score (0 = off)", value=float(rules.min_score), step=5.0, min_value=0.0)
        r_vm = st.number_input("Min volume at alert (x normal, 0 = off) - back-test: 10x+ wala group hi tika",
                               value=float(rules.min_volume_multiple), step=1.0, min_value=0.0)
        r4, r5, r6, r7 = st.columns(4)
        r_st = r4.text_input("Trade start (HH:MM)", value=rules.start)
        r_en = r5.text_input("Trade end (HH:MM)", value=rules.end)
        r_mx = r6.number_input("Max trades / din (0 = off)", value=int(rules.max_trades_per_day), step=1, min_value=0)
        r_fd = r7.checkbox("Fade (ulta trade) allowed", value=rules.allow_fade)
        strat = st.text_area("Strategy (apne shabdon mein)", value=PF_INFO.get("strategy") or "")
        if st.form_submit_button("Save rules", type="primary"):
            try:
                if datetime.strptime(r_en, "%H:%M") <= datetime.strptime(r_st, "%H:%M"):
                    raise ValueError("End time start se baad hona chahiye")
                store.save_rules(E.PortfolioRules(r_dir, r_cat, r_st, r_en, float(r_ms), bool(r_fd), int(r_mx),
                                                  float(r_vm)), PF)
                store.update_portfolio(PF, strategy=strat)
                st.success("Rules saved")
                st.rerun()
            except ValueError as exc:
                st.error(str(exc))
    st.caption(f"Data: {store.path}  ·  bar cache: {prices.cache_dir}")
    st.json(asdict(settings), expanded=False)
