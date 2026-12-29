#!/usr/bin/env python3
"""
Glass Dashboard bridge: serves the glass web page (glass_web/) and connects it to the
launcher's control logic (ControlPanel in Options-angel_live-ok.py).

glass_server.py runs that ControlPanel without a window (headless_tk.py) and calls start()
here. The page shows the same feed, strategy state, reversal rows and order engine the launcher
would, and its buttons call the same handlers, so nothing here re-implements the strategy.

The server binds to 127.0.0.1 only and uses the standard library only (no new packages).
The Tk launcher is separate and is not touched.
"""

import json
import re
import os
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import deleted_strikes   # dashboard deletes, kept on disk until restored
import insights_runner   # strike highlights, liquidity sweeps, daily report
import trade_report      # day's points and the all-symbol points report (trade files on disk)
import candle_book       # live chart candles from the shared feed's prices (no new broker connection)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(BASE_DIR, "glass_web")
DEFAULT_PORT = 8780
# When this engine started and whether it presses START by itself (GLASS_AUTOSTART): /api/health
# tells start_today.py if the running app is today's and will start its scanners (AJ, 28 Dec)
STARTED_AT = datetime.now()
STARTED_TS = time.time()
STATIC_TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
                ".js": "application/javascript; charset=utf-8", ".svg": "image/svg+xml",
                ".png": "image/png", ".ico": "image/x-icon"}

NEXT_DAY_MODES = [
    ("PLAN", "📋 Next-day plan setups"),
    ("15M", "⭐ 15M intraday (2 CE + 2 PE)"),
    ("1H", "⏳ 1H structure (2 CE + 2 PE)"),
    ("BOTH", "🎯 Both 15M & 1H focus"),
    ("ALL", "All mapped strikes"),
]
NEXT_DAY_COLS = ["Focus Group", "Action / Setup", "Type", "Strike", "Expiry", "LTP",
                 "Planned Entry", "Planned SL", "LL Price", "HH Price", "T1", "T2 (Pivot P)", "T3", "T4", "R:R",
                 "S3", "S2", "S1", "P", "R1", "R2", "R3"]


