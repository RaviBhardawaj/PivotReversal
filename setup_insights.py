"""
Setup insights: strike highlights, index liquidity sweeps and the daily report.

Pure Python (standard library only) so it can be tested without the feed. The glass dashboard
feeds it a price sample every second (see InsightsRunner in glass_dashboard.py); nothing here
places orders or changes the strategy.

Highlights (ATM and near-ITM strikes only, NITM = 1 or 2 strikes in the money):
  RISING     LTP up RISE_PCT % or more over the last 5 minutes, and the last three completed
             1-minute candles each made a higher low.
  REJECT_P   The last completed 5-minute candle traded within P_BAND of the option's P (or
             through it) and closed at least P_BAND back below P, with an upper wick over
             WICK_MIN of the candle.
  HOLD_P     The mirror: dipped to P from above and closed at least P_BAND back above it.
  A P highlight stays for P_KEEP_MIN minutes, and is cleared early when price crosses back
  through P.

Index liquidity sweeps (NIFTY etc.): the levels are the prior-day high/low and intraday 5-minute
swing highs/lows. A sweep is a trade through a level that closes back inside within
SWEEP_RECLAIM_BARS 5-minute candles; two closes beyond it without a reclaim is a break.
"""

import json
import os
from collections import deque
from datetime import datetime

RISE_PCT = 3.0
RISE_LOOKBACK_S = 300
P_BAND = 0.01
WICK_MIN = 0.5
P_KEEP_MIN = 15
NITM_STRIKES = 2
SWEEP_RECLAIM_BARS = 2
SWING_SPAN = 2            # a 5m swing high/low needs this many candles on each side

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
REPORT_DIR = os.path.join(BASE_DIR, "reports")


def _r(x, d=2):
    return round(float(x), d) if x else 0.0


def moneyness(strike, opt_type, spot, step, nitm=NITM_STRIKES):
    """ATM, NITM (1..nitm strikes in the money), ITM or OTM."""
    if not spot or not step:
        return ""
    atm = int(round(spot / step) * step)
    if int(strike) == atm:
        return "ATM"
    n = (atm - int(strike)) / step if opt_type == "CE" else (int(strike) - atm) / step
    if n > 0:
        return "NITM" if n <= nitm else "ITM"
    return "OTM"


