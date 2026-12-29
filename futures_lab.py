#!/usr/bin/env python3
"""
futures_lab.py: the futures watchlist's one light process (AJ, 28 Dec). TEST only.

Every future on the watchlist (futures_watch.py, set on the dashboard) runs here with the same
strategy code the option engines use, unchanged, on the future's own price:

  * levels: the future's daily Fibonacci pivots (P, S1-S3, R1-R3) from its previous session's
    official daily candle, Dhan first and Angel One as the backup, rebuilt from 1-minute candles
    while the daily candle is not out yet (the same rules as an option strike's levels)
  * BUY:  StrategyStrikeState in BUY mode (sweep of the BUY level, LL, reclaim, fast reclaim,
          confirmation candle, retest, no chase, far-entry skip); SL = LL; targets up the ladder
  * SELL: StrategyStrikeState in SELL mode (sweep of the SELL level, HH, rejection ...); SL = HH
  * exits: ForwardTestTracker (SL, T1-T5, 5-lot exit from 29 Dec, one re-entry after an SL,
          square-off before the close of the future's own exchange), its trade file is the record

No option chain, no order engine, no Google Sheet: one price per future from the shared Dhan
socket (feed_hub.py, the same login and socket as NIFTY), so tens of futures fit in one process.
Nothing is ever sent to a broker (every tracker is paper_only).

glass_server.py starts it when the watchlist has a future and stops it when it is empty.
    FUTURES_LAB_PORT (default 8790): its JSON state on http://127.0.0.1:<port>/state
"""
import json
import os
import queue
import sys
import threading
import time
import traceback
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)
os.environ.setdefault("PIVOT_DATA_DIR", "futures_lab")      # the engine module's own files stay apart
os.environ.setdefault("PIVOT_SHEET_SUFFIX", "FUT")
os.environ.pop("PIVOT_SYMBOL", None)

import futures_watch as fw   # noqa: E402

TYPE = "FUT"                  # Type of a future's trade rows (Strike 0)
TIMEFRAME = "FUT Daily"       # Timeframe of a future's trade rows: the future's own daily pivots
LEVEL_RETRY_S = 60            # a future without levels is retried every minute
ONE_MIN_RECHECK_S = 900       # levels rebuilt from 1-minute candles: look for the official candle again