def _f(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _fmt(v):
    v = _f(v)
    return f"{v:.2f}" if v else "-"


_LAUNCHER = {"at": 0.0, "pids": []}


def _is_launcher(command: str) -> bool:
    """A command line that runs the Tk launcher: a Python interpreter whose script is
    Options-angel_live-ok.py. A pgrep, grep or editor that only names the file is not (AJ, 28 Dec:
    each symbol's engine checking at the same time saw the others' pgrep and showed the banner)."""
    cmd = command.strip()
    if cmd.startswith('"'):                              # Windows: "C:\\...\\python.exe" "...\\Options-angel_live-ok.py"
        exe, _, rest = cmd[1:].partition('"')
    else:
        exe, _, rest = cmd.partition(" ")
    if "python" not in os.path.basename(exe.replace("\\", "/")).lower():
        return False
    name = "Options-angel_live-ok.py"
    i = rest.find(name)
    if i < 0 or (rest[i + len(name):i + len(name) + 1] not in ("", " ", '"')):
        return False
    before = rest[:i]
    if ".py" in before or " -c " in f" {before} " or " -m " in f" {before} ":
        return False                                     # another script or module is what runs
    return True


def launcher_pids():
    """PIDs of a running Tk launcher (Options-angel_live-ok.py), checked at most every 5 seconds."""
    if time.time() - _LAUNCHER["at"] < 5:
        return _LAUNCHER["pids"]
    pids = []
    try:
        if sys.platform == "win32":
            # Windows has no ps: python processes with their command lines, matched below
            ps = ("Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" | "
                  "Where-Object { $_.CommandLine -like '*Options-angel_live-ok.py*' } | "
                  "ForEach-Object { \"$($_.ProcessId) $($_.CommandLine)\" }")
            out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                                 timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        else:
            out = subprocess.run(["ps", "-axww", "-o", "pid=,command="], capture_output=True, text=True, timeout=3).stdout
        me = os.getpid()
        for line in out.splitlines():
            pid, _, cmd = line.strip().partition(" ")
            if pid.isdigit() and int(pid) != me and "Options-angel_live-ok.py" in cmd and \
                    _is_launcher(cmd.strip() if sys.platform != "win32" else cmd.strip().replace("\\", "/")):
                pids.append(int(pid))
    except Exception:
        pass
    _LAUNCHER.update(at=time.time(), pids=pids)
    return pids


LAUNCHER_MSG = ("The Python launcher (Options-angel_live-ok.py) is running. Close it first: running both "
                "would stream the same feed twice and write the same sheet and orders twice.")


class GlassDashboard:
    """Bridges the HTTP server and the launcher's ControlPanel (`app`) and module (`m`)."""

    def __init__(self, app, m):
        self.app = app
        self.m = m
        self.snap = {"ready": False}
        self.snap_lock = threading.Lock()
        self.notes = []            # messages for the web page (gap check, saves, errors)
        self.notes_lock = threading.Lock()

    # ── Tk thread helpers ───────────────────────────────────
    def on_tk(self, fn, timeout=8.0):
        """Run fn on the Tk main thread and return its result (Tk is not thread-safe)."""
        ev, box = threading.Event(), {}

        def run():
            try:
                box["r"] = fn()
            except Exception as e:      # handed back to the HTTP thread
                box["e"] = e
            finally:
                ev.set()
        self.app.root.after(0, run)    # ControlPanel routes off-thread after() through its queue
        if not ev.wait(timeout):
            raise TimeoutError("The launcher window is busy; try again")
        if "e" in box:
            raise box["e"]
        return box.get("r")

    def note(self, text, kind="info"):
        with self.notes_lock:
            self.notes.append({"t": time.time(), "text": text, "kind": kind})
            del self.notes[:-30]

    # ── snapshot of the Tk window (taken on the Tk thread) ──
    def start_snapshots(self):
        def tick():
            try:
                s = self._take_snapshot()
                with self.snap_lock:
                    self.snap = s
            except Exception as e:
                if time.time() - getattr(self, "_snap_err_at", 0) > 30:
                    self._snap_err_at = time.time()
                    print(f"[GLASS] snapshot note: {e}")
            finally:
                self.app._tk_after(500, tick)
        self.app._tk_after(500, tick)

    EXPIRY_VIEWS = ("CURRENT", "NEXT", "ALL")

    def _current_expiry_only(self):
        """Keep the launcher's expiry ticks on the page's expiry filter (Current by default,
        so next / far expiry rows are not listed unless asked for). Runs on the Tk thread."""
        a = self.app
        view = getattr(self, "expiry_view", "CURRENT")
        want = {"CURRENT": (True, False), "NEXT": (False, True), "ALL": (False, False)}[view]
        try:
            if (bool(a.exp_cur_var.get()), bool(a.exp_next_var.get())) != want:
                a.exp_cur_var.set(want[0])
                a.exp_next_var.set(want[1])
                a._on_dash_filter_changed()
        except Exception:
            pass

    def _take_snapshot(self):
        a, m = self.app, self.m
        self._current_expiry_only()
        tree = a.tree
        cols = list(tree["columns"])
        rows = []
        for iid in tree.get_children():
            vals = tree.item(iid, "values")
            tags = tree.item(iid, "tags")
            rows.append({"v": dict(zip(cols, [str(x) for x in vals])), "tag": (tags[0] if tags else "")})
        filters = {}
        for (grp, key), var in a.dash_filter_vars.items():
            filters.setdefault(grp, [])
            if var.get():
                filters[grp].append(key)
        try:
            status_color = a.status_lbl.cget("fg")
        except Exception:
            status_color = "#3fb950"
        return {
            "ready": True,
            "controls": {
                "exchange": a.exchange_var.get(),
                "exchanges": list(m.EXCHANGE_CONFIG.keys()),
                "symbol": a.symbol_var.get(),
                "symbols": list(a.sym_cb["values"] or []),
                "expiry": a.expiry_var.get(),
                "expiries": list(a.exp_cb["values"] or []),
                "next_expiry": a.next_exp_var.get(),
                "use_next": bool(a.use_next_exp.get()),
                "strikes": int(a.strikes_var.get()),
            },
            "start_enabled": getattr(a.top_start_btn, "_state", "normal") == "normal",
            "stop_enabled": getattr(a.top_stop_btn, "_state", "disabled") == "normal",
            "status": {"text": a.status_var.get(), "color": str(status_color)},
            "spot_info": a.spot_info.get(),
            "sec_15m": a.sec_15m_info.get(),
            "sec_1h": a.sec_1h_info.get(),
            "max_oi": a.max_oi_info.get(),
            "filters": filters,
            "exp_cur": bool(a.exp_cur_var.get()),
            "exp_next": bool(a.exp_next_var.get()),
            "show_plan": bool(a.show_plan_cols_var.get()),
            "filter_info": a.dash_filter_info.get(),
            "columns": cols,
            "rows": rows,
            "level_source": a.level_source_var.get(),
            "live_source": a.live_source_var.get() if hasattr(a, "live_source_var") else "",
            "ft_filter": a.ft_tf_filter_var.get(),
            "taken_at": time.time(),
        }

    # ── live data read straight from the feed and order engine ──
    def live_state(self):
        m = self.m
        feed = m.feed
        with self.snap_lock:
            snap = dict(self.snap)
        sym = (snap.get("controls") or {}).get("symbol") or "NIFTY"
        with feed.lock:
            spot = _f(feed.spot_price.get(sym, 0))
            zone = feed.spot_zone.get(sym, "")
            mtf = dict(feed.mtf_pivots or {})
            mkt_dir = dict(feed.market_direction.get(sym, {}) or {})
            h1b = dict(feed.h1_bias.get(sym, {}) or {})
        f15 = dict(feed.focus_15m or (feed.daily_focus or {}).get("15M", {}) or {})
        f1h = dict(feed.focus_1h or (feed.daily_focus or {}).get("1H", {}) or {})
        pivots = []
        for tf in ("Weekly", "Daily", "1-Hour", "15-Min"):
            tp = mtf.get(tf) or {}
            row = {"tf": tf, "zone": "--"}
            if tp:
                try:
                    row["zone"] = m.get_pivot_zone_detail(spot, tp)["zone"] if spot > 0 else "--"
                except Exception:
                    pass
                for k in ("S3", "S2", "S1", "P", "R1", "R2", "R3"):
                    row[k] = _f(tp.get(k))
            pivots.append(row)

        def focus(f):
            p = f.get("p_strikes") or ([f["P_STRIKE"]] if f.get("P_STRIKE") else [])
            return {"ce": [x for x in (f.get("CE1"), f.get("CE2")) if x], "pe": [x for x in (f.get("PE1"), f.get("PE2")) if x],
                    "p": list(p)}
        try:
            eng = m.live_order_manager.engine
            orders = eng.summary()
            orders["max_trades"] = eng.settings.get("max_trades")
            orders["max_loss_rs"] = eng.settings.get("max_loss_rs")
            orders["lots"] = eng.settings.get("lots")
            orders["max_lots"] = eng.settings.get("max_lots")
            orders["buy_only"] = bool(eng.settings.get("option_buying_only", True))
            orders["positions"] = eng.positions_view()
            self._test_figures(orders, eng, sym, (snap.get("controls") or {}).get("exchange") or "NFO")
        except Exception as e:
            orders = {"error": str(e)}
        with self.notes_lock:
            notes = list(self.notes)
        # Deleted strikes are hidden here (and get no new entries in ForwardTestTracker.log_entry)
        # Current expiry only (no next / far expiry rows); deleted strikes stay hidden. Each row
        # carries its contract key "k" so the page can update rows in place.
        cur_exp = str((snap.get("controls") or {}).get("expiry") or "").strip().upper()
        nxt_exp = str((snap.get("controls") or {}).get("next_expiry") or "").strip().upper()
        view = getattr(self, "expiry_view", "CURRENT")
        only = cur_exp if view == "CURRENT" else (nxt_exp if view == "NEXT" else "")
        dkeys = deleted_strikes.active_keys()
        rows = []
        for r in snap.get("rows") or []:
            v = r.get("v") or {}
            r_exp = str(v.get("Expiry") or "").strip().upper()
            if only and r_exp not in ("", "-", only):
                continue
            k = deleted_strikes.key(sym, v.get("Expiry"), v.get("Strike"), v.get("Type"))
            if k not in dkeys:
                rows.append({**r, "k": f"{k}|{v.get('Side', '')}"})
        snap["rows"] = rows
        snap["current_expiry"] = cur_exp
        snap["next_expiry"] = nxt_exp
        snap["expiry_view"] = view
        snap.update({
            "now": datetime.now().strftime("%H:%M:%S"),
            "market_open": bool(m.is_live_market_open()),
            "feed_running": bool(getattr(feed, "running", False)),
            "launcher_running": bool(launcher_pids()),
            "user_stopped": bool(getattr(self, "user_stopped", False)),
            "closed_prices": getattr(feed, "closed_note", ""),
            "mapper": getattr(feed, "mapper_note", ""),
            "spot": {"symbol": sym, "price": spot, "zone": zone, "direction": mkt_dir.get("direction", ""),
                     "dir_color": mkt_dir.get("color", ""), "dir_desc": mkt_dir.get("desc", ""),
                     "h1_bias": h1b.get("bias", ""), "h1_zone": h1b.get("zone", ""), "h1_action": h1b.get("action", "")},
            "pivots": pivots,
            "focus": {"15M": focus(f15), "1H": focus(f1h)},
            "orders": orders,
            "sheet_url": f"https://docs.google.com/spreadsheets/d/{m.SPREADSHEET_ID}/edit",
            "entry_levels": getattr(m, "get_entry_levels", dict)(),
            "strike_zones": self._strike_zones_state(sym, mtf),
            "level_sources": list(m.LEVEL_SOURCES.values()),
            "live_sources": list(getattr(m, "LIVE_SOURCES", {}).values()),
            "filter_groups": [{"group": g, "options": [{"key": k, "label": t} for k, t in opts]}
                              for g, opts in m.DASH_FILTER_GROUPS],
            "excluded_strikes": self._excluded_list(),
            "deleted_strikes": deleted_strikes.active(),
            "notes": notes,
            "highlights": self.insights.get_highlights() if getattr(self, "insights", None) else {},
            "day_points": self.day_points(),
            "today_trades": self.today_trades(),
            "last_day": self.last_day_trades(),
        })
        return snap

    _TRADE_KEYS = ("id", "strike", "type", "side", "tf", "pts", "status", "kind", "reason", "entry", "sl",
                   "exit", "entry_time", "exit_time", "expiry", "inst", "targets")

    def today_trades(self):
        """Today's recorded trades of this engine, short form, so the cockpit shows a closed row's
        booked points (from the trade file) instead of its live price."""
        try:
            d, active = self._own_trades()
            return [{k: t.get(k) for k in self._TRADE_KEYS} for t in trade_report.day_trades(d, active)]
        except Exception:
            return []

    def last_day_trades(self):
        """The last trading day's trades before today (date and short rows), for the ALL view when
        today has none yet (after midnight, before the open). The trade file is cached by its mtime."""
        try:
            d, _ = self._own_trades()
            day, trades = trade_report.last_day(d)
            return {"date": day, "trades": [{k: t.get(k) for k in self._TRADE_KEYS} for t in trades]}
        except Exception:
            return {"date": "", "trades": []}

    def _test_figures(self, orders, eng, sym, exch):
        """TEST mode (broker OFF) with no simulated order today: the top boxes show today's
        forward-test trades instead of zeros (P&L = points x lot size x lots). LIVE mode, or TEST
        mode once the engine has simulated orders, keeps the order engine's own figures."""
        orders["source"] = "LIVE" if not orders.get("test_mode") else "TEST_ORDERS"
        if not orders.get("test_mode") or int(orders.get("trades") or 0) > 0:
            return
        d, active = self._own_trades()
        trades = trade_report.day_trades(d, active)
        try:
            lot = int(self.m.get_symbol_lot_size(sym, exch) or 1)
        except Exception:
            lot = 1
        rs = 0.0
        for t in trades:
            try:
                lots = eng._lots_for(t["tf"])
            except Exception:
                lots = 1
            rs += float(t["pts"] or 0) * lot * lots
        orders.update(source="TEST_TRADES", trades=len(trades), pnl_rs=round(rs, 2),
                      open=sum(1 for t in trades if t["status"] == "OPEN"), lot_size=lot)

    # ── live chart candles (AJ, 29 Dec: real-time charts with the trade's levels) ──
    # The sampler reads the shared feed's last price once a second, only while the feed is live
    # (feed_fresh), for every open trade, this symbol's spot and any contract a chart asked for in
    # the last 10 minutes. The morning comes once per contract from the 1-minute history the
    # catch-up uses. No new broker socket; history requests go one at a time.
    CANDLE_WATCH_S = 600

    def _candle_fetch(self, key):
        m = self.m
        if key[0] == "SPOT":
            # Dhan only, straight: underlying_bars would mark Angel "down" for the level source
            # (it has no 1-minute interval there)
            _tok, _aex, did, dseg, dinst = m.underlying_instrument(key[1])
            now = datetime.now()
            return m.dhan_intraday_candles(m._dhan_data_login(), did, dseg, dinst, 1,
                                           now.replace(hour=9, minute=0, second=0, microsecond=0), now)
        _, sym, ot, stk, exp = key
        day = datetime.now().strftime("%Y-%m-%d")
        try:
            tok = m.LiveOrderManager.find_token(ot, stk, exp, sym)
        except Exception:
            tok = ""
        return m.option_minute_bars(sym, exp, stk, ot, day, token=tok)

    def _candle_keys(self):
        m, feed = self.m, self.m.feed
        with self.snap_lock:
            ctl = dict(self.snap.get("controls") or {})
        sym = (ctl.get("symbol") or os.getenv("PIVOT_SYMBOL") or "NIFTY").upper()
        keys = {("SPOT", sym)}
        tracker = getattr(feed, "forward_tracker", None)
        try:
            for t in (tracker.get_active_trades() if tracker else []):
                keys.add(("OPT", str(t.get("Symbol") or sym).upper(), str(t.get("Type") or "").upper(),
                          int(_f(t.get("Strike"))), str(t.get("Expiry") or "").upper()))
        except RuntimeError:
            pass
        now = time.time()
        for k, ts in list(self._candle_watch.items()):
            if now - ts > self.CANDLE_WATCH_S:
                del self._candle_watch[k]
            else:
                keys.add(k)
        return keys

    def _candle_price(self, key):
        feed = self.m.feed
        if key[0] == "SPOT":
            with feed.lock:
                return _f(feed.spot_price.get(key[1], 0))
        return _f(feed.get_strike_ltp(key[2], key[3], key[4] or None))

    def _feed_live(self) -> bool:
        """Live prices now: the scanner runs, the session is open and a price came in the last
        20 s (feed_fresh says True outside the session, when prices are only the last closes)."""
        feed = self.m.feed
        try:
            if not getattr(feed, "running", False):
                return False
            sess = getattr(feed, "_ws_session_open", None)
            if sess is not None and not sess():
                return False
            fresh = getattr(feed, "feed_fresh", None)
            return bool(fresh and fresh())
        except Exception:
            return False

    def start_candles(self):
        self.candle_book = candle_book.CandleBook(fetch=self._candle_fetch, min_gap_s=1.0)   # each engine 1 a second: 5 engines stay at Dhan's 5
        self._candle_watch = {}

        def run():
            while True:
                time.sleep(1.0)
                try:
                    if not self._feed_live():
                        continue        # no live price: no candle (get_strike_ltp falls back to closes)
                    for k in self._candle_keys():
                        self.candle_book.add(k, self._candle_price(k))
                except Exception as e:
                    print(f"[GLASS] candles: {e}")
        threading.Thread(target=run, name="candles", daemon=True).start()

    def candles(self, q):
        """GET /api/candles?symbol=SENSEX&type=PE&strike=82100&expiry=31DEC2026&tf=5, or
        ?spot=SENSEX&tf=5. Bars are [epoch seconds, o, h, l, c], oldest first."""
        peer = str(q.get("peer") or "").upper()
        me = (os.getenv("PIVOT_SYMBOL") or "NIFTY").strip().upper()
        if peer and peer != me:
            return self._peer_candles(peer, q)
        book = getattr(self, "candle_book", None)
        if book is None:
            return {"ok": False, "error": "Candles are not running"}
        tf = int(_f(q.get("tf") or 1)) or 1
        if q.get("spot"):
            key = ("SPOT", str(q["spot"]).upper())
        else:
            try:
                key = ("OPT", str(q.get("symbol") or "").upper(), str(q.get("type") or "").upper(),
                       int(_f(q.get("strike"))), str(q.get("expiry") or "").upper())
            except (TypeError, ValueError):
                return {"ok": False, "error": "symbol, type, strike and expiry are needed"}
            if not key[1] or key[2] not in ("CE", "PE") or not key[3]:
                return {"ok": False, "error": "symbol, type, strike and expiry are needed"}
        self._candle_watch[key] = time.time()
        if q.get("retry") == "1":
            book.retry_failed()
        hist = book.ensure_seeded(key)
        live = self._feed_live()
        return {"ok": True, "key": list(key), "tf": tf, "bars": book.bars(key, tf),
                "history": hist, "live": live, "levels": self._candle_levels(key)}

    _LV = ("S3", "S2", "S1", "P", "R1", "R2", "R3")

    def _candle_levels(self, key):
        """The chart's pivots: the strike's own (as the engine trades it), or the spot's 15M ones."""
        feed = self.m.feed
        try:
            with feed.lock:
                if key[0] == "SPOT":
                    sp = dict((feed.mtf_pivots or {}).get("15M") or {})
                else:
                    _, _sym, ot, stk, exp = key
                    sp = feed.strike_pivots.get((ot, stk, exp)) or feed.strike_pivots.get((ot, stk)) or {}
                    if not sp:
                        for tok, meta in list((getattr(feed, "token_to_meta", {}) or {}).items()):
                            if str(meta.get("opt_type")) == ot and int(_f(meta.get("strike"))) == stk and \
                                    (not exp or str(meta.get("expiry") or "").upper() == exp):
                                sp = feed.strike_pivots.get(str(tok)) or {}
                                if sp:
                                    break
                    sp = dict(sp)
        except Exception:
            sp = {}
        return {k: round(_f(sp.get(k)), 2) for k in self._LV if _f(sp.get(k)) > 0}

    def _peer_candles(self, peer, q):
        """A chart for a trade on another symbol's engine (the ALL view), asked through this one."""
        import urllib.request
        from urllib.parse import urlencode
        p = next((x for x in platform_peers() if str(x.get("symbol") or x.get("label") or "").upper() == peer), None)
        if not p:
            return {"ok": False, "error": f"{peer}: no such engine"}
        qs = urlencode({k: v for k, v in q.items() if k != "peer"})
        try:
            with urllib.request.urlopen(p["url"].rstrip("/") + "/api/candles?" + qs, timeout=3) as r:
                return json.loads(r.read().decode("utf-8") or "{}")
        except Exception as e:
            return {"ok": False, "error": f"{peer}: not answering ({type(e).__name__})"}

    # ── points: today's total for this engine, and the report over every symbol ──
    def _own_trades(self):
        m = self.m
        tracker = getattr(m.feed, "forward_tracker", None)
        try:
            active = [dict(t) for t in tracker.get_active_trades()] if tracker else None
        except RuntimeError:            # the feed changed the open trades mid-read: use the saved snapshot
            active = None
        return getattr(m, "DATA_DIR", trade_report.BASE_DIR), active

    def day_points(self):
        try:
            d, active = self._own_trades()
            return trade_report.day_points(d, active)
        except Exception as e:
            return {"error": str(e)}

    def report(self, q):
        d, active = self._own_trades()
        days = int(q.get("days") or 1) if str(q.get("days") or "1").lstrip("-").isdigit() else 1
        more = {k: q.get(k, "") for k in trade_report.MULTI if k not in ("symbol", "side", "tf")}
        return trade_report.build(trade_report.BASE_DIR, days=days, symbol=q.get("symbol", ""), side=q.get("side", ""),
                                  tf=q.get("tf", ""), own_dir=d, own_active=active,
                                  date_from=q.get("from", ""), date_to=q.get("to", ""), **more)

    # ── futures watchlist (AJ, 28 Dec): every future in one light TEST process, futures_lab.py ──
    def futures_state(self):
        """The futures process's live state (levels, setups, test trades), or the watchlist alone
        while it is starting / not needed (no future on the list)."""
        import futures_watch as fw
        port = int(os.getenv("FUTURES_LAB_PORT", fw.DEFAULT_PORT) or fw.DEFAULT_PORT)
        try:
            from urllib.request import urlopen
            with urlopen(f"http://127.0.0.1:{port}/state", timeout=2.5) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception:
            w = fw.load()
            on = fw.enabled_symbols(w)
            return {"ok": True, "up": False, "test": True, "watchlist": w, "buy": w["buy"], "sell": w["sell"], "rows": [],
                    "missing": {}, "note": ("Starting the futures engine…" if on else "Add a future to start watching it.")}

    def futures_change(self, body):
        import futures_watch as fw
        return fw.change(body)

    def futures_generate(self, body=None):
        """Generate orders on the Futures watchlist: the futures process refreshes every future's levels
        and lists its planned orders (TEST only, no trade is opened)."""
        import futures_watch as fw
        from urllib.request import Request, urlopen
        port = int(os.getenv("FUTURES_LAB_PORT", fw.DEFAULT_PORT) or fw.DEFAULT_PORT)
        try:
            req = Request(f"http://127.0.0.1:{port}/generate", data=b"{}", method="POST",
                          headers={"Content-Type": "application/json"})
            with urlopen(req, timeout=5) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception:
            return {"ok": False, "error": "The futures engine is not running yet: add a future (or switch one on) first"}

    # ── one platform: every symbol's engine, the ALL view and Generate for ALL (AJ, 28 Dec) ──
    def next_day_build(self, body=None):
        """This engine's next-session levels and orders, now (the same build as the 15:45 timer).
        Only after this symbol's close: before it, today's candle is not complete."""
        claim_dhan_here("Generate")
        m, feed = self.m, self.m.feed
        sym = (self.snap.get("controls") or {}).get("symbol") or (os.getenv("PIVOT_SYMBOL") or "NIFTY")
        now = datetime.now()
        try:
            after = m.tcal.is_after_close(now, sym)
        except Exception:
            after = False
        pre_open = (not after) and now.time() < m.tcal.market_open_time(sym)
        if not after and not pre_open:
            # market hours: today's plan is the one in use; the next one is built after the close
            close = m.tcal.market_close_time(sym).strftime("%H:%M")
            plan = m.load_next_day_plan(sym, now) or {}
            if str(plan.get("target_trading_date", ""))[:10] == now.date().isoformat() and plan.get("setups"):
                n = len(plan["setups"])
                return {"ok": True, "symbol": sym, "orders": n, "session": plan["target_trading_date"],
                        "missing": plan.get("missing_levels") or [],
                        "message": f"{sym}: today's plan is in use ({n} order(s)); the next one is built after the {close} close"}
            return {"ok": True, "waiting": True, "symbol": sym, "orders": 0, "session": "",
                    "message": f"{sym}: market open until {close}; its next-day orders are built after the close "
                               f"(by itself while the scanner runs, or press Generate / run start_today.command then)"}
        if pre_open:            # after midnight, before the open: the plan for today's session
            plan = feed.build_pre_open_plan(sym, now) or {}
        else:
            with feed.lock:
                feed._next_levels_date = None          # build again even if the 15:45 timer already ran
            feed.build_next_day_levels(sym)
            plan = (feed.next_day_plan or {}).get(sym) or {}
        n = len(plan.get("setups") or [])
        miss = plan.get("missing_levels") or []
        why = self._missing_why(sym, miss, "session" if pre_open else "next")
        if miss and not pre_open:
            try:
                exp = (getattr(feed, "_next_orders_job", None) or (sym, None))[1]
                feed.retry_next_session_levels(sym, exp)       # fetches the missing ones again every 5 minutes
            except Exception as e:
                print(f"[NEXT-DAY ORDERS] {sym}: retry not started ({e})")
        return {"ok": bool(plan), "symbol": sym, "orders": n, "session": plan.get("target_trading_date", ""),
                "missing": miss, "why": why, "retrying": bool(miss),
                "message": f"{sym}: {n} order(s) for {plan.get('target_trading_date', 'the next session')}"
                + (f", waiting for levels of {len(miss)} strike(s): {why}; retried every 5 minutes" if miss else "") if plan else "",
                "error": "" if plan else f"{sym}: no next-session levels yet" + (f" ({why})" if why else " (see the log)")}

    def _missing_why(self, sym, missing, mode="next") -> str:
        """Why the next session's strikes have no levels, in a few words (the mapper's own reasons)."""
        fails = ((getattr(self.m.feed, "mapper_failed", {}) or {}).get((sym, mode)) or {})
        reasons = []
        for k in (missing or list(fails)):
            w = fails.get(k)
            if w and w not in reasons:
                reasons.append(w)
        if not reasons:
            note = str(getattr(self.m.feed, "mapper_note", "") or "")
            reasons = [note] if (missing and note) else []
        return plain_data_reason("; ".join(reasons[:2]))[:400]

    # ── upcoming trades: every setup not triggered yet, with entry, SL and T1-T5 (AJ, 28 Dec) ──
    def _session_levels(self, sym: str, session: str) -> dict:
        """{token: levels} of the session on screen: the session cache when it is this session's,
        else the feed's own strike levels (they carry the same S3-R3)."""
        m, feed = self.m, self.m.feed
        cd = m.read_json_file(m.STRIKE_PIVOT_CACHE)
        if cd.get("symbol") == sym and cd.get("basis_key") == f"{session}:session" and cd.get("strikes"):
            return dict(cd.get("strikes") or {})
        out = {}
        with feed.lock:
            items = list((getattr(feed, "strike_pivots", {}) or {}).items())
        for k, v in items:
            if not (isinstance(k, tuple) and len(k) == 3 and isinstance(v, dict)):
                continue
            lv = dict(v)
            lv.setdefault("opt_type", k[0])
            lv.setdefault("strike", k[1])
            lv.setdefault("expiry", k[2])
            out[f"{k[0]}:{k[1]}:{k[2]}"] = lv
        return out

    def _session_mtf(self, sym: str) -> dict:
        """The index pivots that pick today's strikes: the feed's, else today's cached ones
        (tv_pivot_cache.json, built today before the close). Never fetched from here."""
        m, feed = self.m, self.m.feed
        if feed.mtf_pivots:
            return dict(feed.mtf_pivots)
        c = (m.read_json_file(os.path.join(m.DATA_DIR, "tv_pivot_cache.json")) or {}).get(sym) or {}
        today = datetime.now().date()
        try:
            prev = m.tcal.prev_trading_day(today, sym).isoformat()
        except Exception:
            prev = ""
        # built today before the close, or after the last session's close (the same sessions)
        if c.get("15-Min") and c.get("1-Hour") and ((c.get("date") == today.isoformat() and c.get("basis") == "pre_close")
                                                    or (c.get("date") == prev and c.get("basis") == "post_close")):
            return {k: c[k] for k in ("Weekly", "Daily", "1-Hour", "15-Min") if k in c}
        return {}

    def upcoming(self):
        """This engine's upcoming trades. Until the close: today's setups from the session's strike
        levels and strikes (the Next-day plan's rules) with each one's live stage; when the levels are
        not loaded, the plan stored for today. After the close: the next session's stored plan."""
        import next_day_orders
        import platform_symbols as ps
        import upcoming_trades as ut
        m, feed = self.m, self.m.feed
        c = self.snap.get("controls") or {}
        sym = c.get("symbol") or (os.getenv("PIVOT_SYMBOL") or "NIFTY").strip().upper()
        exp = str(c.get("expiry") or "").strip().upper()
        now = datetime.now()
        try:
            after = bool(m.tcal.is_after_close(now, sym))
        except Exception:
            after = False
        session = m.pivot_session_date(now, sym).isoformat()
        el = dict(getattr(m, "get_entry_levels", dict)() or {})
        running = bool(getattr(feed, "running", False))
        setups, missing, source, levels = [], [], "", {}
        if not after:
            levels = m.drop_expired(self._session_levels(sym, session), now.date())
            mtf = self._session_mtf(sym) if levels else {}
            if mtf:
                step = m.get_symbol_step(sym, m.get_symbol_exchange(sym))
                focus = m.select_daily_4_focus_strikes(mtf, step)
                setups, missing = next_day_orders.build_setups(sym, session, exp, focus, levels, el)
                if not setups and exp:
                    setups, missing = next_day_orders.build_setups(sym, session, "", focus, levels, el)
                source = "live" if running else "levels"
        plan = {}
        if not setups:
            plan = m.load_next_day_plan(sym, now) or {}
            if str(plan.get("target_trading_date", ""))[:10] == session:
                setups, missing = list(plan.get("setups") or []), list(plan.get("missing_levels") or [])
                source = "plan"
        dkeys = deleted_strikes.active_keys()
        setups = [s for s in setups if deleted_strikes.key(sym, s.get("expiry"), s.get("strike"), s.get("type")) not in dkeys]
        with feed.lock:
            states = ut.states_from_feed(getattr(feed, "strategy_states", {}) or {}) if not after else {}

        def ltp_of(ot, stk, e):
            if running:
                return feed.get_strike_ltp(ot, stk, e or None)
            lv = next_day_orders.find_levels(levels, ot, stk, e) if levels else None
            return _f((lv or {}).get("prev_c") or (lv or {}).get("close"))
        label = ps.label(sym)
        rows = ut.build_rows(sym, label, session, "next" if after else "today", setups, states,
                             ltp_of if not after else None, el, source)
        for r in rows:
            r["ltp_kind"] = "live" if running else "close"
        if not setups:
            why = (f"{label}: the next session's plan is not built yet. Press Generate for ALL (after the "
                   f"{m.tcal.market_close_time(sym).strftime('%H:%M')} close)." if after else
                   f"{label}: today's strike levels are not loaded yet. Press Load levels (or START on its page).")
        elif missing:
            why = f"{label}: waiting for the levels of {len(missing)} strike(s): {', '.join(missing[:6])}"
        else:
            why = ""
        return {"ok": True, "symbol": sym, "label": label, "session": session, "phase": "next" if after else "today",
                "source": source, "feed_running": running, "market_open": bool(m.is_live_market_open()),
                "entry_levels": el, "rows": rows, "missing": missing, "note": why,
                "generated_at": plan.get("generated_at", "") if source == "plan" else now.strftime("%Y-%m-%d %H:%M:%S")}

    def platform_upcoming(self):
        """Every symbol's upcoming trades (this engine and each other engine's /api/upcoming)."""
        import urllib.request
        import platform_symbols as ps
        now = time.time()
        cache = getattr(self, "_up_cache", None)
        if cache and now - cache[0] < 2.0:
            return cache[1]
        try:
            mine = self.upcoming()
        except Exception as e:
            traceback.print_exc()
            me = (os.getenv("PIVOT_SYMBOL") or ps.MAIN_SYMBOL).strip().upper()
            mine = {"ok": False, "symbol": me, "label": ps.label(me), "rows": [], "note": f"{ps.label(me)}: {str(e)[:120]}"}
        markets = [dict(mine, url="", self=True, up=True)]
        peers = platform_peers()
        out = [None] * len(peers)

        def ask(i, p):
            sym = p.get("symbol") or p.get("label", "")
            base = {"symbol": sym, "label": p.get("label", "") or ps.label(sym), "url": p["url"], "self": False}
            try:
                with urllib.request.urlopen(p["url"].rstrip("/") + "/api/upcoming", timeout=4) as r:
                    d = json.loads(r.read() or b"{}")
                out[i] = {**d, **base, "label": d.get("label") or base["label"], "up": True}
            except Exception as e:
                out[i] = {**base, "up": False, "rows": [],
                          "note": f"{base['label']}: engine " + ("starting" if "refused" in str(e).lower() else
                                                                 "not answering" if "404" not in str(e) else "needs the update")}
        th = [threading.Thread(target=ask, args=(i, p), daemon=True) for i, p in enumerate(peers)]
        for t in th:
            t.start()
        for t in th:
            t.join(5)
        markets += [x for x in out if x]
        res = {"ok": True, "markets": markets, "at": datetime.now().strftime("%H:%M:%S")}
        self._up_cache = (now, res)
        return res

    def platform_map_levels(self, body):
        """Load levels: map one symbol's strike levels now (its engine's Map levels), so its upcoming
        trades show without pressing START on its page."""
        import urllib.request
        sym = str((body or {}).get("symbol") or "").strip().upper()
        me = (os.getenv("PIVOT_SYMBOL") or "NIFTY").strip().upper()
        self._up_cache = None
        if not sym or sym == me:
            return self.map_levels()
        p = next((p for p in platform_peers() if (p.get("symbol") or p.get("label")) == sym), None)
        if not p:
            return {"ok": False, "error": f"{sym} is not running on this Mac"}
        req = urllib.request.Request(p["url"].rstrip("/") + "/api/map-levels", data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                d = json.loads(r.read() or b"{}")
        except Exception as e:
            return {"ok": False, "error": f"{sym}: {str(e)[:120]}"}
        return {"ok": bool(d.get("ok")), "message": f"{sym}: mapping strike levels, they show here in a minute",
                "error": d.get("error", "")}

    def platform_entry_levels(self, body):
        """Use one set of entry levels on every symbol (AJ, 28 Dec: SELL was switched on for NIFTY and
        the stocks kept SELL Off, so they had no SELL orders). body: {"CE": .., "PE": .., "SELL": ..};
        empty = this page's own levels. Each engine saves them in its own file, as its Save does."""
        import urllib.request
        m = self.m
        want = {k: str(v).upper() for k, v in (body or {}).items() if k in m.ENTRY_LEVEL_CHOICES}
        if not want:
            want = dict(m.get_entry_levels())
        bad = {k: v for k, v in want.items() if v not in m.ENTRY_LEVEL_CHOICES[k]}
        if bad:
            return {"ok": False, "error": f"Unknown entry level: {bad}"}
        me = (os.getenv("PIVOT_SYMBOL") or "NIFTY").strip().upper()
        done, failed = [], []
        r = self.entry_levels(want)
        (done if r.get("ok") else failed).append(me)
        for p in platform_peers():
            sym = p.get("symbol") or p.get("label") or p.get("url")
            req = urllib.request.Request(p["url"].rstrip("/") + "/api/entry-levels", data=json.dumps(want).encode(),
                                         method="POST", headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=8) as resp:
                    ok = json.loads(resp.read() or b"{}").get("ok")
            except Exception:
                ok = False
            (done if ok else failed).append(sym)
        # every other symbol on the list (switched off, still starting, not reached): its own file, which
        # its engine reads at start and re-reads when it changes (AJ, 28 Dec: RELIANCE and NATURALGAS
        # kept SELL Off)
        try:
            import platform_symbols as ps
            for row in ps.load():
                sym = row["symbol"]
                if sym in done or sym == me:
                    continue
                if write_entry_levels_file(m, sym, want):
                    done.append(sym)
                    if sym in failed:
                        failed.remove(sym)
        except Exception as e:
            print(f"[PLATFORM] entry levels for the other symbols: {e}")
        self._plat_cache = self._up_cache = None
        names = {"S1S2": "S1 → S2", "R1R2": "R1 → R2", "OFF": "Off"}
        lv = " · ".join(f"{'SELL' if k == 'SELL' else k + ' BUY'} {names.get(v, v)}" for k, v in want.items())
        msg = f"Entry levels {lv} saved for {', '.join(done)}." + (f" Not saved: {', '.join(failed)}." if failed else "")
        return {"ok": bool(done), "message": msg, "done": done, "failed": failed}

    # the row columns the ALL view shows (the full row has about 40)
    _ALL_COLS = ("Strike", "Type", "Side", "Status", "Signal", "Entry", "SL", "LL", "T1", "T2", "T3", "T4", "T5", "LTP",
                 "Trading Zone", "Expiry", "5M State", "OI", "Volume")

    def _market_rows(self, st: dict, full: bool = False) -> dict:
        """What the ALL view and the Symbols card need from one engine's /api/state. full (the ALL
        view): every row, planned setups too, in short form, and the last trading day's trades."""
        o = st.get("orders") or {}
        rows = []
        for r in st.get("rows") or []:
            v, tag = r.get("v") or {}, str(r.get("tag") or "")
            stt = str(v.get("Status") or "")
            if full:
                rows.append({"k": r.get("k"), "tag": tag, "v": {c: v.get(c) for c in self._ALL_COLS if c in v}})
            elif tag in ("active_buy", "active_sell", "target", "sl") or any(
                    k in stt for k in ("Target", "T1", "T2", "T3", "T4", "T5", "SL Hit", "Exit", "Closed", "Square", "Trailing")):
                rows.append(r)
        sp = st.get("spot") or {}
        return {"up": True, "feed_running": bool(st.get("feed_running")), "market_open": bool(st.get("market_open")),
                "test_mode": bool(o.get("test_mode")), "auto_trade": bool(o.get("auto")),
                "orders": {k: o.get(k) for k in ("trades", "open", "pnl_rs", "source", "max_trades")},
                "entry_levels": st.get("entry_levels") or {}, "day_points": st.get("day_points") or {},
                "spot": {"symbol": sp.get("symbol", ""), "price": sp.get("price", 0), "zone": sp.get("zone", "")},
                "rows": rows, "today_trades": st.get("today_trades") or [],
                **({"last_day": st.get("last_day") or {"date": "", "trades": []}, "rows_total": len(st.get("rows") or []),
                    "time": st.get("time") or st.get("now") or ""} if full else {})}

    def platform_state(self, full: bool = False):
        """Every market of the platform with its live trades, mode and day points, for the ALL view
        and the Symbols card. Each other engine is asked on 127.0.0.1 (3 s at most, in parallel).
        full (the ALL view): every row with its planned setups, the last trading day's trades and the
        futures watchlist too; an engine that does not answer is listed with why (its data is missing)."""
        import urllib.request
        import platform_symbols as ps
        now = time.time()
        caches = getattr(self, "_plat_caches", None)
        if caches is None:
            caches = self._plat_caches = {}
        cache = caches.get(full) if getattr(self, "_plat_cache", 1) is not None else None
        if cache and now - cache[0] < 1.5:
            return cache[1]
        rows = ps.load()
        me = (os.getenv("PIVOT_SYMBOL") or ps.MAIN_SYMBOL).strip().upper()
        markets = [{"symbol": me, "label": ps.label(me) if me != ps.MAIN_SYMBOL else me, "url": "", "self": True,
                    "enabled": True, **self._market_rows(self.live_state(), full)}]
        peers = platform_peers()
        out = [None] * len(peers)
        fut = {}

        def ask(i, p):
            base = {"symbol": p.get("symbol") or p.get("label", ""), "label": p.get("label", ""), "url": p["url"],
                    "self": False, "enabled": True}
            try:
                with urllib.request.urlopen(p["url"].rstrip("/") + "/api/state", timeout=3) as r:
                    st = json.loads(r.read() or b"{}")
                out[i] = {**base, **self._market_rows(st, full)}
            except Exception as e:
                msg = str(e).lower()
                out[i] = {**base, "up": False, "rows": [],
                          "error": "starting" if "refused" in msg else "not answering (timed out)" if "timed out" in msg else str(e)[:80]}

        def ask_fut():
            try:
                fut["state"] = self.futures_state()
            except Exception as e:
                fut["state"] = {"ok": False, "up": False, "rows": [], "note": str(e)[:80]}
        th = [threading.Thread(target=ask, args=(i, p), daemon=True) for i, p in enumerate(peers)]
        if full:
            th.append(threading.Thread(target=ask_fut, daemon=True))
        for t in th:
            t.start()
        for t in th:
            t.join(4)
        for i, p in enumerate(peers):              # still no answer after 4 s: listed as missing, never left out
            if out[i] is None:
                out[i] = {"symbol": p.get("symbol") or p.get("label", ""), "label": p.get("label", ""), "url": p["url"],
                          "self": False, "enabled": True, "up": False, "rows": [], "error": "not answering (timed out)"}
        markets += [x for x in out if x]
        on = {r["symbol"] for r in rows if r["enabled"]}
        for r in rows:                              # switched off: listed in the card, no engine
            if r["symbol"] not in on:
                markets.append({"symbol": r["symbol"], "label": ps.label(r["symbol"]), "url": "", "self": False,
                                "enabled": False, "up": False, "rows": []})
        for x in markets:
            x["exchange"] = ps.exchange(x["symbol"]) if x["symbol"] else ""
        res = {"ok": True, "markets": markets, "max": ps.MAX_ENGINES, "gen": dict(getattr(self, "_gen", {}) or {}),
               "platform": os.getenv("GLASS_PLATFORM") == "1"}
        if full:
            f = fut.get("state") or {"up": False, "rows": [], "note": "not answering (timed out)"}
            res["futures"] = {"up": bool(f.get("up")), "note": f.get("note") or f.get("feed_note") or "",
                              "rows": [{k: r.get(k) for k in ("symbol", "tsym", "expiry", "exchange", "ltp", "fresh", "market_open",
                                                              "levels", "buy", "sell", "orders", "open", "today", "trades")}
                                       for r in f.get("rows") or []]}
        self._plat_cache = res
        caches[full] = (now, res)
        return res

    def platform_scanners(self):
        """One list of every live scanner on the platform and why any is not running (AJ, 28 Dec):
        each symbol switched on (this engine and the others, asked on 127.0.0.1 in parallel) and the
        futures watchlist. Read only: it starts and stops nothing."""
        import urllib.request
        import platform_symbols as ps
        import trading_calendar as tc
        now = datetime.now()
        me = (os.getenv("PIVOT_SYMBOL") or ps.MAIN_SYMBOL).strip().upper()
        engines = [{"symbol": me, "label": ps.label(me), "url": "", "self": True}]
        engines += [{"symbol": p.get("symbol") or p.get("label", ""), "label": p.get("label", ""), "url": p["url"],
                     "self": False} for p in platform_peers()]
        states = [None] * len(engines)

        def ask(i, e):
            if e["self"]:
                with self.snap_lock:
                    states[i] = dict(self.snap)
                return
            try:
                with urllib.request.urlopen(e["url"].rstrip("/") + "/api/state", timeout=3) as r:
                    states[i] = json.loads(r.read() or b"{}")
            except Exception as ex:
                states[i] = {"_error": "starting" if "refused" in str(ex).lower() else "not answering"}
        th = [threading.Thread(target=ask, args=(i, e), daemon=True) for i, e in enumerate(engines)]
        for t in th:
            t.start()
        for t in th:
            t.join(4)
        out = []
        for e, st in zip(engines, states):
            sym = e["symbol"]
            c = None
            try:
                import start_today
                phase = start_today.market_phase(sym, now, tc)
                c = tc.session_times(sym, now.date())[1]
            except Exception:
                phase = "session"
            row = dict(e, phase=phase, **scanner_status(st, phase, c))
            mp = str((st or {}).get("mapper") or "")
            mm = re.search(r"(\d+) without data", mp)
            if mm and int(mm.group(1)) > 0:
                row["levels_note"] = plain_data_reason(mp)       # e.g. both broker logins refused
            out.append(row)
        dhan = self.dhan_login_status()
        fut = {"symbol": "FUTURES", "label": "FUTURES", "url": "", "self": False}
        try:
            f = self.futures_state()
            n = len((f.get("watchlist") or {}).get("symbols") or [])
            if f.get("up"):
                fut.update(running=True, status="running", reason=f"{len(f.get('rows') or [])} future(s), TEST only, starts by itself")
            elif n:
                fut.update(running=False, status="starting", reason="its engine starts by itself with the app")
            else:
                fut.update(running=False, status="none", reason="no future on the watchlist")
        except Exception as ex:
            fut.update(running=False, status="error", reason=str(ex)[:80])
        out.append(fut)
        n_on = sum(1 for x in out if x.get("running"))
        return {"ok": True, "scanners": out, "running": n_on, "total": len(out), "at": now.strftime("%H:%M:%S"),
                "dhan": dhan}

    def dhan_login_status(self) -> dict:
        """Whether this computer stepped aside because the Dhan login is in use elsewhere, and how many
        LIVE trades are open here (their orders are no longer managed from this computer)."""
        try:
            from brokers.dhan import dhan_login_state
            st = dhan_login_state(dhan_token_dir())
        except Exception:
            return {"aside": False}
        out = {"aside": st["aside"], "since": datetime.fromtimestamp(st["since"]).strftime("%H:%M") if st["since"] else ""}
        if st["aside"]:
            live = 0
            try:
                eng = self.m.live_order_manager.engine
                if not eng.test_mode:
                    live = sum(1 for p in list(eng.positions.values()) if p.get("state") in ("OPENING", "OPEN"))
            except Exception:
                pass
            out["live_open"] = live
            out["message"] = ("Dhan login is in use on another computer (or web.dhan.co) since "
                              f"{out['since']}: this computer stepped aside and does not log in to Dhan. "
                              "Press Take over to use Dhan here (the other computer then steps aside).")
            if live:
                out["warning"] = (f"{live} LIVE trade(s) open here: their SL / targets are not sent from this computer "
                                  "while it stands aside. Take over here, or manage them on the other computer.")
        return out

    def dhan_take_over(self, body=None):
        """Take over: this computer holds the Dhan login again; every engine here logs in on its next call."""
        claim_dhan_here("Take over")
        try:
            self.m._DHAN_DATA.update(ad=None, fail_at=0.0, block_s=300)   # market data logs in again now
        except Exception:
            pass
        return {"ok": True, "message": "Taking over the Dhan login on this computer: the other copy steps aside"}

    def platform_change(self, body):
        """Add, switch on / off or remove a symbol (NIFTY dashboard only)."""
        import platform_symbols as ps
        if os.getenv("PIVOT_SYMBOL"):
            return {"ok": False, "error": "Symbols are added and removed on the NIFTY dashboard"}
        act, sym = str((body or {}).get("action") or ""), (body or {}).get("symbol")
        if act == "add":
            ok, msg, _ = ps.add(sym)
            if ok:      # a new symbol starts with this page's entry levels (shown in its message)
                el = dict(self.m.get_entry_levels())
                s = ps.clean_symbol(sym)
                if write_entry_levels_file(self.m, s, el, only_new=True):
                    names = {"S1S2": "S1 → S2", "R1R2": "R1 → R2", "OFF": "Off"}
                    msg += (f" · entry levels as here: CE BUY {names.get(el.get('CE'), el.get('CE'))}, "
                            f"PE BUY {names.get(el.get('PE'), el.get('PE'))}, SELL {names.get(el.get('SELL'), el.get('SELL'))}")
        elif act in ("on", "off"):
            ok, msg, _ = ps.set_enabled(sym, act == "on")
        elif act == "remove":
            ok, msg, _ = ps.remove(sym)
        else:
            return {"ok": False, "error": "Unknown action"}
        self._plat_cache = None
        return {"ok": ok, ("message" if ok else "error"): msg}

    def generate_all(self, body=None):
        """Generate for ALL: the next-day plan of every symbol, one engine after the other, so the
        candle requests of two engines never run at once (Dhan allows 5 requests a second)."""
        import urllib.request
        g = getattr(self, "_gen", None) or {}
        if g.get("running"):
            return {"ok": False, "error": "Generate for ALL is already running"}
        claim_dhan_here("Generate")
        peers = platform_peers()
        me = (os.getenv("PIVOT_SYMBOL") or "NIFTY").strip().upper()
        jobs = [(me, None)] + [(p.get("symbol") or p.get("label"), p["url"]) for p in peers]
        self._gen = {"running": True, "done": 0, "total": len(jobs), "results": [], "started": datetime.now().strftime("%H:%M:%S")}

        def run():
            for sym, url in jobs:
                self._gen["current"] = sym
                try:
                    if url is None:
                        res = self.next_day_build()
                    else:
                        req = urllib.request.Request(url.rstrip("/") + "/api/next-day/build", data=b"{}", method="POST",
                                                     headers={"Content-Type": "application/json"})
                        with urllib.request.urlopen(req, timeout=900) as r:     # slow candle sources: up to 15 min
                            res = json.loads(r.read() or b"{}")
                except Exception as e:
                    res = {"ok": False, "symbol": sym, "error": f"{sym}: {str(e)[:120]}"}
                res.setdefault("symbol", sym)
                self._gen["results"].append(res)
                self._gen["done"] += 1
                print(f"[GENERATE ALL] {res.get('message') or res.get('error')}")
            self._gen.update(running=False, current="", finished=datetime.now().strftime("%H:%M:%S"))
            self._plat_cache = None
        threading.Thread(target=run, name="generate-all", daemon=True).start()
        return {"ok": True, "message": f"Building the next-day plan for {len(jobs)} symbols, one after the other"}

    # ── setup insights: daily report (also written by itself at 15:35) ──
    def report_build(self, body):
        path, rep = self.insights.build_report()
        return {"ok": True, "message": f"Daily report saved: reports/{os.path.basename(path)}", "report": rep}

    # ── actions: each calls the launcher's own handler on the Tk thread ──
    def set_controls(self, body):
        a = self.app

        def run():
            if "exchange" in body and body["exchange"] != a.exchange_var.get():
                a.exchange_var.set(body["exchange"])
                a._on_exchange_change()
            if "symbol" in body and str(body["symbol"]).strip().upper() != a.symbol_var.get():
                a.symbol_var.set(str(body["symbol"]).strip().upper())
                a._on_symbol_entered()
            if "expiry" in body and body["expiry"] != a.expiry_var.get():
                a.expiry_var.set(body["expiry"])
                a._on_expiry_selected()
            if "next_expiry" in body and body["next_expiry"] != a.next_exp_var.get():
                a.next_exp_var.set(body["next_expiry"])
                a._on_next_expiry_selected()
            if "use_next" in body:
                a.use_next_exp.set(bool(body["use_next"]))
                a._on_use_next_exp_toggled()   # updates which expiries may get orders
            if "strikes" in body:
                n = max(3, min(50, int(body["strikes"])))
                a.strikes_var.set(n)
                a.slbl.config(text=str(n))
        self.on_tk(run, timeout=30)
        return {"ok": True}

    def start(self, body=None):
        """START. Pressed on any symbol's page (or in the cockpit / ALL), it starts the live scanner of
        every symbol switched on, not only this one (AJ, 28 Dec: "one live scanner run on all symbols"):
        each other engine gets its own START ({"only": true}, so it does not pass it on again). A market
        that is closed or loading does not hold up the others. STOP still stops this page's symbol only."""
        if not (body or {}).get("auto"):
            claim_dhan_here("START")        # pressed on this computer: it holds the Dhan login now
        res = self._start_here()
        if not (body or {}).get("only"):
            if (res or {}).get("ok") or "already" in str((res or {}).get("error", "")):
                self.user_stopped = False
            start_peers()              # every other symbol too (each retries on its own while it loads)
            keep_peers_running(self)
            if not (res or {}).get("ok") and "already" in str((res or {}).get("error", "")):
                res = {"ok": True, "message": "Already running here; starting every other symbol too"}
        return res

    def _start_here(self):
        a = self.app

        def run():
            if launcher_pids():
                return {"ok": False, "error": LAUNCHER_MSG}
            if not a.expiry_var.get():
                return {"ok": False, "error": "Please select an expiry"}
            if getattr(a.top_start_btn, "_state", "normal") != "normal":
                return {"ok": False, "error": "The scanner is already starting or running"}
            a.start_feed()
            return {"ok": True}
        res = self.on_tk(run)
        if (res or {}).get("ok"):
            self.user_stopped = False
        return res

    def _strike_zones_state(self, sym, mtf):
        """Ticked zones and every zone's strike (S3 … R3) for 15M and 1H, for the Strike zones card."""
        m = self.m
        if not hasattr(m, "get_strike_zones"):
            return {}
        try:
            step = m.get_symbol_step(sym or "NIFTY", m.get_symbol_exchange(sym or "NIFTY")) or 50
        except Exception:
            step = 50
        out = {"zones": m.get_strike_zones(), "choices": list(m.STRIKE_ZONE_CHOICES), "strikes": {}}
        for tf, key in (("15M", "15-Min"), ("1H", "1-Hour")):
            piv = (mtf or {}).get(key) or {}
            out["strikes"][tf] = {z: int(round(float(piv[z]) / step) * step) for z in m.STRIKE_ZONE_CHOICES
                                  if piv.get(z)}
        return out

    def strike_zones(self, body):
        """Which index zones give the traded strikes: {"15M": {"CE": ["S2"], "PE": ["R2"]}, "1H": {...}}.
        The running feed re-picks and re-subscribes the strikes within seconds."""
        m = self.m
        want = {}
        for tf, sides in (body or {}).items():
            if tf in ("15M", "1H") and isinstance(sides, dict):
                want[tf] = {k: [str(z).upper() for z in v if str(z).upper() in m.STRIKE_ZONE_CHOICES]
                            for k, v in sides.items() if k in ("CE", "PE") and isinstance(v, list)}
        new = m.set_strike_zones(want)
        msg = " · ".join(f"{tf} CE {'+'.join(v['CE']) or 'none'} / PE {'+'.join(v['PE']) or 'none'}" for tf, v in new.items())
        return {"ok": True, "strike_zones": new, "message": f"Strike zones saved: {msg}. The running scanner picks the new strikes within seconds."}

    def entry_levels(self, body):
        """Entry level per side (CE / PE BUY: S1, S2, S1S2, OFF; SELL: R2, R1, R1R2, OFF). Applies to the next setup."""
        m = self.m
        want = {k: v for k, v in (body or {}).items() if k in m.ENTRY_LEVEL_CHOICES}
        bad = {k: v for k, v in want.items() if str(v).upper() not in m.ENTRY_LEVEL_CHOICES[k]}
        if bad:
            return {"ok": False, "error": f"Unknown entry level: {bad}"}
        new = m.set_entry_levels(want)
        names = {"S1S2": "S1 then S2", "R1R2": "R1 then R2", "OFF": "off"}
        msg = " · ".join(f"{k} {'BUY' if k != 'SELL' else ''} {names.get(v, v)}".replace("  ", " ") for k, v in new.items())
        return {"ok": True, "entry_levels": new, "message": f"Entry levels saved: {msg}. Applies from the next setup."}

    def catch_up(self, body):
        """Replay today's candles for the contracts asked for and record any trade the rules
        took (paper, CAUGHT UP). body: {"contracts": [{"type": "CE", "strike": 7550,
        "expiry": "15JAN2027", "levels": {"P": .., "S1": .., "S2": ..}}]}"""
        m = self.m
        sym = (os.getenv("PIVOT_SYMBOL") or self.app.symbol_var.get() or "NIFTY").strip().upper()
        out = []
        for c in (body or {}).get("contracts", []) or []:
            try:
                r = m.feed.catch_up_contract(sym, c.get("type"), c.get("strike"),
                                             c.get("expiry") or self.app.expiry_var.get(), levels=c.get("levels"))
            except Exception as e:
                r = {"result": "skip", "why": f"error: {e}"}
            out.append({"contract": f"{c.get('type')} {c.get('strike')}", **r})
        return {"ok": True, "results": out}

    def redo_exits(self, body=None):
        """Walk today's paper trades again with the SL kept at the LL / HH (Crude, AJ 28 Dec)."""
        sym = (os.getenv("PIVOT_SYMBOL") or self.app.symbol_var.get() or "NIFTY").strip().upper()
        try:
            return {"ok": True, "results": self.m.feed.redo_exits_ll(sym)}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def stop(self, body=None):
        """Stop live scanner. Pressed on any page it stops every symbol's live scanner (AJ, 28 Dec, chosen
        on the card: "STOP stops every symbol"), as START starts every symbol; each other engine gets
        {"only": true}. Each one is marked stopped by the user, so nothing starts it again by itself
        until START. Only the scanner: orders, LIVE / TEST and AUTO-TRADE are not touched (the cockpit's
        red STOP, which exits positions, is a separate button and stays per symbol)."""
        def run():
            self.app.stop_feed()
            return {"ok": True}
        self.user_stopped = True       # STOP pressed: nothing starts it again by itself
        res = self.on_tk(run)
        if not (body or {}).get("only"):
            stop_peers()
            if (res or {}).get("ok"):
                res = dict(res, message="Live scanner stopped on every symbol")
        return res

    def set_filters(self, body):
        a = self.app

        def run():
            if body.get("clear"):
                a._clear_dash_filters()
                self._current_expiry_only()
                return {"ok": True}
            for g in body.get("filters", {}) or {}:
                ticked = set(body["filters"][g] or [])
                for (grp, key), var in a.dash_filter_vars.items():
                    if grp == g:
                        var.set(key in ticked)
            if str(body.get("expiry_view", "")).upper() in self.EXPIRY_VIEWS:
                self.expiry_view = str(body["expiry_view"]).upper()
            self._current_expiry_only()
            if "show_plan" in body:
                a.show_plan_cols_var.set(bool(body["show_plan"]))
            a._on_dash_filter_changed()
            return {"ok": True}
        return self.on_tk(run)

    def auto_trade(self, body):
        eng = self.m.live_order_manager.engine
        if not body.get("on"):
            ok, msg = eng.set_auto(False)
            return {"ok": ok, "message": msg}
        if launcher_pids():
            return {"ok": False, "error": LAUNCHER_MSG}
        if not eng.connected:
            return {"ok": False, "error": f"{eng.status_msg}\n\nOpen ⚙ Settings → Broker to connect."}
        if not body.get("confirmed"):
            s = eng.settings
            tfs = " and ".join(t for t, on in (("15M", s["trade_15m"]), ("1H", s["trade_1h"])) if on) or "no"
            return {"ok": False, "confirm": (
                ("TEST MODE: orders are simulated on live prices, nothing goes to Dhan, "
                 if eng.test_mode else
                 f"Real orders will be sent to {self.m.BROKER_LABELS.get(eng.broker_name, eng.broker_name)} ")
                + f"for every {tfs} entry.\n\nLots per trade: {s['lots']}   Max trades/day: {s['max_trades']}   "
                f"Max loss/day: {('₹' + format(s['max_loss_rs'], ',')) if s['max_loss_rs'] else 'no loss limit'}\nSELL setups: {'traded' if s['take_sell_setups'] else 'skipped'}   "
                f"Stop-loss at broker: {'yes' if s['sl_at_broker'] else 'no'}\n\nTurn on auto-trading?")}
        ok, msg = eng.set_auto(True, confirmed=True)
        return {"ok": ok, "message": msg}

    def kill(self, body):
        eng = self.m.live_order_manager.engine
        n = sum(1 for p in list(eng.positions.values()) if p["state"] in ("OPENING", "OPEN"))
        if not body.get("confirmed"):
            return {"ok": False, "confirm": (f"Auto-trading goes OFF, pending orders are cancelled and "
                                             f"{n} open position(s) are exited at market.\n\nContinue?")}
        eng.kill()
        return {"ok": True, "message": "STOP sent: auto-trading off, open positions exiting"}

    # ── manual Dhan orders and exits ──
    def manual_order(self, body):
        """Manual entry from the dashboard: {type, strike, expiry, side, lots, order_type, price, sl, target}."""
        b = body or {}
        mgr = self.m.live_order_manager
        ok, msg, tid = mgr.manual_order(
            str(b.get("type", "")).upper(), b.get("strike"), str(b.get("expiry", "") or ""),
            symbol=str(b.get("symbol", "") or ""), side=str(b.get("side", "BUY")).upper(),
            lots=b.get("lots", 1), order_type=str(b.get("order_type", "LIMIT")).upper(),
            price=_f(b.get("price")), sl=_f(b.get("sl")), target=_f(b.get("target")),
            ltp=_f(b.get("ltp")), bid=_f(b.get("bid")), ask=_f(b.get("ask")))
        return {"ok": ok, "message": ("✅ " if ok else "") + msg, "error": "" if ok else msg, "id": tid}

    def order_mode(self, body):
        """LIVE (orders to Dhan) or TEST (simulated on live prices, nothing sent)."""
        eng = self.m.live_order_manager.engine
        test = bool((body or {}).get("test"))
        if test != eng.test_mode and not (body or {}).get("confirmed"):
            return {"ok": False, "confirm": (
                "BROKER OFF (TEST): every order (auto and manual) runs exactly like live, mid price, steps, "
                "SL order, exits, but is filled on live prices here. Nothing goes to Dhan. Live prices keep "
                "running.\n\nTest trades are kept apart from live ones. Auto-trade turns OFF when you switch. "
                "Refused while a real position is open: close it first."
                if test else
                "BROKER ON (LIVE): orders go to Dhan with real money. Auto-trade turns OFF when you switch; "
                "turn it on again when you are ready. If Dhan does not connect, orders stay in TEST.")}
        ok, msg = eng.set_test_mode(test)
        return {"ok": ok, "message": msg, "error": "" if ok else msg}

    def exit_position(self, body):
        tid = str((body or {}).get("id", ""))
        ok, msg = self.m.live_order_manager.exit_position(tid, "Manual exit")
        return {"ok": ok, "message": msg, "error": "" if ok else msg}

    def modify_position(self, body):
        b = body or {}
        val = lambda k: None if b.get(k) in (None, "") else _f(b.get(k))
        ok, msg = self.m.live_order_manager.modify_position(str(b.get("id", "")), sl=val("sl"),
                                                             target=val("target"), price=val("price"))
        return {"ok": ok, "message": msg, "error": "" if ok else msg}

    def level_source(self, body):
        a = self.app
        label = body.get("label", "")
        if label not in self.m.LEVEL_SOURCES.values():
            return {"ok": False, "error": "Unknown levels source"}

        def run():
            a.level_source_var.set(label)
            a._on_level_source_change()
        self.on_tk(run)
        return {"ok": True}

    def live_source(self, body):
        a = self.app
        label = body.get("label", "")
        if label not in getattr(self.m, "LIVE_SOURCES", {}).values() or not hasattr(a, "live_source_var"):
            return {"ok": False, "error": "Unknown live price source"}

        def run():
            a.live_source_var.set(label)
            a._on_live_source_change()
        self.on_tk(run)
        return {"ok": True, "message": f"Live prices: {label}"}

    def map_levels(self):
        self.on_tk(self.app._on_map_strike_levels_click)
        return {"ok": True, "message": "Mapping strike levels; the status line shows progress"}

    def ft_filter(self, body):
        v = body.get("value", "ALL")
        if v not in ("ALL", "15M Intraday", "1H Structure"):
            return {"ok": False, "error": "Unknown filter"}
        self.on_tk(lambda: self.app.ft_tf_filter_var.set(v))
        feed = self.m.feed
        feed.ft_timeframe_filter = v
        threading.Thread(target=feed.sync_forward_test_to_sheet, daemon=True).start()
        return {"ok": True}

    def gap_check(self):
        sym = self.snap.get("controls", {}).get("symbol") or "NIFTY"
        try:
            from eod_planner import detect_gap
            res = detect_gap(sym)
        except Exception as e:
            return {"ok": True, "title": "Gap Check", "message": f"Gap check info: {e}"}
        if not res:
            return {"ok": True, "title": f"{sym} Gap Detection", "message": "No gap data yet (available after 09:15)."}
        gt, gp = res.get("type", "NORMAL"), _f(res.get("gap_pct"))
        msg = f"{sym} Open Gap: {gp:+.2f}% ({gt})\n\n"
        if gt == "GAP_UP":
            msg += "Market opened higher -> Watch for R2 Rejection (SELL setups) first."
        elif gt == "GAP_DOWN":
            msg += "Market opened lower -> Watch for S2 Reclaim (BUY setups) first."
        else:
            msg += "Normal open -> All planned pivot levels are valid as-is."
        return {"ok": True, "title": f"{sym} Gap Detection", "message": msg, "gap": res}

    # ── next-day plan (same sources and rows as the launcher's Next-Day Plan window) ──
    def next_day_plan(self, mode="", inc_s3=True, refresh=False):
        m, feed = self.m, self.m.feed
        c = self.snap.get("controls", {})
        sym, exp = c.get("symbol") or "NIFTY", c.get("expiry") or ""
        cfg = m.EXCHANGE_CONFIG.get(next((k for k, v in m.EXCHANGE_CONFIG.items() if sym in v["symbols"]), "NFO"), {})
        step = cfg.get("steps", {}).get(sym, 50)
        mtf_all = feed.mtf_pivots or m.get_tv_multi_timeframe_pivots(sym)
        focus = feed.daily_focus or m.select_daily_4_focus_strikes(mtf_all, step)
        f15, f1h = focus.get("15M", {}), focus.get("1H", {})
        nd_plan = m.load_next_day_plan(sym) or {}
        if refresh:
            strikes_dict = feed.fetch_and_map_all_strikes(sym, exp, force_fetch=True) or {}
            cdata = {}
        else:
            cdata = m.read_json_file(m.STRIKE_PIVOT_NEXT_CACHE)
            if not (cdata.get("symbol") == sym and cdata.get("date", "") > datetime.now().strftime("%Y-%m-%d")):
                cdata = m.read_json_file(m.STRIKE_PIVOT_CACHE)
                strikes_dict = cdata.get("strikes", {}) or {}
            else:
                # After the close both caches hold the next session's levels; a strike the
                # session cache already has from the official daily candle wins over one the
                # next cache rebuilt from 1-minute candles (what TradingView shows is the official one)
                strikes_dict = dict(cdata.get("strikes", {}) or {})
                ses = m.read_json_file(m.STRIKE_PIVOT_CACHE)
                if ses.get("symbol") == sym and ses.get("date") == cdata.get("date"):
                    for t, v in (ses.get("strikes") or {}).items():
                        cur = strikes_dict.get(t)
                        if not isinstance(v, dict) or v.get("source") in m.ONE_MIN_SOURCES:
                            continue
                        if not cur or cur.get("source") in m.ONE_MIN_SOURCES:
                            strikes_dict[t] = v
            if not strikes_dict:
                strikes_dict = feed.fetch_and_map_all_strikes(sym, exp, force_fetch=False) or {}
        mode = mode or ("PLAN" if nd_plan.get("setups") else "15M")

        def strike_data(ot, stk):
            for s in strikes_dict.values():
                if (s.get("opt_type") == ot and int(_f(s.get("strike"))) == int(_f(stk))
                        and (not exp or s.get("expiry") == exp)):
                    return s
            return None

        def ltp_str(ot, stk):
            try:
                v = feed.get_strike_ltp(ot, int(_f(stk)), exp)
                if v <= 0:
                    sd = strike_data(ot, stk)
                    if sd:
                        v = _f(sd.get("prev_c") or sd.get("close") or sd.get("P"))
                return f"{v:.2f}" if v > 0 else "-"
            except Exception:
                return "-"

        def lv(sd):
            return [_fmt(sd.get(k)) if sd else "-" for k in ("S3", "S2", "S1", "P", "R1", "R2", "R3")]

        rows = []

        dkeys = deleted_strikes.active_keys()

        def add(vals, ot):
            _v = dict(zip(NEXT_DAY_COLS, [str(x) for x in vals]))
            if deleted_strikes.key(sym, _v.get("Expiry"), _v.get("Strike"), ot) in dkeys:
                return                          # deleted on the dashboard
            rows.append({"v": dict(zip(NEXT_DAY_COLS, [str(x) for x in vals])), "type": ot})

        def plan_setup_row(fg, stp, sd, ll, hh):
            ot = stp.get("type", "CE")
            add([fg, stp.get("setup") or f"{stp.get('side')} ({stp.get('calculated_level', '')})", ot,
                 stp.get("strike", 0), str(stp.get("expiry") or exp or ""), ltp_str(ot, stp.get("strike", 0)),
                 _fmt(stp.get("planned_ep") or stp.get("entry_price")), _fmt(stp.get("sl")), _fmt(ll), _fmt(hh),
                 _fmt(stp.get("target_1")), _fmt(stp.get("target_2")), _fmt(stp.get("target_3")),
                 _fmt(stp.get("target_4")), str(stp.get("rr", "-"))] + lv(sd), ot)

        if mode == "PLAN" and nd_plan.get("setups"):
            for stp in nd_plan.get("setups", []):
                sl = _f(stp.get("sl"))
                plan_setup_row(f"Plan ({stp.get('timeframe', 'Intraday')})", stp,
                               strike_data(stp.get("type", "CE"), stp.get("strike", 0)) or stp.get("levels"),
                               sl if stp.get("side") == "BUY" else 0, sl if stp.get("side") == "SELL" else 0)
        else:
            wanted = []
            if mode in ("15M", "BOTH"):
                wanted.append(("15M Intraday", f15))
            if mode in ("1H", "BOTH"):
                wanted.append(("1H Structure", f1h))
            if mode == "ALL":
                both = set(f15.get("all_4", [])) & set(f1h.get("all_4", []))
                items = sorted(strikes_dict.values(), key=lambda x: (_f(x.get("strike")), x.get("opt_type", "")))
                for it in items:
                    stk = it.get("strike", 0)
                    fg = ("⭐15M & ⏳1H" if stk in both else "⭐15M Intraday" if stk in set(f15.get("all_4", []))
                          else "⏳1H Structure" if stk in set(f1h.get("all_4", [])) else "All Mapped")
                    wanted.append((fg, {"_one": (it.get("opt_type", "CE"), stk)}))
            seen = set()
            for grp, f in wanted:
                if "_one" in f:
                    combos = [f["_one"]]
                else:
                    keys = ["CE1", "CE2"] + (["CE3"] if inc_s3 else []) + ["PE1", "PE2"] + (["PE3"] if inc_s3 else [])
                    combos = [(k[:2], f.get(k)) for k in keys if f.get(k)]
                for ot, stk in combos:
                    for role in ("★ BUY (S2 Reclaim)", "▼ SELL (R2 Reject)"):
                        if (grp, role, ot, stk) in seen:
                            continue
                        seen.add((grp, role, ot, stk))
                        sd = strike_data(ot, stk)
                        if not sd:
                            add([grp, role, ot, stk, exp, ltp_str(ot, stk)] + ["-"] * 9 + ["-"] * 7, ot)
                            continue
                        s3, s2, s1, p, r1, r2, r3 = (_f(sd.get(k)) for k in ("S3", "S2", "S1", "P", "R1", "R2", "R3"))
                        if "BUY" in role:
                            entry, sl = s2, (s3 if s3 > 0 else round(s2 * 0.90, 2))
                            t = (s1, p, r1, r2)
                            rr = f"{((t[1] - entry) / max(entry - sl, 0.5)):.1f}:1" if entry > sl else "-"
                        else:
                            entry, sl = r2, (r3 if r3 > 0 else round(r2 * 1.10, 2))
                            t = (r1, p, s1, s2)
                            rr = f"{((entry - t[1]) / max(sl - entry, 0.5)):.1f}:1" if sl > entry else "-"
                        add([grp, role, ot, stk, sd.get("expiry") or exp, ltp_str(ot, stk), _fmt(entry), _fmt(sl),
                             "-", "-"] + [_fmt(x) for x in t] + [rr] + lv(sd), ot)

        piv15 = nd_plan.get("levels_15m") or mtf_all.get("15-Min", {}) or {}
        piv1h = nd_plan.get("levels_1h") or mtf_all.get("1-Hour", {}) or {}
        return {
            "ok": True, "symbol": sym, "mode": mode, "modes": [{"key": k, "label": t} for k, t in NEXT_DAY_MODES],
            "session": nd_plan.get("target_trading_date") or nd_plan.get("generated_date") or cdata.get("date", datetime.now().strftime("%Y-%m-%d")),
            "status": nd_plan.get("status", "ACTIVE") if nd_plan else "LIVE CALCULATED",
            "ref_spot": _f(nd_plan.get("spot")),
            "piv15": {k: _f(piv15.get(k)) for k in ("S3", "S2", "S1", "P", "R1", "R2", "R3")},
            "piv1h": {k: _f(piv1h.get(k)) for k in ("S3", "S2", "S1", "P", "R1", "R2", "R3")},
            "focus_ce": (nd_plan.get("resistance") or {}).get("focus_ce", []),
            "focus_pe": (nd_plan.get("support") or {}).get("focus_pe", []),
            "columns": NEXT_DAY_COLS, "rows": rows,
            "deleted_strikes": deleted_strikes.active(),
        }

    # ── settings (same four tabs as the launcher's ⚙ Settings window) ──
    def settings(self):
        m = self.m
        eng = m.live_order_manager.engine
        brokers = {}
        for code, cls in m.ADAPTERS.items():
            keys = []
            for k in cls.env_keys:
                secret = k in cls.secret_keys
                cur = os.getenv(k, "") or ""
                keys.append({"key": k, "secret": secret, "saved": bool(cur), "value": "" if secret else cur})
            brokers[code] = {"label": m.BROKER_LABELS.get(code, code), "keys": keys}
        s = dict(eng.settings)
        return {"ok": True, "broker": eng.broker_name or s.get("broker"), "brokers": brokers,
                "status_msg": eng.status_msg, "connected": eng.connected, "auto": eng.auto_trade,
                "settings": s, "timeframes": list(m.TIMEFRAMES), "levels": list(m.ALL_LEVELS),
                "level_labels": dict(m.LEVEL_LABELS),
                "levels_on": sorted(m.tf_levels(x for x in str(s.get("levels", "")).split(","))),
                "trail_sl": m.trail_switch_on(), "switches": _switches()}

    def set_switch(self, body):
        """Options trading / Futures trading switches (Settings -> Orders, AJ 29 Dec). One file next
        to the app: every symbol's scanner and the futures watchlist read it within a second, and it
        stays after a restart. OFF = no new entries and no live-price connection once no trade of
        that kind is open; open trades keep their targets and SL until they close."""
        import trading_switches as ts
        kind = str((body or {}).get("kind") or "").lower()
        on = bool((body or {}).get("on"))
        if kind not in ts.KINDS:
            return {"ok": False, "message": "❌ unknown switch (options or futures)", "switches": _switches()}
        try:
            ts.set_switch(kind, on)
        except Exception as e:
            return {"ok": False, "message": f"❌ {e}", "switches": _switches()}
        label = ts.LABELS[kind]
        print(f"🔀 {label} switched {'ON' if on else 'OFF'} for every symbol")
        what = "options (every symbol)" if kind == "options" else "futures (the futures watchlist)"
        msg = (f"✅ {label} ON: new {what} entries allowed, live prices on."
               if on else f"✅ {label} OFF: no new {what} entries. Open trades keep their targets and SL "
                          "until they close; then its live-price connection closes too.")
        return {"ok": True, "on": on, "kind": kind, "message": msg, "switches": _switches()}

    def set_trail(self, body):
        """The trailing SL switch (Settings -> Orders). One file next to the app, so every running
        symbol's engine picks it up within a second, and it stays after a restart."""
        on = bool((body or {}).get("on"))
        try:
            self.m.set_trail_switch(on)
        except Exception as e:
            return {"ok": False, "on": self.m.trail_switch_on(), "message": f"❌ {e}"}
        print(f"🔒 Trailing SL switched {'ON' if on else 'OFF'} for every symbol")
        return {"ok": True, "on": on, "message": ("✅ Trailing SL ON for every symbol: T1 → SL to entry, T2 → T1, T3 → T2, T4 → T3."
                                              if on else "✅ Trailing SL OFF for every symbol: the SL stays the LL / HH (a SL that already moved stays where it is).")}

    def save_keys(self, body):
        m = self.m
        cls = m.ADAPTERS.get(body.get("broker", ""))
        if not cls:
            return {"ok": False, "error": "Unknown broker"}
        upd = {}
        for k in cls.env_keys:
            v = str((body.get("keys") or {}).get(k, "") or "").strip()
            if v or k not in cls.secret_keys:     # a blank secret keeps the saved one
                upd[k] = v
        m._write_env(upd)
        return {"ok": True}

    def broker_test(self, body):
        self.save_keys(body)
        eng = self.m.live_order_manager.engine
        sample = None
        try:
            sample = self.on_tk(self.app._sample_order_instrument)
        except Exception:
            pass
        ok, msg = eng.test_connection(body.get("broker"), sample)
        return {"ok": ok, "message": ("✅ " if ok else "❌ ") + msg}

    def broker_use(self, body):
        eng = self.m.live_order_manager.engine
        if eng.auto_trade:
            return {"ok": False, "message": "Turn auto-trading off before changing broker."}
        self.save_keys(body)
        ok, msg = eng.connect(body.get("broker"))
        return {"ok": ok, "message": ("✅ " if ok else "❌ ") + msg, "broker": eng.broker_name}

    def save_settings(self, body):
        allowed = {"lots", "lots_15m", "lots_1h", "entry_type", "limit_buffer_pct", "chase_after_s", "product",
                   "sl_at_broker", "sl_limit_gap_pct", "take_sell_setups", "trade_15m", "trade_1h",
                   "max_trades", "max_loss_rs", "max_order_value", "entry_cap_pct", "t5_runner", "levels", "opt_types", "strike_tf", "symbols", "strikes"}
        new = {k: v for k, v in (body or {}).items() if k in allowed}
        try:
            self.m.live_order_manager.engine.save_settings(new)
        except Exception as e:
            return {"ok": False, "message": f"❌ {e}"}
        return {"ok": True, "message": "✅ Saved. Applies to the next entry."}

    def strikes_preview(self, sel):
        """Today's strategy strikes and whether each gets real orders (the Strikes tab preview)."""
        m, feed = self.m, self.m.feed
        df = getattr(feed, "daily_focus", None) or {}
        focus = {"15M": feed.focus_15m or df.get("15M", {}) or {}, "1H": feed.focus_1h or df.get("1H", {}) or {}}
        sym = self.snap.get("controls", {}).get("symbol", "") or ""
        both = set(focus["15M"].get("all_4", [])) & set(focus["1H"].get("all_4", []))
        out = []
        for tf in m.TIMEFRAMES:
            f = focus[tf]
            items = []
            for stk in sorted(set(f.get("all_4", []))):
                lvs = m.strike_levels(stk, f)
                types = tuple(t for t, k in (f.get("buy_pairs") or []) if int(k) == stk) or ("CE", "PE")
                trade_tf = "15M / 1H" if stk in both else ("15M Intraday" if tf == "15M" else "1H Structure")
                for t in types:
                    why = m.strike_selection_reason(sel, {"Timeframe": trade_tf, "Type": t, "Symbol": sym, "Strike": stk},
                                                    {"levels": [f"{tf}:{x}" for x in lvs], "opt_type": t, "symbol": sym, "strike": stk})
                    items.append({"symbol": sym, "strike": stk, "type": t,
                                  "levels": "/".join(m.LEVEL_LABELS[x] for x in m.ALL_LEVELS if x in lvs) or "-",
                                  "ok": not why, "why": why})
            out.append({"tf": tf, "items": items})
        return {"ok": True, "groups": out}

    def recent_orders(self):
        eng = self.m.live_order_manager.engine
        return {"ok": True, "orders": list(reversed(list(eng.recent)[-20:]))}

    # ── mapped strikes management with expiry selection and single/multiple delete ──
    def mapped_strikes_get(self):
        try:
            from mapped_strikes_manager import mapped_strikes_mgr
            cfg = mapped_strikes_mgr.get_config()
            snap_ctrl = self.snap.get("controls", {})
            cur_exp = snap_ctrl.get("expiry") or ""
            next_exp = snap_ctrl.get("next_expiry") or ""
            all_exp = list(snap_ctrl.get("expiries") or [])
            exp_set = set(cfg.get("expiries", []))
            if cur_exp: exp_set.add(cur_exp)
            if next_exp: exp_set.add(next_exp)
            for e in all_exp:
                if e: exp_set.add(e)
            cfg["all_expiries"] = sorted(list(exp_set))
            cfg["current_expiry"] = cur_exp
            cfg["next_expiry"] = next_exp
            # Attach live prices if available from feed
            feed = self.m.feed
            for s in cfg.get("strikes", []):
                try:
                    ot = s.get("opt_type", "CE")
                    stk = int(float(s.get("strike", 0)))
                    exp = s.get("expiry") or cur_exp
                    s["ltp"] = feed.get_strike_ltp(ot, stk, exp) if feed else 0.0
                except Exception:
                    s["ltp"] = 0.0
            return {"ok": True, "config": cfg}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def mapped_strikes_add(self, body):
        try:
            from mapped_strikes_manager import mapped_strikes_mgr
            sym = body.get("symbol") or self.snap.get("controls", {}).get("symbol") or "NIFTY"
            strike = float(body.get("strike", 0))
            ot = body.get("opt_type", "BOTH")
            lots = int(body.get("lots", 1))
            exp = body.get("expiry") or ""
            note = body.get("note") or ""
            source = body.get("source") or "Manual"
            item = mapped_strikes_mgr.add_strike(sym, strike, ot, lots, source=source, notes=note, expiry=exp)
            return {"ok": True, "item": item, "config": mapped_strikes_mgr.get_config()}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def mapped_strikes_delete(self, body):
        try:
            from mapped_strikes_manager import mapped_strikes_mgr
            item_id = body.get("id") or body.get("strike_id") or ""
            ok = mapped_strikes_mgr.delete_strike(item_id)
            return {"ok": ok, "message": "Strike deleted" if ok else "Strike not found", "config": mapped_strikes_mgr.get_config()}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def mapped_strikes_delete_multiple(self, body):
        try:
            from mapped_strikes_manager import mapped_strikes_mgr
            ids = body.get("ids") or []
            if not isinstance(ids, list):
                ids = [ids]
            count = mapped_strikes_mgr.delete_strikes(ids)
            return {"ok": True, "count": count, "message": f"Deleted {count} strike(s)", "config": mapped_strikes_mgr.get_config()}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def mapped_strikes_delete_expiry(self, body):
        try:
            from mapped_strikes_manager import mapped_strikes_mgr
            exp = body.get("expiry") or ""
            sym = body.get("symbol") or None
            count = mapped_strikes_mgr.delete_strikes_by_expiry(exp, sym)
            return {"ok": True, "count": count, "message": f"Deleted {count} strike(s) for expiry {exp}", "config": mapped_strikes_mgr.get_config()}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def mapped_strikes_clear(self):
        try:
            from mapped_strikes_manager import mapped_strikes_mgr
            count = mapped_strikes_mgr.clear_strikes()
            return {"ok": True, "count": count, "message": f"Cleared {count} strike(s)", "config": mapped_strikes_mgr.get_config()}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def mapped_strikes_toggle(self, body):
        try:
            from mapped_strikes_manager import mapped_strikes_mgr
            enabled = bool(body.get("enabled", False))
            val = mapped_strikes_mgr.set_restricted_mode(enabled)
            return {"ok": True, "restricted_mode": val, "config": mapped_strikes_mgr.get_config()}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def mapped_strikes_save(self, body):
        try:
            from mapped_strikes_manager import mapped_strikes_mgr
            if "strikes" in body:
                mapped_strikes_mgr.data["strikes"] = body["strikes"]
            if "restrict_to_selected_only" in body:
                mapped_strikes_mgr.set_restricted_mode(bool(body["restrict_to_selected_only"]))
            if "default_lots" in body:
                mapped_strikes_mgr.set_default_lots(int(body["default_lots"]))
            mapped_strikes_mgr.save()
            return {"ok": True, "message": "Saved mapped strikes configuration", "config": mapped_strikes_mgr.get_config()}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def mapped_strikes_import_focus(self, body):
        try:
            from mapped_strikes_manager import mapped_strikes_mgr
            feed = self.m.feed
            c = self.snap.get("controls", {})
            sym = body.get("symbol") or c.get("symbol") or "NIFTY"
            exp = body.get("expiry") or c.get("expiry") or ""
            lots = int(body.get("lots") or mapped_strikes_mgr.data.get("default_lots", 1))
            f15 = feed.focus_15m or (feed.daily_focus or {}).get("15M", {}) or {}
            f1h = feed.focus_1h or (feed.daily_focus or {}).get("1H", {}) or {}
            count = mapped_strikes_mgr.import_from_focus(f15, f1h, symbol=sym, default_lots=lots, expiry=exp)
            return {"ok": True, "imported_count": count, "message": f"Imported {count} focus strike(s) for {exp or 'all'}", "config": mapped_strikes_mgr.get_config()}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ── main live dashboard strikes: delete (kept until restored) ──
    # Deletes are saved in deleted_strikes.json by deleted_strikes.py, so they survive the
    # snapshot refresh, a page reload and an app restart. A deleted strike is hidden from the
    # dashboard and the next-day plan, and the strategy takes no new entry on it. Open trades
    # are not touched. ↺ Restore (one or all) brings strikes back.
    @staticmethod
    def _excluded_list():
        return [f"{d['symbol']}|{d['strike']}|{d['type']}|{d['expiry']}" for d in deleted_strikes.active()]

    def _sym(self, body=None):
        return ((body or {}).get("symbol") or (self.snap.get("controls") or {}).get("symbol") or "NIFTY")

    def _done(self, msg, **extra):
        try:
            self.on_tk(self.app._refresh_display)
        except Exception:
            pass
        print(f"[DELETED STRIKES] {msg}")
        return {"ok": True, "message": msg, "excluded": self._excluded_list(), **extra}

    def strikes_delete(self, body):
        sym, stk, ot, exp = self._sym(body), body.get("strike", 0), body.get("opt_type") or body.get("type", ""), body.get("expiry", "")
        r = deleted_strikes.delete([{"symbol": sym, "strike": stk, "type": ot, "expiry": exp}])
        if not r["added"] and not deleted_strikes.is_deleted(sym, ot, stk, exp):
            return {"ok": False, "error": f"Could not delete {stk} {ot}: strike or type missing"}
        return self._done(f"Deleted strike {deleted_strikes._norm_strike(stk)} {ot} ({exp or 'ALL'})",
                          key=deleted_strikes.key(sym, exp, stk, ot))

    def strikes_delete_multiple(self, body):
        items = [{"symbol": s.get("symbol") or self._sym(), "strike": s.get("strike", 0),
                  "type": s.get("opt_type") or s.get("type", ""), "expiry": s.get("expiry", "")}
                 for s in body.get("strikes", [])]
        r = deleted_strikes.delete(items)
        return self._done(f"Deleted {r['added']} strike(s)", count=r["added"])

    def strikes_delete_expiry(self, body):
        exp = str(body.get("expiry", "")).strip().upper()
        if not exp or exp == "ALL":
            return {"ok": False, "error": "Please select a specific expiry date to delete"}
        sym = self._sym(body)
        items = [{"symbol": sym, "strike": (r.get("v") or {}).get("Strike"), "type": (r.get("v") or {}).get("Type"),
                  "expiry": exp}
                 for r in self.live_state().get("rows", [])
                 if str((r.get("v") or {}).get("Expiry", "")).strip().upper() == exp]
        r = deleted_strikes.delete(items)
        return self._done(f"Deleted {r['added']} strike(s) of expiry {exp}", count=r["added"])

    def strikes_regenerate(self, body):
        """↻ Regenerate: bring every deleted strike back and rebuild today's strike levels."""
        r = deleted_strikes.restore(None)
        try:
            self.on_tk(self.app._on_map_strike_levels_click)
            msg = f"Restored {r['restored']} deleted strike(s); rebuilding strike levels (the status line shows progress)"
        except Exception as e:
            msg = f"Restored {r['restored']} deleted strike(s); level rebuild not started: {e}"
        return self._done(msg, restored=r["restored"])

    def strikes_restore(self, body):
        if body.get("all"):
            r = deleted_strikes.restore(None)
            return self._done(f"Restored all {r['restored']} deleted strike(s)", restored=r["restored"])
        key = body.get("key", "")
        if "|" in key:                         # the page's own "SYM|STRIKE|TYPE|EXPIRY" key
            sym, stk, ot, exp = (key.split("|") + ["", "", "", ""])[:4]
            key = deleted_strikes.key(sym, exp, stk, ot)
        elif not key:
            key = deleted_strikes.key(self._sym(body), body.get("expiry", ""), body.get("strike", 0),
                                      body.get("opt_type") or body.get("type", ""))
        r = deleted_strikes.restore([key])
        return self._done(f"Restored {r['restored']} strike(s)", restored=r["restored"])


def _make_handler(dash):
    class Handler(BaseHTTPRequestHandler):
        server_version = "GlassDashboard/1.0"

        def log_message(self, *a):      # keep the launcher's terminal quiet
            pass

        def _send(self, code, body, ctype="application/json; charset=utf-8"):
            data = body if isinstance(body, bytes) else json.dumps(body, default=str).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _local_only(self):
            # Browsers send Origin on cross-site POSTs; only accept our own page.
            origin = self.headers.get("Origin")
            if origin and urlparse(origin).hostname not in ("127.0.0.1", "localhost"):
                self._send(403, {"ok": False, "error": "Forbidden"})
                return False
            return True

        def do_GET(self):
            u = urlparse(self.path)
            q = {k: v[-1] for k, v in parse_qs(u.query).items()}
            try:
                if u.path == "/api/state":
                    return self._send(200, dash.live_state())
                if u.path == "/api/next-day-plan":
                    return self._send(200, dash.next_day_plan(q.get("mode", ""), q.get("s3", "1") == "1",
                                                              q.get("refresh") == "1"))
                if u.path == "/api/settings":
                    return self._send(200, dash.settings())
                if u.path == "/api/mapped-strikes":
                    return self._send(200, dash.mapped_strikes_get())
                if u.path == "/api/orders/recent":
                    return self._send(200, dash.recent_orders())
                if u.path == "/api/report":
                    return self._send(200, dash.report(q))
                if u.path == "/api/health":
                    return self._send(200, {"ok": True, "started": STARTED_AT.isoformat(timespec="seconds"), "started_ts": STARTED_TS,
                                            "autostart": os.getenv("GLASS_AUTOSTART") == "1",
                                            "symbol": (os.getenv("PIVOT_SYMBOL") or "NIFTY").strip().upper()})
                if u.path == "/api/markets":
                    return self._send(200, markets_info())
                if u.path == "/api/platform":
                    return self._send(200, dash.platform_state(full=parse_qs(u.query).get("full", [""])[0] == "1"))
                if u.path == "/api/upcoming":
                    return self._send(200, dash.upcoming())
                if u.path == "/api/platform/scanners":
                    return self._send(200, dash.platform_scanners())
                if u.path == "/api/platform/upcoming":
                    return self._send(200, dash.platform_upcoming())
                if u.path == "/api/futures":
                    return self._send(200, dash.futures_state())
                if u.path == "/api/candles":
                    return self._send(200, dash.candles(q))
                return self._static(u.path)
            except (BrokenPipeError, ConnectionResetError):
                return          # the page was closed or reloaded mid-reply: nothing to report
            except Exception as e:
                traceback.print_exc()
                try:
                    return self._send(500, {"ok": False, "error": str(e)})
                except (BrokenPipeError, ConnectionResetError):
                    return

        def do_POST(self):
            if not self._local_only():
                return
            u = urlparse(self.path)
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}") if n else {}
            except Exception:
                return self._send(400, {"ok": False, "error": "Bad JSON"})
            routes = {
                "/api/controls": lambda: dash.set_controls(body),
                "/api/start": lambda: dash.start(body),
                "/api/catch-up": lambda: dash.catch_up(body),
                "/api/redo-exits": lambda: dash.redo_exits(body),
                "/api/stop": lambda: dash.stop(body),
                "/api/filters": lambda: dash.set_filters(body),
                "/api/entry-levels": lambda: dash.entry_levels(body),
                "/api/strike-zones": lambda: dash.strike_zones(body),
                "/api/auto-trade": lambda: dash.auto_trade(body),
                "/api/kill": lambda: dash.kill(body),
                "/api/orders/manual": lambda: dash.manual_order(body),
                "/api/orders/exit": lambda: dash.exit_position(body),
                "/api/orders/mode": lambda: dash.order_mode(body),
                "/api/orders/modify": lambda: dash.modify_position(body),
                "/api/level-source": lambda: dash.level_source(body),
                "/api/live-source": lambda: dash.live_source(body),
                "/api/map-levels": dash.map_levels,
                "/api/ft-filter": lambda: dash.ft_filter(body),
                "/api/gap-check": dash.gap_check,
                "/api/settings/keys": lambda: dash.save_keys(body),
                "/api/settings/test": lambda: dash.broker_test(body),
                "/api/settings/use": lambda: dash.broker_use(body),
                "/api/settings/save": lambda: dash.save_settings(body),
                "/api/settings/trail": lambda: dash.set_trail(body),
                "/api/settings/switch": lambda: dash.set_switch(body),
                "/api/settings/strikes-preview": lambda: dash.strikes_preview(body),
                "/api/mapped-strikes/add": lambda: dash.mapped_strikes_add(body),
                "/api/mapped-strikes/delete": lambda: dash.mapped_strikes_delete(body),
                "/api/mapped-strikes/delete-multiple": lambda: dash.mapped_strikes_delete_multiple(body),
                "/api/mapped-strikes/delete-expiry": lambda: dash.mapped_strikes_delete_expiry(body),
                "/api/mapped-strikes/clear": dash.mapped_strikes_clear,
                "/api/mapped-strikes/toggle": lambda: dash.mapped_strikes_toggle(body),
                "/api/mapped-strikes/save": lambda: dash.mapped_strikes_save(body),
                "/api/mapped-strikes/import-focus": lambda: dash.mapped_strikes_import_focus(body),
                "/api/strikes/delete": lambda: dash.strikes_delete(body),
                "/api/strikes/delete-multiple": lambda: dash.strikes_delete_multiple(body),
                "/api/strikes/delete-expiry": lambda: dash.strikes_delete_expiry(body),
                "/api/strikes/restore": lambda: dash.strikes_restore(body),
                "/api/strikes/regenerate": lambda: dash.strikes_regenerate(body),
                "/api/report/build": lambda: dash.report_build(body),
                "/api/platform/change": lambda: dash.platform_change(body),
                "/api/platform/generate-all": lambda: dash.generate_all(body),
                "/api/dhan/take-over": lambda: dash.dhan_take_over(body),
                "/api/platform/entry-levels": lambda: dash.platform_entry_levels(body),
                "/api/next-day/build": lambda: dash.next_day_build(body),
                "/api/platform/map-levels": lambda: dash.platform_map_levels(body),
                "/api/futures/change": lambda: dash.futures_change(body),
                "/api/futures/generate": lambda: dash.futures_generate(body),
            }
            fn = routes.get(u.path)
            if not fn:
                return self._send(404, {"ok": False, "error": "Not found"})
            try:
                return self._send(200, fn())
            except (BrokenPipeError, ConnectionResetError):
                return          # the page was closed or reloaded mid-reply: nothing to report
            except Exception as e:
                traceback.print_exc()
                try:
                    return self._send(500, {"ok": False, "error": str(e)})
                except (BrokenPipeError, ConnectionResetError):
                    return

        def _static(self, path):
            rel = "index.html" if path in ("", "/") else path.lstrip("/")
            full = os.path.realpath(os.path.join(WEB_DIR, rel))
            if not full.startswith(os.path.realpath(WEB_DIR) + os.sep) or not os.path.isfile(full):
                return self._send(404, {"ok": False, "error": "Not found"})
            with open(full, "rb") as f:
                data = f.read()
            return self._send(200, data, STATIC_TYPES.get(os.path.splitext(full)[1], "application/octet-stream"))
    return Handler


MARKET_LABELS = {"CRUDEOIL": "CRUDE OIL"}


def write_entry_levels_file(m, symbol: str, levels: dict, only_new: bool = False) -> bool:
    """Save entry levels in another symbol's own folder (instances/<SYMBOL>/entry_levels.json), in the
    format its engine writes; other keys in the file are kept. only_new: leave an existing file alone."""
    import platform_symbols as ps
    try:
        d = ps.engine_env({"symbol": symbol})["PIVOT_DATA_DIR"]
        folder = d if os.path.isabs(d) else os.path.join(getattr(m, "BASE_DIR", os.getcwd()), d)
        path = os.path.join(folder, "entry_levels.json")
        if only_new and os.path.exists(path):
            return False
        cur = {}
        try:
            with open(path) as fh:
                cur = json.load(fh) or {}
        except Exception:
            cur = {}
        new = {**(cur if isinstance(cur, dict) else {}),
               **{k: str(v).upper() for k, v in levels.items() if k in m.ENTRY_LEVEL_CHOICES},
               "v": getattr(m, "ENTRY_LEVELS_VERSION", 2), "split": True}
        os.makedirs(folder, exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w") as fh:
            json.dump(new, fh, indent=1)
        os.replace(tmp, path)
        return True
    except Exception as e:
        print(f"[PLATFORM] could not save {symbol}'s entry levels: {e}")
        return False


def platform_peers() -> list:
    """The other markets of the platform, from platform_symbols.json when glass_server.py runs the
    platform (GLASS_PLATFORM=1, every engine: a symbol added later shows at once), else GLASS_PEERS."""
    if os.getenv("GLASS_PLATFORM") == "1":
        try:
            import platform_symbols as ps
            me = (os.getenv("PIVOT_SYMBOL") or ps.MAIN_SYMBOL).strip().upper()
            return ps.peers_for(ps.load(), int(os.getenv("GLASS_MAIN_PORT") or ps.MAIN_PORT), me=me)
        except Exception as e:
            print(f"[PLATFORM] symbol list note: {e}")
    try:
        return [p for p in json.loads(os.getenv("GLASS_PEERS", "[]") or "[]") if isinstance(p, dict) and p.get("url")]
    except ValueError:
        return []


def dhan_token_dir() -> str:
    return os.getenv("PIVOT_TOKEN_DIR") or BASE_DIR


def claim_dhan_here(why="START"):
    try:
        from brokers.dhan import claim_dhan_login
        claim_dhan_login(dhan_token_dir(), why)
    except Exception as e:
        print(f"[DHAN] claim note: {e}")


def plain_data_reason(why: str) -> str:
    """The candle sources' errors in plain words, with what to do (AJ, 29 Dec: "waiting for levels of
    7 strike(s)" while both logins failed). The original text follows in brackets."""
    w = str(why or "")
    if not w:
        return ""
    up, out = w.upper(), []
    if "STEPPED ASIDE" in up:
        out.append("Dhan login is in use on another computer: this one stepped aside. Press Take over Dhan here "
                   "(Scanners strip) to generate on this computer")
    if "STEPPED ASIDE" not in up and any(k in up for k in ("DH-901", "DH-906", "CANCELLED BY ANOTHER", "KEEPS CANCELLING", "DHAN LOGIN FAILED",
                             "ANOTHER PART OF THE APP", "ONCE EVERY 2 MINUTES")):
        out.append("Dhan login cancelled by another Dhan login (another computer or copy of the app with the same "
                   "Dhan account, or web.dhan.co): Dhan keeps only the newest token. Run the app on one computer only")
    if any(k in up for k in ("AG8004", "INVALID API KEY", "AG8001")):
        out.append("Angel One refuses the API key (AG8004): check the key is active and its static IP in the "
                   "SmartAPI dashboard")
    if "NOT COMPLETE YET" in up:
        out.append("today's candle is not complete yet")
    if "DATA PLAN" in up or "DH-902" in up:
        out.append("Dhan historical data needs its data plan")
    return (". ".join(out) + f" [{w[:160]}]") if out else w


def scanner_status(st, phase="session", close=None) -> dict:
    """One engine's scanner: running or not, and the reason in plain words (pure, tested)."""
    if not st or st.get("_error"):
        return {"running": False, "status": "starting",
                "reason": "its engine is still starting (login, instrument list)" if (st or {}).get("_error") != "not answering"
                else "its engine is not answering"}
    if st.get("feed_running") or st.get("stop_enabled"):
        why = "running" if phase in ("session", "before") else "running (market closed: last prices, no new trades)"
        return {"running": True, "status": "running", "reason": why}
    if st.get("launcher_running"):
        return {"running": False, "status": "blocked", "reason": "the old Python launcher is running: close it"}
    if st.get("user_stopped"):
        return {"running": False, "status": "stopped", "reason": "stopped with STOP on its page; START starts it again"}
    if not st.get("ready") or not (st.get("controls") or {}).get("expiry"):
        return {"running": False, "status": "loading", "reason": "loading (login, expiry); it starts once loaded"}
    if phase == "holiday":
        return {"running": False, "status": "closed", "reason": "no session today (weekend or holiday)"}
    if phase == "closed":
        return {"running": False, "status": "closed",
                "reason": f"market closed for today{f' at {close:%H:%M}' if close else ''}; START still maps it (last prices)"}
    if phase == "before":
        at = os.getenv("GLASS_AUTOSTART_AT", "09:00") or "09:00"
        return {"running": False, "status": "waiting",
                "reason": f"before the session: starts by itself at {at}, or press START" if os.getenv("GLASS_AUTOSTART") == "1"
                else "before the session: press START (or run start_today.command)"}
    return {"running": False, "status": "off", "reason": "not started: press START"}


def stop_peers():
    """STOP on any page also stops every other symbol's live scanner ({"only": true}, not passed on
    again). Sent to all at once; an engine that is down or still starting has nothing to stop."""
    def run(p):
        import urllib.request
        url = p["url"].rstrip("/") + "/api/stop"
        try:
            req = urllib.request.Request(url, data=b'{"only": true}', method="POST",
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=40) as r:
                res = json.loads(r.read() or b"{}")
            print(f"[STOP] {p.get('label', url)}: {'stopped too' if res.get('ok') else res.get('error', '')}")
        except Exception as e:
            print(f"[STOP] {p.get('label', url)}: not reached ({str(e)[:80]})")
    th = [threading.Thread(target=run, args=(p,), daemon=True) for p in platform_peers()]
    for t in th:
        t.start()
    for t in th:
        t.join(45)


def start_peers(tries: int = 90, wait_s: float = 10.0):
    """START on any symbol's dashboard also starts every other symbol's engine (GLASS_PEERS): no
    separate START per symbol. Each peer gets {"only": true}, so it does not pass START on again. Retried while that engine is still loading (no expiry yet); a peer that is
    already running is left as it is. GLASS_START_PEERS=0 turns it off."""
    if os.getenv("GLASS_START_PEERS", "1") == "0":
        return
    peers = platform_peers()

    def run(p):
        import urllib.request
        url = p["url"].rstrip("/") + "/api/start"
        for i in range(tries):
            try:
                req = urllib.request.Request(url, data=b'{"only": true}', method="POST",
                                             headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=40) as r:
                    res = json.loads(r.read() or b"{}")
            except Exception as e:
                res = {"ok": False, "error": str(e)}
            err = str(res.get("error", ""))
            if res.get("ok") or "already" in err:
                print(f"[START] {p.get('label', url)}: {'started too' if res.get('ok') else 'already running'}")
                return
            if i == tries - 1:
                print(f"[START] {p.get('label', url)} did not start: {err[:120]}")
            time.sleep(wait_s)

    for p in peers:
        threading.Thread(target=run, args=(p,), daemon=True).start()


_KEEPER = {"on": False}


def _switches() -> dict:
    try:
        import trading_switches as ts
        st = ts.state()
        return {"options": st["options"], "futures": st["futures"]}
    except Exception:
        return {"options": True, "futures": True}


def keep_peers_running(dash, every_s: float = 30.0):
    """While NIFTY's scanner runs, the Crude Oil engine runs too (AJ, 28 Dec: after the 11:15
    update its engine came back but was never started, so no Crude entries all afternoon). Every
    30 s: a peer that is up but not running, and was not stopped with its own STOP, is started.
    GLASS_START_PEERS=0 turns it off."""
    if _KEEPER["on"] or os.getenv("GLASS_START_PEERS", "1") == "0":
        return
    _KEEPER["on"] = True
    peers = platform_peers()

    def nifty_running():
        try:
            return bool(dash.m.feed.running)
        except Exception:
            return False

    def run():
        import urllib.request
        while True:
            time.sleep(every_s)
            if not nifty_running():
                continue
            for p in platform_peers():          # symbols added on the dashboard join within 30 s
                base = p["url"].rstrip("/")
                try:
                    with urllib.request.urlopen(base + "/api/state", timeout=15) as r:
                        st = json.loads(r.read() or b"{}")
                except Exception:
                    continue          # the Crude engine is still loading or restarting
                if not st.get("ready") or st.get("stop_enabled") or st.get("user_stopped") \
                        or not st.get("start_enabled") or not (st.get("controls") or {}).get("expiry"):
                    continue
                try:
                    req = urllib.request.Request(base + "/api/start", data=b'{"only": true, "auto": true}', method="POST",
                                                 headers={"Content-Type": "application/json"})
                    with urllib.request.urlopen(req, timeout=40) as r:
                        res = json.loads(r.read() or b"{}")
                    print(f"[START] {p.get('label', base)} was not running: "
                          f"{'started' if res.get('ok') else res.get('error', '')}")
                except Exception as e:
                    print(f"[START] {p.get('label', base)}: start failed ({str(e)[:80]})")

    threading.Thread(target=run, name="keep-peers", daemon=True).start()


def markets_info():
    """The markets in this dashboard (NIFTY on 8780, Crude Oil on 8781, started together by
    glass_server.py) for the switch in the header. GLASS_PEERS lists the other one(s) as
    [{"label": ..., "url": ..., "order": n}]."""
    me = (os.getenv("PIVOT_SYMBOL") or "NIFTY").strip().upper()
    label = MARKET_LABELS.get(me, me)
    peers = platform_peers()
    order = 1 if me == "CRUDEOIL" else 0
    try:
        import platform_symbols as ps
        rows = ps.load()
        order = ps.order_of(rows, me) if me != "NIFTY" else 0
        label = ps.label(me) if me != "NIFTY" else label
    except Exception:
        pass
    mine = {"label": label, "url": "", "active": True, "order": order}
    rows = [mine] + [dict(p, active=False) for p in peers if isinstance(p, dict) and p.get("url")]
    rows.sort(key=lambda r: r.get("order", 9))
    return {"ok": True, "self": label, "markets": rows, "symbol": me,
            "platform": me == "NIFTY" and os.getenv("GLASS_PLATFORM") == "1"}


def start(app, module, port=None):
    """Serve the glass dashboard for a ControlPanel. Returns the server, or None when off or the port is busy."""
    if port is None:
        try:
            port = int(os.getenv("GLASS_DASHBOARD_PORT", DEFAULT_PORT))
        except ValueError:
            port = DEFAULT_PORT
    if not port:
        print("[GLASS] Glass dashboard turned off (GLASS_DASHBOARD_PORT=0)")
        return None
    dash = GlassDashboard(app, module)
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", port), _make_handler(dash))
        _orig_err = srv.handle_error

        def _quiet_err(request, client_address, _orig=_orig_err):
            if isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError)):
                return          # browser closed the connection: no traceback in the log
            _orig(request, client_address)
        srv.handle_error = _quiet_err
    except OSError as e:
        print(f"[GLASS] ⚠️ Port {port} is busy ({e}). Is the glass dashboard already running? "
              f"Set GLASS_DASHBOARD_PORT to use another port.")
        return None
    srv.daemon_threads = True
    srv.dash = dash
    dash.start_snapshots()
    dash.start_candles()
    try:
        dash.insights = insights_runner.InsightsRunner(dash, module)
        dash.insights.start()
    except Exception as e:
        print(f"[GLASS] ⚠️ Setup insights not started: {e}")
    threading.Thread(target=srv.serve_forever, name="glass-dashboard", daemon=True).start()
    print(f"[GLASS] ✨ Glass dashboard: http://127.0.0.1:{port}/")
    return srv