class Candles:
    """1-minute and 5-minute OHLC candles built from price samples, plus a short tick history."""

    def __init__(self):
        self.ticks = deque(maxlen=900)       # (ts, price)
        self.m1 = deque(maxlen=40)           # completed 1m candles
        self.m5 = deque(maxlen=90)           # completed 5m candles (a whole session)
        self.c1 = None
        self.c5 = None

    @staticmethod
    def _bucket(ts, mins):
        return int(ts // (mins * 60))

    def add(self, ts, price):
        """Add a sample. Returns (new_1m_closed, new_5m_closed)."""
        if not price or price <= 0:
            return False, False
        self.ticks.append((ts, price))
        out = []
        for attr, done, mins in (("c1", self.m1, 1), ("c5", self.m5, 5)):
            b = self._bucket(ts, mins)
            c = getattr(self, attr)
            closed = False
            if c is None or c["b"] != b:
                if c is not None:
                    done.append(c)
                    closed = True
                c = {"b": b, "t": ts - ts % (mins * 60), "o": price, "h": price, "l": price, "c": price}
                setattr(self, attr, c)
            else:
                c["h"] = max(c["h"], price)
                c["l"] = min(c["l"], price)
                c["c"] = price
            out.append(closed)
        return out[0], out[1]

    def price_ago(self, ts, secs):
        """Price at (or just before) ts - secs; None when the history is shorter than that."""
        want = ts - secs
        if not self.ticks or self.ticks[0][0] > want + 5:
            return None
        best = None
        for t, p in self.ticks:
            if t <= want:
                best = p
            else:
                break
        return best if best is not None else self.ticks[0][1]


def rising(c: Candles, ts, ltp):
    """(is_rising, pct_5m, why)."""
    ago = c.price_ago(ts, RISE_LOOKBACK_S)
    pct = (ltp - ago) / ago * 100 if ago else 0.0
    m = list(c.m1)[-3:]
    higher_lows = len(m) == 3 and m[0]["l"] < m[1]["l"] < m[2]["l"]
    ok = ago is not None and pct >= RISE_PCT and higher_lows and ltp >= m[-1]["l"]
    why = f"+{pct:.1f}% in 5m, 3 higher 1m lows" if ok else ""
    return ok, round(pct, 2), why


def p_reaction(candle, p):
    """REJECT_P / HOLD_P / None for one completed 5-minute candle against the option's P."""
    if not candle or not p or p <= 0:
        return None, ""
    o, h, l, cl = candle["o"], candle["h"], candle["l"], candle["c"]
    rng = h - l
    if rng <= 0:
        return None, ""
    upper = (h - max(o, cl)) / rng
    lower = (min(o, cl) - l) / rng
    if h >= p * (1 - P_BAND) and cl <= p * (1 - P_BAND) and upper >= WICK_MIN:
        return "REJECT_P", f"hit {h:.2f} vs P {p:.2f}, 5m closed {cl:.2f}, wick {upper * 100:.0f}%"
    if l <= p * (1 + P_BAND) and cl >= p * (1 + P_BAND) and lower >= WICK_MIN:
        return "HOLD_P", f"dipped to {l:.2f} vs P {p:.2f}, 5m closed {cl:.2f} above"
    return None, ""


class HighlightEngine:
    """Highlights for the dashboard rows and P / rising events for the daily report."""

    def __init__(self):
        self.candles = {}          # (strike, type) -> Candles
        self.p_state = {}          # (strike, type) -> {"kind", "why", "until", "p"}
        self.rise_on = set()
        self.rise_logged = {}      # (strike, type) -> last RISING event (one per 15 minutes in the report)
        self.events = []           # report events (P reactions, rising onsets)

    def update(self, ts, spot, step, rows):
        """rows: [{"strike", "type", "ltp", "p"}]. Returns {"STRIKE|TYPE": highlight}."""
        out = {}
        hhmm = datetime.fromtimestamp(ts).strftime("%H:%M")
        for r in rows:
            k = (int(r["strike"]), r["type"])
            ltp, p = float(r.get("ltp") or 0), float(r.get("p") or 0)
            c = self.candles.setdefault(k, Candles())
            _, closed5 = c.add(ts, ltp)
            mon = moneyness(k[0], k[1], spot, step)
            if closed5 and c.m5:
                kind, why = p_reaction(c.m5[-1], p)
                if kind:
                    self.p_state[k] = {"kind": kind, "why": why, "until": ts + P_KEEP_MIN * 60, "p": p}
                    cd = c.m5[-1]
                    self.events.append({"time": datetime.fromtimestamp(cd["t"] + 300).strftime("%H:%M"), "strike": k[0],
                                        "type": k[1], "kind": kind, "moneyness": mon, "p": _r(p), "high": _r(cd["h"]),
                                        "low": _r(cd["l"]), "close_5m": _r(cd["c"])})
            ps = self.p_state.get(k)
            if ps and (ts > ps["until"] or (ps["kind"] == "REJECT_P" and ltp > ps["p"]) or
                       (ps["kind"] == "HOLD_P" and ltp < ps["p"])):
                self.p_state.pop(k, None)
                ps = None
            up, pct, why_up = rising(c, ts, ltp)
            if up and k not in self.rise_on and ts - self.rise_logged.get(k, 0) > P_KEEP_MIN * 60:
                self.rise_logged[k] = ts
                self.events.append({"time": hhmm, "strike": k[0], "type": k[1], "kind": "RISING", "moneyness": mon,
                                    "ltp": _r(ltp), "pct_5m": pct})
            (self.rise_on.add if up else self.rise_on.discard)(k)
            if mon not in ("ATM", "NITM"):
                continue
            flags, why = [], []
            if up:
                flags.append("up")
                why.append(why_up)
            if ps:
                flags.append("rej" if ps["kind"] == "REJECT_P" else "hold")
                why.append(ps["why"])
            if flags:
                out[f"{k[0]}|{k[1]}"] = {"flags": flags, "why": "; ".join(why), "moneyness": mon, "pct_5m": pct}
        del self.events[:-400]
        return out


class IndexSweeps:
    """Liquidity sweeps of prior-day and intraday swing highs/lows on the index."""

    def __init__(self):
        self.c = Candles()
        self.levels = []           # {"name", "side": "low"/"high", "price", "state", ...}
        self.events = []
        self.day = None

    def set_prev_day(self, high, low):
        for name, side, px in (("prev_day_high", "high", high), ("prev_day_low", "low", low)):
            if px and px > 0 and not any(l["name"] == name for l in self.levels):
                self.levels.append({"name": name, "side": side, "price": float(px), "state": "open"})

    def _add_swings(self):
        m = list(self.c.m5)
        n = SWING_SPAN
        if len(m) < 2 * n + 1:
            return
        mid = m[-n - 1]
        left, right = m[-2 * n - 1:-n - 1], m[-n:]
        t = datetime.fromtimestamp(mid["t"]).strftime("%H:%M")
        if all(mid["h"] > x["h"] for x in left + right):
            self.levels.append({"name": f"swing_high_{t}", "side": "high", "price": mid["h"], "state": "open"})
        if all(mid["l"] < x["l"] for x in left + right):
            self.levels.append({"name": f"swing_low_{t}", "side": "low", "price": mid["l"], "state": "open"})

    def update(self, ts, spot):
        """Add an index price. Returns the new sweep / break events (for AI triggers)."""
        d = datetime.fromtimestamp(ts).date()
        if self.day != d:
            if self.day is not None:        # a new session: yesterday's levels and events go
                self.levels = []
            self.day, self.c, self.events = d, Candles(), []
        _, closed5 = self.c.add(ts, spot)
        new = []
        now = datetime.fromtimestamp(ts).strftime("%H:%M")
        for l in self.levels:
            if l["state"] in ("swept", "broken"):
                continue
            beyond = spot < l["price"] if l["side"] == "low" else spot > l["price"]
            if l["state"] == "open" and beyond:
                l.update(state="through", since=now, extreme=spot, closes_beyond=0, bars=0)
            elif l["state"] == "through":
                l["extreme"] = min(l["extreme"], spot) if l["side"] == "low" else max(l["extreme"], spot)
        if closed5 and self.c.m5:
            cd = self.c.m5[-1]
            for l in self.levels:
                if l["state"] == "open":
                    # a wick through the level inside one candle that closed back inside
                    wick = cd["l"] < l["price"] <= cd["c"] if l["side"] == "low" else cd["h"] > l["price"] >= cd["c"]
                    if wick:
                        l.update(state="through", since=datetime.fromtimestamp(cd["t"]).strftime("%H:%M"),
                                 extreme=cd["l"] if l["side"] == "low" else cd["h"], closes_beyond=0, bars=0)
                    else:
                        continue
                if l["state"] != "through":
                    continue
                l["extreme"] = min(l["extreme"], cd["l"]) if l["side"] == "low" else max(l["extreme"], cd["h"])
                back = cd["c"] > l["price"] if l["side"] == "low" else cd["c"] < l["price"]
                l["bars"] += 1
                if back:
                    l["state"] = "swept"
                    ev = {"time": l["since"], "kind": "LL_SWEEP" if l["side"] == "low" else "HH_SWEEP",
                          "level": l["name"], "level_price": _r(l["price"]), "extreme": _r(l["extreme"]),
                          "reclaimed_at": now, "bias": "bullish" if l["side"] == "low" else "bearish"}
                else:
                    l["closes_beyond"] += 1
                    if l["closes_beyond"] < SWEEP_RECLAIM_BARS:
                        continue
                    l["state"] = "broken"
                    ev = {"time": l["since"], "kind": "LL_BREAK" if l["side"] == "low" else "HH_BREAK",
                          "level": l["name"], "level_price": _r(l["price"]), "extreme": _r(l["extreme"]),
                          "reclaimed_at": None, "bias": "bearish" if l["side"] == "low" else "bullish"}
                self.events.append(ev)
                new.append(ev)
            self._add_swings()
            # keep the nearest few open swing levels on each side
            for side in ("low", "high"):
                sw = [l for l in self.levels if l["side"] == side and l["name"].startswith("swing") and l["state"] == "open"]
                for l in sorted(sw, key=lambda x: abs(x["price"] - spot))[4:]:
                    self.levels.remove(l)
        return new

    def open_levels(self):
        return [{"name": l["name"], "side": l["side"], "price": _r(l["price"])} for l in self.levels
                if l["state"] in ("open", "through")]

    def ohlc(self):
        m = list(self.c.m5) + ([self.c.c5] if self.c.c5 else [])
        if not m:
            return {}
        return {"open": _r(m[0]["o"]), "high": _r(max(x["h"] for x in m)), "low": _r(min(x["l"] for x in m)),
                "close": _r(m[-1]["c"])}


def prev_day_hl_from_pivots(daily, prev_close):
    """Prior-day high/low from its Fibonacci pivots and close: H+L = 3P - C, H-L = R3 - P."""
    try:
        p, r3 = float(daily["P"]), float(daily["R3"])
        c = float(prev_close)
    except (KeyError, TypeError, ValueError):
        return 0.0, 0.0
    if p <= 0 or c <= 0 or r3 <= p:
        return 0.0, 0.0
    s, d = 3 * p - c, r3 - p
    return _r((s + d) / 2), _r((s - d) / 2)


# ── daily report ─────────────────────────────────────────

def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _mins(hhmm):
    try:
        h, m = str(hhmm)[:5].split(":")
        return int(h) * 60 + int(m)
    except ValueError:
        return -1


def trade_context(t, sweeps, p_events):
    """What was going on around a trade: index sweeps in the 45 minutes before entry, P reactions."""
    em = _mins(t["time"])
    ctx = []
    want = "bullish" if (t["type"] == "CE") == (t["side"] == "BUY") else "bearish"
    with_sweep = False
    for s in sweeps:
        sm = _mins(s.get("reclaimed_at") or s["time"])
        if 0 <= em - sm <= 45:
            ctx.append(f"index {s['kind']} of {s['level']} at {s['time']}")
            if s.get("bias") == want and s["kind"].endswith("SWEEP"):
                with_sweep = True
    for e in p_events:
        if e["kind"] in ("REJECT_P", "HOLD_P") and 0 <= em - _mins(e["time"]) <= 30 and e.get("moneyness") in ("ATM", "NITM"):
            ctx.append(f"{e['strike']} {e['type']} {'rejected at' if e['kind'] == 'REJECT_P' else 'held'} P at {e['time']}")
    return ctx[:5], with_sweep


def build_report(day, symbol, expiry, trades_rows, alerts_rows, index_ohlc, prev_day, daily_pivots,
                 sweeps, hl_events, open_levels=None):
    """The daily report as a dict (schema pivot_reversal.daily_report/v1).

    trades_rows: forward_test_trades.csv rows (dicts) for the day; alerts_rows: alerts_history.csv rows."""
    trades = []
    for r in trades_rows:
        if str(r.get("Date")) != day:
            continue
        st = str(r.get("Status", "")).upper()
        t = {"time": str(r.get("Entry_Time", ""))[:5], "timeframe": r.get("Timeframe", ""), "strike": int(_f(r.get("Strike"))),
             "type": r.get("Type", ""), "side": r.get("Action", ""), "entry": _r(_f(r.get("Entry_Price"))),
             "sl": _r(_f(r.get("SL"))), "targets": [_r(_f(r.get(f"Target_{i}"))) for i in range(1, 6) if _f(r.get(f"Target_{i}"))],
             "exit": _r(_f(r.get("Exit_Price"))), "exit_time": str(r.get("Exit_Time", ""))[:5],
             "reason": r.get("Exit_Reason", ""), "pts": _r(_f(r.get("PnL_Pts"))), "status": st or "",
             "max_pts": _r(_f(r.get("Max_Pts")))}
        risk = abs(t["entry"] - t["sl"])
        t["r_multiple"] = _r(t["pts"] / risk) if risk and st == "CLOSED" else None
        t["context"], t["with_index_sweep"] = trade_context(t, sweeps, hl_events)
        trades.append(t)
    trades.sort(key=lambda x: x["time"])
    closed = [t for t in trades if t["status"] == "CLOSED"]
    wins = [t for t in closed if t["pts"] > 0]
    losses = [t for t in closed if t["pts"] <= 0]
    p_ev = [e for e in hl_events if e["kind"] in ("REJECT_P", "HOLD_P")]
    rise_ev = [e for e in hl_events if e["kind"] == "RISING"]
    day_alerts = [a for a in alerts_rows if str(a.get("Date")) == day]

    def grp(ts):
        return {"trades": len(ts), "wins": sum(1 for t in ts if t["pts"] > 0), "net_pts": _r(sum(t["pts"] for t in ts))}

    by_side = {f"{tp} {sd}": grp([t for t in closed if t["type"] == tp and t["side"] == sd])
               for tp in ("CE", "PE") for sd in ("BUY", "SELL")}
    by_side = {k: v for k, v in by_side.items() if v["trades"]}
    by_tf = {}
    for t in closed:
        by_tf.setdefault(t["timeframe"] or "-", []).append(t)
    by_tf = {k: grp(v) for k, v in by_tf.items()}
    ws = grp([t for t in closed if t["with_index_sweep"]])
    wo = grp([t for t in closed if not t["with_index_sweep"]])

    obs = []
    if closed:
        obs.append(f"{len(closed)} closed trades: {len(wins)} won, {len(losses)} lost, net {sum(t['pts'] for t in closed):+.1f} pts.")
    if ws["trades"]:
        obs.append(f"Trades taken after an index liquidity sweep in their direction: {ws['wins']} of {ws['trades']} won "
                   f"({ws['net_pts']:+.1f} pts). Without one: {wo['wins']} of {wo['trades']} ({wo['net_pts']:+.1f} pts).")
    elif closed:
        obs.append("No trade today had an index liquidity sweep behind it.")
    for k, v in by_side.items():
        if v["trades"] >= 2 and v["wins"] == 0:
            obs.append(f"{k}: all {v['trades']} trades lost ({v['net_pts']:+.1f} pts).")
    rej = {}
    for e in p_ev:
        if e["kind"] == "REJECT_P" and e.get("moneyness") in ("ATM", "NITM"):
            rej.setdefault(f"{e['strike']} {e['type']}", []).append(e["time"])
    for k, ts in sorted(rej.items(), key=lambda x: -len(x[1]))[:2]:
        if len(ts) >= 2:
            obs.append(f"{k} was rejected at its P {len(ts)} times ({', '.join(ts[:4])}).")
    for l in open_levels or []:
        if l["name"].startswith("prev_day"):
            obs.append(f"Prior-day {'high' if l['side'] == 'high' else 'low'} {l['price']:.2f} was not taken. "
                       f"Liquidity there is still open for the next session.")
    sw = [s for s in sweeps if s["kind"].endswith("SWEEP")]
    for s in sw[:3]:
        obs.append(f"{s['time']}: index {'low' if s['kind'] == 'LL_SWEEP' else 'high'} {s['level_price']:.2f} ({s['level']}) "
                   f"swept to {s['extreme']:.2f} and reclaimed at {s['reclaimed_at']}.")

    return {
        "schema": "pivot_reversal.daily_report/v1",
        "date": day, "symbol": symbol, "expiry": expiry,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "index": {"prev_day": prev_day, **(index_ohlc or {}), "daily_pivots": daily_pivots or {},
                  "liquidity_events": sweeps, "open_levels": open_levels or []},
        "summary": {"entries": len(trades), "closed": len(closed), "open": len(trades) - len(closed),
                    "wins": len(wins), "losses": len(losses), "net_pts": _r(sum(t["pts"] for t in closed)),
                    "alerts": len(day_alerts), "p_rejections": sum(1 for e in p_ev if e["kind"] == "REJECT_P"),
                    "p_holds": sum(1 for e in p_ev if e["kind"] == "HOLD_P"), "rising_onsets": len(rise_ev),
                    "index_sweeps": len(sw)},
        "by_side": by_side, "by_timeframe": by_tf,
        "with_index_sweep": ws, "without_index_sweep": wo,
        "trades": trades,
        "p_events": p_ev[-60:],
        "rising_events": rise_ev[-60:],
        "observations": obs,
    }


def report_markdown(rep, ai_review=None):
    s, ix = rep["summary"], rep["index"]
    L = [f"# Daily report: {rep['symbol']} {rep['date']}", "",
         f"Expiry {rep['expiry']}. Net **{s['net_pts']:+.1f} pts** from {s['closed']} closed trades "
         f"({s['wins']} won, {s['losses']} lost, {s['open']} open). {s['index_sweeps']} index liquidity sweeps, "
         f"{s['p_rejections']} P rejections, {s['p_holds']} P holds, {s['alerts']} alerts.", ""]
    if ix.get("high"):
        pd = ix.get("prev_day") or {}
        L += [f"Index: open {ix.get('open', 0):.2f}, high {ix['high']:.2f}, low {ix.get('low', 0):.2f}, "
              f"close {ix.get('close', 0):.2f}. Prior day high {pd.get('high', 0):.2f}, low {pd.get('low', 0):.2f}.", ""]
    L += ["## Observations", ""] + [f"- {o}" for o in rep["observations"]] + [""]
    if ix.get("liquidity_events"):
        L += ["## Index liquidity events", "", "| Time | Event | Level | Extreme | Reclaimed |", "|---|---|---|---:|---|"]
        L += [f"| {e['time']} | {e['kind']} | {e['level']} {e['level_price']:.2f} | {e['extreme']:.2f} | {e['reclaimed_at'] or '-'} |"
              for e in ix["liquidity_events"]] + [""]
    if rep["trades"]:
        L += ["## Trades", "", "| Time | Contract | TF | Entry | SL | Exit | Reason | Pts | Context |",
              "|---|---|---|---:|---:|---:|---|---:|---|"]
        L += [f"| {t['time']} | {t['strike']} {t['type']} {t['side']} | {t['timeframe']} | {t['entry']:.2f} | {t['sl']:.2f} | "
              f"{t['exit']:.2f} | {t['reason'] or t['status']} | {t['pts']:+.1f} | {'; '.join(t['context']) or '-'} |"
              for t in rep["trades"]] + [""]
    if rep["p_events"]:
        L += ["## P reactions (ATM / NITM)", ""]
        L += [f"- {e['time']} {e['strike']} {e['type']} ({e.get('moneyness', '')}): "
              f"{'rejected at' if e['kind'] == 'REJECT_P' else 'held'} P {e['p']:.2f}, 5m close {e['close_5m']:.2f}"
              for e in rep["p_events"] if e.get("moneyness") in ("ATM", "NITM")][:30] + [""]
    if ai_review:
        L += ["## AI review (Claude)", "", ai_review.get("summary", ""), ""]
        for h, k in (("What worked", "worked"), ("What failed", "failed"), ("Rules to test (not switched on)", "rules_to_test"),
                     ("Next session watch", "next_session_watch")):
            if ai_review.get(k):
                L += [f"**{h}**", ""] + [f"- {x}" for x in ai_review[k]] + [""]
    return "\n".join(L)


def write_report(rep, ai_review=None, folder=None):
    folder = folder or REPORT_DIR
    os.makedirs(folder, exist_ok=True)
    base = os.path.join(folder, f"daily_{rep['date']}")
    data = dict(rep)
    if ai_review:
        data["ai_review"] = ai_review
    for path, text in ((base + ".json", json.dumps(data, indent=2, default=str)), (base + ".md", report_markdown(rep, ai_review))):
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            f.write(text)
        os.replace(tmp, path)
    return base + ".json"


def load_report(day, folder=None):
    folder = folder or REPORT_DIR
    try:
        with open(os.path.join(folder, f"daily_{day}.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def recent_reports(n=5, folder=None, before=None):
    """Summaries of the last n saved reports (for the AI's history)."""
    folder = folder or REPORT_DIR
    try:
        names = sorted(x for x in os.listdir(folder) if x.startswith("daily_") and x.endswith(".json"))
    except OSError:
        return []
    out = []
    for name in reversed(names):
        day = name[6:16]
        if before and day >= before:
            continue
        r = load_report(day, folder)
        if r:
            out.append({"date": day, "summary": r.get("summary"), "with_index_sweep": r.get("with_index_sweep"),
                        "without_index_sweep": r.get("without_index_sweep"), "observations": r.get("observations", [])[:6]})
        if len(out) >= n:
            break
    return out


def save_state(path, day, hl: HighlightEngine, ix: IndexSweeps, extra=None):
    """Keep today's events across a dashboard restart."""
    data = {"day": day, "hl_events": hl.events, "sweeps": ix.events, "levels": ix.levels, **(extra or {})}
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, default=str)
    os.replace(tmp, path)


def load_state(path, day, hl: HighlightEngine, ix: IndexSweeps):
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    if data.get("day") != day:
        return {}
    hl.events = data.get("hl_events", [])
    ix.events = data.get("sweeps", [])
    ix.levels = data.get("levels", [])
    ix.day = datetime.strptime(day, "%Y-%m-%d").date()
    return data


