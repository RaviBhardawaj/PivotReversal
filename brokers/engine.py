"""
Order engine: turns the strategy's forward-test entries and exits into real Dhan orders, and
places manual orders from the dashboard. Dhan is the only order broker.

Flow for one trade
  enter()   → checks → LIMIT entry (smart bid/ask price) → after N s unfilled, limit stepped to the
            ask → after another N s still unfilled, modified to MARKET
  filled    → stop-loss order placed at the broker (SL-limit at the trade's SL)
  on_tick() → trade's trailed SL changed → broker SL order modified
  exit()    → SL order cancelled → marketable LIMIT exit → after N s unfilled, MARKET
  broker SL fills by itself / position closed in the broker app → the trade is closed in the
            forward test on its next tick (pop_forced_close)

Manual orders (dashboard, AUTO-TRADE on or off)
  manual_enter()  → LIMIT at the given price (rests, never chased) or MARKET → broker SL at the
            given SL once filled → exit at the target on the first tick that reaches it
  exit_position() → exit any open position now (manual or strategy); a pending entry is cancelled
Safety
  an exit waits for Dhan to confirm the SL cancel before selling (never two exits); a broker SL
  that gets cancelled/rejected is placed again once while Dhan still holds the position; entries
  over max_order_value are refused; the safety-net square-off is per contract (NIFTY 15:00,
  Crude 23:25); a position closed in the Dhan app is noticed within ~20 s and closed here too.

Every broker call runs on one worker thread (never on the tick thread), one call at a time.
State is saved to order_state.json so an app restart picks up open positions.
"""

import os
import json
import queue
import threading
import time
from datetime import datetime, time as dt_time

from .base import (FILLED, PENDING, REJECTED, CANCELLED, tick_round, inst_tick)
from .dhan import DhanAdapter
from .smart_execution import smart_execution

try:
    from mapped_strikes_manager import mapped_strikes_mgr
except ImportError:
    mapped_strikes_mgr = None

# Orders go to Dhan only (AJ, 22 Dec). Angel One stays a market-data backup (brokers/angel.py) but
# never places orders; Jainam XTS is no longer offered.
ADAPTERS = {"DHAN": DhanAdapter}
BROKER_LABELS = {"DHAN": "Dhan", "ANGEL": "Angel One", "XTS": "Jainam XTS"}

DEFAULT_SETTINGS = {
    "broker":            "DHAN",
    "lots":              1,        # lots per trade
    "lots_15m":          0,        # 0 = use "lots"
    "lots_1h":           0,        # 0 = use "lots"
    "max_lots":          20,       # hard cap per order
    "entry_type":        "SMART_LIMIT",  # SMART_LIMIT (Bid/Ask depth), LIMIT or MARKET
    "smart_execution":   True,     # Best bid/ask execution calculation
    "limit_buffer_pct":  0.5,
    "chase_after_s":     1,        # seconds between entry price steps (mid → half way → ask → cap)
    "test_mode":         False,    # True: every order is simulated on live prices (brokers/paper.py), nothing to Dhan
    "entry_cap_pct":     2.0,      # never pay more than the price at order time + this % (0 = no cap, MARKET last)
    "product":           "INTRADAY",
    "sl_at_broker":      True,     # place a stop-loss order at the broker
    "sl_limit_gap_pct":  5.0,      # SL-limit price this far beyond the trigger, so it fills on a gap
    "option_buying_only": True,    # Only place BUY orders (CE/PE); never sell/short options
    "take_sell_setups":  False,    # SELL setups short an option; turned off for option buying
    "trade_15m":         True,
    "trade_1h":          True,
    "max_trades":        0,        # broker orders per day; 0 = no limit (AJ, 1 Jan: the 6-a-day cap is removed)
    "max_loss_rs":       0,        # ₹ loss per day that stops new entries; 0 = no loss limit (AJ, 28 Dec)
    "max_order_value":   300000,
    "t5_runner":         True,     # at T5 book half (whole lots) and keep the rest with its Dhan SL at T4   # ₹ cap on one entry (price × quantity × multiplier); 0 = no cap
    # strike selection: which of the strategy's strikes get real orders
    # pivot levels per timeframe, e.g. "15M:R1,1H:P" (PN = strikes next to P; a bare "R1" means both)
    "levels":            "15M:R1,15M:R2,15M:S1,15M:S2,15M:P,15M:PN,1H:R1,1H:R2,1H:S1,1H:S2,1H:P,1H:PN",
    "opt_types":         "CE,PE",
    "strike_tf":         "ANY",    # ANY = a 15M or 1H strike; BOTH = must be a strike on both
    "symbols":           "",       # e.g. "NIFTY,SENSEX"; blank = all
    "strikes":           "",       # e.g. "22600,22650"; blank = all
}
def loss_limit_hit(realized_rs, limit_rs) -> bool:
    """The day's loss limit is reached. A limit of 0 (or blank) means no loss limit."""
    try:
        lim = abs(float(limit_rs or 0))
    except (TypeError, ValueError):
        lim = 0.0
    return lim > 0 and float(realized_rs or 0) <= -lim


# Exchanges whose strategy trades close in full at T5, as the forward test does, instead of the
# T5 runner (AJ, 28 Dec: Crude "close full for now", then NIFTY too: "both need to work same way").
# Empty this set to bring the half runner back.
T5_FULL_CLOSE_EXCHANGES = {"MCX", "NFO", "BFO", "NSE", "BSE"}
ALL_LEVELS = ("R1", "R2", "S1", "S2", "P", "PN")
LEVEL_LABELS = {"R1": "R1", "R2": "R2", "S1": "S1", "S2": "S2", "P": "P", "PN": "Next to P"}
TIMEFRAMES = ("15M", "1H")
ALL_TF_LEVELS = tuple(f"{tf}:{lv}" for tf in TIMEFRAMES for lv in ALL_LEVELS)


def tf_levels(values):
    """Levels qualified by timeframe: 'R1' (old form, no timeframe) counts for both 15M and 1H."""
    out = set()
    for x in values:
        x = str(x).strip().upper()
        if not x:
            continue
        out |= {x} if ":" in x else {f"{tf}:{x}" for tf in TIMEFRAMES}
    return out


def tf_level_label(x):
    tf, _, lv = x.partition(":")
    return f"{tf} {LEVEL_LABELS.get(lv, lv)}"


def csv_set(v):
    """'a, b,c' -> {'A','B','C'}"""
    return {x.strip().upper() for x in str(v or "").replace(";", ",").split(",") if x.strip()}


def strike_selection_reason(s, trade, inst):
    """Why the strike selection in settings s rules this entry out ('' = allowed)."""
    lv_on = tf_levels(csv_set(s.get("levels", "")))
    lv = tf_levels(inst.get("levels") or [])
    if lv_on != set(ALL_TF_LEVELS):
        if not lv_on:
            return "no strike level selected"
        if not lv:
            return "strike level unknown"
        if not (lv & lv_on):
            return f"level {' / '.join(tf_level_label(x) for x in ALL_TF_LEVELS if x in lv)} not selected"
    types = csv_set(s.get("opt_types", ""))
    ot = str(inst.get("opt_type") or trade.get("Type") or "").upper()
    if not types:
        return "no option type selected"
    if ot not in types:
        return f"{ot} not selected"
    if str(s.get("strike_tf", "ANY")).upper() == "BOTH":
        tf = str(trade.get("Timeframe", ""))
        if not ("15M" in tf and "1H" in tf):
            return "strike is not on both 15M and 1H"
    syms = csv_set(s.get("symbols", ""))
    sym = str(inst.get("symbol") or trade.get("Symbol") or "").upper()
    if syms and sym not in syms:
        return f"{sym} not selected"
    only = set()
    for x in csv_set(s.get("strikes", "")):
        try:
            only.add(round(float(x), 2))
        except ValueError:
            pass
    if only:
        try:
            stk = round(float(inst.get("strike") or trade.get("Strike")), 2)
        except (TypeError, ValueError):
            return "strike unknown"
        if stk not in only:
            return f"strike {stk:g} not in your strike list"
    return ""

ENTRY_CUTOFF = dt_time(15, 0)   # no new entries from 3:00 PM (the strategy squares off then)
MAX_CHASE_STEPS = 4             # unfilled entry: 3 steps toward the ask, then the last step (cap / MARKET)
MCX_SQUARE_OFF = dt_time(23, 0)   # the app passes the day's own time (an MCX early close: 30 min before it)


def default_square_off(inst) -> dt_time:
    """Engine safety-net square-off for a contract: NIFTY / SENSEX 15:00, Crude (MCX) 23:00."""
    return MCX_SQUARE_OFF if str((inst or {}).get("exchange", "")).upper() == "MCX" else ENTRY_CUTOFF


def mcx_qty_in_lots() -> bool:
    """MCX (Crude Oil) order quantity is sent as a number of LOTS (1 = one 100-barrel lot), not
    units. If a broker wants units it rejects 1 as 'not a multiple of the lot size', which is
    safe; the other way round would buy 100 lots. MCX_QTY_IN_UNITS=1 in .env sends units."""
    return (os.getenv("MCX_QTY_IN_UNITS", "") or "").strip() != "1"


def order_qty(inst, lots) -> int:
    """Quantity sent to the broker for `lots` lots of this contract."""
    if str(inst.get("exchange", "")).upper() == "MCX" and mcx_qty_in_lots():
        return int(lots)
    return int(lots) * int(inst["lot_size"])


def filled_in_order_units(pos, filled) -> int:
    """A fill count in the same unit as pos['qty']. An MCX order sent in lots whose broker reports
    the fill in units (100 for one Crude lot) is converted back, so the exit never sends 100 lots."""
    try:
        filled = int(filled or 0)
    except (TypeError, ValueError):
        return 0
    mult = int(pos.get("mult", 1) or 1)
    if mult > 1 and filled > int(pos.get("qty") or 0) and filled % mult == 0:
        filled //= mult
    return min(filled, int(pos.get("qty") or filled)) if pos.get("qty") else filled


