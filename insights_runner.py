"""
Runs setup_insights and the AI analyst next to the glass dashboard.

A background thread samples the feed once a second during market hours (read-only: it never
touches the strategy or orders), keeps the strike highlights for the dashboard, watches the index
for liquidity sweeps, triggers the AI analyst, and writes the daily report after 15:35.
"""

import csv
import os
import threading
import time
import traceback
from datetime import datetime

import ai_analyst
import setup_insights as si

STRIKES_AROUND_ATM = 4
OPTION_TRIGGER_STATES = {"RECLAIM_S2": "BUY", "RECLAIM_R2": "SELL"}
REPORT_AFTER = (15, 35)


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def read_csv(path):
    try:
        with open(path, newline="") as f:
            return list(csv.DictReader(f))
    except OSError:
        return []


class InsightsRunner:
    def __init__(self, dash, m):
        self.dash, self.m = dash, m
        self.hl = si.HighlightEngine()
        self.ix = si.IndexSweeps()
        self.highlights = {}
        self.lock = threading.Lock()
        self.analyst = ai_analyst.Analyst(notify=lambda t: dash.note(t, "info"))
        self.day = datetime.now().strftime("%Y-%m-%d")
        self.state_path = os.path.join(si.REPORT_DIR, "insights_state.json")
        self.report_done_day = None
        self.opt_states = {}
        self.prev_day = {}
        self.symbol, self.expiry = "", ""
        self._saved_at = 0.0
        os.makedirs(si.REPORT_DIR, exist_ok=True)
        data = si.load_state(self.state_path, self.day, self.hl, self.ix)
        self.report_done_day = data.get("report_done_day")
        self.prev_day = data.get("prev_day") or {}

    def start(self):
        threading.Thread(target=self._loop, name="setup-insights", daemon=True).start()

    # ── sampling ─────────────────────────────────────────
    def _loop(self):
        while True:
            try:
                self.tick()
            except Exception:
                if time.time() - getattr(self, "_err_at", 0) > 60:
                    self._err_at = time.time()
                    traceback.print_exc()
            time.sleep(1.0)

    def _controls(self):
        with self.dash.snap_lock:
            c = dict((self.dash.snap or {}).get("controls") or {})
        return c.get("symbol") or "NIFTY", str(c.get("expiry") or "").strip().upper(), c.get("exchange") or "NFO"

    def tick(self, now=None):
        m, feed = self.m, self.m.feed
        now = now or datetime.now()
        day = now.strftime("%Y-%m-%d")
        if day != self.day:
            self.day, self.hl, self.highlights, self.opt_states = day, si.HighlightEngine(), {}, {}
            self.ix, self.prev_day = si.IndexSweeps(), {}
        if (now.hour, now.minute) >= REPORT_AFTER and self.report_done_day != day and self.hl.events + self.ix.events:
            self.build_report(with_ai=True)
        if not m.is_live_market_open(now) or not getattr(feed, "running", False):
            return
        sym, exp, exch = self._controls()
        self.symbol, self.expiry = sym, exp
        try:
            step = m.get_symbol_step(sym, exch) or 50
        except Exception:
            step = 50
        ts = now.timestamp()
        with feed.lock:
            spot = _f(feed.spot_price.get(sym))
            stok = str(feed.spot_token.get(sym, ""))
            prev_close = _f((feed.live_data.get(stok) or {}).get("close"))
            daily = dict((feed.mtf_pivots or {}).get("Daily") or {})
            rows = []
            if spot > 0:
                atm = round(spot / step) * step
                for tok, meta in feed.token_to_meta.items():
                    if exp and str(meta.get("expiry", "")).strip().upper() not in ("", exp):
                        continue
                    stk = int(_f(meta.get("strike")))
                    if abs(stk - atm) > STRIKES_AROUND_ATM * step:
                        continue
                    ot = meta.get("opt_type", "")
                    sp = (feed.strike_pivots.get(str(tok)) or feed.strike_pivots.get((ot, stk, meta.get("expiry")))
                          or feed.strike_pivots.get((ot, stk)) or {})
                    ltp = _f((feed.live_data.get(str(tok)) or {}).get("ltp"))
                    if ltp > 0:
                        rows.append({"strike": stk, "type": ot, "ltp": ltp, "p": _f(sp.get("P"))})
            states = [(k, st) for k, st in feed.strategy_states.items() if isinstance(k, tuple) and k[-1] in ("BUY", "SELL")]
        if spot <= 0:
            return
        if not self.prev_day:
            h, l = si.prev_day_hl_from_pivots(daily, prev_close)
            if h and l:
                self.prev_day = {"high": h, "low": l, "close": prev_close}
                self.ix.set_prev_day(h, l)
        hl = self.hl.update(ts, spot, step, rows)
        with self.lock:
            self.highlights = hl
        for ev in self.ix.update(ts, spot):
            self.analyst.ask(self.snapshot, f"Index {ev['kind']} of {ev['level']} {ev['level_price']} "
                                            f"(extreme {ev['extreme']}) at {ev['time']}", auto=True)
        for k, st in states:
            s = getattr(st, "state", "")
            prev = self.opt_states.get(k)
            self.opt_states[k] = s
            if s in OPTION_TRIGGER_STATES and prev != s and prev is not None:
                mon = si.moneyness(st.strike, st.opt_type, spot, step)
                if mon in ("ATM", "NITM"):
                    lvl = getattr(st, "trigger_level", "S2")
                    ex = getattr(st, "ll", 0) if s == "RECLAIM_S2" else getattr(st, "hh", 0)
                    self.analyst.ask(self.snapshot, f"{st.strike} {st.opt_type} ({mon}) swept {lvl} "
                                                    f"({'LL' if s == 'RECLAIM_S2' else 'HH'} {ex:.2f}) and reclaimed it", auto=True)
        if ts - self._saved_at > 60:
            self._saved_at = ts
            self.save()

    def save(self):
        try:
            si.save_state(self.state_path, self.day, self.hl, self.ix,
                          {"report_done_day": self.report_done_day, "prev_day": self.prev_day})
        except OSError:
            pass

    # ── for the page and the AI ──────────────────────────
    def get_highlights(self):
        with self.lock:
            return dict(self.highlights)

    def snapshot(self):
        """What the AI reads: index, levels, sweeps, highlighted strikes with their pivots and setup state."""
        m, feed = self.m, self.m.feed
        sym, exp, exch = self._controls()
        try:
            step = m.get_symbol_step(sym, exch) or 50
        except Exception:
            step = 50
        with feed.lock:
            spot = _f(feed.spot_price.get(sym))
            mtf = {k: dict(v) for k, v in (feed.mtf_pivots or {}).items() if isinstance(v, dict)}
            mdir = dict(feed.market_direction.get(sym, {}) or {})
            strikes = []
            atm = round(spot / step) * step if spot else 0
            for tok, meta in feed.token_to_meta.items():
                if exp and str(meta.get("expiry", "")).strip().upper() not in ("", exp):
                    continue
                stk, ot = int(_f(meta.get("strike"))), meta.get("opt_type", "")
                if not atm or abs(stk - atm) > 3 * step:
                    continue
                sp = (feed.strike_pivots.get(str(tok)) or feed.strike_pivots.get((ot, stk, meta.get("expiry")))
                      or feed.strike_pivots.get((ot, stk)) or {})
                d = feed.live_data.get(str(tok)) or {}
                row = {"strike": stk, "type": ot, "moneyness": si.moneyness(stk, ot, spot, step), "ltp": _f(d.get("ltp")),
                       "day_high": _f(d.get("s_high")), "day_low": _f(d.get("s_low")),
                       "levels": {k: _f(sp.get(k)) for k in ("S3", "S2", "S1", "P", "R1", "R2", "R3")}}
                for side in ("BUY", "SELL"):
                    st = feed.strategy_states.get((ot, stk, meta.get("expiry"), side)) or feed.strategy_states.get((ot, stk, side))
                    if st is not None and getattr(st, "state", "WAITING") != "WAITING":
                        row[f"{side.lower()}_setup"] = {"state": st.state, "level": getattr(st, "trigger_level", ""),
                                                        "LL": _f(getattr(st, "ll", 0)), "HH": _f(getattr(st, "hh", 0)),
                                                        "trade": getattr(st, "trade_status", ""),
                                                        "entry": _f(getattr(st, "entry_price", 0)), "sl": _f(getattr(st, "sl", 0))}
                strikes.append(row)
        hl = self.get_highlights()
        for r in strikes:
            h = hl.get(f"{r['strike']}|{r['type']}")
            if h:
                r["highlight"] = h
        strikes.sort(key=lambda r: (r["type"], r["strike"]))
        return {"time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "symbol": sym, "expiry": exp, "spot": spot,
                "market_direction": mdir.get("direction", ""),
                "index": {"prev_day": self.prev_day, "today": self.ix.ohlc(), "pivots": mtf,
                          "liquidity_events_today": self.ix.events[-10:], "open_liquidity_levels": self.ix.open_levels()},
                "strikes": strikes,
                "recent_p_and_rising_events": self.hl.events[-25:],
                "today_trades": self._trades_today()[-10:]}

    def _trades_today(self):
        rows = read_csv(getattr(self.m, "FORWARD_TEST_FILE", "forward_test_trades.csv"))
        keep = ("Entry_Time", "Timeframe", "Type", "Strike", "Action", "Entry_Price", "SL", "Exit_Price", "Exit_Time",
                "Exit_Reason", "PnL_Pts", "Status")
        return [{k: r.get(k) for k in keep} for r in rows if r.get("Date") == self.day]

    def build_report(self, with_ai=False):
        m, feed = self.m, self.m.feed
        sym, exp, _ = self._controls()
        with feed.lock:
            daily = dict((feed.mtf_pivots or {}).get("Daily") or {})
        trades = read_csv(getattr(m, "FORWARD_TEST_FILE", "forward_test_trades.csv"))
        alerts = read_csv(getattr(m, "ALERT_LOG_FILE", "alerts_history.csv"))
        rep = si.build_report(self.day, sym, exp, trades, alerts, self.ix.ohlc(), self.prev_day, daily,
                              list(self.ix.events), list(self.hl.events), self.ix.open_levels())
        path = si.write_report(rep)
        self.report_done_day = self.day
        self.save()
        if with_ai and self.analyst.enabled():
            history = si.recent_reports(5, before=self.day)
            self.analyst.eod_review(rep, history, on_done=lambda rv: si.write_report(rep, rv))
        return path, rep

    def latest_report(self):
        try:
            names = sorted(x for x in os.listdir(si.REPORT_DIR) if x.startswith("daily_") and x.endswith(".json"))
        except OSError:
            names = []
        return si.load_report(names[-1][6:16]) if names else None

    def status(self):
        a = self.analyst.status()
        a["sweeps_today"] = self.ix.events[-10:]
        a["open_levels"] = self.ix.open_levels()
        a["prev_day"] = self.prev_day
        return a