class FutureRow:
    """One future on the watchlist: its contract, levels, live price, two setups and its tracker."""

    def __init__(self, lab, symbol, contract):
        m = lab.m
        self.lab, self.m, self.symbol, self.c = lab, m, symbol, contract
        self.ex = contract["exchange"]
        self.key = (lab.seg_of(contract["exchange_type"]), contract["token"])
        self.dir = os.path.join(lab.lab_dir, symbol)
        os.makedirs(self.dir, exist_ok=True)
        self.tracker = m.ForwardTestTracker(os.path.join(self.dir, "forward_test_trades.csv"))
        self.tracker.paper_only = True                     # TEST only: never an order
        self.tracker.set_allowed_expiries([contract["expiry"]])
        self.piv, self.piv_src, self.piv_day, self.piv_at, self.piv_err = None, "", "", 0.0, ""
        self.raw = None              # exact pivots (self.piv: the same on the future's tick)
        self.flat = False            # every level the same price: not traded
        self.tpiv, self.off, self.bands = None, 0.0, ""
        self.live = {}
        self.prev_close = 0.0
        self.last_tick = 0.0
        self.day = None
        self.st_buy = self.st_sell = None
        self.new_states(datetime.now())

    def set_levels(self, piv, bands):
        """The future's levels on its own price tick (prices that can really trade; the exact levels
        stay in self.raw), and the same levels in the setups' price space (futures_watch.level_offset).
        The offset is a whole number of ticks, so a level moved into the setups' space and back stays
        on the tick."""
        tick = self.c.get("tick") or 0.05
        self.raw, self.bands = dict(piv), bands
        self.piv = {k: v for k, v in self.m.tick_levels(piv, tick).items() if k not in ("raw", "tick")}
        self.off = round(round(fw.level_offset(piv, bands) / tick) * tick, 4)
        self.tpiv = {k: (round(v - self.off, 4) if k in self.m.StrategyStrikeState._LOCK_KEYS else v)
                     for k, v in self.piv.items()}
        lv = [float(self.piv[k]) for k in ("S3", "R3") if k in self.piv]
        # a candle with high = low (the contract did not really trade that day, e.g. a thin BSE stock
        # future): every level is the same price, so there is nothing to trade on
        self.flat = len(lv) == 2 and abs(lv[1] - lv[0]) < tick

    def to_setup(self, px):
        return round(px - self.off, 4) if px else 0.0

    def to_price(self, v):
        return self.m.tick_px(v + self.off, tick=self.c.get("tick") or 0.05) if v else 0.0

    def flat_note(self):
        return ("not traded: every level is the same price (that day's candle has high = low, the contract hardly traded)"
                if getattr(self, "flat", False) else "")

    def plan(self, buy, sell):
        """The planned orders on this future's levels, worked out in the setups' price space (as the
        live setups do: with RANGE bands the T5 extension is a share of the range, not 5% of the
        price) and turned back into the future's own prices on its tick."""
        if not self.tpiv or getattr(self, "flat", False):
            return []
        out = []
        for o in fw.plan_orders(self.tpiv, buy, sell, 0.0001):
            o = dict(o, entry=self.to_price(o["entry"]), sl=self.to_price(o["sl"]),
                     targets=[self.to_price(t) if t else 0.0 for t in o["targets"]])
            out.append(o)
        return out

    def new_states(self, now):
        """Fresh BUY / SELL setups (start, a new day): each picks up today's trade from the tracker."""
        m, exp = self.m, self.c["expiry"]
        self.day = now.date()
        self.st_buy = m.StrategyStrikeState(TYPE, 0, expiry=exp, mode="BUY")
        self.tracker.seed_state(self.st_buy, self.symbol)
        self.st_sell = m.StrategyStrikeState(TYPE, 0, expiry=exp, mode="SELL")
        self.tracker.seed_state(self.st_sell, self.symbol)