def qty_multiplier(inst) -> int:
    """Rupees per point per unit of order quantity (lot size when MCX quantity is in lots)."""
    if str(inst.get("exchange", "")).upper() == "MCX" and mcx_qty_in_lots():
        return int(inst.get("lot_size") or 1)
    return 1
OPEN_STATES = ("OPENING", "OPEN", "CLOSING")


def _num(v):
    try:
        return round(float(v), 2)
    except (TypeError, ValueError):
        return None


def _now():
    return datetime.now()


class OrderEngine:
    def __init__(self, base_dir, log=print, alert=None, order_logger=None,
                 market_open=None, session_getter=None, env_reader=None, session_relogin=None, clock=_now,
                 poll_s=0.5, reconcile_s=10.0, start_threads=True, entry_cutoff=None, square_off_for=None):
        self.base_dir = base_dir
        self.log = log
        self.alert = alert or (lambda t, m: None)
        self.order_logger = order_logger or (lambda **k: None)
        self.market_open = market_open or (lambda: True)
        self.entry_cutoff = entry_cutoff or (lambda: ENTRY_CUTOFF)   # MCX: 30 min before its close
        self.square_off_for = square_off_for or default_square_off    # per contract (NIFTY 15:00, MCX 23:25)
        self.cancel_wait_s = 3.0     # how long an exit waits for Dhan to confirm the SL cancel
        self.session_getter = session_getter
        self.session_relogin = session_relogin
        self.env_reader = env_reader or (lambda k: os.getenv(k, ""))
        self.clock = clock
        self.poll_s = poll_s
        self.reconcile_s = reconcile_s
        self._wake = threading.Event()            # set by the Dhan order-update feed: poll now
        self._stream_stop = None
        self.keepalive_s = 45.0
        self._last_keepalive = 0.0
        self.ws_updates = 0
        self.ws_last = 0.0

        self.settings_file = os.path.join(base_dir, "order_settings.json")
        self.settings = dict(DEFAULT_SETTINGS)
        self._load_settings()
        self.state_file = self._state_path()

        self.broker = None
        self.broker_name = ""
        self.connected = False
        self.status_msg = "Not connected"
        self.broker_note = ""     # why orders run in TEST although LIVE was chosen (Dhan not connected)
        self.auto_trade = False
        self.positions = {}          # trade_id -> position dict
        self.realized_rs = 0.0
        self.recent = []             # last orders for the Settings window
        self._forced = {}            # trade_id -> (price, reason) for the forward test
        self._flock = threading.Lock()
        self.skipped = {}            # trade_id -> why no order was sent
        self._resume_auto = False
        self._seq = 0
        self._lock = threading.RLock()
        self._jobs = queue.Queue()
        self._last_reconcile = 0.0
        self._missing = {}           # trade_id -> consecutive reconcile misses
        self._limit_note = ""
        self._load_state()
        self._start_threads = start_threads
        if start_threads:
            threading.Thread(target=self._worker, name="order-worker", daemon=True).start()
            threading.Thread(target=self._monitor, name="order-monitor", daemon=True).start()

    # ════════════════════════════════════════════════════════
    # settings and state
    # ════════════════════════════════════════════════════════
    def _load_settings(self):
        try:
            with open(self.settings_file) as f:
                saved = json.load(f)
            for k, v in saved.items():
                if k in DEFAULT_SETTINGS:
                    self.settings[k] = v
            if self.settings.get("broker") not in ADAPTERS:
                self.settings["broker"] = "DHAN"      # orders go to Dhan only
            if not saved.get("fast_exec_v1"):
                # 22 Dec: faster entries (1 s steps) and the overpay cap, also for saved settings
                self.settings["chase_after_s"] = min(float(self.settings.get("chase_after_s") or 1), 1)
            if not saved.get("no_loss_limit_v1"):
                # 28 Dec (AJ): the ₹5,000 daily loss limit is removed; one can be set again in Settings
                self.settings["max_loss_rs"] = 0
            if not saved.get("no_trade_limit_v1"):
                # 1 Jan (AJ): the 6 trades per day cap is removed; one can be set again in Settings
                self.settings["max_trades"] = 0
            if not saved.get("sell_default_v2"):
                # SELL setups used to be off by default; from 8 Oct they are traded like BUY setups
                self.settings["take_sell_setups"] = True
        except FileNotFoundError:
            pass
        except Exception as e:
            self.log(f"[ORDERS] Settings file unreadable ({e}); using defaults")

    def save_settings(self, new: dict):
        with self._lock:
            for k, v in new.items():
                if k in DEFAULT_SETTINGS:
                    self.settings[k] = type(DEFAULT_SETTINGS[k])(v)
            self.settings["lots"] = max(1, min(int(self.settings["lots"]), int(self.settings["max_lots"])))
            tmp = self.settings_file + ".tmp"
            with open(tmp, "w") as f:
                json.dump(dict(self.settings, sell_default_v2=True, fast_exec_v1=True, no_loss_limit_v1=True,
                               no_trade_limit_v1=True), f, indent=2)
            os.replace(tmp, self.settings_file)

    def _today(self):
        return self.clock().strftime("%Y-%m-%d")

    @property
    def test_mode(self):
        return bool(self.settings.get("test_mode"))

    def _state_path(self):
        # test trades are kept apart, so a test day never mixes with (or closes) live positions
        return os.path.join(self.base_dir, "order_state_test.json" if self.test_mode else "order_state.json")

    def set_test_mode(self, on):
        """Switch between LIVE (orders to Dhan) and TEST (simulated on live prices).
        Refused while any position or order is open. Returns (ok, message)."""
        on = bool(on)
        with self._lock:
            if on == self.test_mode:
                return True, self.status_msg
            self.broker_note = ""
            if any(p["state"] in OPEN_STATES for p in self.positions.values()):
                return False, "Close the open positions first (mode is not switched with trades running)"
            self.auto_trade = False
            self._save_state()
            self.save_settings({"test_mode": on})
            self.state_file = self._state_path()
            self.positions, self.realized_rs, self.recent = {}, 0.0, []
            self.skipped, self._missing, self._limit_note = {}, {}, ""
            with self._flock:
                self._forced = {}
            self._resume_auto = False
            self._load_state()
            self._resume_auto = False          # a mode switch never turns auto-trading on by itself
            self.broker, self.connected = None, False
            if self._stream_stop is not None:
                self._stream_stop.set()
                self._stream_stop = None
        ok, msg = self.connect()
        self.log(f"[ORDERS] Mode: {'TEST (no real orders)' if on else 'LIVE (orders go to Dhan)'}")
        return ok, msg

    def _paper_quote(self, pos, ltp, bid=0.0, ask=0.0):
        b = self.broker
        if b is not None and getattr(b, "is_paper", False):
            b.quote(pos["inst"].get("inst_id") or pos["inst"].get("token"), ltp, bid, ask)

    def _save_state(self):
        try:
            data = {"date": self._today(), "broker": self.broker_name, "auto_trade": self.auto_trade,
                    "realized_rs": round(self.realized_rs, 2), "positions": self.positions}
            tmp = self.state_file + ".tmp"
            with open(tmp, "w") as f:
                json.dump(data, f, indent=1, default=str)
            os.replace(tmp, self.state_file)
        except Exception as e:
            self.log(f"[ORDERS] Could not save order state: {e}")

    def _load_state(self):
        try:
            with open(self.state_file) as f:
                d = json.load(f)
        except Exception:
            return
        if d.get("date") != self._today():
            return                                  # a new day starts clean
        self.positions = d.get("positions", {}) or {}
        self.realized_rs = float(d.get("realized_rs", 0) or 0)
        self._resume_auto = bool(d.get("auto_trade"))   # crash restart during the day
        if self.positions:
            self.log(f"[ORDERS] Restored {len(self.positions)} order record(s) from today")

    # ════════════════════════════════════════════════════════
    # connection
    # ════════════════════════════════════════════════════════
    def creds_for(self, name):
        cls = ADAPTERS[name]
        creds = {k: self.env_reader(k) for k in cls.env_keys}
        if name == "ANGEL":
            creds["_session_getter"] = self.session_getter
            creds["_session_relogin"] = self.session_relogin
        return creds

    def has_creds(self, name):
        """Check if credentials are configured for the specified broker."""
        name = (name or "").upper()
        if name == "DHAN":
            cid = self.env_reader("DHAN_CLIENT_ID")
            tok = self.env_reader("DHAN_ACCESS_TOKEN")
            pin = self.env_reader("DHAN_PIN")
            totp = self.env_reader("DHAN_TOTP_SECRET")
            token_file = os.path.join(os.getenv("PIVOT_TOKEN_DIR") or self.base_dir, ".dhan_token")
            return bool(cid and (tok or (pin and totp) or os.path.exists(token_file)))
        elif name == "ANGEL":
            return bool(self.env_reader("ANGEL_CLIENT_ID") or (self.session_getter and self.session_getter()))
        elif name == "XTS":
            return bool(self.env_reader("XTS_API_KEY") and self.env_reader("XTS_API_SECRET"))
        return False

    def connect(self, name=None, allow_fallback=False):
        """Log in to Dhan (the only order broker). Returns (ok, message). Safe to call again.
        allow_fallback is kept for older callers; orders never fall back to another broker."""
        target = (name or self.settings.get("broker") or "DHAN").upper()
        if target not in ADAPTERS:
            return False, f"Orders go to Dhan only ({BROKER_LABELS.get(target, target)} is not offered)"
        if self.test_mode:
            from .paper import PaperBroker
            adapter = PaperBroker(log=self.log)
            adapter.login()
            adapter.seed(self.positions)
            with self._lock:
                self.broker, self.broker_name, self.connected = adapter, target, True
                self.status_msg = "TEST MODE: orders are simulated on live prices, nothing goes to Dhan"
            self.log(f"[ORDERS] {self.status_msg}")
            if self._resume_auto:
                self._resume_auto = False
                self.set_auto(True, confirmed=True)
            return True, self.status_msg
        try:
            adapter = ADAPTERS[target](self.creds_for(target), log=self.log, cache_dir=self.base_dir)
            account = adapter.login()
        except Exception as e:
            with self._lock:
                self.connected = False
                self.status_msg = str(e)
                live_open = sum(1 for p in self.positions.values() if p["state"] in OPEN_STATES)
            if live_open:
                # real positions are open: never switch them away; their SL orders stay at Dhan
                self.broker_note = (f"Dhan not connected with {live_open} real position(s) open: their SL orders "
                                    "stay at Dhan. Press BROKER ON to try again, or exit them in the Dhan app.")
                self.log(f"[ORDERS] \u26a0\ufe0f {self.broker_note} ({e})")
                return False, str(e)
            # Broker not connected (AJ, 28 Dec): the app keeps trading on live prices in TEST,
            # nothing can reach Dhan. BROKER ON tries Dhan again.
            was_auto = self.auto_trade or self._resume_auto
            ok, _ = self.set_test_mode(True)
            if ok and was_auto:
                self.set_auto(True, confirmed=True)     # simulated orders only: nothing goes to Dhan
            self.broker_note = f"Dhan not connected ({str(e)[:120]}): running in TEST. Press BROKER ON to try again."
            self.log(f"[ORDERS] {self.broker_note}")
            return False, self.broker_note
        with self._lock:
            self.broker_note = ""
            self.broker, self.broker_name, self.connected = adapter, target, True
            self.status_msg = f"Connected: {BROKER_LABELS[target]} {account}"
            if self.settings.get("broker") != target:
                self.save_settings({"broker": target})
        self.log(f"[ORDERS] {self.status_msg}")
        self._start_fast_path(adapter)
        self._sync_with_broker(startup=True)
        if self._resume_auto:
            self._resume_auto = False
            self.set_auto(True, confirmed=True)
            self.log("[ORDERS] Auto-trading resumed after restart")
        return True, self.status_msg

    def _start_fast_path(self, adapter):
        """Contract list loaded before the first signal, and live order updates from Dhan."""
        if hasattr(adapter, "warm"):
            t0 = time.time()
            try:
                adapter.warm()
                self.log(f"[ORDERS] Contracts ready in {int((time.time() - t0) * 1000)} ms")
            except Exception as e:
                self.log(f"[ORDERS] Contract warm-up failed ({e}); it loads on the first order")
        if self._stream_stop is not None:
            self._stream_stop.set()                # an older feed (reconnect) stops
            self._stream_stop = None
        if self._start_threads and hasattr(adapter, "order_stream"):
            stop = threading.Event()
            self._stream_stop = stop
            threading.Thread(target=adapter.order_stream, args=(self.on_order_update, stop),
                             daemon=True, name="dhan-order-updates").start()

    def on_order_update(self, data=None):
        """Dhan pushed an order change: read the order book now instead of at the next poll."""
        self.ws_updates += 1
        self.ws_last = time.time()
        self._wake.set()

    def test_connection(self, name, sample_inst=None):
        """Log in with a broker without switching to it: login, funds, and one instrument lookup."""
        try:
            if name not in ADAPTERS:
                return False, "Orders go to Dhan only"
            ad = ADAPTERS[name](self.creds_for(name), log=self.log, cache_dir=self.base_dir)
            account = ad.login()
            lines = [f"Login OK ({account})"]
            f = ad.funds()
            lines.append(f"Available funds: ₹{f:,.0f}" if f is not None else "Funds: not reported")
            if sample_inst:
                r = ad.resolve(sample_inst)
                lines.append(f"Contract {sample_inst.get('tsym')} → ID {r['inst_id']}")
            return True, "\n".join(lines)
        except Exception as e:
            return False, str(e)

    def set_auto(self, on, confirmed=False):
        if on and not self.connected:
            return False, "Connect a broker first"
        if on and not confirmed:
            return False, "Needs confirmation"
        self.auto_trade = bool(on)
        self._jobs.put(("save", None))
        self.log(f"[ORDERS] Auto-trading {'ON' if on else 'OFF'}")
        return True, "Auto-trading ON" if on else "Auto-trading OFF"

    # ════════════════════════════════════════════════════════
    # called by the strategy
    # ════════════════════════════════════════════════════════
    def _lots_for(self, timeframe):
        s = self.settings
        lots = s["lots"]
        if "15M" in timeframe and s["lots_15m"]:
            lots = s["lots_15m"]
        elif "1H" in timeframe and s["lots_1h"]:
            lots = s["lots_1h"]
        return max(1, min(int(lots), int(s["max_lots"])))

    def _check_entry(self, trade, inst):
        s = self.settings
        tf = str(trade.get("Timeframe", ""))
        if not self.auto_trade:
            return "auto-trading off"
        if not self.connected:
            return "broker not connected"
        if not (("15M" in tf and s["trade_15m"]) or ("1H" in tf and s["trade_1h"])):
            return f"timeframe {tf or '-'} not enabled"
        if s.get("option_buying_only", True) and trade.get("Action") != "BUY":
            return "Option buying only: short selling disabled"
        if trade.get("Action") == "SELL" and not s["take_sell_setups"]:
            return "SELL setups are off"
        if mapped_strikes_mgr and mapped_strikes_mgr.is_restricted_mode():
            sym = str(inst.get("symbol") or trade.get("Symbol") or "").upper()
            stk = float(inst.get("strike") or trade.get("Strike") or 0.0)
            ot = str(inst.get("opt_type") or trade.get("Type") or "").upper()
            if not mapped_strikes_mgr.is_strike_active(sym, stk, ot):
                return f"Strike {stk:g} {ot} not in selected Mapped Strikes list"
        why = strike_selection_reason(s, trade, inst)
        if why:
            return why
        if not self.market_open() or self.clock().time() >= self.entry_cutoff():
            return "outside entry hours"
        if not inst.get("lot_size") or int(inst["lot_size"]) <= 0:
            return "lot size unknown"
        active = [p for p in self.positions.values() if p["date"] == self._today() and p["state"] != "FAILED"]
        if int(s.get("max_trades") or 0) > 0 and len(active) >= int(s["max_trades"]):   # 0: no limit
            return f"max {s['max_trades']} trades for today reached"
        if loss_limit_hit(self.realized_rs, s["max_loss_rs"]):
            return f"max loss ₹{s['max_loss_rs']} for today reached"
        tok = str(inst.get("token"))
        if any(p["state"] in OPEN_STATES and str(p["inst"].get("token")) == tok for p in self.positions.values()):
            return "already holding this contract"
        return ""

    def enter(self, trade, inst):
        """
        trade: the forward-test trade dict. inst: {symbol, exchange, token, tsym, expiry, strike, opt_type, lot_size, bid, ask}.
        Returns a short status for trade['Order_ID'].
        """
        if not self.auto_trade:
            return "NO ORDER (auto-trading off)"
        trade = dict(trade, _t_signal=time.time())
        self._jobs.put(("new", (trade, dict(inst))))
        return "QUEUED"

    def _job_new(self, arg):
        trade, inst = arg
        tid = trade.get("Trade_ID")
        if tid in self.positions:
            return
        why = self._check_entry(trade, inst)
        if why:
            self.skipped[tid] = why
            self.log(f"[ORDERS] No order for {inst.get('tsym')}: {why}")
            # every setup is recorded: the skipped ones go to the order log / sheet with the reason
            self._record({"inst": inst}, trade.get("Action", ""), 0, trade.get("Entry_Price", 0),
                         "-", "NO ORDER", f"{why} | {trade.get('Timeframe', '')}")
            return
        if True:
            sym = str(inst.get("symbol") or trade.get("Symbol") or "").upper()
            stk = float(inst.get("strike") or trade.get("Strike") or 0.0)
            ot = str(inst.get("opt_type") or trade.get("Type") or "").upper()
            custom_lots = trade.get("Lots") or inst.get("lots")
            if not custom_lots and mapped_strikes_mgr:
                custom_lots = mapped_strikes_mgr.get_lots_for(sym, stk, ot, fallback_lots=0)
            if custom_lots and int(custom_lots) > 0:
                lots = max(1, min(int(custom_lots), int(self.settings["max_lots"])))
            else:
                lots = self._lots_for(str(trade.get("Timeframe", "")))
            pos = {
                "trade_id": tid, "date": self._today(), "broker": self.broker_name,
                "inst": dict(inst), "side": trade["Action"], "qty": order_qty(inst, lots),
                "lots": lots, "mult": qty_multiplier(inst), "timeframe": trade.get("Timeframe", ""),
                "signal_px": float(trade.get("Entry_Price", 0)), "sl_want": float(trade.get("SL", 0) or 0),
                "bid": float(trade.get("Bid") or inst.get("bid") or 0.0),
                "ask": float(trade.get("Ask") or inst.get("ask") or 0.0),
                "state": "OPENING", "entry_oid": "", "entry_tag": self._tag("E"), "entry_px": 0.0,
                "filled": 0, "placed_at": time.time(), "t_signal": trade.get("_t_signal") or time.time(), "chased": False, "chase_steps": 0, "chased_at": 0.0,
                "sl_oid": "", "sl_tag": "", "sl_trigger": 0.0,
                "exit_oid": "", "exit_tag": "", "exit_px": 0.0, "exit_reason": "", "exit_tries": 0,
                "exit_placed_at": 0.0, "exit_chased": False, "note": "",
            }
            if float(inst.get("ltp") or trade.get("LTP") or 0) > 0:
                pos["last_ltp"] = float(inst.get("ltp") or trade.get("LTP"))
            why = self._value_block(pos["signal_px"] or pos["ask"], pos["qty"], pos["mult"])
            if why:
                self.skipped[tid] = why
                self.log(f"[ORDERS] No order for {inst.get('tsym')}: {why}")
                self._record({"inst": inst}, trade.get("Action", ""), 0, trade.get("Entry_Price", 0),
                             "-", "NO ORDER", f"{why} | {trade.get('Timeframe', '')}")
                return
            self.positions[tid] = pos
        self._job_enter(pos)

    def _value_block(self, px, qty, mult=1):
        """Why an entry of qty at px is over the max order value, or ''."""
        cap = float(self.settings.get("max_order_value") or 0)
        val = float(px or 0) * int(qty or 0) * int(mult or 1)
        if cap > 0 and val > cap:
            return f"order value ₹{val:,.0f} over the ₹{cap:,.0f} cap"
        return ""

    # ════════════════════════════════════════════════════════
    # manual orders (dashboard): LIMIT or MARKET entry, exit any position
    # ════════════════════════════════════════════════════════
    def manual_enter(self, inst, side="BUY", lots=1, order_type="LIMIT", price=0.0, sl=0.0, target=0.0):
        """One manual entry on Dhan, independent of AUTO-TRADE. inst as for enter(); price for LIMIT
        (MARKET uses inst['ltp'] for checks); sl places a broker stop-loss once filled; target exits
        on the first tick at or beyond it. Returns (ok, message, trade_id)."""
        side, otype = str(side or "BUY").upper(), str(order_type or "LIMIT").upper()
        s = self.settings
        try:
            lots, price, sl, target = int(lots), float(price or 0), float(sl or 0), float(target or 0)
        except (TypeError, ValueError):
            return False, "Lots, price, SL and target must be numbers", ""
        _tk = inst_tick(inst)          # typed prices snap to the contract's tick (0.05 / Crude 0.10)
        price, sl, target = (tick_round(v, _tk) for v in (price, sl, target))
        ref = price if otype == "LIMIT" else float(inst.get("ltp") or inst.get("ask") or 0)
        why = ""
        if not self.connected or self.broker is None:
            why = "Dhan not connected"
        elif side not in ("BUY", "SELL"):
            why = "Side must be BUY or SELL"
        elif side == "SELL" and s.get("option_buying_only", True):
            why = "Option buying only: short selling disabled"
        elif otype not in ("LIMIT", "MARKET"):
            why = "Order type must be LIMIT or MARKET"
        elif otype == "LIMIT" and price <= 0:
            why = "Enter a limit price"
        elif not inst.get("lot_size") or int(inst["lot_size"]) <= 0:
            why = "Lot size unknown for this contract"
        elif lots < 1 or lots > int(s["max_lots"]):
            why = f"Lots must be 1 to {s['max_lots']}"
        elif not self.market_open():
            why = "Market closed"
        elif loss_limit_hit(self.realized_rs, s["max_loss_rs"]):
            why = f"Max loss ₹{s['max_loss_rs']} for today reached"
        elif sl > 0 and ref > 0 and ((side == "BUY" and sl >= ref) or (side == "SELL" and sl <= ref)):
            why = f"SL {sl:g} is on the wrong side of the price {ref:g}"
        elif target > 0 and ref > 0 and ((side == "BUY" and target <= ref) or (side == "SELL" and target >= ref)):
            why = f"Target {target:g} is on the wrong side of the price {ref:g}"
        if not why:
            why = self._value_block(ref, order_qty(inst, lots), qty_multiplier(inst))
        if why:
            return False, why, ""
        with self._lock:
            tid = "M" + self._tag("M")
            pos = {
                "trade_id": tid, "date": self._today(), "broker": self.broker_name, "manual": True,
                "inst": dict(inst), "side": side, "qty": order_qty(inst, lots), "lots": lots,
                "mult": qty_multiplier(inst), "timeframe": "Manual", "signal_px": ref, "sl_want": sl,
                "target": target, "manual_type": otype, "manual_px": price,
                "bid": float(inst.get("bid") or 0), "ask": float(inst.get("ask") or 0), "last_ltp": float(inst.get("ltp") or 0),
                "state": "OPENING", "entry_oid": "", "entry_tag": self._tag("E"), "entry_px": 0.0,
                "filled": 0, "placed_at": time.time(), "t_signal": time.time(), "chased": False, "chase_steps": 0, "chased_at": 0.0,
                "sl_oid": "", "sl_tag": "", "sl_trigger": 0.0,
                "exit_oid": "", "exit_tag": "", "exit_px": 0.0, "exit_reason": "", "exit_tries": 0,
                "exit_placed_at": 0.0, "exit_chased": False, "note": "",
            }
            self.positions[tid] = pos
        self._jobs.put(("enter", tid))
        self.log(f"[ORDERS] Manual {side} {inst.get('tsym')} x{pos['qty']} {otype} {price or ''} queued")
        return True, f"{side} {lots} lot(s) {inst.get('tsym') or ''} {otype}{f' @ {price:g}' if otype == 'LIMIT' else ''} sent", tid

    def exit_position(self, trade_id, reason="Manual exit"):
        """Exit one position now (manual or auto): a pending entry is cancelled, the broker SL is
        cancelled (confirmed), then the filled quantity is sold. The forward test closes the trade too."""
        pos = self.positions.get(trade_id)
        if not pos or pos["state"] not in ("OPENING", "OPEN"):
            return False, "No open position with that ID"
        pos["user_exit"] = True
        self._jobs.put(("exit_req", (trade_id, reason, float(pos.get("last_ltp") or 0),
                                     float(pos.get("bid") or 0), float(pos.get("ask") or 0))))
        return True, f"Exit sent for {pos['inst'].get('tsym') or trade_id}"

    def modify_position(self, trade_id, sl=None, target=None, price=None):
        """Change an open position from the dashboard: sl moves (or places) the SL order at Dhan,
        price changes a manual LIMIT entry that has not filled, target changes a manual position's
        target. None = leave as is; 0 = remove (SL / target). Returns (ok, message)."""
        pos = self.positions.get(trade_id)
        if not pos or pos["state"] not in ("OPENING", "OPEN"):
            return False, "No open position with that ID"
        buy = pos["side"] == "BUY"
        ref = float(pos.get("last_ltp") or pos.get("entry_px") or pos.get("signal_px") or 0)
        try:
            sl = None if sl is None else float(sl)
            target = None if target is None else float(target)
            price = None if price is None else float(price)
        except (TypeError, ValueError):
            return False, "SL, target and price must be numbers"
        _tk = inst_tick(pos.get("inst"))
        sl, target, price = (None if v is None else tick_round(v, _tk) for v in (sl, target, price))
        if sl is not None and sl > 0 and ref > 0 and ((buy and sl >= ref) or (not buy and sl <= ref)):
            return False, f"SL {sl:g} is on the wrong side of the price {ref:g}"
        if sl is not None and sl <= 0:
            return False, "Enter an SL above 0 (every position keeps a stop-loss at Dhan)"
        if target is not None and not pos.get("manual"):
            return False, "Strategy trades exit at their T1–T5 levels; only a manual position's target can be changed"
        if target is not None and target > 0 and ref > 0 and ((buy and target <= ref) or (not buy and target >= ref)):
            return False, f"Target {target:g} is on the wrong side of the price {ref:g}"
        if price is not None:
            if not (pos.get("manual") and pos.get("manual_type") == "LIMIT" and pos["state"] == "OPENING"):
                return False, "Only a manual LIMIT entry that has not filled can get a new price"
            if price <= 0:
                return False, "Enter a limit price"
            if self._value_block(price, pos["qty"], pos.get("mult", 1)):
                return False, self._value_block(price, pos["qty"], pos.get("mult", 1))
        if sl is None and target is None and price is None:
            return False, "Nothing to change"
        self._jobs.put(("modify_req", (trade_id, sl, target, price)))
        parts = [f"SL {sl:g}" if sl is not None else "", f"target {target:g}" if target else ("target removed" if target == 0 else ""),
                 f"entry {price:g}" if price is not None else ""]
        return True, "Updating " + ", ".join(p for p in parts if p)

    def _job_modify_req(self, arg):
        tid, sl, target, price = arg
        pos = self.positions.get(tid)
        if not pos or pos["state"] not in ("OPENING", "OPEN"):
            return
        if price is not None and pos["state"] == "OPENING" and pos["entry_oid"]:
            try:
                self.broker.modify(pos["entry_oid"], pos["inst"], pos["side"], pos["qty"], "LIMIT", price=price,
                                   product=self.settings["product"], tag=pos["entry_tag"])
                pos["manual_px"] = pos["entry_order_px"] = price
                self._record(pos, pos["side"], pos["qty"], price, pos["entry_oid"], "MODIFIED", "entry price changed (dashboard)")
            except Exception as e:
                pos["note"] = f"Entry change failed: {e}"
                self.log(f"⚠️ [ORDER] Entry modify failed {pos['inst'].get('tsym')}: {e}")
        if target is not None:
            pos["target"] = target
        if sl is not None:
            pos["sl_want"] = sl
            pos["sl_user"] = sl
            if pos["state"] == "OPEN":
                self._job_sl_sync(pos)        # modifies the Dhan SL order (or places it)
            self._record(pos, "SL", pos["filled"] or pos["qty"], sl, pos.get("sl_oid") or "-", "SL SET", "changed on the dashboard")

    def on_contract_tick(self, symbol, opt_type, strike, expiry, ltp, bid=0.0, ask=0.0):
        """Every watched-strike tick. Cheap when there is no open manual position. Keeps manual
        positions' prices fresh and exits one at its target (or at its SL when no broker SL is live)."""
        if not self._manual_open or ltp <= 0:
            return
        for pos in list(self.positions.values()):
            if not pos.get("manual") or pos["state"] not in ("OPENING", "OPEN"):
                continue
            i = pos["inst"]
            if str(i.get("opt_type")) != str(opt_type) or _num(i.get("strike")) != _num(strike):
                continue
            if expiry and i.get("expiry") and str(i.get("expiry")).upper() != str(expiry).upper():
                continue
            if symbol and i.get("symbol") and str(i.get("symbol")).upper() != str(symbol).upper():
                continue
            pos["last_ltp"] = float(ltp)
            if bid:
                pos["bid"] = float(bid)
            if ask:
                pos["ask"] = float(ask)
            self._paper_quote(pos, ltp, bid, ask)
            if pos["state"] != "OPEN" or pos.get("user_exit"):
                continue
            buy = pos["side"] == "BUY"
            tgt, sl = float(pos.get("target") or 0), float(pos.get("sl_want") or 0)
            reason = ""
            if tgt and ((buy and ltp >= tgt) or (not buy and ltp <= tgt)):
                reason = "Target hit (manual)"
            elif sl and not pos["sl_oid"] and ((buy and ltp <= sl) or (not buy and ltp >= sl)):
                reason = "SL hit (manual)"
            if reason:
                pos["user_exit"] = True
                self._jobs.put(("exit_req", (pos["trade_id"], reason, float(ltp), float(bid or 0), float(ask or 0))))

    @property
    def _manual_open(self):
        try:
            return any(p.get("manual") and p["state"] in ("OPENING", "OPEN") for p in self.positions.values())
        except RuntimeError:
            return True

    def positions_view(self):
        """Today's positions for the dashboard, newest first."""
        out = []
        for p in sorted(list(self.positions.values()), key=lambda q: q.get("placed_at", 0), reverse=True):
            if p.get("date") != self._today():
                continue
            i = p["inst"]
            ltp = float(p.get("last_ltp") or 0)
            pnl = 0.0
            if p["state"] == "OPEN" and ltp and p["entry_px"]:
                pnl = (1 if p["side"] == "BUY" else -1) * (ltp - p["entry_px"]) * p["filled"] * p.get("mult", 1)
            elif p["state"] == "CLOSED" and p["exit_px"] and p["entry_px"]:
                pnl = (1 if p["side"] == "BUY" else -1) * (p["exit_px"] - p["entry_px"]) * p["filled"] * p.get("mult", 1)
            out.append({
                "id": p["trade_id"], "contract": i.get("tsym") or f"{i.get('symbol', '')} {i.get('strike', '')} {i.get('opt_type', '')}",
                "symbol": i.get("symbol", ""), "strike": i.get("strike"), "type": i.get("opt_type"), "expiry": i.get("expiry", ""),
                "source": "Manual" if p.get("manual") else (p.get("timeframe") or "Auto"),
                "side": p["side"], "qty": p["qty"], "lots": p.get("lots"), "filled": p["filled"],
                "entry": round(float(p["entry_px"] or 0), 2), "ltp": round(ltp, 2),
                "sl": round(float(p.get("sl_trigger") or p.get("sl_want") or 0), 2),
                "sl_at_broker": bool(p.get("sl_oid")), "target": float(p.get("target") or 0),
                "exit": round(float(p.get("exit_px") or 0), 2), "reason": p.get("exit_reason", ""),
                "state": self.order_status_for(p["trade_id"]), "can_exit": p["state"] in ("OPENING", "OPEN"),
                "pnl": round(pnl, 2), "note": p.get("note", ""),
                "send_ms": p.get("send_ms"), "fill_ms": p.get("fill_ms"), "slip": p.get("slip"), "manual": bool(p.get("manual")),
            })
        return out

    def on_tick(self, trade, ltp=0.0, bid=0.0, ask=0.0):
        """Cheap; called every tick for an open trade. Moves the broker SL when the strategy trails it."""
        tid = trade.get("Trade_ID")
        pos = self.positions.get(tid)
        if not pos or pos["state"] not in OPEN_STATES:
            return
        pos["last_ltp"] = float(ltp or 0)
        if bid:
            pos["bid"] = float(bid)
        if ask:
            pos["ask"] = float(ask)
        self._paper_quote(pos, ltp, bid, ask)
        if pos["state"] != "OPEN":
            return
        want = float(trade.get("SL", 0) or 0)
        if want and abs(want - pos["sl_want"]) >= 0.05:
            pos["sl_want"] = want
            self._jobs.put(("sl_sync", tid))

    def exit(self, trade, reason, ltp=0.0, bid=0.0, ask=0.0):
        tid = trade.get("Trade_ID")
        pos = self.positions.get(tid)
        if not pos and tid not in self._pending_new():
            return "NO_ACTIVE_ORDER"
        t4 = float(trade.get("Target_4") or trade.get("T4") or 0)     # the forward test calls it Target_4
        exch = str(((pos or {}).get("inst") or {}).get("exchange") or trade.get("Exchange") or "").upper()
        if reason == "Target 5 Hit" and self.settings.get("t5_runner", True) and t4 > 0 \
                and exch not in T5_FULL_CLOSE_EXCHANGES:
            self._jobs.put(("runner", (tid, t4, float(ltp or 0), float(bid or 0), float(ask or 0))))
            return "T5: HALF EXIT QUEUED"
        self._jobs.put(("exit_req", (tid, reason, float(ltp or 0), float(bid or 0), float(ask or 0))))
        return "EXIT QUEUED"

    def _job_runner(self, arg):
        """T5 hit on a strategy trade: book half the lots, keep the rest as a runner whose Dhan SL
        moves up to T4. The SL quantity is cut to the runner BEFORE the booked half is sold, so
        Dhan never holds more SELL quantity than the position. One lot: nothing is sold, the whole
        position runs with its SL at T4. Anything that cannot be done safely = a normal full exit."""
        tid, t4, ltp, bid, ask = arg
        pos = self.positions.get(tid)
        if not pos or pos["state"] != "OPEN":
            return self._job_exit_req((tid, "Target 5 Hit", ltp, bid, ask))
        buy = pos["side"] == "BUY"
        if (buy and t4 >= ltp) or (not buy and t4 <= ltp) or not pos["sl_oid"]:
            return self._job_exit_req((tid, "Target 5 Hit", ltp, bid, ask))
        unit = max(1, int(pos["qty"]) // max(1, int(pos.get("lots") or 1)))
        lots = int(pos["filled"]) // unit
        book_lots = lots // 2
        keep = int(pos["filled"]) - book_lots * unit
        exit_side = "SELL" if buy else "BUY"
        trig = tick_round(t4, inst_tick(pos["inst"]))
        try:
            self.broker.modify(pos["sl_oid"], pos["inst"], exit_side, keep, "SL", price=self._sl_order_px(pos, trig),
                               trigger=trig, product=self.settings["product"], tag=pos["sl_tag"])
        except Exception as e:
            self.log(f"⚠️ [ORDER] Runner SL move failed {pos['inst'].get('tsym')} ({e}); full exit at T5")
            return self._job_exit_req((tid, "Target 5 Hit", ltp, bid, ask))
        pos.update(sl_trigger=trig, sl_want=trig, sl_user=trig, last_ltp=ltp or pos.get("last_ltp", 0),
                   runner=True, manual=True, target=0.0, timeframe=f"{pos.get('timeframe', '')} runner".strip())
        self._record(pos, exit_side, keep, trig, pos["sl_oid"], "SL MOVED", "T5 runner: SL at T4")
        if book_lots <= 0:
            pos["note"] = "T5 hit: 1 lot, running with SL at T4"
            return
        half = dict(pos, trade_id=f"{tid}-T5", qty=book_lots * unit, lots=book_lots, filled=book_lots * unit,
                    sl_oid="", sl_tag="", state="CLOSING", exit_oid="", exit_tries=0, exit_reason="Target 5 Hit (half)",
                    runner=False, manual=True, bid=bid or pos.get("bid", 0), ask=ask or pos.get("ask", 0),
                    timeframe="T5 booked", note="")
        pos["qty"] = pos["filled"] = keep
        pos["lots"] = lots - book_lots
        pos["note"] = f"T5 hit: {book_lots} lot(s) booked, {pos['lots']} running with SL at T4"
        self.positions[half["trade_id"]] = half
        self._send_exit(half)

    def _pending_new(self):
        return {a[0].get("Trade_ID") for j, a in list(self._jobs.queue) if j == "new"}

    def _job_exit_req(self, arg):
        if len(arg) == 5:
            tid, reason, ltp, bid, ask = arg
        else:
            tid, reason, ltp = arg[:3]
            bid, ask = 0.0, 0.0
        pos = self.positions.get(tid)
        if not pos or pos["state"] not in ("OPENING", "OPEN"):
            return
        pos["exit_reason"] = reason
        if ltp:
            pos["last_ltp"] = ltp
        if bid:
            pos["bid"] = bid
        if ask:
            pos["ask"] = ask
        pos["state"] = "CLOSING"
        self._job_exit(pos)

    def pop_forced_close(self, trade_id):
        """A close that happened at the broker (SL filled, rejected entry, kill switch). Used once."""
        with self._flock:
            return self._forced.pop(trade_id, None)

    def kill(self):
        """Stop everything: auto-trading off, pending orders cancelled, open positions exited."""
        self.auto_trade = False
        n = sum(1 for p in list(self.positions.values()) if p["state"] in ("OPENING", "OPEN"))
        self._jobs.put(("kill", None))
        self.alert("🛑 KILL SWITCH", f"Auto-trading off; exiting {n} position(s)")
        return n

    def _job_kill(self, _):
        for pos in list(self.positions.values()):
            if pos["state"] in ("OPENING", "OPEN"):
                pos["exit_reason"] = "Kill switch"
                pos["state"] = "CLOSING"
                try:
                    self._job_exit(pos)
                except Exception as e:
                    self.log(f"[ORDERS] Kill exit failed for {pos['trade_id']}: {e}")

    def summary(self):
        try:
            today = [p for p in list(self.positions.values()) if p["date"] == self._today()]
        except RuntimeError:
            today = []
        if True:
            return {
                "broker": BROKER_LABELS.get(self.broker_name or self.settings["broker"], "-"),
                "connected": self.connected,
                "test_mode": self.test_mode,
                "auto": self.auto_trade,
                "trades": sum(1 for p in today if p["state"] != "FAILED"),
                "open": sum(1 for p in today if p["state"] in OPEN_STATES),
                "pnl_rs": round(self.realized_rs + self._open_pnl(), 2),
                "status": self.status_msg,
                "note": self._limit_note,
                "broker_note": getattr(self, "broker_note", ""),
            }

    def _open_pnl(self):
        tot = 0.0
        for p in list(self.positions.values()):
            if p["state"] == "OPEN" and p.get("last_ltp") and p["entry_px"]:
                sgn = 1 if p["side"] == "BUY" else -1
                tot += sgn * (p["last_ltp"] - p["entry_px"]) * p["filled"] * p.get("mult", 1)
        return tot

    def order_ref(self, trade_id):
        """What the forward-test sheet shows in Order_ID: the broker order id, or why there is none."""
        p = self.positions.get(trade_id)
        if p:
            return p.get("entry_oid") or ""
        why = self.skipped.get(trade_id)
        return f"No order: {why}" if why else ""

    def order_status_for(self, trade_id):
        p = self.positions.get(trade_id)
        if not p:
            why = self.skipped.get(trade_id)
            return f"No order: {why}" if why else ""
        return {"OPENING": "Pending", "OPEN": "Filled", "CLOSING": "Exiting",
                "CLOSED": "Closed", "FAILED": "Rejected"}.get(p["state"], p["state"])

    # ════════════════════════════════════════════════════════
    # internals
    # ════════════════════════════════════════════════════════
    def _tag(self, leg):
        self._seq = (self._seq + 1) % 100
        return f"PV{self.clock().strftime('%y%m%d%H%M%S')}{self._seq:02d}{leg}"   # 17 chars

    def _record(self, pos, action, qty, price, oid, status, remark=""):
        inst = pos["inst"]
        row = {"time": self.clock().strftime("%H:%M:%S"), "contract": inst.get("tsym", ""),
               "action": action, "qty": qty, "price": round(float(price or 0), 2),
               "order_id": oid, "status": status, "remark": remark}
        self.recent.append(row)
        del self.recent[:-50]
        try:
            self.order_logger(mode=f"{'TEST' if self.test_mode else 'LIVE'}-{self.broker_name}", symbol=inst.get("symbol", ""),
                              opt_type=inst.get("opt_type", ""), strike=inst.get("strike", ""),
                              token=inst.get("token", ""), action=action, qty=qty, price=float(price or 0),
                              order_id=oid, status=status, remark=remark)
        except Exception as e:
            self.log(f"[ORDERS] Order log write failed: {e}")

    def _force_close(self, pos, px, reason):
        with self._flock:
            self._forced[pos["trade_id"]] = (round(float(px or 0), 2), reason)

    def _book_pnl(self, pos):
        if pos["entry_px"] and pos["exit_px"] and pos["filled"]:
            sgn = 1 if pos["side"] == "BUY" else -1
            self.realized_rs += sgn * (pos["exit_px"] - pos["entry_px"]) * pos["filled"] * pos.get("mult", 1)
            lim = abs(float(self.settings["max_loss_rs"]))
            if loss_limit_hit(self.realized_rs, lim) and not self._limit_note:
                self._limit_note = f"Max loss ₹{lim:,.0f} hit: no new entries today"
                self.alert("⚠️ MAX LOSS HIT", self._limit_note)

    def _worker(self):
        while True:
            job, arg = self._jobs.get()
            try:
                with self._lock:
                    if self.broker is None and job != "save":
                        continue
                    if job == "save":
                        pass
                    elif job in ("new", "exit_req", "kill", "modify_req", "runner"):
                        getattr(self, f"_job_{job}")(arg)
                    else:
                        pos = self.positions.get(arg)
                        if pos is None:
                            continue
                        getattr(self, f"_job_{job}")(pos)
                    self._save_state()
            except Exception as e:
                self.log(f"[ORDERS] {job} failed: {e}")
            finally:
                self._jobs.task_done()

    # ── jobs (run on the worker thread, under the lock) ─────
    def _job_enter(self, pos):
        if pos["state"] != "OPENING" or pos["entry_oid"]:
            return
        b = self.broker
        try:
            pos["inst"] = b.resolve(pos["inst"])
        except Exception as e:
            return self._entry_failed(pos, str(e))
        s = self.settings
        px = pos["signal_px"]
        ltp = pos.get("last_ltp") or px
        bid = pos.get("bid", 0.0)
        ask = pos.get("ask", 0.0)

        if pos.get("manual"):
            otype = pos["manual_type"]
            price = pos["manual_px"] if otype == "LIMIT" else 0.0
        elif s.get("smart_execution", True) or s.get("entry_type") in ("SMART_LIMIT", "LIMIT"):
            otype, price, rationale = smart_execution.compute_buy_entry_price(ltp=ltp, bid=bid, ask=ask, signal_ep=px)
            mid = (float(bid) + float(ask)) / 2 if bid and ask else 0.0
            refs = [float(v) for v in (px, ltp, mid) if v]
            pos["cap_ref"] = (max if pos["side"] == "BUY" else min)(refs) if refs else 0.0
            cap = self._entry_cap(pos)
            if cap and price > cap:
                price, rationale = cap, f"{rationale}; capped at signal +{s.get('entry_cap_pct')}% ({cap:.2f})"
            pos["exec_rationale"] = rationale
            self.log(f"[SMART-EXEC] {pos['inst'].get('tsym')} Entry: {rationale}")
        elif s["entry_type"] == "LIMIT":
            buf = 1 + float(s["limit_buffer_pct"]) / 100 if pos["side"] == "BUY" else 1 - float(s["limit_buffer_pct"]) / 100
            otype, price = "LIMIT", tick_round(px * buf)
        else:
            otype, price = "MARKET", 0.0
        if price:     # every order price is a multiple of the contract's tick (0.05 NIFTY, 0.10 Crude)
            price = tick_round(price, inst_tick(pos["inst"]))
        try:
            oid = b.place(pos["inst"], pos["side"], pos["qty"], otype, price=price,
                          product=s["product"], tag=pos["entry_tag"])
        except Exception as e:
            oid = self._find_by_tag(pos["entry_tag"])     # did it reach the broker despite the error?
            if not oid:
                return self._entry_failed(pos, str(e))
        pos["entry_oid"] = oid
        pos["placed_at"] = time.time()
        pos["send_ms"] = int((pos["placed_at"] - float(pos.get("t_signal") or pos["placed_at"])) * 1000)
        pos["entry_order_px"] = price
        self._record(pos, pos["side"], pos["qty"], price or px, oid, "PLACED",
                     f"{otype} {pos['lots']} lot(s) | {pos['timeframe']} | sent in {pos['send_ms']} ms")
        self.log(f"✅ [ORDER] {pos['side']} {pos['inst'].get('tsym')} x{pos['qty']} {otype} {price or ''} → {oid}")

    def _job_cap_cancel(self, pos):
        if pos["state"] == "OPENING" and pos["entry_oid"]:
            self._cancel_entry(pos, f"Not filled at the cap {self._entry_cap(pos):.2f}: price ran away")

    def _cancel_entry(self, pos, msg):
        """Cancel an unfilled entry; a part fill stays open (with its SL), nothing filled = failed."""
        pos["cancel_reason"] = msg
        try:
            self.broker.cancel(pos["entry_oid"], pos["inst"], pos["entry_tag"])
        except Exception as e:
            self.log(f"[ORDERS] Entry cancel {pos['entry_oid']} raised {e}; checking its status")
        st = self._wait_final(pos["entry_oid"])
        if st and st.status == PENDING:
            pos["note"] = "Entry cancel not confirmed; check Dhan"
            return
        if st and (st.status == FILLED or st.filled_qty):
            return self._apply_entry_status(pos, st)
        self._entry_not_filled(pos)

    def _entry_not_filled(self, pos):
        msg = pos.get("cancel_reason") or "Not filled"
        self._record(pos, pos["side"], pos["qty"], pos.get("entry_order_px", 0), pos["entry_oid"], "CANCELLED", msg)
        pos["state"] = "FAILED"
        pos["note"] = msg
        self._force_close(pos, pos["signal_px"], "Not filled (price cap)")
        self.log(f"⏭ [ORDER] {pos['inst'].get('tsym')}: {msg}")

    def _entry_failed(self, pos, msg):
        pos["state"] = "FAILED"
        pos["note"] = msg
        self._record(pos, pos["side"], pos["qty"], pos["signal_px"], pos["entry_oid"] or "-", "REJECTED", msg)
        self._force_close(pos, pos["signal_px"], "Order Rejected")
        self.alert(f"❌ ORDER REJECTED {pos['inst'].get('tsym')}", msg[:120])
        self.log(f"❌ [ORDER] Entry rejected {pos['inst'].get('tsym')}: {msg}")

    def _find_by_tag(self, tag):
        try:
            for oid, st in self.broker.orders().items():
                if st.tag == tag:
                    return oid
        except Exception:
            pass
        return ""

    def _sl_order_px(self, pos, trigger):
        gap = float(self.settings["sl_limit_gap_pct"]) / 100
        return tick_round(trigger * (1 - gap) if pos["side"] == "BUY" else trigger * (1 + gap), inst_tick(pos["inst"]))

    def _job_place_sl(self, pos):
        if pos["state"] != "OPEN" or pos["sl_oid"] or not self.settings["sl_at_broker"]:
            return
        trig = tick_round(pos["sl_want"], inst_tick(pos["inst"]))
        if trig <= 0:
            return
        ltp = pos.get("last_ltp") or pos["entry_px"]
        if (pos["side"] == "BUY" and trig >= ltp) or (pos["side"] == "SELL" and trig <= ltp):
            pos["note"] = "SL already crossed; app exits on the next tick"
            return
        if pos.get("sl_replaced"):
            # a re-placed SL: only while Dhan still holds the position (a pending SELL with no
            # position would open a short if it triggered)
            try:
                held = self.broker.positions()
            except Exception:
                held = {}
            if not held.get(str(pos["inst"].get("inst_id", pos["inst"].get("token")))):
                return
        exit_side = "SELL" if pos["side"] == "BUY" else "BUY"
        pos["sl_tag"] = self._tag("S")
        try:
            oid = self.broker.place(pos["inst"], exit_side, pos["filled"], "SL", price=self._sl_order_px(pos, trig),
                                    trigger=trig, product=self.settings["product"], tag=pos["sl_tag"])
        except Exception as e:
            pos["note"] = f"SL order failed ({e}); app watches the SL"
            self.alert(f"⚠️ SL ORDER FAILED {pos['inst'].get('tsym')}", "The app will exit on its own SL check")
            self.log(f"⚠️ [ORDER] SL order failed {pos['inst'].get('tsym')}: {e}")
            return
        pos["sl_oid"], pos["sl_trigger"] = oid, trig
        self._record(pos, exit_side, pos["filled"], trig, oid, "SL PLACED", f"trigger {trig}")

    def _job_sl_sync(self, pos):
        if pos["state"] != "OPEN":
            return
        if not pos["sl_oid"]:
            return self._job_place_sl(pos)
        trig = tick_round(pos["sl_want"], inst_tick(pos["inst"]))
        if abs(trig - pos["sl_trigger"]) < inst_tick(pos["inst"]) / 2:
            return
        exit_side = "SELL" if pos["side"] == "BUY" else "BUY"
        try:
            self.broker.modify(pos["sl_oid"], pos["inst"], exit_side, pos["filled"], "SL",
                               price=self._sl_order_px(pos, trig), trigger=trig,
                               product=self.settings["product"], tag=pos["sl_tag"])
            pos["sl_trigger"] = trig
            self._record(pos, exit_side, pos["filled"], trig, pos["sl_oid"], "SL MOVED", f"trigger {trig}")
        except Exception as e:
            pos["note"] = f"SL move failed ({e}); app watches the SL"
            self.log(f"⚠️ [ORDER] SL move failed {pos['inst'].get('tsym')}: {e}")

    def _job_exit(self, pos):
        if pos["state"] != "CLOSING" or pos["exit_oid"]:
            return
        b = self.broker
        book = self._safe_orders()
        # 1. entry still pending → cancel it; exit only what was filled
        if pos["entry_oid"] and pos["filled"] < pos["qty"]:
            st = book.get(pos["entry_oid"])
            if st and st.status == PENDING:
                try:
                    b.cancel(pos["entry_oid"], pos["inst"], pos["entry_tag"])
                except Exception:
                    pass
                book = self._safe_orders()
                st = book.get(pos["entry_oid"])
            if st:
                self._apply_entry_status(pos, st, from_exit=True)
        if not pos["filled"]:
            pos["state"] = "CLOSED"
            self._record(pos, pos["side"], pos["qty"], 0, pos["entry_oid"] or "-", "CANCELLED",
                         f"entry cancelled ({pos['exit_reason']})")
            if pos.get("user_exit") and not pos.get("manual"):
                self._force_close(pos, pos.get("last_ltp") or pos["signal_px"], pos["exit_reason"])
            return
        # 2. broker SL: cancel it and WAIT for Dhan to confirm before sending the exit, so the
        #    position is never sold twice (SL fill + exit). Already filled = closed by the SL.
        if pos["sl_oid"]:
            st = book.get(pos["sl_oid"])
            if st is None or st.status == PENDING:
                try:
                    b.cancel(pos["sl_oid"], pos["inst"], pos["sl_tag"])
                except Exception as e:
                    self.log(f"[ORDERS] SL cancel {pos['sl_oid']} raised {e}; checking its status")
                st = self._wait_final(pos["sl_oid"])
            if st and st.status == FILLED:
                return self._closed_by_sl(pos, st)
            if st is None or st.status == PENDING:
                pos["sl_cancel_tries"] = int(pos.get("sl_cancel_tries", 0)) + 1
                if pos["sl_cancel_tries"] < 3:
                    self.log(f"⚠️ [ORDER] SL cancel not confirmed for {pos['inst'].get('tsym')}; exit held, retrying")
                    self._jobs.put(("exit", pos["trade_id"]))
                else:
                    pos["note"] = "SL cancel not confirmed: broker SL still live, exit held. Check Dhan."
                    self.alert(f"🚨 EXIT HELD {pos['inst'].get('tsym')}", "Broker SL still live; close it in Dhan if needed")
                return
            pos["sl_oid"] = ""
        self._send_exit(pos)

    def _wait_final(self, oid, timeout=None):
        """Re-read an order until it is no longer pending (or the wait ends). Returns its status."""
        timeout = self.cancel_wait_s if timeout is None else timeout
        end = time.time() + timeout
        st = self._safe_orders().get(oid)
        while (st is None or st.status == PENDING) and time.time() < end:
            time.sleep(0.25)
            st = self._safe_orders().get(oid)
        return st

    def _send_exit(self, pos):
        exit_side = "SELL" if pos["side"] == "BUY" else "BUY"
        ltp = pos.get("last_ltp") or pos["entry_px"] or pos["signal_px"]
        bid = pos.get("bid", 0.0)
        ask = pos.get("ask", 0.0)

        if pos["exit_reason"] == "Kill switch" or pos["exit_tries"] >= 1:
            otype, price = "MARKET", 0.0      # STOP, or a retry after a failed exit: go straight to market
        elif self.settings.get("smart_execution", True):
            otype, price, rationale = smart_execution.compute_sell_exit_price(ltp=ltp, bid=bid, ask=ask)
            pos["exit_rationale"] = rationale
            self.log(f"[SMART-EXEC] {pos['inst'].get('tsym')} Exit: {rationale}")
        else:
            buf = float(self.settings["limit_buffer_pct"]) * 4 / 100          # marketable limit: 4× the entry buffer
            price = tick_round(ltp * (1 - buf) if exit_side == "SELL" else ltp * (1 + buf))
            otype = "LIMIT"
        if price:
            price = tick_round(price, inst_tick(pos["inst"]))
        pos["exit_tag"] = self._tag("X")
        pos["exit_tries"] += 1
        try:
            oid = self.broker.place(pos["inst"], exit_side, pos["filled"], otype, price=price,
                                    product=self.settings["product"], tag=pos["exit_tag"])
        except Exception as e:
            oid = self._find_by_tag(pos["exit_tag"])
            if not oid:
                self._record(pos, exit_side, pos["filled"], price, "-", "EXIT FAILED", str(e))
                if pos["exit_tries"] < 3:
                    self._jobs.put(("exit", pos["trade_id"]))
                else:
                    pos["note"] = "EXIT FAILED: close this position in the broker app"
                    self.alert(f"🚨 EXIT FAILED {pos['inst'].get('tsym')}", "Close it manually in the broker app")
                return
        pos["exit_oid"], pos["exit_placed_at"], pos["exit_chased"] = oid, time.time(), False
        self._record(pos, exit_side, pos["filled"], price or ltp, oid, "EXIT PLACED", f"{otype} | {pos['exit_reason']}")

    def _entry_cap(self, pos):
        """Highest price a strategy entry may pay (price at order time + entry_cap_pct), 0 = no cap."""
        pct = float(self.settings.get("entry_cap_pct") or 0)
        if pct <= 0 or pos.get("manual") or not pos.get("signal_px"):
            return 0.0
        tick = inst_tick(pos["inst"])
        # measured from the price when the order went out (a gap past the level is still taken,
        # 9 Nov rule), so only a further run-away is refused
        ref = float(pos.get("cap_ref") or pos["signal_px"])
        px = ref * (1 + pct / 100) if pos["side"] == "BUY" else ref * (1 - pct / 100)
        return tick_round(px, tick)

    def _job_chase(self, pos):
        """Unfilled entry, every chase_after_s: 1st step half way to the ask, 2nd and 3rd at the ask
        (it may have moved), never past the cap; the last step is a LIMIT at the cap (or MARKET with no cap).
        If the ask is already past the cap the entry is cancelled: no overpaying. Exit: MARKET."""
        if pos["state"] == "OPENING" and pos["entry_oid"]:
            oid, side, qty, tag = pos["entry_oid"], pos["side"], pos["qty"], pos["entry_tag"]
            buy = side == "BUY"
            tick = inst_tick(pos["inst"])
            curr_px = float(pos.get("entry_order_px") or pos["signal_px"])
            ask, bid = float(pos.get("ask") or 0), float(pos.get("bid") or 0)
            ltp = float(pos.get("last_ltp") or pos["signal_px"])
            cap = self._entry_cap(pos)
            steps = int(pos.get("chase_steps", 1))
            far = ask if buy else bid                    # the side that fills now
            try:
                if steps < MAX_CHASE_STEPS:
                    if far > 0:
                        gap = (far - curr_px) if buy else (curr_px - far)
                        # 1st step: half way to the ask; later steps: the (new) ask itself
                        move = (max(tick, gap / 2) if steps <= 1 else gap) if gap > 0 else 0
                        new_px = curr_px + move if buy else curr_px - move
                        new_px = min(new_px, far) if buy else max(new_px, far)
                        why = f"step {steps}: {'half way to' if steps <= 1 else 'at'} the {'ask' if buy else 'bid'} {far:.2f}"
                    else:
                        new_px, why = smart_execution.compute_chase_modification(side, curr_px, bid=bid, ask=ask, ltp=ltp)
                    if cap:
                        new_px = min(new_px, cap) if buy else max(new_px, cap)
                    new_px = tick_round(new_px, tick)
                    if (buy and new_px >= curr_px + tick / 2) or (not buy and 0 < new_px <= curr_px - tick / 2):
                        self.broker.modify(oid, pos["inst"], side, qty, "LIMIT", price=new_px,
                                           product=self.settings["product"], tag=tag)
                        pos["entry_order_px"] = new_px
                        self._record(pos, side, qty, new_px, oid, "MODIFIED", f"Chase {why}")
                        self.log(f"[SMART-EXEC] Chase {oid} -> {new_px} ({why})")
                    return
                # last step
                if cap:
                    if far > 0 and ((buy and far > cap) or (not buy and far < cap)):
                        return self._cancel_entry(pos, f"Not filled: price ran past the cap {cap:.2f} (ask {far:.2f})")
                    if abs(cap - curr_px) >= tick / 2:
                        self.broker.modify(oid, pos["inst"], side, qty, "LIMIT", price=cap,
                                           product=self.settings["product"], tag=tag)
                        pos["entry_order_px"] = cap
                        self._record(pos, side, qty, cap, oid, "MODIFIED", f"last step: LIMIT at the cap {cap:.2f}")
                    pos["cap_deadline"] = time.time() + float(self.settings["chase_after_s"]) * 2
                else:
                    self.broker.modify(oid, pos["inst"], side, qty, "MARKET", product=self.settings["product"], tag=tag)
                    self._record(pos, side, qty, 0, oid, "MODIFIED", "unfilled LIMIT → MARKET")
            except Exception as e:
                self.log(f"[ORDERS] Could not chase {oid}: {e}")
            return
        if pos["state"] == "CLOSING" and pos["exit_oid"]:
            oid, side, qty, tag = pos["exit_oid"], ("SELL" if pos["side"] == "BUY" else "BUY"), pos["filled"], pos["exit_tag"]
            try:
                self.broker.modify(oid, pos["inst"], side, qty, "MARKET", product=self.settings["product"], tag=tag)
                self._record(pos, side, qty, 0, oid, "MODIFIED", "unfilled exit LIMIT → MARKET")
            except Exception as e:
                self.log(f"[ORDERS] Could not convert exit {oid} to MARKET: {e}")

    # ── monitor (status polling and reconciliation) ─────────
    def _safe_orders(self):
        try:
            return self.broker.orders() if self.broker else {}
        except Exception as e:
            self.log(f"[ORDERS] Order book read failed: {e}")
            return {}

    def _apply_entry_status(self, pos, st, from_exit=False):
        if st.status == FILLED or (st.status in (CANCELLED, REJECTED) and st.filled_qty > 0):
            pos["filled"] = filled_in_order_units(pos, st.filled_qty) or pos["qty"]
            pos["entry_px"] = st.avg_price or pos["signal_px"]
            if not from_exit and pos["state"] == "OPENING":
                pos["state"] = "OPEN"
                pos["fill_ms"] = int((time.time() - float(pos.get("placed_at") or time.time())) * 1000)
                ref = float(pos.get("signal_px") or 0)
                pos["slip"] = round((pos["entry_px"] - ref) * (1 if pos["side"] == "BUY" else -1), 2) if ref else 0.0
                self._record(pos, pos["side"], pos["filled"], pos["entry_px"], pos["entry_oid"], "FILLED",
                             f"signal→sent {pos.get('send_ms', 0)} ms, sent→fill {pos['fill_ms']} ms, "
                             f"vs signal {pos['slip']:+.2f}")
                self.log(f"🎯 [ORDER] Entry FILLED for {pos['inst'].get('tsym')} @ {pos['entry_px']:.2f}. Immediately placing broker Stop-Loss (trig {pos['sl_want']})...")
                self._jobs.put(("place_sl", pos["trade_id"]))
        elif st.status in (CANCELLED, REJECTED) and not from_exit:
            if st.status == CANCELLED and pos.get("cancel_reason"):
                self._entry_not_filled(pos)
            else:
                self._entry_failed(pos, st.message or st.status.lower())

    def _closed_by_sl(self, pos, st):
        pos["exit_oid"] = pos["sl_oid"]
        pos["exit_px"] = st.avg_price or pos["sl_trigger"]
        pos["state"] = "CLOSED"
        self._book_pnl(pos)
        self._record(pos, "SELL" if pos["side"] == "BUY" else "BUY", pos["filled"], pos["exit_px"],
                     pos["sl_oid"], "SL FILLED", pos.get("exit_reason") or "broker stop-loss")
        if not pos.get("exit_reason") and not pos.get("manual"):
            self._force_close(pos, pos["exit_px"], "SL Hit (broker)")

    def _keepalive(self):
        """Market hours with nothing open: one cheap call every keepalive_s keeps the HTTPS
        connection to Dhan warm (the next order skips the TLS handshake) and checks the token."""
        now = time.time()
        if self.broker is None or not hasattr(self.broker, "keepalive") or now - self._last_keepalive < self.keepalive_s:
            return
        t = self.clock().time()
        if not (dt_time(9, 0) <= t <= dt_time(23, 30)):
            return
        self._last_keepalive = now
        if getattr(self, "_ready_day", None) == self._today() and \
                any(p["state"] in OPEN_STATES for p in list(self.positions.values())):
            return                                 # the order-book polls already keep it warm
        try:
            f = self.broker.keepalive()
            day = self._today()
            if getattr(self, "_ready_day", None) != day:   # first check of the day (from 9:00)
                self._ready_day = day
                self.log(f"[ORDERS] Dhan ready: token OK, funds ₹{f:,.0f}" if f is not None
                         else "[ORDERS] Dhan ready: token OK")
        except Exception as e:
            self.log(f"[ORDERS] Dhan keep-alive failed (check the token before 9:15): {e}")

    def poll_once(self):
        with self._lock:
            live = [p for p in self.positions.values() if p["state"] in OPEN_STATES]
            if not live or self.broker is None:
                return
            book = self._safe_orders()
            now = time.time()
            for pos in live:
                if pos["state"] == "OPENING" and pos["entry_oid"]:
                    st = book.get(pos["entry_oid"])
                    if st:
                        self._apply_entry_status(pos, st)
                    # Unfilled LIMIT / SMART_LIMIT entry: first chase steps the limit to the ask,
                    # a second one (another chase_after_s later) converts it to MARKET.
                    steps = int(pos.get("chase_steps", 1 if pos.get("chased") else 0))
                    last = pos.get("chased_at") or pos["placed_at"]
                    if pos["state"] == "OPENING" and steps < MAX_CHASE_STEPS and not pos.get("manual") \
                            and self.settings["entry_type"] in ("LIMIT", "SMART_LIMIT") \
                            and now - last >= float(self.settings["chase_after_s"]):
                        pos["chased"], pos["chase_steps"], pos["chased_at"] = True, steps + 1, now
                        self._jobs.put(("chase", pos["trade_id"]))
                    elif pos["state"] == "OPENING" and pos.get("cap_deadline") and now >= pos["cap_deadline"]:
                        pos["cap_deadline"] = 0          # LIMIT at the cap still not filled: price ran away
                        self._jobs.put(("cap_cancel", pos["trade_id"]))
                elif pos["state"] == "OPEN" and pos["sl_oid"]:
                    st = book.get(pos["sl_oid"])
                    if st and st.status == FILLED:
                        self._closed_by_sl(pos, st)
                    elif st and st.status in (CANCELLED, REJECTED):
                        pos["sl_oid"] = ""
                        pos["note"] = f"Broker SL {st.status.lower()} ({st.message}); app watches the SL"
                        self.log(f"⚠️ [ORDER] {pos['note']}")
                        if int(pos.get("sl_replaced", 0)) < 1 and self.settings["sl_at_broker"]:
                            pos["sl_replaced"] = int(pos.get("sl_replaced", 0)) + 1
                            self._jobs.put(("place_sl", pos["trade_id"]))
                elif pos["state"] == "CLOSING" and pos["exit_oid"]:
                    st = book.get(pos["exit_oid"])
                    if st and st.status == FILLED:
                        pos["exit_px"] = st.avg_price or pos.get("last_ltp", 0)
                        pos["state"] = "CLOSED"
                        self._book_pnl(pos)
                        self._record(pos, "SELL" if pos["side"] == "BUY" else "BUY", pos["filled"],
                                     pos["exit_px"], pos["exit_oid"], "EXIT FILLED", pos["exit_reason"])
                        if pos["exit_reason"] in ("Kill switch", "EOD 3PM (engine)") or \
                                (pos.get("user_exit") and not pos.get("manual")):
                            self._force_close(pos, pos["exit_px"], pos["exit_reason"])
                    elif st and st.status in (CANCELLED, REJECTED):
                        self._record(pos, "EXIT", pos["filled"], 0, pos["exit_oid"], "EXIT REJECTED", st.message)
                        pos["exit_oid"] = ""
                        if pos["exit_tries"] < 3:
                            self._jobs.put(("exit", pos["trade_id"]))
                        else:
                            pos["note"] = "EXIT FAILED: close this position in the broker app"
                            self.alert(f"🚨 EXIT FAILED {pos['inst'].get('tsym')}", "Close it manually in the broker app")
                    elif st and not pos["exit_chased"] and now - pos["exit_placed_at"] >= float(self.settings["chase_after_s"]):
                        pos["exit_chased"] = True
                        self._jobs.put(("chase", pos["trade_id"]))
            # safety net: 3 PM square-off of anything the strategy did not close
            now_t = self.clock().time()
            for pos in live:
                if pos["state"] in ("OPENING", "OPEN") and now_t >= self.square_off_for(pos["inst"]):
                    pos["exit_reason"] = "EOD 3PM (engine)"   # name kept: the forward test matches it
                    pos["state"] = "CLOSING"
                    self._jobs.put(("exit", pos["trade_id"]))
            self._save_state()

    def _sync_with_broker(self, startup=False):
        """Compare our open positions with the broker's. Two misses in a row = closed outside the app."""
        with self._lock:
            live = [p for p in self.positions.values() if p["state"] == "OPEN"]
            if not live or self.broker is None:
                return
            try:
                held = self.broker.positions()
            except Exception as e:
                self.log(f"[ORDERS] Position check failed: {e}")
                return
            for pos in live:
                iid = str(pos["inst"].get("inst_id", pos["inst"].get("token")))
                if held.get(iid):
                    self._missing.pop(pos["trade_id"], None)
                    continue
                n = self._missing.get(pos["trade_id"], 0) + 1
                self._missing[pos["trade_id"]] = n
                if n >= 2 or startup:
                    if pos["sl_oid"]:
                        st = self._safe_orders().get(pos["sl_oid"])
                        if st and st.status == FILLED:
                            self._closed_by_sl(pos, st)
                            continue
                        try:
                            self.broker.cancel(pos["sl_oid"], pos["inst"], pos["sl_tag"])
                        except Exception:
                            pass
                    pos["state"] = "CLOSED"
                    pos["exit_px"] = pos.get("last_ltp") or pos["entry_px"]
                    self._book_pnl(pos)
                    self._record(pos, "-", pos["filled"], pos["exit_px"], "-", "CLOSED AT BROKER",
                                 "position no longer open at the broker")
                    self._force_close(pos, pos["exit_px"], "Closed at broker")
            self._save_state()

    def _monitor(self):
        while True:
            self._wake.wait(self.poll_s)
            self._wake.clear()
            try:
                self.poll_once()
                self._keepalive()
                if time.time() - self._last_reconcile >= self.reconcile_s:
                    self._last_reconcile = time.time()
                    self._sync_with_broker()
            except Exception as e:
                self.log(f"[ORDERS] Monitor error: {e}")