class FuturesLab:
    def __init__(self, m, lab_dir=None, feed_factory=None):
        self.m = m
        self.lab_dir = lab_dir or fw.LAB_DIR
        os.makedirs(self.lab_dir, exist_ok=True)
        self.rows = {}               # symbol -> FutureRow
        self.by_key = {}             # (feed segment, token) -> symbol
        self.missing = {}            # symbol -> why it is not running (no future in the list ...)
        self.watch = fw.load(self.lab_dir)
        self.q = queue.Queue()
        self.lock = threading.RLock()
        self.feed = None
        self.feed_state, self.feed_note = "starting", ""
        self.feed_factory = feed_factory
        self.running = True
        self._subscribed = set()
        self.alerts = m.AlertManager(os.path.join(self.lab_dir, "alerts_history.csv"))
        self._patch_engine()

    # ── the engine module, in this process only ──
    def _patch_engine(self):
        """The strategy reads its BUY / SELL level and price tick through module functions. In this
        process (futures only) they answer with the futures watchlist's levels and each future's
        own tick. The option engines run in their own processes and are not touched."""
        m, lab = self.m, self
        orig_tick = m.price_tick

        def entry_level(side):
            return lab.watch["sell"] if str(side).upper() == "SELL" else lab.watch["buy"]

        def price_tick(symbol="", exchange=""):
            r = lab.rows.get(str(symbol or "").upper())
            return r.c["tick"] if r else orig_tick(symbol, exchange)
        m.entry_level = entry_level
        m.sell_enabled = lambda: lab.watch["sell"] != "OFF"
        m.price_tick = price_tick

    @staticmethod
    def seg_of(exchange_type):
        from dhan_data import EXCHANGE_TYPE_TO_SEG
        return EXCHANGE_TYPE_TO_SEG.get(exchange_type, "NSE_FNO")

    # ── watchlist ──
    def contract_for(self, symbol):
        df = self.m.Session.scrip_df
        if df is None:
            return None, "instrument list not loaded yet"
        sub = df[(df["name"] == symbol) & (df["instrumenttype"].isin(fw.FUT_TYPES))]
        c = fw.pick_contract(sub.to_dict("records"), datetime.now().date())
        if not c:
            return None, f"no {symbol} future in the instrument list (index, stock or MCX futures only)"
        return c, ""

    def sync_watchlist(self):
        self.watch = fw.load(self.lab_dir)
        want = fw.enabled_symbols(self.watch)
        today = datetime.now().date()
        with self.lock:
            for s in [s for s in self.rows if s not in want]:
                self._drop(s)
            for s in list(self.missing):
                if s not in want:
                    self.missing.pop(s, None)
            for s in want:
                r = self.rows.get(s)
                if r and r.piv and r.bands != self.watch["bands"]:
                    r.set_levels(r.raw, self.watch["bands"])    # a running setup restarts on the new bands
                # keep the contract until its expiry day, unless it is on the wrong exchange (29 Dec:
                # RELIANCE / TCS had moved to the thin BSE contract on NSE's expiry day)
                if (r and r.c["expiry_date"] > today.isoformat()
                        and r.c["exchange"] == fw.home_exchange(s)):
                    continue
                c, why = self.contract_for(s)
                if not c:
                    self.missing[s] = why
                    continue
                if r and r.c["token"] == c["token"]:
                    continue
                if r:
                    if r.tracker.get_active_trades():
                        continue                    # never roll under an open trade
                    print(f"[FUTURES] {s}: rolled to {c['expiry']} ({c['tsym']})")
                    self._drop(s)
                self.missing.pop(s, None)
                try:
                    row = FutureRow(self, s, c)
                except Exception as e:
                    self.missing[s] = f"could not start: {e}"
                    traceback.print_exc()
                    continue
                self.rows[s] = row
                self.by_key[row.key] = s
                print(f"[FUTURES] {s}: {c['tsym']} ({c['exchange']}, lot {c['lot']}, tick {c['tick']}) on the watchlist")
        self._subscribe()

    def _drop(self, s):
        r = self.rows.pop(s, None)
        if r:
            self.by_key.pop(r.key, None)
            r.tracker._save_snapshot()

    # ── live prices: the shared Dhan socket ──
    def _subscribe(self, force=False):
        f = self.feed
        if not f or self.feed_state != "connected":
            return
        with self.lock:
            want = {(r.c["exchange_type"], r.c["token"]) for r in self.rows.values()}
        new = want if force else want - self._subscribed
        if not new:
            return
        lists = {}
        for et, tok in new:
            lists.setdefault(et, []).append(tok)
        try:
            f.subscribe("futures", 0, [{"exchangeType": et, "tokens": toks} for et, toks in lists.items()])
            self._subscribed |= new
        except Exception as e:
            self.feed_note = f"subscribe failed: {e}"

    def open_trades(self) -> bool:
        """A futures trade is still open (it keeps its prices, targets and SL when switched off)."""
        with self.lock:
            rows = list(self.rows.values())
        try:
            return any(r.tracker.get_active_trades() for r in rows)
        except Exception:
            return True

    def idle(self) -> bool:
        """Futures trading switched OFF (Settings -> Orders) and no futures trade open: no
        live-price connection (AJ, 29 Dec)."""
        try:
            import trading_switches
            if trading_switches.futures_on():
                return False
        except Exception:
            return False
        return not self.open_trades()

    @staticmethod
    def _switch_off() -> bool:
        try:
            import trading_switches
            return not trading_switches.futures_on()
        except Exception:
            return False

    def switch_loop(self, every_s=5.0):
        """Futures switched OFF while connected (and nothing open): close the connection."""
        while self.running:
            time.sleep(every_s)
            f = self.feed
            if f is not None and self.idle():
                print("[FUTURES] Futures trading OFF and no open futures trade: live-price connection closed")
                self.feed = None
                try:
                    f.close_connection()
                except Exception:
                    pass

    def feed_loop(self):
        from feed_hub import HUB_ENV, HubFeed
        wait = 3
        while self.running:
            if self.idle():
                self.feed, self.feed_state = None, "off"
                self.feed_note = "Futures trading is OFF (Settings -> Orders): no new entries, no live prices"
                time.sleep(5)
                continue
            addr = os.getenv(HUB_ENV)
            if not addr and not self.feed_factory:
                self.feed_state, self.feed_note = "waiting", "the shared Dhan socket is not running (start the NIFTY dashboard)"
                time.sleep(10)
                continue
            f = self.feed_factory() if self.feed_factory else HubFeed(addr, "FUTURES")
            self.feed, self._subscribed = f, set()

            def opened(ws, f=f):
                if self.feed is f:
                    self.feed_state, self.feed_note = "connected", ""
                    self._subscribe(force=True)
            f.on_open = opened
            f.on_data = lambda ws, tick: self.q.put(tick)
            f.on_error = lambda ws, err: setattr(self, "feed_note", str(err)[:200])
            f.on_close = lambda ws: None
            self.feed_state = "connecting"
            t0 = time.time()
            try:
                f.connect()
            except Exception as e:
                self.feed_note = f"feed: {e}"
            self.feed_state = "reconnecting"
            wait = 3 if time.time() - t0 > 60 else min(wait * 2, 60)
            time.sleep(wait)

    # ── levels: the future's own daily pivots ──
    def future_candle(self, row, now):
        """(candle, source, day): the future's candle of the session before the one its levels are
        for, as an option strike's (official daily candle, else that day from 1-minute candles)."""
        m, ex, tok, inst = self.m, row.ex, row.c["token"], row.c["instrument"]
        day = m.tcal.prev_trading_day(m.pivot_session_date(now, ex), ex)
        rows, src = [], ""
        try:
            rows, src = m.strike_daily_candles(ex, tok, inst, now=now)
        except Exception as e:
            src = f"daily candles unavailable ({e})"
        for _ in range(6):
            hit = [r for r in rows if r[0] == day.isoformat() and r[2] > 0 and r[3] > 0 and r[4] > 0]
            if hit:
                return hit[-1], src, day
            c, label, errs = None, "", []
            fns = {"Dhan": ("Dhan 1-min", lambda: m.dhan_intraday_day(ex, tok, day, inst)),
                   "Angel": ("Angel 1-min", lambda: m.angel_intraday_day(ex, tok, day))}
            for name in m._source_order():
                lab, fn = fns[name]
                if m._source_down(name):
                    errs.append(f"{name}: skipped")
                    continue
                try:
                    c = fn()
                except Exception as e:
                    m._note_source_error(name, e)
                    errs.append(f"{name}: {str(e)[:120]}")
                    continue
                label = lab
                if c:
                    break
            if c:
                return c, label, day
            if not label:
                return None, f"no candle for {day} yet ({'; '.join(errs) or src})", day
            day = m.prev_weekday(day)                     # no trades that day: a holiday
        return None, "no candle found", day

    def levels_loop(self):
        while self.running:
            now = datetime.now()
            with self.lock:
                rows = list(self.rows.values())
            for r in rows:
                if not self.running:
                    return
                want = self.m.tcal.prev_trading_day(self.m.pivot_session_date(now, r.ex), r.ex).isoformat()
                stale = r.piv is None or r.piv_day < want or (
                    "1-min" in r.piv_src and time.time() - r.piv_at > ONE_MIN_RECHECK_S)
                force = getattr(r, "force", False)
                r.force = False
                if not force and (not stale or (r.piv is None and time.time() - r.piv_at < LEVEL_RETRY_S and r.piv_err)):
                    continue
                try:
                    c, src, day = self.future_candle(r, now)
                except Exception as e:
                    c, src, day = None, str(e), None
                r.piv_at = time.time()
                if not c:
                    r.piv_err = src
                    continue
                piv = self.m.calc_fib_pivots(float(c[2]), float(c[3]), float(c[4]))   # as TradingView draws them
                with self.lock:
                    changed = r.raw != piv
                    r.set_levels(piv, self.watch["bands"])
                    r.piv_src, r.piv_day, r.piv_err = src, str(c[0]), ""
                if changed:
                    print(f"[FUTURES] {r.symbol} {r.c['expiry']}: levels from {src} {c[0]} (H {c[2]} L {c[3]} C {c[4]}): "
                          + " ".join(f"{k} {piv[k]}" for k in ("S3", "S2", "S1", "P", "R1", "R2", "R3")))
            time.sleep(5)

    # ── ticks: the same entry / exit steps as the option engine's feed loop ──
    def on_tick(self, msg, now=None):
        key = (str(msg.get("segment") or ""), str(msg.get("token") or ""))
        sym = self.by_key.get(key)
        r = self.rows.get(sym) if sym else None
        if not r:
            return
        m = self.m
        m.set_active_exchange(r.ex)
        now = now or datetime.now()
        ltp = float(msg.get("last_traded_price") or 0) / 100.0
        if ltp <= 0:
            return
        high = float(msg.get("high_price_of_the_day") or 0) / 100.0
        low = float(msg.get("low_price_of_the_day") or 0) / 100.0
        if msg.get("closed_price"):
            r.prev_close = float(msg["closed_price"]) / 100.0
        r.last_tick = time.time()
        if r.day != now.date():
            r.new_states(now)
            r.tracker.start_new_day(now.strftime("%Y-%m-%d"))
        cur = r.live
        today_s = now.strftime("%Y-%m-%d")
        if cur.get("s_date") != today_s:
            s_live, s_high, s_low = False, 0.0, 0.0
        else:
            s_live, s_high, s_low = cur.get("s_live", False), cur.get("s_high", 0.0), cur.get("s_low", 0.0)
        if m.traded_today_tick(msg, ltp, cur.get("ltp", 0) if cur.get("s_date") == today_s else 0, now):
            s_high = max([ltp] + ([s_high] if s_high > 0 else []))
            s_low = min([ltp] + ([s_low] if s_low > 0 else []))
            s_live = True
        elif s_live:
            s_high, s_low = max(s_high, ltp), (min(s_low, ltp) if s_low > 0 else ltp)
        if s_live and m.session_range_ok(msg, ltp, low, high, now):
            s_low = min(s_low, low) if s_low > 0 else low
            s_high = max(s_high, high)
        bid = ask = 0.0
        b5, s5 = msg.get("best_5_buy_data"), msg.get("best_5_sell_data")
        if b5:
            bid = float(b5[0].get("price", 0) or 0) / 100.0
        if s5:
            ask = float(s5[0].get("price", 0) or 0) / 100.0
        r.live = {"s_date": today_s, "s_live": s_live, "s_high": s_high, "s_low": s_low, "ltp": ltp,
                  "bid": bid or cur.get("bid", 0.0), "ask": ask or cur.get("ask", 0.0)}
        if not r.piv:
            return
        self.step(r, ltp, now, live_tick=s_live, s_high=s_high or ltp, s_low=s_low or ltp,
                  bid=r.live["bid"], ask=r.live["ask"])

    def step(self, r, ltp, now, live_tick=True, s_high=0.0, s_low=0.0, bid=0.0, ask=0.0):
        """One price of one future through both setups and its open trade (the option feed loop's
        steps for one strike, on the future: entry checks, no chase, zone, record, exits). The setups
        run in their price space (price - r.off, see futures_watch.level_offset); the trade is
        recorded and exits on the future's own prices."""
        m, piv, sym, exp = self.m, r.piv, r.symbol, r.c["expiry"]
        tp, x, y = r.tpiv, r.to_setup, r.to_price
        st_buy, st_sell, tr = r.st_buy, r.st_sell, r.tracker
        buy_was_waiting, buy_recorded = st_buy.trade_status == "Waiting", False
        lx, hx, lox = x(ltp), x(s_high or ltp), x(s_low or ltp)
        flat = getattr(r, "flat", False)      # every level the same price: no setup, no entry (open trades still exit)
        if live_tick and not flat:
            st_buy.update_tick(lx, tp, now, opt_high=hx, opt_low=lox)
            st_sell.update_tick(lx, tp, now, opt_high=hx, opt_low=lox)
        buy_e = m.check_option_entry(lx, tp, "CE", ll=st_buy.ll, state=st_buy.state, level=st_buy.trigger_level, opt_low=lox)
        sell_e = m.check_option_sell_entry(lx, tp, "PE", hh=st_sell.hh, state=st_sell.state, level=st_sell.trigger_level,
                                           opt_high=hx)
        mkt_open = m.is_live_market_open(now)
        try:
            import trading_switches
            if not trading_switches.futures_on():
                mkt_open = False      # Futures trading OFF: no new entries (open trades still exit below)
        except Exception:
            pass
        tg = lambda st, e: [y(st.targets[i] if len(st.targets) > i else e[f"T{i + 1}"]) for i in range(5)]

        fp = getattr(st_sell, "frozen_pivots", None) or tp
        if (sell_e["entry"] and mkt_open and live_tick and not flat and m.sell_enabled()
                and m.at_entry_price(lx, st_sell.entry_price, "SELL") and fp["S2"] * 0.95 <= lx <= fp["R2"] * 1.05):
            t = tr.log_entry(sym, TYPE, 0, "SELL", round(ltp, 2), y(st_sell.sl), *tg(st_sell, sell_e), opt_piv=piv,
                             timeframe=TIMEFRAME, token=r.c["token"], exchange=r.ex, expiry=exp, bid=bid, ask=ask,
                             place_order=False)
            if t:
                self._entry_alert(r, t, f"{st_sell.trigger_level} Reject")

        fp = getattr(st_buy, "frozen_pivots", None) or tp
        if (buy_e["entry"] and mkt_open and live_tick and not flat
                and m.buy_entry_ok(lx, st_buy.entry_price, st_buy.sl, st_buy.targets[0] if st_buy.targets else 0.0)
                and fp["S2"] * 0.95 <= lx <= fp["R2"] * 1.05):
            t = tr.log_entry(sym, TYPE, 0, "BUY", round(ltp, 2), y(st_buy.sl), *tg(st_buy, buy_e), opt_piv=piv,
                             timeframe=TIMEFRAME, token=r.c["token"], exchange=r.ex, expiry=exp, bid=bid, ask=ask,
                             place_order=False)
            buy_recorded = bool(t)
            if t:
                self._entry_alert(r, t, f"{st_buy.trigger_level} Reclaim")
        if buy_was_waiting and st_buy.trade_status == "Active" and not buy_recorded:
            st_buy.unconfirm_buy()

        closed = tr.update_tick(TYPE, 0, ltp, expiry=exp, symbol=sym, bid=bid, ask=ask) if live_tick else None
        if closed:
            self._closed(r, closed)
        return closed

    def _closed(self, r, t):
        st = r.st_buy if t.get("Action") == "BUY" else r.st_sell
        st.trade_status = f"{t.get('Exit_Reason', 'Exit')} Closed"
        st.state = "WAITING"
        if "SL" in str(t.get("Exit_Reason", "")):
            st.sl_hit_count += 1
        self._exit_alert(r, t)

    def _entry_alert(self, r, t, why):
        try:
            self.alerts.send_alert_once(f"{r.symbol} FUT", TYPE, 0, f"{t['Action']} {r.symbol} FUT {r.c['expiry']}",
                                        float(t["Entry_Price"]), f"TEST | {why}", float(t["SL"]), float(t["Target_1"]))
        except Exception as e:
            print(f"[FUTURES] alert note: {e}")

    def _exit_alert(self, r, t):
        px, pnl = float(t.get("Exit_Price") or 0), float(t.get("PnL_Pts") or 0)
        print(f"[FUTURES] {r.symbol} {t.get('Action')} closed: {t.get('Exit_Reason')} @ {px:.2f} ({pnl:+.2f} pts)")
        try:
            import csv
            with open(self.alerts.filepath, "a", newline="") as f:
                csv.writer(f).writerow([datetime.now().strftime("%Y-%m-%d %H:%M:%S"), datetime.now().strftime("%Y-%m-%d"),
                                        f"{r.symbol} FUT", TYPE, 0, f"EXIT {t.get('Action')} {t.get('Exit_Reason')}",
                                        f"{px:.2f}", TIMEFRAME, f"{float(t.get('SL') or 0):.2f}", f"{pnl:+.2f}"])
            self.m.trigger_immediate_alert(f"{'✅' if pnl >= 0 else '🛑'} TEST EXIT {t.get('Action')} {r.symbol} FUT — {t.get('Exit_Reason')}",
                                           f"Exit @ {px:.2f} | {pnl:+.2f} pts")
        except Exception as e:
            print(f"[FUTURES] alert note: {e}")

    def housekeeping(self, now=None):
        """Every second: square-off before each exchange's close, a new day, saved open trades."""
        now = now or datetime.now()
        for r in list(self.rows.values()):
            self.m.set_active_exchange(r.ex)
            if r.day != now.date():
                r.new_states(now)
                r.tracker.start_new_day(now.strftime("%Y-%m-%d"))
            act = r.tracker.get_active_trades()
            if now.weekday() < 5 and act and any(now.time() >= self.m.trade_square_off_time(t) for t in act):
                for t in act:                       # square-off at the last price this process saw
                    px = float(r.live.get("ltp") or 0)
                    if px > 0:
                        t["Current_Price"] = round(px, 2)
                for c in r.tracker.eod_square_off("EOD 3PM Square-off @ CMP"):
                    self._closed(r, c)

    def worker(self):
        last_sync = last_house = 0.0
        while self.running:
            try:
                msg = self.q.get(timeout=0.5)
            except queue.Empty:
                msg = None
            try:
                with self.lock:
                    if msg is not None:
                        self.on_tick(msg)
                        n = 0
                        while n < 500:            # catch up on a burst before the next housekeeping
                            try:
                                self.on_tick(self.q.get_nowait())
                            except queue.Empty:
                                break
                            n += 1
                    if time.time() - last_house >= 1.0:
                        last_house = time.time()
                        self.housekeeping()
                if time.time() - last_sync >= 3.0:
                    last_sync = time.time()
                    self.sync_watchlist()
            except Exception as e:
                print(f"[FUTURES] worker note: {e}")
                traceback.print_exc()
                time.sleep(1)

    def generate(self):
        """Generate orders (dashboard button): fetch every future's levels again now and list its
        planned BUY / SELL orders. Only levels are refreshed: a setup on the same levels keeps
        running, open test trades keep their entry, SL and targets, and nothing opens a trade."""
        with self.lock:
            rows = list(self.rows.values())
            for r in rows:
                r.force = True
        self.gen_at = datetime.now().strftime("%H:%M:%S")
        return {"ok": True, "message": f"Futures: refreshing the levels and orders of {len(rows)} future(s) — "
                                       f"they show in Planned orders within a few seconds (TEST only)"}

    # ── what the dashboard shows ──
    def state(self):
        import trade_report
        now = datetime.now()
        out = []
        with self.lock:
            rows = list(self.rows.values())
            for r in rows:
                self.m.set_active_exchange(r.ex)
                active = [dict(t) for t in r.tracker.get_active_trades()]
                ltp = float(r.live.get("ltp") or 0)
                trades = trade_report.day_trades(r.dir, active, now.strftime("%Y-%m-%d"))
                lots_rs = 0.0
                for t in trades:
                    lots_rs += float(t["pts"] or 0) * r.c["lot"] * int(t.get("lots") or 1)
                dp = trade_report.summarize(trades)
                st_b, st_s = r.st_buy, r.st_sell
                open_t = None
                for t in active:
                    e = float(t.get("Entry_Price") or 0)
                    nxt = int(t.get("Target_Hit") or 0) + 1
                    open_t = {"side": t.get("Action"), "entry": e, "sl": float(t.get("SL") or 0),
                              "initial_sl": float(t.get("Initial_SL") or 0), "entry_time": t.get("Entry_Time"),
                              "targets": [float(t.get(f"Target_{i}") or 0) for i in range(1, 6)], "hit": nxt - 1,
                              "next": float(t.get(f"Target_{nxt}") or 0) if nxt <= 5 else 0.0,
                              "pts": float(t.get("PnL_Pts") or 0), "lots": int(t.get("Lots") or 1),
                              "lots_open": int(t.get("Lots_Open") or 1)}
                out.append({
                    "symbol": r.symbol, "tsym": r.c["tsym"], "expiry": r.c["expiry"], "exchange": r.ex,
                    "lot": r.c["lot"], "tick": r.c["tick"], "ltp": ltp, "prev_close": r.prev_close,
                    "chg_pct": round((ltp / r.prev_close - 1) * 100, 2) if ltp and r.prev_close else 0.0,
                    "day_high": r.live.get("s_high", 0.0), "day_low": r.live.get("s_low", 0.0),
                    "fresh": bool(r.last_tick and time.time() - r.last_tick < 120),
                    "market_open": self.m.is_live_market_open(now),
                    "levels": {k: (r.piv or {}).get(k) for k in ("S3", "S2", "S1", "P", "R1", "R2", "R3")} if r.piv else None,
                    "levels_src": r.piv_src, "levels_day": r.piv_day, "levels_err": r.piv_err, "flat": r.flat_note(),
                    "zone": fw.zone_of(ltp, r.piv),
                    "buy": {"state": st_b.state, "status": st_b.trade_status, "level": st_b.trigger_level,
                            "signal": st_b.signal if not r.off else "", "ll": r.to_price(st_b.ll) if "CONFIRMED" not in st_b.state else 0.0},
                    "sell": {"state": st_s.state, "status": st_s.trade_status, "level": st_s.trigger_level,
                             "signal": st_s.signal if not r.off else "", "hh": r.to_price(st_s.hh) if "CONFIRMED" not in st_s.state else 0.0},
                    "bands": r.bands, "offset": r.off,
                    "session": self.m.pivot_session_date(now, r.ex).isoformat(),
                    "orders": r.plan(self.watch["buy"], self.watch["sell"]),
                    "open": open_t,
                    "today": {"trades": dp["trades"], "closed": dp["closed"], "wins": dp["wins"], "losses": dp["losses"],
                              "total_pts": dp["total_pts"], "rs": round(lots_rs, 2)},
                    "trades": trades[:20],
                })
        out.sort(key=lambda x: [s["symbol"] for s in self.watch["symbols"]].index(x["symbol"])
                 if any(s["symbol"] == x["symbol"] for s in self.watch["symbols"]) else 99)
        return {"ok": True, "up": True, "test": True, "time": now.strftime("%H:%M:%S"),
                "feed": self.feed_state, "feed_note": self.feed_note, "trading_on": not self._switch_off(), "buy": self.watch["buy"], "sell": self.watch["sell"],
                "bands": self.watch["bands"], "generated_at": getattr(self, "gen_at", ""),
                "watchlist": self.watch, "missing": dict(self.missing), "rows": out,
                "scrip": self.m.Session.scrip_df is not None}

    def start(self, port=None):
        for fn, name in ((self.worker, "futures-worker"), (self.feed_loop, "futures-feed"), (self.levels_loop, "futures-levels"),
                         (self.switch_loop, "futures-switch")):
            threading.Thread(target=fn, name=name, daemon=True).start()
        if port is None:
            port = int(os.getenv("FUTURES_LAB_PORT", fw.DEFAULT_PORT) or fw.DEFAULT_PORT)
        lab = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                try:
                    body = lab.state() if self.path.startswith("/state") else {"ok": True}
                    data = json.dumps(body, default=str).encode()
                    code = 200
                except Exception as e:
                    traceback.print_exc()
                    data, code = json.dumps({"ok": False, "error": str(e)}).encode(), 500
                try:
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def do_POST(self):
                try:
                    body = lab.generate() if self.path.startswith("/generate") else {"ok": False, "error": "Not found"}
                    data, code = json.dumps(body).encode(), 200
                except Exception as e:
                    traceback.print_exc()
                    data, code = json.dumps({"ok": False, "error": str(e)}).encode(), 500
                try:
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass
        srv = ThreadingHTTPServer(("127.0.0.1", port), H)
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, name="futures-http", daemon=True).start()
        self.srv = srv
        return srv


def main():
    import glass_server as gs              # installs the window-less tkinter before the engine loads
    gs.watch_parent()
    print("[FUTURES] Loading the strategy engine (futures only, TEST)...")
    m = gs.load_engine()
    threading.Thread(target=gs.angel_login, args=(m,), daemon=True).start()   # Angel One: backup candles only
    while not gs.load_scrip(m):
        time.sleep(30)
    lab = FuturesLab(m)
    lab.sync_watchlist()
    srv = lab.start()
    print(f"[FUTURES] ✨ Futures watchlist on http://127.0.0.1:{srv.server_address[1]}/state "
          f"({len(lab.rows)} future(s), TEST only, nothing is sent to a broker)")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        lab.running = False


if __name__ == "__main__":
    main()
