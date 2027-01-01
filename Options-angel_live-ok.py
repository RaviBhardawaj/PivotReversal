"""
Angel One - Live Option Chain with Greeks
Control Panel + Google Sheets Feed
Fixes: expiry sort, max OI highlight, BSE/MCX exchange types
"""

import os, re, sys, time, pyotp, requests, threading, pickle, json, csv, socket, functools
import pandas as pd
import tkinter as tk
from tkinter import ttk, messagebox
from dotenv import load_dotenv
import logging as _logging, logzero as _logzero
# SmartApi logs every refused request with its full headers (API key, public IP, MAC address):
# keep those out of the app's log. Angel's error message still reaches the app's own lines.
# Silenced before SmartApi is imported (AJ, 28 Dec): its import looks up this Mac's IP and logs
# "Exception while retriving IP Address" when that fails, though it then always uses fixed values
# (its `finally` sets them), so the message never changed prices or orders.
_logzero.loglevel(_logging.CRITICAL)
from SmartApi import SmartConnect
try:
    import log_redact; log_redact.install()   # no API key / token in the SmartAPI library's error lines
except Exception:
    pass
from SmartApi.smartWebSocketV2 import SmartWebSocketV2
from datetime import datetime, date, timedelta
from datetime import time as dt_time
import gspread
from google.auth.transport.requests import Request
from google_auth_oauthlib.flow import InstalledAppFlow

# Force IPv4 socket resolution to eliminate 24s IPv6 fallback latency on macOS
_orig_getaddrinfo = socket.getaddrinfo
def _ipv4_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    try:
        res = _orig_getaddrinfo(host, port, family, type, proto, flags)
        ipv4 = [r for r in res if r[0] == socket.AF_INET]
        return ipv4 if ipv4 else res
    except Exception:
        return _orig_getaddrinfo(host, port, family, type, proto, flags)
socket.getaddrinfo = _ipv4_getaddrinfo

load_dotenv()
API_KEY     = os.getenv("ANGEL_API_KEY")
CLIENT_ID   = os.getenv("ANGEL_CLIENT_ID")
MPIN        = os.getenv("ANGEL_MPIN")
TOTP_SECRET = os.getenv("ANGEL_TOTP_SECRET")

SCRIP_URL      = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
SPREADSHEET_ID = "1TNuwFBf1xtTq7xyu_d32MPoWhSp7HzMdacNSnFV6i2U"
SCOPES         = ["https://www.googleapis.com/auth/spreadsheets"]
BASE_DIR       = os.path.dirname(os.path.abspath(__file__))
# A second instance (Crude Oil next to NIFTY) keeps its trades, orders, levels and caches in its own
# folder (PIVOT_DATA_DIR, e.g. instances/CRUDEOIL) and its own Google Sheet tabs (PIVOT_SHEET_SUFFIX).
# Keys (.env, credentials.json, token.pickle), the instrument list and the strategy settings
# (entry levels, strike zones, data source) stay shared in BASE_DIR.
DATA_DIR       = os.path.abspath(os.path.join(BASE_DIR, os.getenv("PIVOT_DATA_DIR"))) if os.getenv("PIVOT_DATA_DIR") else BASE_DIR
os.makedirs(DATA_DIR, exist_ok=True)
SHEET_SUFFIX   = (os.getenv("PIVOT_SHEET_SUFFIX") or "").rstrip()
DEFAULT_SYMBOL = (os.getenv("PIVOT_SYMBOL") or "").strip().upper()


def sheet_tab(name: str) -> str:
    """Google Sheet tab title of this instance ("Forward Test" / "Forward Test CRUDE")."""
    return f"{name} {SHEET_SUFFIX.strip()}" if SHEET_SUFFIX.strip() else name

try:
    from mapped_strikes_manager import mapped_strikes_mgr
except ImportError:
    mapped_strikes_mgr = None
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)
from brokers import (OrderEngine, ADAPTERS, BROKER_LABELS, ALL_LEVELS, LEVEL_LABELS,   # live orders
                     TIMEFRAMES, tf_levels, strike_selection_reason)
from dhan_data import (DhanFeed, is_plan_error as is_dhan_plan_error,          # Dhan market data
                       intraday_candles as dhan_intraday_candles, INDEX_IDS as DHAN_INDEX_IDS)
import trading_calendar as tcal                                                 # sessions, closes, holidays
import next_day_orders                                                          # next session's orders

# ── Exchange config ───────────────────────────────────────
EXCHANGE_CONFIG = {
    "NFO": {
        "symbols":       ["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY"],
        "exchange_type":  2,
        "spot_exchange":  1,
        "steps":         {"NIFTY":50,"BANKNIFTY":100,"FINNIFTY":50,"MIDCPNIFTY":25},
        "spot_tokens":   {"NIFTY":"99926000","BANKNIFTY":"99926009",
                          "FINNIFTY":"99926037","MIDCPNIFTY":"99926074"},
        "inst_types":    ["OPTIDX", "OPTSTK"],
    },
    "BFO": {
        "symbols":       ["SENSEX", "BANKEX"],
        "exchange_type":  7,
        "spot_exchange":  3,
        "steps":         {"SENSEX":100,"BANKEX":100},
        "spot_tokens":   {"SENSEX":"1","BANKEX":"500112"},
        "inst_types":    ["OPTIDX", "OPTSTK"],
    },
    "MCX": {
        "symbols":       ["CRUDEOIL","GOLD","SILVER","NATURALGAS"],
        "exchange_type":  5,
        "spot_exchange":  5,
        # CRUDEOIL strike step is read from the instrument list (50 today), not fixed here
        "steps":         {"GOLD":100,"SILVER":1000,"NATURALGAS":10},
        "spot_tokens":   {},
        "inst_types":    ["OPTFUT"],
    },
}

def get_symbol_exchange(symbol: str) -> str:
    """Determine exchange segment for any given symbol (NFO, BFO, or MCX)."""
    sym = (symbol or "").strip().upper()
    if sym in ("SENSEX", "BANKEX"):
        return "BFO"
    if sym in ("CRUDEOIL", "GOLD", "SILVER", "NATURALGAS"):
        return "MCX"
    if Session.scrip_df is not None:
        df = Session.scrip_df
        m = df[df["name"] == sym]
        if not m.empty:
            for seg in ["NFO", "BFO", "MCX"]:
                if (m["exch_seg"] == seg).any():
                    return seg
    return "NFO"

def get_symbol_step(symbol: str, exchange: str = "NFO") -> int:
    """Get or auto-detect strike step for any index or stock."""
    sym = (symbol or "").strip().upper()
    cfg = EXCHANGE_CONFIG.get(exchange, {})
    if sym in cfg.get("steps", {}):
        return cfg["steps"][sym]
    if Session.scrip_df is not None:
        df = Session.scrip_df
        sub = df[(df["name"] == sym) & (df["exch_seg"].isin([exchange, "NFO", "BFO", "MCX"])) & (df["strike"].astype(float) > 0)]
        if not sub.empty:
            strikes = sorted(set(sub["strike"].astype(float).div(100).astype(int)))
            diffs = [s2 - s1 for s1, s2 in zip(strikes[:-1], strikes[1:]) if s2 - s1 > 0]
            if diffs:
                from collections import Counter
                return Counter(diffs).most_common(1)[0][0]
    return 50

def get_symbol_lot_size(symbol: str, exchange: str = "NFO") -> int:
    """Retrieve official contract lot size for any symbol (NIFTY 1 lot = 65 qty)."""
    sym = (symbol or "").strip().upper()
    if sym == "NIFTY":
        return 65
    if Session.scrip_df is not None:
        df = Session.scrip_df
        sub = df[(df["name"] == sym) & (df["exch_seg"].isin([exchange, "NFO", "BFO", "MCX"]))]
        if not sub.empty and "lotsize" in sub.columns:
            try:
                ls = int(sub.iloc[0]["lotsize"])
                if ls > 0: return ls
            except Exception:
                pass
    defaults = {"NIFTY": 65, "BANKNIFTY": 15, "FINNIFTY": 25, "MIDCPNIFTY": 50, "SENSEX": 10, "BANKEX": 15,
                "CRUDEOIL": 100}
    return defaults.get(sym, 1)

def get_symbol_spot_token(symbol: str, exchange: str = "NFO") -> tuple:
    """Get (spot_token, spot_exchange_type) for any index or equity stock."""
    sym = (symbol or "").strip().upper()
    cfg = EXCHANGE_CONFIG.get(exchange, {})
    if sym in cfg.get("spot_tokens", {}):
        return str(cfg["spot_tokens"][sym]), cfg.get("spot_exchange", 1)
    if exchange == "MCX":
        # MCX options are options on the future: the "spot" is the near-month future (CRUDEOIL)
        try:
            return str(underlying_instrument(sym)[0]), 5
        except Exception:
            return "", 5
    if Session.scrip_df is not None:
        df = Session.scrip_df
        eq_seg = "BSE" if exchange == "BFO" else ("MCX" if exchange == "MCX" else "NSE")
        eq_match = df[(df["name"] == sym) & (df["exch_seg"] == eq_seg)]
        if not eq_match.empty:
            spot_exch = 3 if eq_seg == "BSE" else (5 if eq_seg == "MCX" else 1)
            return str(eq_match.iloc[0]["token"]), spot_exch
    return "", cfg.get("spot_exchange", 1)

ENTRY_BAND_PCT = 0.01   # a trade is taken only within 1% of its entry level (min 0.50)


OPEN_TRADE_STATUSES = ("Active", "Target 1 Hit", "Target 2 Hit", "Target 3 Hit", "Target 4 Hit", "Target 5 Hit")   # T5: the 5-lot exit's last lot runs on


def display_sl(trade_status: str, m5_state: str, sl: float, is_buy: bool, planned_ep: float,
               ll: float = 0.0, hh: float = 0.0, entry_sl: float = 0.0) -> str:
    """SL text for the dashboard and sheet. Once a trade is entered its SL is the LL (HH for a
    SELL) it was entered with, at every target and after the exit; when the SL has trailed
    (T1 -> entry, T2 -> T1 ...) the trailed stop follows in brackets. Before entry: a preview."""
    ts, m5 = str(trade_status or ""), str(m5_state or "")
    entered = ts in OPEN_TRADE_STATUSES or "CONFIRMED" in m5 or ("Hit" in ts) or ("Closed" in ts)
    if entered and (entry_sl > 0 or sl > 0):
        base = entry_sl if entry_sl > 0 else sl
        if sl > 0 and abs(sl - base) >= 0.01:
            return f"{base:.2f} (trail {sl:.2f})"
        return f"{base:.2f}"
    if entered or ("RECLAIM" in m5 if is_buy else "REJECT" in m5):
        if is_buy:
            eff = ll if (0 < ll < planned_ep) else (sl if (0 < sl < planned_ep) else round(planned_ep * 0.90, 2))
        else:
            eff = hh if hh > planned_ep else (sl if sl > planned_ep else round(planned_ep * 1.10, 2))
        return f"{eff:.2f}" if eff > 0 else "-"
    return "-"


def at_entry_price(ltp: float, entry_px: float, side: str) -> bool:
    """True when the live price is at the planned entry level: a SELL at or just under its
    level, a BUY at or just over it. Never chase a price that has already run away."""
    if ltp <= 0 or entry_px <= 0:
        return False
    band = max(entry_px * ENTRY_BAND_PCT, 0.5)
    if side == "SELL":
        return entry_px - band <= ltp <= entry_px + 0.05
    return entry_px - 0.05 <= ltp <= entry_px + band


# BUY chase room (AJ, 9 Nov): when price breaks the confirmation high in one jump (a fast
# reclaim, or a slow feed), the 1% band alone missed the trade for good. A BUY may still be
# taken while the LTP is no more than this fraction of the risk (entry - LL) above the
# entry, and still below T1. The trade is recorded at the real LTP.
BUY_CHASE_RISK_FRAC = 0.30

# Far entry (AJ, 21 Dec): a BUY is skipped when the confirmation candle's high is already at or
# above the level's first target (P for S1, S1 for S2). 25600 PE: S1 28.26, P 78.45, entry 94.80.
BUY_SKIP_FAR_ENTRY = True

# Fast reclaim buy (AJ, 21 Dec): once price has touched the BUY level (S1/S2 per the entry
# setting) and trades back above it, buy at once near the level instead of waiting for a 5M
# candle to close and buying its high. A setup that only came near the level (not touched)
# still uses the confirmation-candle rule.
FAST_RECLAIM_BUY = True


def buy_entry_ok(ltp: float, entry_px: float, ll: float = 0.0, t1: float = 0.0) -> bool:
    """True when a BUY may be taken at this LTP: inside the 1% entry band, or above it by at
    most BUY_CHASE_RISK_FRAC of the risk (entry - LL) and still below T1. Never at or above T1:
    a fill there has no room to the first target (25550 PE 23NOV, 9 Nov: entry 723.05, T1 718.25)."""
    if t1 > 0 and ltp >= t1:
        return False
    if at_entry_price(ltp, entry_px, "BUY"):
        return True
    if ltp <= 0 or entry_px <= 0 or ltp < entry_px or ll <= 0 or ll >= entry_px:
        return False
    return ltp <= entry_px + BUY_CHASE_RISK_FRAC * (entry_px - ll)


def session_range_ok(message: dict, ltp: float, low: float, high: float, now: datetime = None) -> bool:
    """True when the packet's day low / high can be trusted as today's: a trade today, the
    session open for DAY_RANGE_AFTER_MIN minutes, and the price inside that range."""
    now = now or datetime.now()
    if low <= 0 or high <= 0 or ltp <= 0 or not (low <= ltp <= high):
        return False
    if not is_live_market_open(now) or now.time() < _t_add(market_open_time(), DAY_RANGE_AFTER_MIN):
        return False
    return traded_today_tick(message, ltp, 0.0, now)


def traded_today_tick(message: dict, ltp: float, prev_ltp: float = 0.0, now: datetime = None) -> bool:
    """True when this feed tick is a real trade from today's session (09:15 IST onwards; 09:00 on MCX).
    Before the day's first trade the feed repeats yesterday's close and high/low."""
    now = now or datetime.now()
    if not is_live_market_open(now) or ltp <= 0:
        return False
    ltt = message.get("last_traded_timestamp") or 0
    try:
        ltt = float(ltt)
    except (TypeError, ValueError):
        ltt = 0
    if ltt > 0:
        if ltt > 1e12:            # milliseconds
            ltt /= 1000.0
        _o = market_open_time()
        start = now.replace(hour=_o.hour, minute=_o.minute, second=0, microsecond=0)
        return datetime.fromtimestamp(ltt) >= start
    # no trade time in this feed mode: only a price that moved during market hours counts
    return prev_ltp > 0 and abs(ltp - prev_ltp) > 1e-9


# ── Market session per exchange (NSE/BSE options vs MCX Crude Oil options) ──────────────
# One app instance trades one exchange: NFO/BFO (09:15-15:30) or MCX (09:00-23:30, or 23:55 while
# the US is on winter time). Every session time the strategy uses (open, 3 PM-style square-off,
# close, next-session levels) comes from session_times(), so Crude runs the same rules on its own
# clock: the square-off is 30 minutes before the close, as for NIFTY (15:00 for a 15:30 close).
ACTIVE_EXCHANGE = (os.getenv("PIVOT_EXCHANGE") or "NFO").strip().upper()
tcal.set_active_exchange(ACTIVE_EXCHANGE)


def set_active_exchange(exchange: str):
    """Called when the feed is prepared for a symbol: the session clock follows that exchange
    (here and in trading_calendar, for calls that give no symbol)."""
    global ACTIVE_EXCHANGE
    ACTIVE_EXCHANGE = (exchange or "NFO").strip().upper()
    tcal.set_active_exchange(ACTIVE_EXCHANGE)


def _t_add(t, minutes: int):
    """dt_time + minutes, kept inside the same day (capped at 23:59)."""
    m = min(max(t.hour * 60 + t.minute + minutes, 0), 23 * 60 + 59)
    return dt_time(m // 60, m % 60)


def session_times(exchange: str = None, day: date = None) -> dict:
    """Session clock of an exchange (default: the one this app instance trades), from
    trading_calendar: open, close, square_off (no new entries / close open trades, 30 minutes
    before the close: 15:00 for NSE), roll (show next session's levels from here) and
    next_levels (build next session's levels and orders)."""
    ex = (exchange or ACTIVE_EXCHANGE or "NFO").upper()
    day = day or datetime.now().date()      # the app's clock: MCX half-days / special sessions by date
    o, c = tcal.session_times(ex, day)
    sq = _t_add(c, -30)
    if ex == "MCX":
        sq = min(sq, MCX_SQUARE_OFF)        # Crude 23:00 (AJ, 1 Jan); an early close: 30 min before it
    # one square-off for every trade, TEST and LIVE alike (AJ, 1 Jan): NSE / BSE 15:00, Crude 23:00
    return {"open": o, "close": c, "square_off": sq, "lot_square_off": sq,
            "roll": tcal.levels_roll_time(ex, day), "next_levels": tcal.next_day_build_time(ex, day)}


def market_open_time(exchange: str = None) -> dt_time:
    return session_times(exchange)["open"]


def session_close_time(exchange: str = None) -> dt_time:
    return session_times(exchange)["close"]


# Crude (MCX) square-off on a normal day (AJ, 1 Jan 2027: "NSE BSE square-off at 3 PM and crude at
# 11 PM", TEST and LIVE the same). On an MCX early close (1 Jan 2027: 17:00) it is 30 min before it.
MCX_SQUARE_OFF = dt_time(23, 0)


def trade_square_off_time(trade: dict) -> dt_time:
    """Square-off time of the exchange the trade is on, on the trade's own day, whatever exchange
    this app instance is switched to: NSE / BSE 15:00, Crude 23:00 (16:30 on an MCX day that ends
    at 17:00). The same for TEST (5-lot) and LIVE trades, options and futures."""
    trade = trade or {}
    ex = str(trade.get('Exchange') or '').upper() or get_symbol_exchange(trade.get('Symbol', ''))
    return eod_square_off_time(ex, _trade_day(trade))


# ── NSE index options (29 Dec). Since 1 Jan 2027 every trade squares off at its exchange's one
#    time (trade_square_off_time), so this list no longer changes the time; kept for callers.
INDEX_3PM_SYMBOLS = {s.strip().upper() for s in (os.getenv("INDEX_3PM_SYMBOLS")
                     or "NIFTY,BANKNIFTY,FINNIFTY,MIDCPNIFTY").split(",") if s.strip()}


def is_index_option_3pm(trade: dict, exchange: str = None) -> bool:
    """Is this an option (CE / PE) on one of INDEX_3PM_SYMBOLS, which squares off at 3:00 PM?"""
    trade = trade or {}
    if str(trade.get('Type') or '').strip().upper() not in ('CE', 'PE'):
        return False                                   # futures rows are Type FUT
    sym = str(trade.get('Symbol') or '').strip().upper()
    ex = (exchange or str(trade.get('Exchange') or '') or get_symbol_exchange(sym)).upper()
    return sym in INDEX_3PM_SYMBOLS and ex != 'MCX'


def trade_exchange(trade: dict) -> str:
    trade = trade or {}
    return str(trade.get('Exchange') or '').upper() or get_symbol_exchange(trade.get('Symbol', ''))


def market_closed_for(trade: dict, now: datetime = None) -> bool:
    """Has the trade's own exchange closed for the day (NSE 15:30, MCX 23:30 / 23:55)?"""
    now = now or datetime.now()
    day = str((trade or {}).get('Date') or now.strftime('%Y-%m-%d'))
    if day < now.strftime('%Y-%m-%d'):
        return True
    return now.time() >= session_close_time(trade_exchange(trade))


def sync_state_closed(st, tracker, symbol="", ltp=0.0, exchange="", token="", timeframe="15M Intraday") -> dict:
    """A strike still shown as an open trade ("Active" / "Target N Hit") whose trade the tracker
    has closed (the 3 PM square-off, a restart, a manual exit) is shown closed too, so it leaves
    "Act on" for "Done today". Returns the closed trade, or None when nothing changed."""
    if st is None or tracker is None or st.trade_status not in OPEN_TRADE_STATUSES:
        return None
    side = "BUY" if getattr(st, "mode", "BUY") == "BUY" else "SELL"
    c = tracker.closed_for_state(symbol, st.opt_type, st.strike, getattr(st, "expiry", ""), side)
    if not c:
        # No closed trade either: if no trade is open on it, the row is a confirmation that was
        # never recorded. From the square-off time: in TEST it is squared off at its last price like
        # any test trade (listed under Closed); in LIVE there was never an order, so the row just
        # goes back to watching.
        if (not tracker.has_open_on(symbol, st.opt_type, st.strike, getattr(st, "expiry", ""), side)
                and datetime.now().time() >= trade_square_off_time({'Symbol': symbol, 'Type': st.opt_type})):
            px = _safe_float(ltp)
            try:
                c = tracker.square_off_unrecorded(symbol, st, px, exchange=exchange or get_symbol_exchange(symbol),
                                                  token=token, timeframe=timeframe) if px > 0 else None
            except Exception as _e:
                print(f"[SQUARE-OFF] unrecorded {side} {st.opt_type} {st.strike}: {_e}")
                c = None
            if c:
                st.trade_status = f"{c.get('Exit_Reason', 'Exit')} Closed"
                st.state = "WAITING"
                return c
            st.state, st.trade_status = "WAITING", "Waiting"
            st.entry_price = st.sl = st.entry_sl = 0.0
            st.entry_time, st.targets = "", []
            st.signal = f"{'★' if side == 'BUY' else '▼'} {side} {st.opt_type}: confirmed but never recorded as a trade (nothing to square off)"
        return None
    st.trade_status = f"{c.get('Exit_Reason', 'Exit')} Closed"
    st.state = "WAITING"
    return c


def eod_square_off_time(exchange: str = None, day: date = None) -> dt_time:
    return session_times(exchange, day)["square_off"]


def _trade_day(trade):
    """The trade's own session date (its Date), so a past trade replays on that day's clock
    (an MCX half-day, the US summer / winter close); today when it has none."""
    try:
        return datetime.strptime(str((trade or {}).get('Date') or '')[:10], '%Y-%m-%d').date()
    except Exception:
        return None


def levels_roll_time(exchange: str = None) -> dt_time:
    return session_times(exchange)["roll"]


def hhmm(t) -> str:
    return t.strftime("%H:%M")


def is_live_market_open(dt: datetime = None, exchange: str = None) -> bool:
    """
    True in the live session of the exchange this instance trades: Monday to Friday,
    09:15-15:30 IST for NSE/BSE options, 09:00-23:30/23:55 IST for MCX (Crude Oil).
    Supports FORCE_MARKET_OPEN=1 environment variable for testing/override.
    """
    if os.getenv("FORCE_MARKET_OPEN") == "1":
        return True
    if dt is None:
        dt = datetime.now()
    if dt.weekday() >= 5:  # Saturday=5, Sunday=6
        return False
    st = session_times(exchange, dt.date())
    return st["open"] <= dt.time() <= st["close"]

# ═══════════════════════════════════════════════════════════
# FIBONACCI PIVOTS & REVERSAL STRATEGY LOGIC
# ═══════════════════════════════════════════════════════════
def calc_fib_pivots(high: float, low: float, close: float) -> dict:
    """
    Exact Fibonacci Pivot formula:
        P  = (H + L + C) / 3
        R1 = P + 0.382 * (H - L)
        S1 = P - 0.382 * (H - L)
        R2 = P + 0.618 * (H - L)
        S2 = P - 0.618 * (H - L)
        R3 = P + (H - L)
        S3 = P - (H - L)
    """
    if high <= 0 or low <= 0 or close <= 0:
        return None
    if high < low:
        high, low = low, high

    rng = high - low   # a flat candle gives all levels = P, as on TradingView

    p  = (high + low + close) / 3.0
    r1 = p + 0.382 * rng
    s1 = max(p - 0.382 * rng, 0.05)
    r2 = p + 0.618 * rng
    s2 = max(p - 0.618 * rng, 0.05)
    r3 = p + rng
    s3 = max(p - rng, 0.05)

    return {
        "P":  round(p, 2),
        "R1": round(r1, 2), "R2": round(r2, 2), "R3": round(r3, 2),
        "S1": round(s1, 2), "S2": round(s2, 2), "S3": round(s3, 2),
    }

def get_pivot_zone(price: float, pivots: dict) -> str:
    """Classifies price into Fibonacci Pivot zones (terse label for display)."""
    if not pivots or price <= 0:
        return "N/A"
    p  = pivots["P"]
    r1, r2, r3 = pivots["R1"], pivots["R2"], pivots["R3"]
    s1, s2, s3 = pivots["S1"], pivots["S2"], pivots["S3"]
    near_band = max(p * 0.0015, 0.5)
    if abs(price - p) <= near_band: return "Near P"
    if s2 <= price <= s1:           return "In S1–S2"
    if r1 <= price <= r2:           return "In R1–R2"
    if price > r3:                  return "> R3"
    if r2 < price <= r3:            return "R2–R3"
    if p  < price < r1:             return "P–R1"
    if s1 < price < p:              return "S1–P"
    if s3 <= price < s2:            return "S2–S3"
    if price < s3:                  return "< S3"
    return "Normal"


def get_detailed_strike_zone(price: float, pivots: dict) -> str:
    """
    Returns an intuitive, detailed zone label showing where price is trading relative
    to Support, Resistance, or Pivot levels (works offline or live).
    """
    if not pivots or price <= 0:
        return "N/A"
    p  = pivots["P"]
    r1, r2, r3 = pivots["R1"], pivots["R2"], pivots["R3"]
    s1, s2, s3 = pivots["S1"], pivots["S2"], pivots["S3"]

    tol_s1 = max(s1 * 0.015, 0.5)
    tol_s2 = max(s2 * 0.015, 0.5)
    tol_r1 = max(r1 * 0.015, 0.5)
    tol_r2 = max(r2 * 0.015, 0.5)
    tol_p  = max(p  * 0.015, 0.5)

    if s2 <= price <= s1:
        return f"Buy Area (Above S2: {s2:.1f}–{s1:.1f})"
    if r1 <= price <= r2:
        return f"Sell Area (Below R2: {r1:.1f}–{r2:.1f})"
    if abs(price - s2) <= tol_s2:
        return f"Buy Area (Near S2: {s2:.1f})"
    if abs(price - s1) <= tol_s1:
        return f"Buy Area (Near S1: {s1:.1f})"
    if abs(price - r2) <= tol_r2:
        return f"Sell Area (Near R2: {r2:.1f})"
    if abs(price - r1) <= tol_r1:
        return f"Sell Area (Near R1: {r1:.1f})"
    if abs(price - p) <= tol_p:
        return f"Near Pivot P ({p:.1f})"
    if p < price < r1:
        return f"Mid P–R1 ({p:.1f}–{r1:.1f})"
    if s1 < price < p:
        return f"Mid S1–P ({s1:.1f}–{p:.1f})"
    if price > r3:
        return f"Breakout > R3 ({r3:.1f})"
    if r2 < price <= r3:
        return f"High R2–R3 ({r2:.1f}–{r3:.1f})"
    if s3 <= price < s2:
        return f"Deep S2–S3 ({s3:.1f}–{s2:.1f})"
    if price < s3:
        return f"Breakdown < S3 ({s3:.1f})"
    return f"Trading @ {price:.1f}"


def get_pivot_zone_detail(price: float, pivots: dict) -> dict:
    """
    Returns a rich zone dict with:
      zone      : short label (same as get_pivot_zone)
      above_p   : True if price > P
      in_support: True if In S1-S2 or near S1/S2
      in_resist : True if In R1-R2 or near R1/R2
      nearest_sup: closest support level and distance
      nearest_res: closest resistance level and distance
    """
    if not pivots or price <= 0:
        return {"zone": "N/A", "above_p": None, "in_support": False,
                "in_resist": False, "nearest_sup": None, "nearest_res": None}
    p  = pivots["P"]
    r1, r2, r3 = pivots["R1"], pivots["R2"], pivots["R3"]
    s1, s2, s3 = pivots["S1"], pivots["S2"], pivots["S3"]
    zone = get_pivot_zone(price, pivots)
    tol  = max(p * 0.005, 2.0)   # 0.5% tolerance for "near" check
    in_support = zone in ("In S1–S2",) or abs(price - s1) <= tol or abs(price - s2) <= tol
    in_resist  = zone in ("In R1–R2",) or abs(price - r1) <= tol or abs(price - r2) <= tol
    # nearest support below price
    sups = [(s1, "S1"), (s2, "S2"), (s3, "S3")]
    nearest_sup = min(sups, key=lambda x: abs(price - x[0]))
    ress = [(r1, "R1"), (r2, "R2"), (r3, "R3")]
    nearest_res = min(ress, key=lambda x: abs(price - x[0]))
    return {
        "zone":        zone,
        "above_p":     price > p,
        "in_support":  in_support,
        "in_resist":   in_resist,
        "nearest_sup": {"level": nearest_sup[1], "price": nearest_sup[0], "dist": round(price - nearest_sup[0], 2)},
        "nearest_res": {"level": nearest_res[1], "price": nearest_res[0], "dist": round(nearest_res[0] - price, 2)},
    }


def get_market_direction(spot: float, daily_pivots: dict, prev_spot: float = 0) -> dict:
    """
    Market direction engine based on Daily Pivot P.

    Rules:
      - BULLISH  : spot > Daily P  (price is above pivot, upward bias)
      - BEARISH  : spot < Daily P  (price is below pivot, downward bias)
      - REVERSAL_AT_P : spot was above P but crossed below P with significant move (>= 0.15%)
      - NEAR_P        : spot within ±0.15% of P — decision zone, wait for candle confirmation
    Returns dict with 'direction', 'bias' (CE/PE/NEUTRAL), 'color', and description.
    """
    if not daily_pivots or spot <= 0:
        return {"direction": "LOADING", "bias": "NEUTRAL", "color": "#8b949e", "desc": "Waiting for data"}

    p = daily_pivots["P"]
    band = max(p * 0.0015, 0.5)   # 0.15% near-P band

    if abs(spot - p) <= band:
        return {"direction": "NEAR P", "bias": "NEUTRAL", "color": "#ffd700",
                "desc": f"Decision zone — wait for breakout above/below P ({p})"}

    if spot > p:
        # Was it a reversal from below? (prev_spot < p and now above)
        if prev_spot > 0 and prev_spot < p:
            return {"direction": "BREAKOUT ↑ P", "bias": "CE", "color": "#3fb950",
                    "desc": f"Price crossed above P ({p}) — BULLISH breakout, look for CE"}
        return {"direction": "BULLISH", "bias": "CE", "color": "#3fb950",
                "desc": f"Above Daily P ({p}) — Bullish bias, trade CE on dips to S1/S2"}
    else:
        # Was it a reversal from above?
        if prev_spot > 0 and prev_spot > p:
            return {"direction": "REVERSAL ↓ P", "bias": "PE", "color": "#f85149",
                    "desc": f"Price broke below P ({p}) — BEARISH reversal, look for PE"}
        return {"direction": "BEARISH", "bias": "PE", "color": "#f85149",
                "desc": f"Below Daily P ({p}) — Bearish bias, trade PE on rallies to R1/R2"}


def get_1h_trade_bias(spot: float, h1_pivots: dict) -> dict:
    """
    Reads 1H pivot zone to decide intraday trade direction.

    Logic:
      - Near/In S1-S2 on 1H → look for CE (buy calls from option S1/S2, target option R1/R2)
      - Near/In R1-R2 on 1H → look for PE (buy puts from option S1/S2, target option R1/R2)
      - Near P on 1H        → NEUTRAL (wait)
    Returns dict with 'bias' (CE/PE/NEUTRAL), 'zone', 'action', 'color'.
    """
    if not h1_pivots or spot <= 0:
        return {"bias": "NEUTRAL", "zone": "N/A", "action": "Wait for data", "color": "#8b949e"}

    zd = get_pivot_zone_detail(spot, h1_pivots)
    zone = zd["zone"]
    p    = h1_pivots["P"]
    s1   = h1_pivots["S1"]
    s2   = h1_pivots["S2"]
    r1   = h1_pivots["R1"]
    r2   = h1_pivots["R2"]

    if zd["in_support"]:
        return {"bias": "CE", "zone": zone, "color": "#3fb950",
                "action": f"1H near Support ({s1}/{s2}) — Buy CE @ option S1/S2, target option R1/R2"}
    if zd["in_resist"]:
        return {"bias": "PE", "zone": zone, "color": "#f85149",
                "action": f"1H near Resistance ({r1}/{r2}) — Buy PE @ option S1/S2, target option R1/R2"}
    if zone in ("P–R1", "Near P"):
        return {"bias": "NEUTRAL", "zone": zone, "color": "#ffd700",
                "action": f"1H near Pivot ({p}) — Decision zone, wait for directional move"}
    if zone in ("S1–P", "S2–S3", "< S3"):
        return {"bias": "CE", "zone": zone, "color": "#58a6ff",
                "action": "1H below P but not at support — CE bias, wait for S1/S2 touch"}
    if zone in ("R2–R3", "> R3"):
        return {"bias": "PE", "zone": zone, "color": "#ff7b72",
                "action": "1H above R2 — Extended, PE bias, wait for R1/R2 reaction"}
    return {"bias": "NEUTRAL", "zone": zone, "color": "#8b949e",
            "action": "Monitor — no clear S/R touch"}


# SELL setup steps after a sweep, before the entry: the HH keeps tracking the high here
SELL_SETUP_STATES = ("SWEEP_R2", "RECLAIM_R2", "RETEST_R2", "TRADING_IN_FAVOR_SELL", "SWEEP_R1", "RECLAIM_R1",
                     "SWEEP_R3", "RECLAIM_R3", "RETEST_R3")
# S3/R3 levels take over from S2/R2 once price has gone this fraction of the way from S2 to S3
# (BUY: S2 swept and not held) or from R2 to R3 (SELL: R2 broken and price pushing on to R3).
S3_FALL_FRACTION = 0.5
# BUY never at S3 (AJ, 21 Dec: 25800 CE bought at S3 24.02 with the S2 setting). When S2 breaks,
# the S2 setup stays on S2: the LL keeps the lowest price and the buy comes when price is back
# above S2. True = the old S2 -> S3 hand-over.
BUY_AT_S3 = False
# S1 first BUY (AJ, 17 Nov; S1-first 23 Nov): when S2 > 0.05 the FIRST buy try is at S1,
# with exactly the S2 structure (sweep / reclaim / close-above candle / retest / break of its
# high). S2 is the SECOND try: once price reaches S2 (within the 1% near-touch band) the S1
# setup is dropped and the normal S2 setup takes over, and after an S1 SL the one re-entry
# comes from S2. When S2 <= 0.05, S1 is the only buy level, as before.
# False = old behaviour (buy at S2 only).
S1_CONTINUATION_BUY = True
# Entry level per side (AJ, 5 Dec), set on the glass dashboard and saved in entry_levels.json.
#   CE / PE BUY: "S1"   every BUY at S1 (S2/S3 are not buy levels; if price falls through S2 the
#                       S1 setup keeps tracking the LL, and the entry still needs price back above S1)
#                "S2"   every BUY at S2 (S3 takes over when S2 does not hold), S1 only when S2 <= 0.05
#                "S1S2" S1 first try, S2 second try (the S1_CONTINUATION_BUY rule above)
#                "OFF"  no new BUYs on that side
#   SELL:        "R2" (R3 takes over above R2), "R1",
#                "R1R2" R1 first try, R2 second try (AJ, 28 Dec: the mirror of S1S2 — once price
#                       reaches R2 the R1 setup is dropped and R2 is the level for the rest of the day;
#                       R3 takes over above R2 as with the R2 setting), or "OFF"
# A change applies to the next setup: a setup still forming restarts on the new level, an open
# trade keeps its entry, SL and targets. After an SL the one re-entry uses the same level.
ENTRY_LEVEL_CHOICES = {"CE": ("S1", "S2", "S1S2", "OFF"), "PE": ("S1", "S2", "S1S2", "OFF"),
                       "SELL": ("R2", "R1", "R1R2", "OFF")}
# SELL is Off (and every SELL strike hidden) until it is switched on in Entry levels (AJ, 20 Dec).
ENTRY_LEVELS_DEFAULT = {"CE": "S1", "PE": "S1", "SELL": "OFF"}
ENTRY_LEVELS_VERSION = 2      # files written before v2 had SELL on by default: they start with SELL Off
# Each instance keeps its own entry levels (AJ, 22 Dec): the Crude companion (its own DATA_DIR) used
# to share NIFTY's file, so "BUY S2" set for Crude also made NIFTY enter at S2.
ENTRY_LEVELS_FILE = os.path.join(DATA_DIR, "entry_levels.json")
_entry_levels = dict(ENTRY_LEVELS_DEFAULT)
_entry_levels_mtime = None


def _split_entry_levels():
    """Once: the Crude companion takes a copy of the shared file (it keeps what was set on the Crude
    dashboard), and NIFTY's own file goes back to BUY at S1 (its trades are from S1)."""
    shared = os.path.join(BASE_DIR, "entry_levels.json")
    try:
        if DATA_DIR != BASE_DIR:
            if not os.path.exists(ENTRY_LEVELS_FILE) and os.path.exists(shared):
                os.makedirs(DATA_DIR, exist_ok=True)
                import shutil as _sh
                _sh.copy2(shared, ENTRY_LEVELS_FILE)
            return
        if os.path.exists(shared):
            with open(shared) as fh:
                raw = json.load(fh)
            if isinstance(raw, dict) and not raw.get("split"):
                crude = os.path.join(BASE_DIR, "instances", "CRUDEOIL", "entry_levels.json")
                if not os.path.exists(crude):
                    os.makedirs(os.path.dirname(crude), exist_ok=True)
                    with open(crude, "w") as fh:
                        json.dump({**raw, "split": True}, fh, indent=1)
                raw.update({"CE": "S1", "PE": "S1", "split": True})
                with open(shared, "w") as fh:
                    json.dump(raw, fh, indent=1)
                print("[ENTRY LEVELS] NIFTY and Crude now keep their own entry levels; NIFTY BUY set to S1")
    except Exception as e:
        print(f"[ENTRY LEVELS] split note: {e}")


_split_entry_levels()


def _clean_entry_levels(d) -> dict:
    out = dict(ENTRY_LEVELS_DEFAULT)
    for side, choices in ENTRY_LEVEL_CHOICES.items():
        v = str((d or {}).get(side, "") or "").upper().replace(" ", "").replace("→", "").replace("-", "")
        if v in choices:
            out[side] = v
    return out


def get_entry_levels() -> dict:
    """The entry level of each side, re-read from entry_levels.json when the file changes."""
    global _entry_levels, _entry_levels_mtime
    try:
        mt = os.path.getmtime(ENTRY_LEVELS_FILE)
    except OSError:
        mt = None
    if mt is not None and mt != _entry_levels_mtime:
        try:
            with open(ENTRY_LEVELS_FILE) as fh:
                raw = json.load(fh)
            _entry_levels = _clean_entry_levels(raw)
            if not (isinstance(raw, dict) and raw.get("v") == ENTRY_LEVELS_VERSION):
                _entry_levels["SELL"] = "OFF"
            _entry_levels_mtime = mt
        except Exception as e:
            print(f"[ENTRY LEVELS] could not read {ENTRY_LEVELS_FILE}: {e}")
    return dict(_entry_levels)


def entry_level(side) -> str:
    """side: "CE" / "PE" (BUY) or "SELL"."""
    return get_entry_levels().get(str(side).upper(), ENTRY_LEVELS_DEFAULT.get(str(side).upper(), ""))


def sell_enabled() -> bool:
    """SELL strikes are shown and traded only once SELL is switched on in Entry levels."""
    return entry_level("SELL") != "OFF"


def set_entry_levels(d, save: bool = True) -> dict:
    """Change one or more sides ({"CE": "S2"} ...). Unknown values are ignored."""
    global _entry_levels, _entry_levels_mtime
    new = _clean_entry_levels({**get_entry_levels(), **(d or {})})
    _entry_levels = new
    if save:
        tmp = ENTRY_LEVELS_FILE + ".tmp"
        with open(tmp, "w") as fh:
            json.dump({**new, "v": ENTRY_LEVELS_VERSION, "split": True}, fh, indent=1)
        os.replace(tmp, ENTRY_LEVELS_FILE)
        try:
            _entry_levels_mtime = os.path.getmtime(ENTRY_LEVELS_FILE)
        except OSError:
            pass
        print(f"[ENTRY LEVELS] CE BUY {new['CE']} | PE BUY {new['PE']} | SELL {new['SELL']}")
    return dict(new)


# ── Strike zones: which index pivot zones give the traded strikes, per timeframe and side ──
# Every zone's strike (S3 … R3, snapped to the strike step) is shown on the dashboard; only the
# ticked ones are subscribed and traded. Default: 15M CALL at S2 / PUT at R2, 1H CALL at S1 / PUT at R1.
STRIKE_ZONE_CHOICES = ("S3", "S2", "S1", "P", "R1", "R2", "R3")
STRIKE_ZONES_DEFAULT = {"15M": {"CE": ["S2"], "PE": ["R2"]}, "1H": {"CE": ["S1"], "PE": ["R1"]}}
STRIKE_ZONES_FILE = os.path.join(BASE_DIR, "strike_zones.json")
_strike_zones = None
_strike_zones_mtime = None


def _clean_strike_zones(d) -> dict:
    out = {tf: {side: list(v) for side, v in sides.items()} for tf, sides in STRIKE_ZONES_DEFAULT.items()}
    for tf in out:
        for side in ("CE", "PE"):
            v = ((d or {}).get(tf) or {}).get(side)
            if isinstance(v, (list, tuple)):
                out[tf][side] = [z for z in STRIKE_ZONE_CHOICES if z in {str(x).upper() for x in v}]
    return out


def get_strike_zones() -> dict:
    """{"15M": {"CE": [...], "PE": [...]}, "1H": {...}}, re-read from strike_zones.json when it changes."""
    global _strike_zones, _strike_zones_mtime
    try:
        mt = os.path.getmtime(STRIKE_ZONES_FILE)
    except OSError:
        mt = None
    if _strike_zones is None or (mt is not None and mt != _strike_zones_mtime):
        raw = {}
        if mt is not None:
            try:
                with open(STRIKE_ZONES_FILE) as fh:
                    raw = json.load(fh)
            except Exception as e:
                print(f"[STRIKE ZONES] could not read {STRIKE_ZONES_FILE}: {e}")
        _strike_zones, _strike_zones_mtime = _clean_strike_zones(raw), mt
    return {tf: {k: list(v) for k, v in sides.items()} for tf, sides in _strike_zones.items()}


def set_strike_zones(d, save: bool = True) -> dict:
    """Change the zones of one or more timeframes/sides ({"15M": {"CE": ["S1", "S2"]}}).
    Unknown zones are ignored. The running feed picks the new strikes up within seconds."""
    global _strike_zones, _strike_zones_mtime
    cur = get_strike_zones()
    for tf, sides in (d or {}).items():
        if tf in cur and isinstance(sides, dict):
            cur[tf].update({k: v for k, v in sides.items() if k in ("CE", "PE")})
    new = _clean_strike_zones(cur)
    _strike_zones = new
    if save:
        tmp = STRIKE_ZONES_FILE + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(new, fh, indent=1)
        os.replace(tmp, STRIKE_ZONES_FILE)
        try:
            _strike_zones_mtime = os.path.getmtime(STRIKE_ZONES_FILE)
        except OSError:
            pass
        print("[STRIKE ZONES] " + " | ".join(f"{tf} CE {'+'.join(v['CE']) or 'none'} PE {'+'.join(v['PE']) or 'none'}"
                                             for tf, v in new.items()))
    return {tf: {k: list(v) for k, v in sides.items()} for tf, sides in new.items()}


def strike_zones_sig() -> str:
    return json.dumps(get_strike_zones(), sort_keys=True)


class StrategyStrikeState:
    """
    Tracks state machine and liquidity sweeps for an option strike:
      - 5M candle OHLC tracking
      - BUY (S2 Buyer Area):
          1. Sweep/Approach below S2 -> records Liquidity Low (LL)
          2. Candle close confirmation above S2 -> bullish candle close
          3. Price retest: dips back towards S2 holding above LL
          4. Trading in favor: bounces from retest and pushes higher
          5. ENTRY CONFIRMED -> BUY ENTRY with SL = LL, Targets = S1, P, R1, R2, R3
      - SELL (R2 Seller Area):
          1. Sweep/Approach above R2 -> records Liquidity High (HH)
          2. Candle close confirmation below R2 -> bearish candle close
          3. Price retest: pushes back towards R2 holding below HH
          4. Trading in favor: drops from retest and pushes lower
          5. ENTRY CONFIRMED -> SELL ENTRY with SL = HH, Targets = R1, P, S1, S2, S3
    """
    def __init__(self, opt_type: str, strike: int, expiry: str = "", mode: str = "BOTH"):
        self.opt_type      = opt_type
        self.strike        = strike
        self.expiry        = expiry
        self.mode          = mode.upper()     # "BUY", "SELL", or "BOTH"
        self.state         = "WAITING"        # WAITING, SWEEP_S2, RECLAIM_S2, RETEST_S2, TRADING_IN_FAVOR_BUY, CONFIRMED_BUY, SWEEP_R2, RECLAIM_R2, RETEST_R2, TRADING_IN_FAVOR_SELL, CONFIRMED_SELL
        self.trigger_level = "S2"             # "S1", "S2", "R1", "R2"
        self.trade_status  = "Waiting"        # Waiting, Active, Target 1 Hit, Target 2 Hit, Target 3 Hit, Target 4 Hit, SL Hit
        self.ll            = 0.0              # Liquidity Low locked during sweep (used as BUY SL)
        self.touch_px      = 0.0              # live tick at / under the BUY level in this setup (fast reclaim)
        self.hh            = 0.0              # Liquidity High locked during sweep (used as SELL SL)
        self.day_low       = 0.0              # Running day low of the option (for LL display column)
        self.day_high      = 0.0              # Running day high of the option (for HH display column)
        self.post_entry_hh = 0.0              # Highest High reached AFTER entry (preserved for sheet/tracker)
        self.post_entry_ll = 0.0              # Lowest Low reached AFTER entry (preserved for sheet/tracker)
        self.exit_price    = 0.0
        self.exit_time     = ""
        self.exit_reason   = ""
        self.entry_price   = 0.0
        self.entry_time    = ""
        self.sl            = 0.0
        self.entry_sl      = 0.0              # SL at entry (the LL / HH), kept when the SL trails
        self.targets       = []
        self.signal        = "WAITING"
        self.last_ltp      = 0.0
        self.candle_5m     = {"open": 0.0, "high": 0.0, "low": 0.0, "close": 0.0, "bucket": -1}
        self.retest_done   = False
        self.retest_low    = 0.0
        self.retest_high   = 0.0
        # Confirmation candle: the first 5M candle that CLOSES back above S2 (below R2) after the sweep.
        # Entry is a break above its high (BUY) / below its low (SELL), after the retest.
        self.sweep_bucket  = -1
        self.conf_high     = 0.0
        self.conf_low      = 0.0
        # Frozen pivot levels — locked at the moment the sweep begins
        # These do NOT drift as opt_piv recalculates each tick from changing opt_high/low
        self.frozen_s2     = 0.0   # S2 at time of SWEEP_S2 detection
        self.frozen_s1     = 0.0   # S1 at time of SWEEP_S1 detection
        self.frozen_r2     = 0.0   # R2 at time of SWEEP_R2 detection
        self.frozen_r1     = 0.0   # R1 at time of SWEEP_R1 detection
        self.frozen_s3     = 0.0   # S3 at time of SWEEP_S3 detection (S2 swept -> buy from S3)
        self.frozen_r3     = 0.0   # R3 at time of SWEEP_R3 detection (sell from R3 as well as R2)
        self.frozen_pivots = {}    # Snapshot of pivots dict at time of sweep
        self.stale_reset   = False  # Set True when stale guard fires — main loop must close tracker
        self.entry_count   = 0      # Total entries taken on this strike
        self.sl_hit_count  = 0      # Number of times SL has been hit on this strike

    _LOCK_KEYS = ("P", "S1", "S2", "S3", "R1", "R2", "R3")

    def seed_from_trade(self, trade: dict, sl_hits: int = 0):
        """After an app restart: carry on with a trade the forward test restored, instead
        of starting this strike from WAITING (which could stack a second entry on it)."""
        side = trade.get("Action", "")
        self.state         = f"CONFIRMED_{side}"
        hit = int(_safe_float(trade.get("Target_Hit", 0)))
        t_high = float(trade.get("Trade_High", 0) or 0)
        t_low = float(trade.get("Trade_Low", 0) or 0)
        if side == "BUY" and t_high > 0:
            for i in range(5, 0, -1):
                tgt_val = _safe_float(trade.get(f"Target_{i}", 0))
                if tgt_val > 0 and t_high >= tgt_val:
                    hit = max(hit, i)
                    break
        elif side == "SELL" and t_low > 0:
            for i in range(5, 0, -1):
                tgt_val = _safe_float(trade.get(f"Target_{i}", 0))
                if tgt_val > 0 and t_low <= tgt_val:
                    hit = max(hit, i)
                    break
        self.trade_status  = f"Target {hit} Hit" if 1 <= hit <= 4 else ("Target 5 Hit" if hit >= 5 else "Active")
        self.post_entry_hh = t_high
        self.post_entry_ll = t_low
        self.entry_price   = round(_safe_float(trade.get("Entry_Price", 0)), 2)
        self.entry_time    = str(trade.get("Entry_Time", ""))
        self.sl            = round(_safe_float(trade.get("SL", 0)), 2)
        self.entry_sl      = round(_safe_float(trade.get("Initial_SL", 0)), 2) or self.sl
        self.targets       = [round(_safe_float(trade.get(f"Target_{i}", 0)), 2) for i in range(1, 6)]
        self.entry_count   = 1 + sl_hits
        self.sl_hit_count  = sl_hits
        if side == "BUY":
            self.ll = self.entry_sl
            self.trigger_level = "S2"
        else:
            self.hh = self.entry_sl
            self.trigger_level = "R2"
        hit_tag = f" — Target {hit} Hit" if hit > 0 else ""
        self.signal = f"♻️ {side} {self.opt_type} restored after restart{hit_tag} | Entry:{self.entry_price:.2f} | SL:{self.sl:.2f}"

    def _setting_changed(self, attr, value) -> bool:
        """True when the entry level setting for this side changed since the last tick (not on the first one)."""
        old = getattr(self, attr, None)
        setattr(self, attr, value)
        return old is not None and old != value

    def _reset_setup(self):
        """Drop a setup that is still forming (never an open trade): back to WAITING."""
        if self.trade_status != "Waiting":
            return
        self.state = "WAITING"
        self.ll = self.hh = 0.0
        self.touch_px = 0.0
        self.retest_done = False
        self.retest_low = self.retest_high = 0.0
        self.conf_high = self.conf_low = 0.0
        self.sweep_bucket = -1
        self.frozen_s1 = self.frozen_s2 = self.frozen_s3 = 0.0
        self.frozen_r1 = self.frozen_r2 = self.frozen_r3 = 0.0
        self.frozen_pivots = {}

    def _fresh_after_exit(self, side: str):
        """Back to WAITING after an exit, with nothing of the old trade or its setup kept, so the
        next setup runs through the first entry's rules (AJ, 29 Dec)."""
        self.trade_status = "Waiting"
        self.sl = self.entry_price = self.entry_sl = 0.0
        self.targets = []
        self._reset_setup()
        self.touch_px = 0.0
        self.signal = (f"★ {self.opt_type} after the exit: next {side} setup on the first entry's rules "
                       f"(sweep of the level, new {'LL' if side == 'BUY' else 'HH'})")

    def unconfirm_buy(self, quiet: bool = False):
        """Undo a BUY confirmation that was never recorded as a trade: keep the setup (LL,
        confirmation high, retest) and wait for the next break / return to the entry."""
        self.state         = "TRADING_IN_FAVOR_BUY"
        self.trade_status  = "Waiting"
        self.entry_count   = max(0, self.entry_count - 1)
        self.entry_price   = self.sl = self.entry_sl = 0.0
        self.entry_time    = ""
        self.targets       = []
        self.signal        = f"★ {self.opt_type} BUY not recorded — still watching the break above {self.conf_high:.2f}"
        if quiet:
            return
        print(f"[S2 SKIP] {self.opt_type} {self.strike} {self.expiry}: confirmed BUY was not recorded "
              f"(not a 15M/1H strike, outside the zone, or the tracker refused it) — watching again")

    def unconfirm_sell(self, prev_state: str = "TRADING_IN_FAVOR_SELL", quiet: bool = False):
        """Undo a SELL confirmation that was never recorded as a trade (as unconfirm_buy): keep the
        setup (HH, confirmation low) and wait for the next break / return to the entry."""
        self.state         = prev_state if prev_state in SELL_SETUP_STATES else "TRADING_IN_FAVOR_SELL"
        self.trade_status  = "Waiting"
        self.entry_count   = max(0, self.entry_count - 1)
        self.entry_price   = self.sl = self.entry_sl = 0.0
        self.entry_time    = ""
        self.targets       = []
        self.signal        = f"▼ {self.opt_type} SELL not recorded — still watching the break below {self.conf_low:.2f}"
        if quiet:
            return
        print(f"[R2 SKIP] {self.opt_type} {self.strike} {self.expiry}: confirmed SELL was not recorded "
              f"(not a 15M/1H strike, outside the zone, after the entry cutoff, or the tracker refused it) — watching again")

    def seed_from_closed(self, trade: dict, sl_hits: int = 0, entries: int = 1):
        """After an app restart: show the strike's last trade of the day (entry, SL, exit) as it
        was shown before the restart. The strike waits for a fresh sweep for any new entry."""
        self.state         = "WAITING"
        self.trade_status  = f"{trade.get('Exit_Reason', 'Exit')} Closed"
        self.entry_price   = round(_safe_float(trade.get("Entry_Price", 0)), 2)
        self.entry_time    = str(trade.get("Entry_Time", ""))
        self.entry_sl      = round(_safe_float(trade.get("Initial_SL", 0) or trade.get("SL", 0)), 2)
        self.sl            = self.entry_sl
        self.targets       = [round(_safe_float(trade.get(f"Target_{i}", 0)), 2) for i in range(1, 6)]
        self.entry_count   = entries
        self.sl_hit_count  = sl_hits
        side = trade.get("Action", "")
        self.signal = (f"{'★' if side == 'BUY' else '▼'} {side} {self.opt_type} {self.trade_status} "
                       f"@ {_safe_float(trade.get('Exit_Price', 0)):.2f} | Entry:{self.entry_price:.2f} | SL:{self.entry_sl:.2f}")

    def update_tick(self, ltp: float, pivots: dict, now: datetime, opt_high: float = 0.0, opt_low: float = 0.0):
        """
        Level lock: the strike's pivot levels (and so planned entry / SL / targets) are locked
        the first time they are seen. They only change when the strike's levels themselves
        change (e.g. a new session's levels are mapped). A trade already running keeps the
        entry, SL and targets it was entered with until it exits; the new levels apply to the
        next setup after that.
        """
        if not pivots or ltp <= 0:
            return
        sig = tuple(round(float(pivots.get(k, 0) or 0), 2) for k in self._LOCK_KEYS)
        locked = getattr(self, "locked_pivots", None)
        if not locked:
            self.locked_pivots = dict(pivots)
            self._locked_sig = sig
        elif sig != getattr(self, "_locked_sig", None):
            in_trade = self.trade_status in ("Active", "Target 1 Hit", "Target 2 Hit", "Target 3 Hit", "Target 4 Hit")
            if not in_trade:
                print(f"[LEVELS] {self.opt_type} {getattr(self, 'strike', '')} {self.mode}: levels changed {self._locked_sig} -> {sig} — new plan")
                self.locked_pivots = dict(pivots)
                self._locked_sig = sig
                if self.state not in ("WAITING",) and "Closed" not in self.trade_status:
                    # a half-formed setup on the old levels is no longer valid
                    self.state = "WAITING"
                    self.trigger_level = "S2" if self.mode != "SELL" else "R2"
                    self.ll = self.hh = 0.0
                    self.retest_done = False
                    self.retest_low = self.retest_high = 0.0
                    self.conf_high = self.conf_low = 0.0
                    self.sweep_bucket = -1
                    self.frozen_s2 = self.frozen_s1 = 0.0
                    self.frozen_r2 = self.frozen_r1 = 0.0
                    self.frozen_pivots = {}
            # in a trade: keep tracking on the locked levels; switch after the exit
        return self._update_tick_locked(ltp, self.locked_pivots, now, opt_high, opt_low)

    def _update_tick_locked(self, ltp: float, pivots: dict, now: datetime, opt_high: float = 0.0, opt_low: float = 0.0):
        if not pivots or ltp <= 0:
            return

        self.last_ltp = ltp
        live_now = is_live_market_open(now)
        # LL / HH are TODAY's session low and high: a new trading day starts them again, and
        # ticks outside the session (pre-open, or the last prices loaded while the market is
        # closed, which carry the previous session's high and low) never set them. Before
        # (AJ, 28 Dec): the 09:00 start loaded the last session's lows first, and LL (and the
        # LL stop loss) kept the old, lower value all day.
        if getattr(self, "_day_date", None) != now.date():
            self._day_date = now.date()
            self.day_low = self.day_high = 0.0
            self._seen_day_high = self._seen_day_low = 0.0
        if not live_now:
            opt_high = opt_low = 0.0

        # ── 5M candle builder from live ticks ──
        # The candle gets the day's high/low only when it moves while this candle is open
        # (a trade between two ticks); an older day high is not this candle's high.
        prev_dh, prev_dl = getattr(self, "_seen_day_high", 0.0), getattr(self, "_seen_day_low", 0.0)
        first_seen = prev_dh <= 0 and prev_dl <= 0
        opening_candle = (now.hour == 9 and 15 <= now.minute < 20)
        new_hi = opt_high if (opt_high > 0 and ((prev_dh > 0 and opt_high > prev_dh) or (first_seen and opening_candle))) else 0.0
        new_lo = opt_low if (opt_low > 0 and ((prev_dl > 0 and opt_low < prev_dl) or (first_seen and opening_candle))) else 0.0
        if opt_high > 0: self._seen_day_high = max(prev_dh, opt_high)
        if opt_low > 0:  self._seen_day_low = min(prev_dl, opt_low) if prev_dl > 0 else opt_low
        bucket = (now.hour * 60 + now.minute) // 5
        c = self.candle_5m
        if c["bucket"] != bucket:
            if c["bucket"] != -1 and c["close"] > 0:
                self._prev_candle = dict(c)
            c["open"]   = ltp
            c["high"]   = max(ltp, new_hi)
            c["low"]    = min(ltp, new_lo) if new_lo > 0 else ltp
            c["close"]  = ltp
            c["bucket"] = bucket
        else:
            c["high"]  = max(c["high"], ltp, new_hi)
            c["low"]   = min([x for x in (c["low"], ltp, new_lo) if x > 0])
            c["close"] = ltp

        closed = getattr(self, "_prev_candle", None)
        has_closed_candle = (closed is not None and closed.get("close", 0) > 0)

        s1, s2, s3 = pivots["S1"], pivots["S2"], pivots["S3"]
        r1, r2, r3 = pivots["R1"], pivots["R2"], pivots["R3"]
        p          = pivots["P"]

        # Accurate day/session Low and High reference
        valid_low  = opt_low if opt_low > 0 else ltp
        valid_high = opt_high if opt_high > 0 else ltp

        # ── Always track the running day low/high for display in LL/HH columns ──
        if live_now and valid_low > 0:
            self.day_low  = round(valid_low, 2)   if self.day_low  == 0 else round(min(self.day_low,  valid_low),  2)
        if live_now and valid_high > 0:
            self.day_high = round(valid_high, 2)  if self.day_high == 0 else round(max(self.day_high, valid_high), 2)

        # ── Track post-entry peak High (BUY) & peak Low (SELL) for GSheet & tracker ──
        if self.trade_status in ("Active", "Target 1 Hit", "Target 2 Hit", "Target 3 Hit", "Target 4 Hit") or "Closed" in self.trade_status:
            if ltp > 0:
                self.post_entry_hh = round(max(self.post_entry_hh, ltp), 2) if self.post_entry_hh > 0 else round(ltp, 2)
                self.post_entry_ll = round(min(self.post_entry_ll, ltp), 2) if self.post_entry_ll > 0 else round(ltp, 2)

        # ── Setup state machines and entries ONLY progress during LIVE MARKET hours ──
        if not live_now:
            if self.trade_status == "Waiting" and self.state == "WAITING":
                self.signal = "★ Market Closed — Monitoring Setup"
            return
        # ── No setup / entry in the first minute(s) after the open (AJ, 22 Dec): the opening
        #    ticks are wild and five NIFTY BUYs fired at 09:15:xx and were stopped within seconds.
        if self.trade_status == "Waiting" and now.time() < _t_add(market_open_time(), ENTRY_WARMUP_MIN):
            if self.state == "WAITING":
                self.signal = f"★ Opening minute — setups start at {hhmm(_t_add(market_open_time(), ENTRY_WARMUP_MIN))}"
            return

        # ── After an exit: the next setup (the one re-entry after an SL) follows exactly the first
        #    entry's rules (AJ, 29 Dec: "re-entry logic same as the first entry"). Once price is back
        #    at the BUY / SELL level (within the same 1% band the first sweep uses), the strike starts
        #    again from WAITING with no LL / HH, touch, confirmation or frozen levels of the old trade.
        #    The setup machine below then builds the sweep, LL / HH, fresh touch, fast reclaim,
        #    confirmation candle and retest the same way as for the first entry. The old trade's SL
        #    hit is never itself the sweep. "S1 -> S2" (AJ, 29 Dec): the re-entry is at S1 again while
        #    S2 is untouched today, and at S2 once price has reached S2 (S2 + 1%, the day low counts,
        #    so an SL move down to S2 does too). "R1 -> R2" is the mirror.
        if "Closed" in self.trade_status:
            if self.mode in ("BUY", "BOTH"):
                _blv = entry_level(self.opt_type)
                s2_hit = s2 > 0 and ((ltp <= s2 * 1.01) or (0 < valid_low <= s2 * 1.01))
                if _blv == "S1S2" and s2_hit:
                    self.s2_reached_day = now.date()
                use_s1 = (_blv == "S1" or s2 <= 0.05 or s2 == 0
                          or (_blv == "S1S2" and S1_CONTINUATION_BUY and s1 > s2 and not s2_hit))
                sup_lvl = s1 if use_s1 else s2
                if _blv != "OFF" and sup_lvl > 0 and ltp <= sup_lvl * 1.01:
                    self._fresh_after_exit("BUY")
            if self.mode in ("SELL", "BOTH"):
                _slv = entry_level("SELL")
                r2_hit = r2 > 0 and ((ltp >= r2 * 0.99) or (valid_high >= r2 * 0.99 > 0))
                if _slv == "R1R2" and r2_hit:
                    self.r2_reached_day = now.date()
                _rl = r1 if (_slv == "R1" or (_slv == "R1R2" and r2 > r1 > p > 0 and not r2_hit)) else r2
                if _slv != "OFF" and _rl > 0 and ltp >= _rl * 0.99:
                    self._fresh_after_exit("SELL")

        # ═══════════════════════════════════════════════════════
        # 1. BUY SETUP — S2 Buyer Area with Proper Candle Close, Retest & Trading in Favour
        # ═══════════════════════════════════════════════════════
        if self.mode in ("BUY", "BOTH"):
            if self.mode == "BUY":
                can_buy = (self.trade_status == "Waiting" and 
                           (ltp < r1 or self.state.startswith("SWEEP_S") or self.state.startswith("RECLAIM_S") or "RETEST_S" in self.state or "FAVOR_BUY" in self.state))
            else:
                can_buy = (self.trade_status == "Waiting" and 
                           not self.state.endswith("SELL") and 
                           "R1" not in self.state and 
                           "R2" not in self.state and 
                           "R3" not in self.state and 
                           (ltp < r1 or self.state.startswith("SWEEP_S") or self.state.startswith("RECLAIM_S") or "RETEST_S" in self.state or "FAVOR_BUY" in self.state))
        else:
            can_buy = False

        _blvl = entry_level(self.opt_type) if self.mode in ("BUY", "BOTH") else ""
        if can_buy and self._setting_changed("_buy_setting", _blvl):
            if self.state.startswith(("SWEEP_S", "RECLAIM_S", "RETEST_S")) or self.state == "TRADING_IN_FAVOR_BUY":
                print(f"[ENTRY LEVELS] {self.opt_type} {self.strike} {self.expiry}: BUY level now {_blvl} — "
                      f"setup {self.state} restarts on the new level")
                self._reset_setup()
        if can_buy and _blvl == "OFF":
            can_buy = False
            if self.state == "WAITING":
                self.signal = f"★ {self.opt_type} BUY off (entry level setting)"
        if can_buy:
            # S1 entry mode: the S1 setting, or S2 <= 0.05 / unpopulated; otherwise S2 is the Buyer Area
            use_s1_for_buy = (_blvl == "S1" or s2 <= 0.05 or s2 == 0)
            if _blvl == "S1" and self.state == "WAITING":
                self.trigger_level = "S1"   # dashboard shows the S1 plan while waiting
            elif _blvl == "S2" and not use_s1_for_buy and self.state == "WAITING":
                self.trigger_level = "S2"

            # S2 swept and not held: price has gone well below S2 on its way to S3 -> the buy level
            # becomes S3 (same sweep / reclaim / confirmation candle / retest / entry rules).
            use_s3_for_buy = False
            if BUY_AT_S3 and not use_s1_for_buy and s3 > 0.05 and s2 > s3:
                if self.state == "WAITING":
                    self.frozen_s3 = 0.0
                if self.trigger_level == "S3" and self.state != "WAITING":
                    use_s3_for_buy = True          # an S3 setup is already running: stay on it
                elif ltp < s2 - S3_FALL_FRACTION * (s2 - s3):
                    use_s3_for_buy = True
                    if self.state != "WAITING":    # drop the half-formed S2 setup
                        self.state = "WAITING"
                        self.ll = 0.0
                        self.retest_done = False
                        self.retest_low = self.retest_high = 0.0
                        self.conf_high = self.conf_low = 0.0
                        self.sweep_bucket = -1
                        self.frozen_s2 = self.frozen_s1 = 0.0
                        self.frozen_pivots = {}
            # S1 first (AJ, 23 Nov): S2 is a real level (> 0.05). The first buy try is at S1 with the
            # same structure as S2, until S2 is touched today (day low or LTP within S2 + 1%). From
            # then on S2 is the level (second try); a half-formed S1 setup is dropped.
            use_s1_cont = False
            if S1_CONTINUATION_BUY and _blvl == "S1S2" and not use_s1_for_buy and not use_s3_for_buy and s1 > s2 > 0.05:
                s2_band = s2 * 1.01
                s2_touched = (ltp <= s2_band) or (0 < valid_low <= s2_band)
                if s2_touched:
                    self.s2_reached_day = now.date()   # the upcoming-trades list drops the S1 try
                s1_running = (self.trigger_level == "S1" and self.state not in ("WAITING", "CONFIRMED_BUY"))
                if s1_running:
                    if s2_touched:
                        print(f"[S1 FIRST] {self.opt_type} {self.strike} {self.expiry} {now.strftime('%H:%M:%S')}: "
                              f"S2 {s2:.2f} reached (LTP {ltp:.2f}, low {valid_low:.2f}) — S1 setup dropped, S2 is the second try")
                        self.state = "WAITING"
                        self.trigger_level = "S2"
                        self.ll = 0.0
                        self.retest_done = False
                        self.retest_low = self.retest_high = 0.0
                        self.conf_high = self.conf_low = 0.0
                        self.sweep_bucket = -1
                        self.frozen_s1 = 0.0
                        self.frozen_pivots = {}
                    else:
                        use_s1_cont = True       # an S1 setup is already running: stay on it
                elif self.state == "WAITING":
                    self.frozen_s1 = 0.0
                    cur_lo = c["low"] if c.get("low", 0) > 0 else ltp
                    in_s1_zone = (ltp <= s1 * 1.01 or cur_lo <= s1)
                    if not s2_touched:
                        use_s1_cont = True       # S1 is the first try
                        self.trigger_level = "S1"  # dashboard shows the S1 plan while waiting
                        if in_s1_zone and not getattr(self, "_s1_first_logged", False):
                            self._s1_first_logged = True
                            print(f"[S1 FIRST] {self.opt_type} {self.strike} {self.expiry} {now.strftime('%H:%M:%S')}: "
                                  f"price at S1 {s1:.2f} (LTP {ltp:.2f}), S2 {s2:.2f} untouched — watching S1 structure")
                    else:
                        self.trigger_level = "S2"
                    if s2_touched and in_s1_zone and ltp > s2_band and not getattr(self, "_s1_skip_logged", False):
                        self._s1_skip_logged = True
                        print(f"[S1 FIRST] {self.opt_type} {self.strike} {self.expiry} {now.strftime('%H:%M:%S')}: "
                              f"at S1 {s1:.2f} (LTP {ltp:.2f}) but S2 {s2:.2f} was already reached today "
                              f"(low {valid_low:.2f}) — buying at S2 only (second try)")
            active_lvl = "S1" if (use_s1_for_buy or use_s1_cont) else ("S3" if use_s3_for_buy else "S2")
            if use_s1_for_buy or use_s1_cont:
                fs_sup = self.frozen_s1 if self.frozen_s1 > 0 else s1
            elif use_s3_for_buy:
                fs_sup = self.frozen_s3 if self.frozen_s3 > 0 else s3
            else:
                fs_sup = self.frozen_s2 if self.frozen_s2 > 0 else s2
            sup_thresh = s1 if (use_s1_for_buy or use_s1_cont) else (s3 if use_s3_for_buy else s2)

            # Cascade: if S2 > 0.05 and price does NOT sustain S1 (breaks below S1), it sweeps down into S2
            # If price also does NOT sustain S2 (breaks below S2), it cascades into S3 as extreme support
            if not use_s1_for_buy and ltp < s1 and self.state == "WAITING" and ltp > s2 * 1.01:
                self.signal = f"★ {self.opt_type} S1 did not sustain (LTP < {s1:.2f}) — Falling to S2 Buyer Area ({s2:.2f})"
            elif not use_s1_for_buy and s3 > 0.05 and ltp < s2 and self.state == "WAITING" and ltp > s3 * 1.01:
                self.signal = f"★ {self.opt_type} S2 did not sustain (LTP < {s2:.2f}) — Falling to S3 Extreme Support Area ({s3:.2f})"

            # Step 1: Sweep / Approach below Support (Records NEW LL)
            cur_sweep_low = c["low"] if (c.get("low", 0) > 0 and c["low"] < ltp) else ltp
            if ltp < fs_sup or (self.state == "WAITING" and (cur_sweep_low <= sup_thresh or ltp <= sup_thresh * 1.01)):
                if self.state == "WAITING":
                    self.touch_px = 0.0          # a new setup: only its own ticks count as a touch
                if ltp <= fs_sup + 0.05:
                    # a live tick at / under the level in this setup (AJ, 29 Dec: 25500 CE): the fast
                    # reclaim needs this, never an older low of the day or of the 5M candle
                    self.touch_px = round(ltp, 2)
                self.state         = f"SWEEP_{active_lvl}"
                self.trigger_level = active_lvl
                sweep_ll = round(min(cur_sweep_low, ltp), 2)
                self.ll  = sweep_ll if self.ll == 0 else round(min(self.ll, sweep_ll), 2)
                if ((active_lvl == "S2" and self.frozen_s2 == 0.0) or (active_lvl == "S1" and self.frozen_s1 == 0.0)
                        or (active_lvl == "S3" and self.frozen_s3 == 0.0)):
                    if active_lvl == "S2":   self.frozen_s2 = round(s2, 2)
                    elif active_lvl == "S3": self.frozen_s3 = round(s3, 2)
                    else:                    self.frozen_s1 = round(s1, 2)
                    self.frozen_pivots = {k: (round(v, 2) if isinstance(v, (int, float)) else v) for k, v in pivots.items()}
                self.retest_done = False
                # the reclaim candle must close AFTER this sweep; any older confirmation is void
                self.sweep_bucket = c["bucket"]
                self.conf_high = self.conf_low = 0.0
                note = (" (S1 setting)" if _blvl == "S1" else f" (S2={s2:.2f}<=0.05)") if use_s1_for_buy else (f" (first try, S2 {s2:.2f} untouched)" if use_s1_cont else "")
                re_tag = f" [Re-entry New LL:{self.ll:.2f}]" if self.sl_hit_count > 0 else f" [LL:{self.ll:.2f}]"
                self.signal = f"★ {self.opt_type} SWEEP {active_lvl}{note}{re_tag} — Awaiting Reclaim & Candle Close"

            # Step 2: Support Reclaimed — Await Candle Close Confirmation
            elif (self.state == f"SWEEP_{active_lvl}" or (self.state == "WAITING" and valid_low < sup_thresh and ltp < r1)) and ltp >= fs_sup:
                if self.state == "WAITING":
                    # set up from the day's earlier low, with no tick at the level in this setup:
                    # not a fresh touch, so no fast buy (the 5M confirmation candle and retest apply)
                    self.touch_px = 0.0
                self.state         = f"RECLAIM_{active_lvl}"
                self.trigger_level = active_lvl
                if self.ll == 0:
                    self.ll = round(valid_low if valid_low > 0 else ltp, 2)
                if self.sweep_bucket < 0:
                    self.sweep_bucket = c["bucket"]
                self.signal = f"★ {self.opt_type} RECLAIM {active_lvl} — Awaiting Bullish Candle Close"
                if FAST_RECLAIM_BUY and 0 < self.ll <= fs_sup + 0.05 and getattr(self, "touch_px", 0.0) > 0:
                    # Fast reclaim (AJ, 21 Dec): price touched the level and trades back above it ->
                    # buy right away near the level. No waiting for the 5M candle close, no buying
                    # at its high. Entry price = the level; the buy fires on the next tick above
                    # it while still inside the entry band / chase room (buy_entry_ok).
                    self.conf_high   = round(fs_sup, 2)
                    self.conf_low    = round(self.ll, 2)
                    self.retest_done = True
                    self.retest_low  = round(self.ll, 2)
                    self.state       = "TRADING_IN_FAVOR_BUY"
                    self.signal = (f"★ {self.opt_type} {active_lvl} touched (LL {self.ll:.2f}) and back above "
                                   f"{fs_sup:.2f} — fast buy above the level")

            elif self.state == f"RECLAIM_{active_lvl}":
                # Confirmation candle: a 5M candle that has fully CLOSED, opened in or after the
                # sweep candle, and closed green above the support level. A candle still forming
                # never counts.
                candle_ok = False
                wick_retested = False
                if has_closed_candle and closed.get("bucket", -1) >= self.sweep_bucket:
                    c_close = closed["close"]
                    c_open  = closed["open"]
                    c_low   = closed.get("low", c_close)
                    if c_close >= fs_sup and c_close >= c_open:
                        candle_ok = True
                        if c_low <= fs_sup * 1.015:
                            wick_retested = True

                if candle_ok:
                    self.conf_high = round(closed.get("high", closed["close"]), 2)
                    self.conf_low  = round(closed.get("low", closed["close"]), 2)
                    self.state = f"RETEST_{active_lvl}"
                    self.retest_low = round(min(ltp, valid_low), 2)
                    if wick_retested:
                        self.retest_done = True
                        self.state = "TRADING_IN_FAVOR_BUY"
                        self.signal = f"★ {self.opt_type} {active_lvl} Confirmation Candle Closed Bullish (Retest Wick) — Buy Above {self.conf_high:.2f}"
                    else:
                        self.retest_done = False
                        self.signal = f"★ {self.opt_type} {active_lvl} Confirmation Candle Closed Bullish (High {self.conf_high:.2f}) — Watching Retest"

            elif self.state == f"RETEST_{active_lvl}":
                # Step 3: Retest Support level (price dips towards level holding above LL)
                if ltp <= fs_sup * 1.015:
                    self.retest_done = True
                    self.retest_low = round(min(self.retest_low if self.retest_low > 0 else ltp, ltp), 2)
                    self.state = "TRADING_IN_FAVOR_BUY"
                    self.signal = f"★ {self.opt_type} {active_lvl} Retested @ {self.retest_low:.2f} — Watching In-Favour Push"
                elif ltp < self.ll:
                    self.ll = round(ltp, 2)

            elif self.state == "TRADING_IN_FAVOR_BUY":
                # Step 4: after the retest, price breaks ABOVE the confirmation candle's high -> BUY.
                # Entry price = the confirmation candle high. No chasing: only within the entry
                # band just above it.
                _fp0 = self.frozen_pivots if self.frozen_pivots else pivots
                _ep0 = round(self.conf_high, 2)
                start_favor = (self.conf_high > 0 and ltp > fs_sup and ltp > self.conf_high)
                # Target ladder for this level; levels already at/below the entry are skipped so T1 is
                # always the next pivot level ABOVE the entry (e.g. confirmation high already above S1 -> T1 = P).
                if active_lvl == "S1":
                    _ladder = [_fp0.get('P', p), _fp0.get('R1', r1), _fp0.get('R2', r2), _fp0.get('R3', r3)]
                elif active_lvl == "S3":
                    _ladder = [_fp0.get('S2', s2), _fp0.get('S1', s1), _fp0.get('P', p), _fp0.get('R1', r1), _fp0.get('R2', r2)]
                else:
                    _ladder = [_fp0.get('S1', s1), _fp0.get('P', p), _fp0.get('R1', r1), _fp0.get('R2', r2), _fp0.get('R3', r3)]
                _levels_up = [round(x, 2) for x in _ladder if x and x > _ep0]
                _t1 = _levels_up[0] if _levels_up else round(_ladder[0], 2)
                if start_favor and not _levels_up:
                    self.signal = f"★ {self.opt_type} {active_lvl} Confirmation high {_ep0:.2f} is above every target level — no room, no trade"
                    start_favor = False
                elif start_favor and BUY_SKIP_FAR_ENTRY and _ladder[0] and _ep0 >= round(_ladder[0], 2):
                    # Entry must be near the level (AJ, 21 Dec: 25600 PE S1 28.26, confirmation high
                    # 94.80 above P 78.45 -> bought at 94.80). When the confirmation candle's high is
                    # already at/above the level's first target (P for S1, S1 for S2), the move is
                    # done: no trade from this setup.
                    self.signal = (f"★ {self.opt_type} {active_lvl} Confirmation high {_ep0:.2f} is at/above the first "
                                   f"target {_ladder[0]:.2f} — too far from the level, no trade")
                    if not getattr(self, "_far_logged", False):
                        self._far_logged = True
                        print(f"[BUY SKIP] {self.opt_type} {self.strike} {self.expiry} {now.strftime('%H:%M:%S')}: "
                              f"{active_lvl} {fs_sup:.2f}, confirmation high {_ep0:.2f} is at/above first target "
                              f"{_ladder[0]:.2f} (LL {self.ll:.2f}) — no trade")
                    start_favor = False
                elif start_favor and not buy_entry_ok(ltp, _ep0, self.ll, _t1 if _levels_up else 0.0):
                    # price has run away from the entry: no chasing; wait for it to come back
                    self.signal = f"★ {self.opt_type} {active_lvl} Broke confirmation high — waiting for price to come back to entry {_ep0:.2f} (LTP {ltp:.2f})"
                    if not getattr(self, "_chase_logged", False):
                        self._chase_logged = True
                        print(f"[S2 SKIP] {self.opt_type} {self.strike} {self.expiry} {now.strftime('%H:%M:%S')}: "
                              f"broke confirmation high {_ep0:.2f} but LTP {ltp:.2f} is past the chase room "
                              f"(LL {self.ll:.2f}, T1 {_t1:.2f}) — waiting for a pull-back")
                    start_favor = False
                elif not start_favor and self.conf_high > 0:
                    self.signal = f"★ {self.opt_type} {active_lvl} Retested — Buy Above Confirmation High {self.conf_high:.2f}"
                if start_favor:
                    self._chase_logged = False
                    # Step 5: ENTRY IS CONFIRMED!
                    self.state         = "CONFIRMED_BUY"
                    self.trigger_level = active_lvl
                    fp       = self.frozen_pivots if self.frozen_pivots else pivots
                    entry_px = _ep0

                    # SL = the WHOLE LL (AJ, 21 Dec): the lowest low the strike made before this reclaim
                    # (day low up to now), not only the low of the last touch near the level, which
                    # sat too close and was hit again and again. Never S3 / S2; 10% under entry only
                    # when the strike never traded below the entry.
                    _lows = [x for x in (self.ll, self.day_low, valid_low) if 0 < x < entry_px]
                    if _lows:
                        effective_sl = round(min(_lows), 2)
                    else:
                        effective_sl = round(entry_px * 0.90, 2) if entry_px > 0 else round(ltp * 0.90, 2)

                    # Target ladders (same levels as before; any level at/below the entry is skipped):
                    #   S1 level: P -> R1 -> R2 -> R3 -> R3*1.05
                    #   S3 level: S2 -> S1 -> P -> R1 -> R2
                    #   S2 level: S1 -> P -> R1 -> R2 -> R3
                    _tg = list(_levels_up)
                    _r3v = round(fp.get('R3', r3), 2)
                    while len(_tg) < 5:
                        _tg.append(round(max(_tg[-1] if _tg else _r3v, _r3v) * 1.05, 2) if _r3v > 0 else round((_tg[-1] if _tg else entry_px) * 1.05, 2))
                    t1, t2, t3, t4, t5 = _tg[:5]

                    self.entry_count += 1
                    self.entry_price  = entry_px
                    self.entry_time   = now.strftime("%H:%M:%S")
                    self.sl           = effective_sl
                    self.entry_sl     = effective_sl
                    self.targets      = [t1, t2, t3, t4, t5]
                    mkt_ctx = "Mkt Bullish ↑" if self.opt_type == "CE" else "Mkt Bearish ↓"
                    s2_tag = (" (S1 setting)" if _blvl == "S1" else " (S2<=0.05)") if use_s1_for_buy else (" (S1 first try, S2 untouched)" if use_s1_cont else "")
                    re_tag = " [RE-ENTRY with New LL SL]" if self.sl_hit_count > 0 else ""
                    self.signal       = f"★ BUY {self.opt_type}{re_tag} [{mkt_ctx} | {active_lvl} Reclaim Confirmed{s2_tag} | Entry:{entry_px:.2f} | New LL SL:{effective_sl:.2f} | T1:{t1:.1f} T2:{t2:.1f} T3:{t3:.1f} T4:{t4:.1f} T5:{t5:.1f}]"
                    self.trade_status = "Active"

        # ═══════════════════════════════════════════════════════
        # 2. SELL SETUP — R2 Seller Area with Proper Candle Close, Retest & Trading in Favour
        # ═══════════════════════════════════════════════════════
        if self.mode in ("SELL", "BOTH"):
            if self.mode == "SELL":
                can_sell = (self.trade_status == "Waiting" and 
                            (ltp > s1 or self.state.startswith("SWEEP_R") or self.state.startswith("RECLAIM_R") or "RETEST_R" in self.state or "FAVOR_SELL" in self.state))
            else:
                can_sell = (self.trade_status == "Waiting" and 
                            not self.state.endswith("BUY") and 
                            "S1" not in self.state and 
                            "S2" not in self.state and 
                            "S3" not in self.state and 
                            (ltp > s1 or self.state.startswith("SWEEP_R") or self.state.startswith("RECLAIM_R") or "RETEST_R" in self.state or "FAVOR_SELL" in self.state))
        else:
            can_sell = False

        _slvl = entry_level("SELL") if self.mode in ("SELL", "BOTH") else ""
        if can_sell and self._setting_changed("_sell_setting", _slvl):
            if self.state in SELL_SETUP_STATES or self.state == "TRADING_IN_FAVOR_SELL":
                print(f"[ENTRY LEVELS] {self.opt_type} {self.strike} {self.expiry}: SELL level now {_slvl} — "
                      f"setup {self.state} restarts on the new level")
                self._reset_setup()
        if can_sell and _slvl == "OFF":
            can_sell = False
        if can_sell and _slvl == "R1" and not (r1 > p > 0):
            can_sell = False
        if can_sell:
            # R3 is a second sell level next to R2: it takes over once price is well above R2 on
            # its way to R3 (same sweep / rejection / confirmation candle / retest / entry rules).
            # With the R1 setting, R1 is the only sell level.
            sell_r1 = (_slvl == "R1")
            # R1 first (R1R2, the mirror of S1S2): the first sell try is at R1 with the same structure,
            # until R2 is reached today (day high or LTP within R2 - 1%). From then on R2 is the level
            # (second try); a half-formed R1 setup is dropped. Needs R1 above P and R2 above R1.
            if _slvl == "R1R2" and r2 > r1 > p > 0:
                r2_band = r2 * 0.99
                r2_touched = (ltp >= r2_band) or (valid_high >= r2_band > 0)
                if r2_touched:
                    self.r2_reached_day = now.date()
                r1_running = (self.trigger_level == "R1" and self.state not in ("WAITING", "CONFIRMED_SELL"))
                if r1_running:
                    if r2_touched:
                        print(f"[R1 FIRST] {self.opt_type} {self.strike} {self.expiry} {now.strftime('%H:%M:%S')}: "
                              f"R2 {r2:.2f} reached (LTP {ltp:.2f}, high {valid_high:.2f}) — R1 setup dropped, R2 is the second try")
                        self.state = "WAITING"
                        self.trigger_level = "R2"
                        self.hh = 0.0
                        self.retest_done = False
                        self.retest_low = self.retest_high = 0.0
                        self.conf_high = self.conf_low = 0.0
                        self.sweep_bucket = -1
                        self.frozen_r1 = 0.0
                        self.frozen_pivots = {}
                    else:
                        sell_r1 = True           # an R1 setup is already running: stay on it
                elif self.state == "WAITING":
                    self.frozen_r1 = 0.0
                    if not r2_touched:
                        sell_r1 = True           # R1 is the first try
                        self.trigger_level = "R1"  # dashboard shows the R1 plan while waiting
                    else:
                        self.trigger_level = "R2"
            use_r3 = False
            if not sell_r1 and r3 > r2 > 0:
                if self.state == "WAITING":
                    self.frozen_r3 = 0.0
                if self.trigger_level == "R3" and self.state != "WAITING":
                    use_r3 = True                  # an R3 setup is already running: stay on it
                elif ltp > r2 + S3_FALL_FRACTION * (r3 - r2):
                    use_r3 = True
                    if self.state != "WAITING":    # drop the half-formed R2 setup
                        self.state = "WAITING"
                        self.hh = 0.0
                        self.retest_done = False
                        self.retest_low = self.retest_high = 0.0
                        self.conf_high = self.conf_low = 0.0
                        self.sweep_bucket = -1
                        self.frozen_r2 = self.frozen_r1 = 0.0
                        self.frozen_pivots = {}
            act = "R1" if sell_r1 else ("R3" if use_r3 else "R2")
            r_lvl = r1 if sell_r1 else (r3 if use_r3 else r2)
            if sell_r1:
                fr2 = self.frozen_r1 if self.frozen_r1 > 0 else r1
            elif use_r3:
                fr2 = self.frozen_r3 if self.frozen_r3 > 0 else r3
            else:
                fr2 = self.frozen_r2 if self.frozen_r2 > 0 else r2

            # HH = the highest price of the whole sweep. Once a sweep is on, it keeps rising
            # with price through the rejection, candle close, retest and in-favour steps until
            # the entry (a sweep that only came near R2 can still make its high afterwards).
            if self.hh > 0 and self.state in SELL_SETUP_STATES:
                self.hh = round(max(self.hh, ltp, c["high"]), 2)

            # Step 1: Sweep / Push above R2 (Records NEW HH)
            cur_sweep_high = c["high"] if (c.get("high", 0) > 0 and c["high"] > ltp) else ltp
            if ltp > fr2 or (self.state == "WAITING" and (cur_sweep_high >= r_lvl or ltp >= r_lvl * 0.99)):
                self.state         = f"SWEEP_{act}"
                self.trigger_level = act
                sweep_hh = round(max(cur_sweep_high, ltp), 2)
                self.hh  = sweep_hh if self.hh == 0 else round(max(self.hh, sweep_hh), 2)
                if (self.frozen_r1 if sell_r1 else (self.frozen_r3 if use_r3 else self.frozen_r2)) == 0.0:
                    if sell_r1:  self.frozen_r1 = round(r1, 2)
                    elif use_r3: self.frozen_r3 = round(r3, 2)
                    else:        self.frozen_r2 = round(r2, 2)
                    self.frozen_pivots = {k: (round(v, 2) if isinstance(v, (int, float)) else v) for k, v in pivots.items()}
                self.retest_done = False
                # the rejection candle must close AFTER this sweep; any older confirmation is void
                self.sweep_bucket = c["bucket"]
                self.conf_high = self.conf_low = 0.0
                re_tag = f" [Re-entry New HH:{self.hh:.2f}]" if self.sl_hit_count > 0 else f" [HH:{self.hh:.2f}]"
                self.signal = f"▼ {self.opt_type} SWEEP {act}{re_tag} — Awaiting Rejection & Candle Close"

            # Step 2: R2 Rejected — Await Candle Close Confirmation
            elif (self.state == f"SWEEP_{act}" or (self.state == "WAITING" and valid_high > r_lvl and ltp > (p if sell_r1 else s1))) and ltp <= fr2:
                self.state         = f"RECLAIM_{act}"
                self.trigger_level = act
                if self.hh == 0:
                    self.hh = round(valid_high if valid_high > 0 else ltp, 2)
                if self.sweep_bucket < 0:
                    self.sweep_bucket = c["bucket"]
                self.signal = f"▼ {self.opt_type} REJECT {act} — Awaiting Bearish Candle Close"

            elif self.state == f"RECLAIM_{act}":
                # Confirmation candle: a fully CLOSED 5M candle, opened in or after the sweep
                # candle, that closed red below R2. A candle still forming never counts.
                candle_ok = False
                wick_retested = False
                if has_closed_candle and closed.get("bucket", -1) >= self.sweep_bucket:
                    c_close = closed["close"]
                    c_open  = closed["open"]
                    c_high  = closed.get("high", c_close)
                    if c_close <= fr2 and c_close <= c_open:
                        candle_ok = True
                        if c_high >= fr2 * 0.985:
                            wick_retested = True

                if candle_ok:
                    self.conf_high = round(closed.get("high", closed["close"]), 2)
                    self.conf_low  = round(closed.get("low", closed["close"]), 2)
                    self.hh = round(max(self.hh, self.conf_high), 2)
                    self.state = f"RETEST_{act}"
                    self.retest_high = round(max(ltp, valid_high), 2)
                    if wick_retested:
                        self.retest_done = True
                        self.state = "TRADING_IN_FAVOR_SELL"
                        self.signal = f"▼ {self.opt_type} {act} Confirmation Candle Closed Bearish (Retest Wick) — Sell Below {self.conf_low:.2f}"
                    else:
                        self.retest_done = False
                        self.signal = f"▼ {self.opt_type} {act} Confirmation Candle Closed Bearish (Low {self.conf_low:.2f}) — Watching Retest"

            elif self.state == f"RETEST_{act}":
                # Step 3: Retest R2 level (price bounces towards R2 holding below HH)
                if ltp >= fr2 * 0.985:
                    self.retest_done = True
                    self.retest_high = round(max(self.retest_high if self.retest_high > 0 else ltp, ltp), 2)
                    self.state = "TRADING_IN_FAVOR_SELL"
                    self.signal = f"▼ {self.opt_type} {act} Retested @ {self.retest_high:.2f} — Watching In-Favour Drop"
                elif ltp > self.hh:
                    self.hh = round(ltp, 2)

            elif self.state == "TRADING_IN_FAVOR_SELL":
                # Step 4: after the retest, price breaks BELOW the confirmation candle's low -> SELL.
                # Entry price = the confirmation candle low. No chasing: only within the entry
                # band just below it.
                _fp0 = self.frozen_pivots if self.frozen_pivots else pivots
                _ep0 = round(self.conf_low, 2)
                start_favor = (self.conf_low > 0 and ltp < fr2 and ltp < self.conf_low)
                _t1 = round(_fp0.get('P', p) if sell_r1 else (_fp0.get('R2', r2) if use_r3 else _fp0.get('R1', r1)), 2)
                if start_favor and _ep0 <= _t1:
                    self.signal = f"▼ {self.opt_type} {act} Confirmation low {_ep0:.2f} is at/below T1 {_t1:.2f} — no room, no trade"
                    start_favor = False
                elif start_favor and not at_entry_price(ltp, _ep0, "SELL"):
                    # price has run away from the entry: no chasing; wait for it to come back
                    self.signal = f"▼ {self.opt_type} {act} Broke confirmation low — waiting for price to come back to entry {_ep0:.2f} (LTP {ltp:.2f})"
                    start_favor = False
                elif not start_favor and self.conf_low > 0:
                    self.signal = f"▼ {self.opt_type} {act} Retested — Sell Below Confirmation Low {self.conf_low:.2f}"
                if start_favor:
                    # Step 5: ENTRY IS CONFIRMED!
                    self.state         = "CONFIRMED_SELL"
                    self.trigger_level = act
                    fp       = self.frozen_pivots if self.frozen_pivots else pivots
                    entry_px = _ep0

                    # SL is the sweep HH, never R3 or a % of entry (strictly > entry_px)
                    effective_sl = round(max(self.hh, self.conf_high), 2)
                if start_favor and effective_sl <= entry_px:
                    self.signal = f"▼ {self.opt_type} {act} No HH above entry {entry_px:.2f} — no trade"
                    self.state = "TRADING_IN_FAVOR_SELL"
                    start_favor = False
                if start_favor:
                    if sell_r1:
                        # R1 sell: P → S1 → S2 → S3 → S3 - 5%
                        t1 = round(fp.get('P',  p),  2)
                        t2 = round(fp.get('S1', s1), 2)
                        t3 = round(fp.get('S2', s2), 2)
                        t4 = round(fp.get('S3', s3), 2)
                        t5 = round(max(fp.get('S3', s3) * 0.95, 0.05), 2)
                    elif use_r3:
                        # R3 sell: R2 → R1 → P → S1 → S2
                        t1 = round(fp.get('R2', r2), 2)
                        t2 = round(fp.get('R1', r1), 2)
                        t3 = round(fp.get('P',  p),  2)
                        t4 = round(fp.get('S1', s1), 2)
                        t5 = round(fp.get('S2', s2), 2)
                    else:
                        # 5-target ladder (descending): R1 → P → S1 → S2 → S3
                        t1 = round(fp.get('R1', r1), 2)
                        t2 = round(fp.get('P',  p),  2)
                        t3 = round(fp.get('S1', s1), 2)
                        t4 = round(fp.get('S2', s2), 2)
                        t5 = round(fp.get('S3', s3), 2)

                    self.entry_count += 1
                    self.entry_price  = entry_px
                    self.entry_time   = now.strftime("%H:%M:%S")
                    self.sl           = effective_sl
                    self.entry_sl     = effective_sl
                    self.targets      = [t1, t2, t3, t4, t5]
                    mkt_ctx = "Mkt Bearish ↓" if self.opt_type == "CE" else "Mkt Bullish ↑"
                    re_tag = " [RE-ENTRY with New HH SL]" if self.sl_hit_count > 0 else ""
                    self.signal       = f"▼ SELL {self.opt_type}{re_tag} [{mkt_ctx} | {act} Rejection Confirmed | Entry:{entry_px:.2f} | New HH SL:{effective_sl:.2f} | T1:{t1:.1f} T2:{t2:.1f} T3:{t3:.1f} T4:{t4:.1f} T5:{t5:.1f}]"
                    self.trade_status = "Active"

            # R1 Sweep & Rejection — SECONDARY setup
            elif self.state == "SWEEP_R1" and ltp <= r1:
                self.state = "RECLAIM_R1"
                if self.hh == 0:
                    self.hh = round(valid_high if valid_high > 0 else ltp, 2)

            elif self.state == "RECLAIM_R1":
                fr1 = self.frozen_r1 if self.frozen_r1 > 0 else r1
                # same rule as R2: a closed red candle below R1, then a break below its low
                if self.conf_low <= 0 and (has_closed_candle and
                        closed.get("bucket", -1) >= self.sweep_bucket and
                        closed["close"] <= fr1 and closed["close"] <= closed["open"]):
                    self.conf_high = round(closed.get("high", closed["close"]), 2)
                    self.conf_low  = round(closed.get("low", closed["close"]), 2)
                confirmed = self.conf_low > 0 and ltp < self.conf_low
                if confirmed and not at_entry_price(ltp, self.conf_low, "SELL"):
                    confirmed = False
                if confirmed:
                    self.state        = "CONFIRMED_SELL"
                    self.trigger_level = "R1"
                    fp       = self.frozen_pivots if self.frozen_pivots else pivots
                    entry_px = round(self.conf_low, 2)
                    # SL is the sweep HH, never R2 or a % of entry (strictly > entry_px)
                    effective_sl = round(max(self.hh, self.conf_high), 2)
                    if effective_sl <= entry_px:
                        self.state = "RECLAIM_R1"
                        self.signal = f"▼ {self.opt_type} R1 No HH above entry {entry_px:.2f} — no trade"
                        confirmed = False
                if confirmed:
                    t1 = round(fp.get('P',  p),  2)
                    t2 = round(fp.get('S1', s1), 2)
                    t3 = round(fp.get('S2', s2), 2)
                    t4 = round(fp.get('S3', s3), 2)
                    t5 = round(fp.get('S3', s3) * 0.95, 2)

                    self.entry_price  = entry_px
                    self.entry_time   = now.strftime("%H:%M:%S")
                    self.sl           = effective_sl
                    self.entry_sl     = effective_sl
                    self.targets      = [t1, t2, t3, t4, t5]
                    mkt_ctx = "Mkt Bearish ↓" if self.opt_type == "CE" else "Mkt Bullish ↑"
                    self.signal       = f"▼ SELL {self.opt_type} [{mkt_ctx} | R1 Reject Confirmed | Entry:{entry_px:.2f} | HH SL:{effective_sl:.2f} | T1:{t1:.1f} T2:{t2:.1f} T3:{t3:.1f} T4:{t4:.1f} T5:{t5:.1f}]"
                    self.trade_status = "Active"

        # ═══════════════════════════════════════════════════════
        # 3. ACTIVE TRADE MONITORING — SL & Target tracking
        # ═══════════════════════════════════════════════════════
        if self.trade_status in ("Active", "Target 1 Hit", "Target 2 Hit", "Target 3 Hit", "Target 4 Hit"):
            # ── Stale-state guard (only applies before targets hit) ──────────────────────────
            # Disabled: an active trade is never reset mid-session; it runs until its own SL / target / 3 PM exit.
            if False and self.trade_status == "Active" and self.entry_price > 0 and ltp > 0:
                stale_buy  = "BUY"  in self.signal and self.entry_price > ltp * 1.5
                stale_sell = "SELL" in self.signal and self.entry_price < ltp * 0.67
                if stale_buy or stale_sell:
                    self.state        = "WAITING"
                    self.trade_status = "Waiting"
                    self.sl = self.entry_price = self.entry_sl = 0.0
                    self.ll = self.hh = 0.0
                    self.retest_done  = False
                    self.retest_low   = 0.0
                    self.retest_high  = 0.0
                    self.conf_high = self.conf_low = 0.0
                    self.sweep_bucket = -1
                    self.targets      = []
                    self.signal       = "WAITING"
                    self.frozen_s2    = self.frozen_s1 = 0.0
                    self.frozen_r2    = self.frozen_r1 = 0.0
                    self.frozen_pivots = {}
                    self.stale_reset  = True   # signals main loop to force-close tracker

        _lots = lot_mode_today(now)
        if self.trade_status in ("Active", "Target 1 Hit", "Target 2 Hit", "Target 3 Hit", "Target 4 Hit") or \
                (_lots and self.trade_status == "Target 5 Hit"):
            if _lots and self.targets and self.trade_status in ("Target 4 Hit", "Target 5 Hit"):
                # 5-lot exit: from T4 the last lot's SL is T1
                if "BUY" in self.signal and self.targets[0] > self.sl:
                    self.sl = round(self.targets[0], 2)
                elif "SELL" in self.signal and (self.sl == 0 or self.targets[0] < self.sl):
                    self.sl = round(self.targets[0], 2)
            if "BUY" in self.signal:
                if self.sl > 0 and ltp <= self.sl:
                    self.trade_status = "Trailing SL Hit" if (self.entry_price > 0 and self.sl >= self.entry_price) else "SL Hit"
                    self.signal = f"★ BUY {self.opt_type} {self.trade_status} @ {ltp:.2f} [Secured/Exited]"
                elif self.targets:
                    # Support & Target progression:
                    # Target rank is monotonic — once a target is hit, never downgrade to an earlier target when price pulls back!
                    high_px = max(getattr(self, "post_entry_hh", 0.0) or 0.0, ltp)
                    _rk_map = {"Active": 0, "Target 1 Hit": 1, "Target 2 Hit": 2, "Target 3 Hit": 3, "Target 4 Hit": 4, "Target 5 Hit": 5}
                    cur_rank = _rk_map.get(self.trade_status, 0)
                    if len(self.targets) > 4 and (high_px >= self.targets[4] or cur_rank >= 5):
                        self.trade_status = "Target 5 Hit"
                        self.signal = f"★ BUY {self.opt_type} All Targets Hit! Final T5:{self.targets[4]:.1f} @ {ltp:.2f}"
                    elif len(self.targets) > 3 and (high_px >= self.targets[3] or cur_rank >= 4):
                        self.trade_status = "Target 4 Hit"
                        if trail_enabled() and (len(self.targets) > 2 and self.targets[2] > self.sl):
                            self.sl = round(self.targets[2], 2)   # trail SL to T3
                        t5_val = self.targets[4] if len(self.targets) > 4 else round(self.targets[3] * 1.05, 2)
                        self.signal = f"★ BUY {self.opt_type} Target 4 Hit @ {high_px:.2f} | Support Sustained → Aiming T5:{t5_val:.1f} | SL:{self.sl:.1f}"
                    elif len(self.targets) > 2 and (high_px >= self.targets[2] or cur_rank >= 3):
                        self.trade_status = "Target 3 Hit"
                        if trail_enabled() and (len(self.targets) > 1 and self.targets[1] > self.sl):
                            self.sl = round(self.targets[1], 2)   # trail SL to T2
                        self.signal = f"★ BUY {self.opt_type} Target 3 Hit @ {high_px:.2f} | Support Sustained → Aiming T4:{self.targets[3]:.1f} | SL:{self.sl:.1f}"
                    elif len(self.targets) > 1 and (high_px >= self.targets[1] or cur_rank >= 2):
                        self.trade_status = "Target 2 Hit"
                        if trail_enabled() and (self.targets[0] > self.sl):
                            self.sl = round(self.targets[0], 2)   # trail SL to T1
                        self.signal = f"★ BUY {self.opt_type} Target 2 Hit @ {high_px:.2f} | Support Sustained → Aiming T3:{self.targets[2]:.1f} | SL:{self.sl:.1f}"
                    elif ltp >= self.targets[0] or cur_rank >= 1:
                        self.trade_status = "Target 1 Hit"
                        if trail_enabled() and (self.entry_price > self.sl):
                            self.sl = round(self.entry_price, 2)  # trail SL to Entry (breakeven)
                        self.signal = f"★ BUY {self.opt_type} Target 1 Hit @ {high_px:.2f} | Support Sustained → Aiming T2:{self.targets[1]:.1f} | SL:{self.sl:.1f}"
            elif "SELL" in self.signal:
                if self.sl > 0 and ltp >= self.sl:
                    self.trade_status = "Trailing SL Hit" if (self.entry_price > 0 and self.sl <= self.entry_price) else "SL Hit"
                    self.signal = f"▼ SELL {self.opt_type} {self.trade_status} @ {ltp:.2f} [Secured/Exited]"
                elif self.targets:
                    low_px = min([x for x in (getattr(self, "post_entry_ll", 0.0) or 0.0, ltp) if x > 0]) if (getattr(self, "post_entry_ll", 0) > 0 or ltp > 0) else ltp
                    _rk_map = {"Active": 0, "Target 1 Hit": 1, "Target 2 Hit": 2, "Target 3 Hit": 3, "Target 4 Hit": 4, "Target 5 Hit": 5}
                    cur_rank = _rk_map.get(self.trade_status, 0)
                    if len(self.targets) > 4 and (low_px <= self.targets[4] or cur_rank >= 5):
                        self.trade_status = "Target 5 Hit"
                        self.signal = f"▼ SELL {self.opt_type} All Targets Hit! Final T5:{self.targets[4]:.1f} @ {ltp:.2f}"
                    elif len(self.targets) > 3 and (low_px <= self.targets[3] or cur_rank >= 4):
                        self.trade_status = "Target 4 Hit"
                        if trail_enabled() and (len(self.targets) > 2 and (self.sl == 0 or self.targets[2] < self.sl)):
                            self.sl = round(self.targets[2], 2)
                        t5_val = self.targets[4] if len(self.targets) > 4 else round(self.targets[3] * 0.95, 2)
                        self.signal = f"▼ SELL {self.opt_type} Target 4 Hit @ {low_px:.2f} | Resistance Sustained → Aiming T5:{t5_val:.1f} | SL:{self.sl:.1f}"
                    elif len(self.targets) > 2 and (low_px <= self.targets[2] or cur_rank >= 3):
                        self.trade_status = "Target 3 Hit"
                        if trail_enabled() and (len(self.targets) > 1 and (self.sl == 0 or self.targets[1] < self.sl)):
                            self.sl = round(self.targets[1], 2)
                        self.signal = f"▼ SELL {self.opt_type} Target 3 Hit @ {low_px:.2f} | Resistance Sustained → Aiming T4:{self.targets[3]:.1f} | SL:{self.sl:.1f}"
                    elif len(self.targets) > 1 and (low_px <= self.targets[1] or cur_rank >= 2):
                        self.trade_status = "Target 2 Hit"
                        if trail_enabled() and (self.sl == 0 or self.targets[0] < self.sl):
                            self.sl = round(self.targets[0], 2)
                        self.signal = f"▼ SELL {self.opt_type} Target 2 Hit @ {low_px:.2f} | Resistance Sustained → Aiming T3:{self.targets[2]:.1f} | SL:{self.sl:.1f}"
                    elif ltp <= self.targets[0] or cur_rank >= 1:
                        self.trade_status = "Target 1 Hit"
                        if trail_enabled() and (self.sl == 0 or self.entry_price < self.sl):
                            self.sl = round(self.entry_price, 2)
                        self.signal = f"▼ SELL {self.opt_type} Target 1 Hit @ {low_px:.2f} | Resistance Sustained → Aiming T2:{self.targets[1]:.1f} | SL:{self.sl:.1f}"


def select_focus_strikes_from_pivots(pivots: dict, step: int = 50, tf_label: str = "15-Min") -> dict:
    """
    Selects the BUY strikes of one timeframe from the index's Fibonacci pivots: the strike of
    every zone ticked for that timeframe in strike_zones.json (get_strike_zones), CALL and PUT
    separately. Default: 15M CALL at S2 / PUT at R2, 1H CALL at S1 / PUT at R1.
    "zone_strikes" holds every zone's strike (S3 … R3) so the dashboard can show them all.
    """
    if not pivots:
        return {}
    r1 = pivots.get("R1", 0)
    r2 = pivots.get("R2", 0)
    r3 = pivots.get("R3", 0)
    s1 = pivots.get("S1", 0)
    s2 = pivots.get("S2", 0)
    s3 = pivots.get("S3", 0)
    p  = pivots.get("P", 0)

    def snap(val): return int(round(val / step) * step) if val else 0

    tf = "1H" if ("HOUR" in str(tf_label).upper() or str(tf_label).upper() == "1H") else "15M"
    zones = get_strike_zones()[tf]
    lv = {"S3": s3, "S2": s2, "S1": s1, "P": p, "R1": r1, "R2": r2, "R3": r3}
    zone_strikes = {z: snap(lv[z]) for z in STRIKE_ZONE_CHOICES if lv.get(z)}
    pair_levels = {}                       # "CE:25550" -> ["S2"]
    for side in ("CE", "PE"):
        for z in zones.get(side, []):
            k = zone_strikes.get(z, 0)
            if k > 0:
                pair_levels.setdefault(f"{side}:{k}", [])
                if z not in pair_levels[f"{side}:{k}"]:
                    pair_levels[f"{side}:{k}"].append(z)
    buy_pairs = sorted(((key.split(":")[0], int(key.split(":")[1])) for key in pair_levels),
                       key=lambda x: (x[0], x[1]))
    ce_list = [k for t, k in buy_pairs if t == "CE"]
    pe_list = [k for t, k in buy_pairs if t == "PE"]
    ce1 = ce_list[0] if ce_list else 0
    ce2 = ce_list[1] if len(ce_list) > 1 else 0
    pe1 = pe_list[0] if pe_list else 0
    pe2 = pe_list[1] if len(pe_list) > 1 else 0
    ce3 = pe3 = 0
    ce_level = "+".join(zones.get("CE", [])) or "-"
    pe_level = "+".join(zones.get("PE", [])) or "-"
    p_stk = p_lo = p_hi = 0
    p_strikes = []

    # "all_4" = the traded/subscribed strikes (name kept for compatibility)
    all_4 = sorted({k for _, k in buy_pairs})
    all_6 = list(all_4)

    return {
        "timeframe": tf_label,
        "CE1": ce1, "CE2": ce2, "CE3": ce3,
        "PE1": pe1, "PE2": pe2, "PE3": pe3,
        "P_STRIKE": p_stk,
        "P_LOW": p_lo, "P_HIGH": p_hi,
        "p_strikes": p_strikes,
        "ce_strikes": ce_list,
        "pe_strikes": pe_list,
        "all_4": all_4,
        "all_6": all_6,
        "buy_pairs": buy_pairs,
        "ce_level": ce_level, "pe_level": pe_level,   # index zones each side's strikes come from
        "zone_strikes": zone_strikes, "pair_levels": pair_levels, "zones": zones,
        "P": p, "R1": r1, "R2": r2, "R3": r3, "S1": s1, "S2": s2, "S3": s3
    }


def strike_levels(strike, *focus_dicts) -> set:
    """Pivot levels a strike stands for in the given 15M/1H focus dicts:
    R1/R2 (CE1/CE2), S1/S2 (PE1/PE2), P (strike nearest P) and PN (the strikes next to P)."""
    out = set()
    try:
        stk = int(round(float(strike)))
    except (TypeError, ValueError):
        return out
    for f in focus_dicts:
        if not f:
            continue
        if "pair_levels" in f:                  # strike zones: the zones this strike was picked from
            for key, lvs in (f.get("pair_levels") or {}).items():
                if int(key.split(":")[1]) == stk:
                    out.update(x for x in lvs if x in ("R1", "R2", "S1", "S2", "P"))
            continue
        for key, lv in (("CE1", "R1"), ("CE2", "R2"), ("PE1", "S1"),
                        ("PE2", "S2"), ("P_STRIKE", "P")):
            if f.get(key) and int(f[key]) == stk:
                out.add(lv)
        if stk in set(f.get("p_strikes") or []) and stk != f.get("P_STRIKE"):
            out.add("PN")
    return out


def strike_levels_tf(strike, f15: dict, f1h: dict) -> set:
    """Levels qualified by timeframe so 15M and 1H strikes never mix, e.g. {'15M:R1', '1H:PN'}."""
    return {f"15M:{x}" for x in strike_levels(strike, f15)} | {f"1H:{x}" for x in strike_levels(strike, f1h)}


def select_intraday_15m_focus_strikes(mtf_pivots: dict, step: int = 50) -> dict:
    """
    Selects INTRADAY focus strikes based strictly on 15-Minute Fibonacci Pivots:
      - 2 CE strikes: nearest strikes to 15M R1 and 15M R2
      - 2 PE strikes: nearest strikes to 15M S1 and 15M S2
    """
    piv = mtf_pivots.get("15-Min", {})
    return select_focus_strikes_from_pivots(piv, step, tf_label="15-Min")


def select_1h_structure_strikes(mtf_pivots: dict, step: int = 50) -> dict:
    """
    Selects 1-HOUR STRUCTURE focus strikes based strictly on 1-Hour Fibonacci Pivots:
      - 2 CE strikes: nearest strikes to 1H R1 and 1H R2
      - 2 PE strikes: nearest strikes to 1H S1 and 1H S2
    """
    piv = mtf_pivots.get("1-Hour", {})
    return select_focus_strikes_from_pivots(piv, step, tf_label="1-Hour")


def select_daily_4_focus_strikes(mtf_pivots: dict, step: int = 50) -> dict:
    """
    Intraday strike selection using 15-Minute timeframe as primary focus for intraday trades (2 CE + 2 PE),
    while also computing 1-Hour structure strikes for overall market context (2 CE + 2 PE),
    with optional S3/R3 strikes (up to 6 strikes).
    """
    f15 = select_intraday_15m_focus_strikes(mtf_pivots, step)
    f1h = select_1h_structure_strikes(mtf_pivots, step)

    res = dict(f15)
    res["15M"] = f15
    res["1H"]  = f1h
    res["all_15m"] = f15.get("all_4", [])
    res["all_1h"]  = f1h.get("all_4", [])
    res["all_15m_6"] = f15.get("all_6", f15.get("all_4", []))
    res["all_1h_6"]  = f1h.get("all_6", f1h.get("all_4", []))
    res["all_focus"] = sorted(list(set(f15.get("all_4", []) + f1h.get("all_4", []))))
    res["focus_pairs"] = sorted(set(f15.get("buy_pairs", [])) | set(f1h.get("buy_pairs", [])))
    res["all_focus_6"] = sorted(list(set(res["all_15m_6"] + res["all_1h_6"])))
    return res


def check_option_levels(ltp: float, pivots: dict, opt_type: str = "CE") -> dict:
    """
    Checks whether an option premium is trading between or near its Support (S1/S2)
    or Resistance (R1/R2) levels.
    - CE: Support (S1–S2 / near S1 / near S2) for dip buy / reversal.
    - PE: Resistance (R1–R2 / near R1 / near R2) as requested ("put near resistance"), plus support.
    """
    if not pivots or ltp <= 0:
        return {"signal": "", "zone": "NORMAL", "is_match": False, "category": ""}

    p  = pivots["P"]
    r1, r2, _r3 = pivots["R1"], pivots["R2"], pivots["R3"]
    s1, s2, _s3 = pivots["S1"], pivots["S2"], pivots["S3"]

    tol_s1 = max(s1 * 0.02, 1.0)
    tol_s2 = max(s2 * 0.02, 1.0)
    tol_r1 = max(r1 * 0.02, 1.0)
    tol_r2 = max(r2 * 0.02, 1.0)
    tol_p  = max(p  * 0.015, 0.5)

    # 1. In Resistance zone / Below R2 -> Direct SELL area (below R2)
    if (r1 <= ltp <= r2) or (p <= ltp <= r2):
        return {
            "signal": "▼ SELL ACTIVE [Below R2 | HH SL]",
            "zone": "BELOW_R2",
            "is_match": True,
            "category": "PE_RES" if opt_type=="PE" else "CE_RES",
            "detail": f"Sell Area Below R2 ({r1}–{r2})"
        }

    # 2. In Support zone / Above S2 -> Direct BUY area (above S2)
    if (s2 <= ltp <= s1) or (s2 <= ltp <= p):
        return {
            "signal": "★ BUY ACTIVE [Above S2 | LL SL]",
            "zone": "ABOVE_S2",
            "is_match": True,
            "category": "CE_SUP" if opt_type=="CE" else "PE_SUP",
            "detail": f"Buy Area Above S2 ({s2}–{s1})"
        }

    # 3. Near Resistance -> SELL trigger zone
    if abs(ltp - r2) <= tol_r2:
        return {
            "signal": "▼ SELL ACTIVE [Near R2 | HH SL]",
            "zone": "NEAR_R2",
            "is_match": True,
            "category": "PE_RES" if opt_type=="PE" else "CE_RES",
            "detail": f"Sell Area Near R2 ({r2})"
        }
    if abs(ltp - r1) <= tol_r1:
        return {
            "signal": "▼ SELL ACTIVE [Near R1 | HH SL]",
            "zone": "NEAR_R1",
            "is_match": True,
            "category": "PE_RES" if opt_type=="PE" else "CE_RES",
            "detail": f"Sell Area Near R1 ({r1})"
        }

    # 4. Near Support -> BUY trigger zone
    if abs(ltp - s2) <= tol_s2:
        return {
            "signal": "★ BUY ACTIVE [Near S2 | LL SL]",
            "zone": "NEAR_S2",
            "is_match": True,
            "category": "CE_SUP" if opt_type=="CE" else "PE_SUP",
            "detail": f"Buy Area Near S2 ({s2})"
        }
    if abs(ltp - s1) <= tol_s1:
        return {
            "signal": "★ BUY ACTIVE [Near S1 | LL SL]",
            "zone": "NEAR_S1",
            "is_match": True,
            "category": "CE_SUP" if opt_type=="CE" else "PE_SUP",
            "detail": f"Buy Area Near S1 ({s1})"
        }

    # 5. Near Pivot P
    if abs(ltp - p) <= tol_p:
        return {"signal": "Near P", "zone": "NEAR_P", "is_match": False, "category": "PIVOT", "detail": f"Near Pivot ({p})"}

    if ltp > r2: return {"signal": "> R2", "zone": "ABOVE_R2", "is_match": False, "category": "", "detail": "Above R2"}
    if ltp < s2: return {"signal": "< S2", "zone": "BELOW_S2", "is_match": False, "category": "", "detail": "Below S2"}

    return {"signal": "", "zone": "NORMAL", "is_match": False, "category": "", "detail": ""}

# ═══════════════════════════════════════════════════════════
# TRADINGVIEW MULTI-TIMEFRAME PIVOTS & NOTIFICATION SYSTEM
# ═══════════════════════════════════════════════════════════
import subprocess

ALERT_LOG_FILE    = os.path.join(DATA_DIR, "alerts_history.csv")
FORWARD_TEST_FILE = os.path.join(DATA_DIR, "forward_test_trades.csv")

# ── Intraday EOD rules ─────────────────────────────────────
EOD_SQUARE_OFF_TIME  = dt_time(15, 0, 0)    # close all open intraday trades at CMP
# Trailing SL ON again (AJ, 21 Dec), every trade, BUY and SELL, NIFTY and Crude: entered with the
# LL (BUY) / HH (SELL); after T1 the SL moves to cost (entry), after T2 to T1, after T3 to T2,
# after T4 to T3. The broker SL order follows (OrderEngine.on_tick).
TRAIL_SL = True
# Trailing only on these exchanges (AJ, 22 Dec): NIFTY (NFO/BFO) keeps the LL as its SL until it is
# hit, T5 or the square-off; Crude (MCX) trails T1 -> cost, T2 -> T1, T3 -> T2.
# Crude too keeps the LL / HH until it is hit, T5 or the square-off (AJ, 28 Dec: "open till target 5
# hit"). Since 28 Dec real broker orders follow the same rule (AJ: TEST and LIVE match): no exchange
# trails, also with a Dhan order. A real position whose SL already trailed up keeps that SL (it is
# never moved back down to the LL), it only stops trailing further.
TRAIL_SL_EXCHANGES = set()
LIVE_ORDER_TRAIL_EXCHANGES = set()


# ── Trailing SL switch (AJ, 28 Dec: "set trailing sl on off"), Settings -> Orders in the dashboard.
#    One switch for every symbol: it is a file next to the app (not in a symbol's own folder), so
#    each running symbol's engine reads it within a second. Off by default (no file = off). On:
#    every trade trails, paper and real broker orders, BUY and SELL: T1 -> SL to entry, T2 -> T1,
#    T3 -> T2, T4 -> T3, and the broker SL order follows. Off: the SL stays the LL / HH; a SL that
#    already trailed is kept (never loosened back). "on_days" keeps the days it was on, so a
#    restart that day leaves the trailed exits and stops as they were.
TRAIL_SWITCH_FILE = os.getenv("PIVOT_TRAIL_FILE") or os.path.join(BASE_DIR, "trail_sl_switch.json")
_trail_cache = {"t": 0.0, "mtime": None, "data": {}}


def trail_switch_state() -> dict:
    """{"on": bool, "changed": "...", "on_days": [...]} of the trailing SL switch (re-read at most once a second)."""
    now = time.time()
    c = _trail_cache
    if now - c["t"] < 1.0:
        return c["data"]
    c["t"] = now
    try:
        mt = os.path.getmtime(TRAIL_SWITCH_FILE)
    except OSError:
        c["mtime"], c["data"] = None, {}
        return c["data"]
    if mt != c["mtime"]:
        try:
            with open(TRAIL_SWITCH_FILE) as f:
                d = json.load(f)
            c["data"] = d if isinstance(d, dict) else {}
            c["mtime"] = mt
        except Exception:
            pass                      # half-written: keep the last state, read again next second
    return c["data"]


def trail_switch_on() -> bool:
    return bool(trail_switch_state().get("on"))


def set_trail_switch(on: bool, now=None) -> dict:
    """Turn the trailing SL switch on or off for every symbol. Returns the new state."""
    now = now or datetime.now()
    day = now.strftime('%Y-%m-%d')
    old = dict(trail_switch_state())
    days = [d for d in (old.get("on_days") or []) if isinstance(d, str)]
    if (on or old.get("on")) and day not in days:
        days.append(day)                      # it was on (some of) today
    d = {"on": bool(on), "changed": now.strftime('%Y-%m-%d %H:%M:%S'), "on_days": sorted(days)[-10:]}
    tmp = TRAIL_SWITCH_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(d, f, indent=2)
    os.replace(tmp, TRAIL_SWITCH_FILE)
    _trail_cache.update(t=time.time(), mtime=os.path.getmtime(TRAIL_SWITCH_FILE), data=d)
    return d


def trail_used_on(day) -> bool:
    """Was the trailing SL switch on at some point that day? (A restart then keeps trailed SLs and exits.)"""
    st = trail_switch_state()
    day = str(day or datetime.now().strftime('%Y-%m-%d'))
    return bool(st.get("on")) or day in (st.get("on_days") or [])


def trail_ladder_sl(trade, hit) -> float:
    """The trailed SL after target `hit`: T1 -> entry, T2 -> T1, T3 -> T2, T4 (and T5) -> T3. 0 = none."""
    hit = min(int(hit or 0), 4)
    if hit <= 0:
        return 0.0
    return _safe_float(trade.get('Entry_Price', 0)) if hit == 1 else _safe_float(trade.get(f'Target_{hit - 1}', 0))


def trail_catch_up(trade, ltp) -> bool:
    """Trailing on: move the SL to the ladder level of the targets already hit, when that is tighter
    and the price is still beyond it (a trade already past T2 when the switch went on gets its SL at
    T1 at once, unless the price is back below T1: then it trails at the next target).
    Never loosens the SL. Returns True when it moved."""
    lvl = round(trail_ladder_sl(trade, trade.get('Target_Hit', 0)), 2)
    if lvl <= 0 or not ltp:
        return False
    sl = _safe_float(trade.get('SL', 0))
    if trade.get('Action', 'BUY') == 'BUY':
        ok = lvl > sl and ltp > lvl
    else:
        ok = (sl == 0 or lvl < sl) and ltp < lvl
    if ok:
        trade['SL'] = lvl
    return ok


def trail_enabled(trade=None) -> bool:
    """Does this trade's SL trail at the targets? The Settings switch (every trade), else by the
    trade's exchange (else this instance's)."""
    if not TRAIL_SL:
        return False
    if trail_switch_on():
        return True
    ex = ""
    if trade:
        ex = str(trade.get('Exchange') or '').upper() or get_symbol_exchange(trade.get('Symbol', ''))
    ex = (ex or ACTIVE_EXCHANGE or "NFO").upper()
    if trade and ex in LIVE_ORDER_TRAIL_EXCHANGES:
        try:
            if ForwardTestTracker._has_live_order(trade):
                return True
        except Exception:
            pass
    return ex in TRAIL_SL_EXCHANGES


# ── 5-lot exit (AJ, 28 Dec), one rule for every symbol: enter with LOT_EXIT_LOTS lots; one lot
#    closes at each of T1, T2, T3 and T4, the SL of the lots still open stays the LL (HH for a
#    SELL); after T4 the last lot's SL moves to T1 and it runs on past T5; anything still open
#    closes at the square-off (since 1 Jan 2027 the same as every trade: NSE / BSE 15:00, Crude
#    23:00; it was LOT_SQUARE_OFF_MIN minutes before the close). Forward-test (paper) trades only:
#    a trade with a real broker order keeps the old exit. Trades from LOT_EXIT_FROM on; earlier
#    trades keep the exit they were taken with. PnL_Pts of a 5-lot trade is the points per lot
#    (all lots' points / LOT_EXIT_LOTS); lot_pnl() gives the total too.
LOT_EXIT_LOTS = int(os.getenv("LOT_EXIT_LOTS", "5") or 5)        # 1 = the old single-lot exit
LOT_EXIT_FROM = os.getenv("LOT_EXIT_FROM", "2026-12-29")
LOT_SQUARE_OFF_MIN = 5


def lot_mode(trade) -> bool:
    """Does this forward-test trade use the 5-lot exit?"""
    if LOT_EXIT_LOTS <= 1 or not trade:
        return False
    if str(trade.get('Date') or datetime.now().strftime('%Y-%m-%d')) < LOT_EXIT_FROM:
        return False
    try:
        return not ForwardTestTracker._has_live_order(trade)
    except Exception:
        return True


def lot_mode_today(now=None) -> bool:
    """The 5-lot exit is on for today's new paper trades (the setup display uses this)."""
    return LOT_EXIT_LOTS > 1 and (now or datetime.now()).strftime('%Y-%m-%d') >= LOT_EXIT_FROM


def lot_targets_hit(trade) -> int:
    """How many targets the trade has reached (0-5): Target_Hit, or worked out from its high / low."""
    hit = int(_safe_float(trade.get('Target_Hit', 0)))
    buy = trade.get('Action', 'BUY') == 'BUY'
    ext = _safe_float(trade.get('Trade_High' if buy else 'Trade_Low', 0))
    if ext > 0:
        for i in range(5, 0, -1):
            tv = _safe_float(trade.get(f'Target_{i}', 0))
            if tv > 0 and (ext >= tv if buy else ext <= tv):
                hit = max(hit, i)
                break
    return min(hit, 5)


def lot_state(trade):
    """(points booked on the closed lots, lots still open) of a 5-lot trade, from its targets hit."""
    e = _safe_float(trade.get('Entry_Price', 0))
    buy = trade.get('Action', 'BUY') == 'BUY'
    booked, closed = 0.0, 0
    for i in range(1, min(int(_safe_float(trade.get('Target_Hit', 0))), 4) + 1):
        tv = _safe_float(trade.get(f'Target_{i}', 0))
        if tv > 0 and closed < LOT_EXIT_LOTS - 1:
            booked += (tv - e) if buy else (e - tv)
            closed += 1
    return booked, LOT_EXIT_LOTS - closed


def lot_pnl(trade, px):
    """(points per lot, total points of all lots) of a 5-lot trade if its open lots closed at px."""
    e = _safe_float(trade.get('Entry_Price', 0))
    buy = trade.get('Action', 'BUY') == 'BUY'
    booked, open_lots = lot_state(trade)
    total = booked + ((px - e) if buy else (e - px)) * open_lots
    return round(total / LOT_EXIT_LOTS, 2), round(total, 2)


def trade_pnl(trade, px) -> float:
    """Points of a trade closed at px: per lot for a 5-lot trade, else the one lot's."""
    if lot_mode(trade):
        return lot_pnl(trade, px)[0]
    e = _safe_float(trade.get('Entry_Price', 0))
    return round((px - e) if trade.get('Action', 'BUY') == 'BUY' else (e - px), 2)


def set_lot_fields(trade, px, closed=False):
    """Lots, Lots_Open, Booked_Pts, Total_Pts and Lot_PnL (points per lot) of a 5-lot trade at px."""
    booked, open_lots = lot_state(trade)
    per, total = lot_pnl(trade, px)
    trade.update({'Lots': LOT_EXIT_LOTS, 'Lots_Open': 0 if closed else open_lots, 'Booked_Pts': round(booked, 2),
                  'Total_Pts': total, 'Lot_PnL': per})


def lot_exit_check(trade, ltp):
    """The 5-lot exit for one price (live tick or candle step). Moves Target_Hit and the SL in
    place. Returns (closed, exit_reason, points per lot)."""
    e = trade['Entry_Price']
    buy = trade.get('Action', 'BUY') == 'BUY'
    sl = _safe_float(trade.get('SL', 0))
    if sl > 0 and (ltp <= sl if buy else ltp >= sl):
        profit_sl = (sl > e) if buy else (sl < e)
        reason = 'Trailing SL Hit' if profit_sl else 'SL Hit'
        per, total = lot_pnl(trade, ltp)
        trade['Total_Pts'] = total
        return True, reason, per
    ext = max(_safe_float(trade.get('Trade_High', e)), ltp) if buy else \
        min([x for x in (_safe_float(trade.get('Trade_Low', e)), ltp) if x > 0] or [ltp])
    before = int(_safe_float(trade.get('Target_Hit', 0)))
    hit = before
    for i in range(1, 6):
        tv = _safe_float(trade.get(f'Target_{i}', 0))
        if tv > 0 and (ext >= tv if buy else ext <= tv):
            hit = max(hit, i)
    if hit > before:
        trade['Target_Hit'] = hit
        t1 = _safe_float(trade.get('Target_1', 0))
        if hit >= 4 and t1 > 0 and ((buy and t1 > sl) or (not buy and (sl == 0 or t1 < sl))):
            trade['SL'] = round(t1, 2)        # last lot: SL at T1 from T4 on
        if trail_enabled(trade):
            # trailing SL switch on: the lots still open trail the ladder (T1 -> entry, T2 -> T1,
            # T3 -> T2, T4 -> T3); after T4 the last lot's SL is T3 (tighter than T1)
            lvl = round(trail_ladder_sl(trade, hit), 2)
            cur = _safe_float(trade.get('SL', 0))
            if lvl > 0 and ((buy and lvl > cur) or (not buy and (cur == 0 or lvl < cur))):
                trade['SL'] = lvl
        booked, open_lots = lot_state(trade)
        print(f"🎯 [FWD TEST] T{hit} Hit — {trade.get('Action')} {trade.get('Type')} {trade.get('Strike')} @ {ltp:.2f} | "
              f"{LOT_EXIT_LOTS - open_lots} of {LOT_EXIT_LOTS} lots booked (+{booked:.2f} pts), {open_lots} open | SL:{trade['SL']:.1f}")
    elif trail_enabled(trade) and trail_catch_up(trade, ltp):
        print(f"🔒 [FWD TEST] Trailing SL on — {trade.get('Action')} {trade.get('Type')} {trade.get('Strike')} SL moved to {trade['SL']:.1f}")
    return False, '', 0.0
# Minutes after the open with no new setup or entry (opening ticks are not used as a sweep / LL).
ENTRY_WARMUP_MIN = 1
DAY_RANGE_AFTER_MIN = int(os.getenv("DAY_RANGE_AFTER_MIN", "3") or 3)  # packet day high/low trusted after this
NEXT_DAY_LEVELS_TIME = dt_time(15, 45, 0)   # compute next-day levels after close

# ── Multi-symbol forward test (other symbols from calculator) ──
MULTI_LEVELS_FILE      = os.path.join(DATA_DIR, "multi_symbol_levels.json")

_alert_history = {}

def trigger_immediate_alert(title: str, message: str, sound: bool = True):
    """
    Triggers an instant macOS desktop banner notification and plays a gentle low-volume beep.
    Rate-limited to once every 45s per message to prevent audio spam.
    """
    now = time.time()
    if now - _alert_history.get(message, 0) < 45:
        return
    _alert_history[message] = now

    def _notify():
        if sys.platform == "win32":
            # Windows: no osascript / afplay; a short system beep instead of the macOS banner.
            if sound:
                try:
                    import winsound
                    winsound.MessageBeep(winsound.MB_ICONASTERISK)
                except Exception:
                    pass
            return
        if sys.platform != "darwin":
            return
        try:
            safe_title = title.replace('"', '\\"')
            safe_msg   = message.replace('"', '\\"')
            # Native macOS Notification banner
            subprocess.run([
                "osascript", "-e",
                f'display notification "{safe_msg}" with title "{safe_title}"'
            ], capture_output=True)
            if sound:
                # Gentle low-volume beep on macOS (-v 0.15 gives a pleasant, quiet alert)
                subprocess.run(["afplay", "-v", "0.15", "/System/Library/Sounds/Tink.aiff"], capture_output=True)
        except Exception as e:
            print(f"Desktop alert error: {e}")

    threading.Thread(target=_notify, daemon=True).start()


class AlertManager:
    """
    Deduplicates alerts so each setup per strike is sent ONCE per day.
    Saves all alerts to alerts_history.csv for auditing.
    """
    def __init__(self, filepath=ALERT_LOG_FILE):
        self.filepath = filepath
        self.sent_today = set()
        self._init_file()

    def _init_file(self):
        if not os.path.exists(self.filepath):
            try:
                with open(self.filepath, 'w', newline='') as f:
                    writer = csv.writer(f)
                    writer.writerow(['Timestamp', 'Date', 'Symbol', 'Type', 'Strike', 'Signal', 'Price', 'Zone', 'SL', 'Target'])
            except Exception as e:
                print(f"Alert log init error: {e}")

    def send_alert_once(self, symbol: str, opt_type: str, strike: int, signal: str, price: float, zone: str, sl: float, target: float):
        # Alerts ONLY active during live market hours
        if not is_live_market_open():
            return False

        date_str = datetime.now().strftime('%Y-%m-%d')
        alert_key = (date_str, symbol, opt_type, strike, signal)
        if alert_key in self.sent_today:
            return False

        self.sent_today.add(alert_key)
        now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

        try:
            with open(self.filepath, 'a', newline='') as f:
                writer = csv.writer(f)
                writer.writerow([now_str, date_str, symbol, opt_type, strike, signal, f"{price:.2f}", zone, f"{sl:.2f}", f"{target:.2f}"])
        except Exception as e:
            print(f"Alert append error: {e}")

        # Trigger desktop banner and audible notification
        icon = "🚨" if "BUY" in signal else "🔴"
        trigger_immediate_alert(
            f"{icon} {signal} — {symbol} {strike}",
            f"{opt_type} {strike} @ {price:.2f} | {zone} | SL:{sl:.1f} | T1:{target:.1f}"
        )
        return True

    def send_exit_alert(self, trade: dict) -> bool:
        """Exit alert (SL / target / 3 PM close) — only for 15M and 1H trades."""
        tf = str(trade.get('Timeframe', '') or '')
        if not ('15M' in tf or '1H' in tf):
            return False
        reason = str(trade.get('Exit_Reason', '') or 'Exit')
        sig = f"EXIT {trade.get('Action', '')} {trade.get('Type', '')} #{trade.get('Trade_ID', '')} {reason}"
        date_str = datetime.now().strftime('%Y-%m-%d')
        key = (date_str, trade.get('Symbol', ''), trade.get('Type', ''), trade.get('Strike', 0), sig)
        if key in self.sent_today:
            return False
        self.sent_today.add(key)
        px  = _safe_float(trade.get('Exit_Price', 0))
        pnl = _safe_float(trade.get('PnL_Pts', 0))
        try:
            with open(self.filepath, 'a', newline='') as f:
                csv.writer(f).writerow([datetime.now().strftime('%Y-%m-%d %H:%M:%S'), date_str,
                                        trade.get('Symbol', ''), trade.get('Type', ''), trade.get('Strike', 0),
                                        sig, f"{px:.2f}", tf, f"{_safe_float(trade.get('SL', 0)):.2f}", f"{pnl:+.2f}"])
        except Exception as e:
            print(f"Alert append error: {e}")
        icon = "✅" if pnl >= 0 else "🛑"
        trigger_immediate_alert(
            f"{icon} EXIT {trade.get('Action', '')} {trade.get('Type', '')} {trade.get('Strike', '')} — {reason}",
            f"{tf} | Exit @ {px:.2f} | PnL {pnl:+.2f} pts"
        )
        return True


def _safe_float(val, default=0.0):
    """Safely convert a value to float, returning default on failure."""
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def price_tick(symbol: str = "", exchange: str = "") -> float:
    """Exchange price tick of an option: 0.05 for NSE/BSE index options, 0.10 for MCX (Crude Oil)."""
    if str(exchange or "").upper() == "MCX" or "CRUDE" in str(symbol or "").upper():
        return 0.10
    return 0.05


_TICK_BY_TOKEN = {"src": None, "map": {}}


def contract_tick(token="", symbol: str = "", exchange: str = "") -> float:
    """The contract's own price tick from the instrument list (Angel gives it in paise: 5.0 = 0.05,
    Crude Oil options 10.0 = 0.10). Falls back to price_tick() when the token is not in the list."""
    tok = str(token or "").strip()
    if tok:
        try:
            df = Session.scrip_df
            if df is not None and _TICK_BY_TOKEN["src"] is not df:
                mp = {}
                if "tick_size" in df.columns and "token" in df.columns:
                    for t, v in zip(df["token"].astype(str), df["tick_size"]):
                        try:
                            tk = float(v or 0) / 100.0
                        except (TypeError, ValueError):
                            continue
                        if tk > 0:
                            mp[t] = round(tk, 4)
                _TICK_BY_TOKEN.update(src=df, map=mp)
            tk = _TICK_BY_TOKEN["map"].get(tok)
            if tk:
                return tk
        except Exception:
            pass
    return price_tick(symbol, exchange)


PIVOT_KEYS = ("P", "R1", "R2", "R3", "S1", "S2", "S3")


def tick_levels(piv: dict, tick: float) -> dict:
    """The pivot levels on the contract's tick (prices that can really trade). The exact levels
    (as TradingView draws them) stay under 'raw'; calling it again rounds from 'raw'."""
    if not piv:
        return piv
    raw = dict(piv.get("raw") or {k: piv[k] for k in PIVOT_KEYS if k in piv})
    out = dict(piv)
    for k, v in raw.items():
        out[k] = tick_px(v, tick=tick) if _safe_float(v) > 0 else v
    out["raw"], out["tick"] = raw, tick
    return out


def tick_px(px, symbol: str = "", exchange: str = "", tick: float = 0.0) -> float:
    """A price rounded to the nearest valid tick (0.05, Crude 0.10), so every entry, SL and target
    the strategy works out is a price the broker accepts. 0 / blank stays 0."""
    v = _safe_float(px)
    if v <= 0:
        return 0.0
    tk = tick if tick and tick > 0 else price_tick(symbol, exchange)
    return round(round(v / tk) * tk, 2)


# ═══════════════════════════════════════════════════════════
# LIVE ORDER MANAGER — real orders via Angel One / Dhan / XTS (brokers/)
# ═══════════════════════════════════════════════════════════
ORDER_LOG_FILE = os.path.join(DATA_DIR, "live_orders_log.csv")

def _write_env(updates: dict):
    """Set KEY=VALUE lines in the .env file next to the app (keeps every other line) and in os.environ.
    Values are never printed or logged."""
    path = os.path.join(BASE_DIR, ".env")
    lines = []
    try:
        with open(path) as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        pass
    done = set()
    for i, ln in enumerate(lines):
        k = ln.split("=", 1)[0].strip()
        if k in updates:
            lines[i] = f"{k}={updates[k]}"
            done.add(k)
    for k, val in updates.items():
        if k not in done:
            lines.append(f"{k}={val}")
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write("\n".join(lines) + "\n")
    try:
        os.chmod(tmp, 0o600)
    except Exception:
        pass
    os.replace(tmp, path)
    for k, val in updates.items():
        os.environ[k] = val


class LiveOrderManager:
    """
    Bridge between the forward-test tracker and the broker order engine (brokers/engine.py).

    There is no paper order mode: when auto-trading is ON, every 15M/1H entry the tracker
    records is sent to Dhan (the only order broker) as a real order, with a
    stop-loss order at the broker, and every exit (SL, target, 3 PM, manual) is sent too.
    When auto-trading is OFF nothing is sent; the forward test in the sheet keeps running.
    Every order is logged to live_orders_log.csv and the "Orders Log" sheet tab.
    """

    def __init__(self):
        self.sheet_queue   = []             # order rows waiting to be appended to the "Orders Log" tab
        self.sheet_lock    = threading.Lock()
        self._init_log()
        self.engine = OrderEngine(
            DATA_DIR,
            log=print,
            alert=lambda t, m: trigger_immediate_alert(t, m),
            order_logger=lambda **k: self._log_order(**k),
            market_open=is_live_market_open,
            entry_cutoff=eod_square_off_time,
            square_off_for=lambda inst: eod_square_off_time(str((inst or {}).get("exchange") or "") or None),
            session_getter=lambda: Session.obj,
            session_relogin=lambda: Session.login(),
            env_reader=lambda k: os.getenv(k, "") or "",
        )

    @property
    def mode(self):
        return "LIVE" if self.engine.auto_trade else "OFF"

    def _init_log(self):
        if not os.path.exists(ORDER_LOG_FILE):
            try:
                with open(ORDER_LOG_FILE, 'w', newline='') as f:
                    csv.writer(f).writerow([
                        'Timestamp', 'Mode', 'Symbol', 'Type', 'Strike',
                        'Token', 'Action', 'Qty', 'Price', 'Order_ID',
                        'Status', 'Remark'
                    ])
            except Exception as e:
                print(f"[OrderLog] Init error: {e}")

    def _log_order(self, mode, symbol, opt_type, strike, token, action,
                   qty, price, order_id, status, remark=""):
        try:
            row = [
                datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                mode, symbol, opt_type, strike, token,
                action, qty, f"{price:.2f}", order_id, status, remark
            ]
            with open(ORDER_LOG_FILE, 'a', newline='') as f:
                csv.writer(f).writerow(row)
            with self.sheet_lock:
                self.sheet_queue.append([str(v) for v in row])
        except Exception as e:
            print(f"[OrderLog] Append error: {e}")

    @staticmethod
    def instrument_for(trade: dict) -> dict:
        """Contract details for a trade, from the Angel instrument list (exact token match)."""
        token = str(trade.get('Token', '') or '')
        inst = {
            "symbol": trade.get('Symbol', ''), "exchange": trade.get('Exchange', 'NFO') or 'NFO',
            "token": token, "tsym": "", "expiry": trade.get('Expiry', ''),
            "strike": trade.get('Strike'), "opt_type": trade.get('Type', ''), "lot_size": 0,
        }
        try:
            df = Session.scrip_df
            if df is not None and token:
                m = df[df["token"].astype(str) == token]
                if not m.empty:
                    row = m.iloc[0]
                    inst["tsym"] = str(row.get("symbol", ""))
                    inst["lot_size"] = int(float(row.get("lotsize", 0) or 0))
                    inst["exchange"] = str(row.get("exch_seg", inst["exchange"]) or inst["exchange"])
                    try:      # price tick: the list gives it in paise (5.0 = 0.05; Crude Oil options 10.0 = 0.10)
                        _tk = float(row.get("tick_size", 0) or 0) / 100.0
                        if _tk > 0:
                            inst["tick"] = round(_tk, 4)
                    except (TypeError, ValueError):
                        pass
                    if inst["exchange"] == "MCX" and not inst.get("tick"):
                        inst["tick"] = 0.10
                    if not inst["expiry"]:
                        inst["expiry"] = str(row.get("expiry", ""))
        except Exception as e:
            print(f"[ORDERS] Instrument lookup error for token {token}: {e}")
        return inst

    def place_order(self, trade: dict, levels=None, bid: float = 0.0, ask: float = 0.0) -> str:
        """Send the entry for a newly recorded forward-test trade (only when auto-trading is ON).
        levels: the strike's pivot levels (R1/R2/S1/S2/P/PN), checked against the strike selection."""
        if not self.engine.auto_trade:
            return "No order: auto-trading off"
        inst = self.instrument_for(trade)
        inst["levels"] = sorted(levels or [])
        if bid:
            inst["bid"] = float(bid)
            trade["Bid"] = float(bid)
        if ask:
            inst["ask"] = float(ask)
            trade["Ask"] = float(ask)
        if mapped_strikes_mgr:
            custom_lots = mapped_strikes_mgr.get_lots_for(trade.get("Symbol", ""), trade.get("Strike", 0), trade.get("Type", ""), fallback_lots=0)
            if custom_lots and custom_lots > 0:
                trade["Lots"] = custom_lots
                inst["lots"] = custom_lots
        return self.engine.enter(trade, inst)

    def exit_order(self, trade: dict, reason: str, ltp: float, bid: float = 0.0, ask: float = 0.0) -> str:
        """Exit the broker position behind a forward-test trade. Safe to call more than once."""
        return self.engine.exit(trade, reason, ltp, bid=bid, ask=ask)

    def on_tick(self, trade: dict, ltp: float, bid: float = 0.0, ask: float = 0.0):
        self.engine.on_tick(trade, ltp, bid=bid, ask=ask)

    def pop_forced_close(self, trade_id):
        return self.engine.pop_forced_close(trade_id)

    def on_contract_tick(self, symbol, opt_type, strike, expiry, ltp, bid=0.0, ask=0.0):
        self.engine.on_contract_tick(symbol, opt_type, strike, expiry, ltp, bid=bid, ask=ask)

    @staticmethod
    def find_token(opt_type: str, strike, expiry: str = "", symbol: str = "") -> str:
        """Token of a watched contract (the feed's list), matched by type, strike and expiry."""
        try:
            stk = int(round(float(strike)))
        except (TypeError, ValueError):
            return ""
        exp = str(expiry or "").strip().upper()
        best = ""
        for tok, m in list(getattr(feed, "token_to_meta", {}).items()):
            if str(m.get("opt_type")) != str(opt_type).upper() or int(m.get("strike") or 0) != stk:
                continue
            if symbol and m.get("symbol") and str(m["symbol"]).upper() != str(symbol).upper():
                continue
            if exp and str(m.get("expiry") or "").strip().upper() == exp:
                return str(tok)
            if not exp and not best:
                best = str(tok)
        return best

    def manual_order(self, opt_type, strike, expiry="", symbol="", side="BUY", lots=1, order_type="LIMIT",
                     price=0.0, sl=0.0, target=0.0, ltp=0.0, bid=0.0, ask=0.0):
        """A manual Dhan order from the dashboard. Returns (ok, message, trade_id)."""
        token = self.find_token(opt_type, strike, expiry, symbol)
        if not token:
            return False, f"{opt_type} {strike} {expiry} is not in the watched strikes", ""
        meta = getattr(feed, "token_to_meta", {}).get(token, {})
        inst = self.instrument_for({"Token": token, "Symbol": symbol or meta.get("symbol", ""),
                                    "Strike": strike, "Type": str(opt_type).upper(),
                                    "Expiry": meta.get("expiry") or expiry})
        inst["ltp"], inst["bid"], inst["ask"] = float(ltp or 0), float(bid or 0), float(ask or 0)
        return self.engine.manual_enter(inst, side=side, lots=lots, order_type=order_type,
                                        price=price, sl=sl, target=target)

    def exit_position(self, trade_id, reason="Manual exit"):
        return self.engine.exit_position(trade_id, reason)

    def modify_position(self, trade_id, sl=None, target=None, price=None):
        """Dashboard edit of an open position. A strategy trade's new SL also becomes the forward
        test's SL, so the strategy exits at the same level the Dhan SL order sits at."""
        ok, msg = self.engine.modify_position(trade_id, sl=sl, target=target, price=price)
        if ok and sl is not None and not str(trade_id).startswith("M"):
            try:
                for t in list(feed.forward_tracker.active_trades.values()):
                    if t.get('Trade_ID') == trade_id:
                        t['SL'] = tick_px(sl, tick=contract_tick(t.get('Token', ''), t.get('Symbol', ''), t.get('Exchange', '')))
            except Exception as e:
                print(f"[ORDERS] Could not update the forward-test SL for {trade_id}: {e}")
        return ok, msg

    def order_ref(self, trade_id):
        return self.engine.order_ref(trade_id)


# Singleton order manager instance
live_order_manager = LiveOrderManager()


def compute_points_summary(closed_rows, active_trades=None) -> dict:
    """
    +/- points calculation across trades.
    closed_rows: list of dicts with 'PnL_Pts'; active_trades: list of dicts with live 'PnL_Pts'.
    """
    pnls   = [_safe_float(r.get('PnL_Pts', 0)) for r in (closed_rows or [])]
    plus   = round(sum(p for p in pnls if p > 0), 2)
    minus  = round(sum(p for p in pnls if p < 0), 2)
    wins   = sum(1 for p in pnls if p > 0)
    losses = sum(1 for p in pnls if p < 0)
    live   = round(sum(_safe_float(t.get('PnL_Pts', t.get('Live_PnL', 0))) for t in (active_trades or [])), 2)
    net    = round(plus + minus, 2)
    n      = len(pnls)
    return {
        "trades": n, "wins": wins, "losses": losses,
        "plus_pts": plus, "minus_pts": minus, "net_pts": net,
        "live_pts": live, "net_incl_live": round(net + live, 2),
        "win_rate": round(100.0 * wins / n, 1) if n else 0.0,
        "avg_pts": round(net / n, 2) if n else 0.0,
    }


DAILY_PNL_HEADERS = ['Date', 'BUY Trades', 'BUY Wins', 'BUY Losses', 'BUY PnL (Pts)',
                     'SELL Trades', 'SELL Wins', 'SELL Losses', 'SELL PnL (Pts)',
                     'Total Trades', 'Win %', 'NET PnL (Pts)', 'Open Live (Pts)', 'Cumulative NET (Pts)']


def daily_pnl_table(closed_rows, active_trades=None) -> list:
    """Date-wise points: BUY and SELL separately, from every CLOSED forward-test trade.
    Newest date first, with a running cumulative NET and an ALL-DAYS total row at the end."""
    days = {}
    for r in closed_rows or []:
        if str(r.get('Status', '')).strip() != 'CLOSED':
            continue
        d = str(r.get('Date', '')).strip()
        if not d:
            continue
        side = 'SELL' if str(r.get('Action', '')).upper() == 'SELL' else 'BUY'
        pnl = _safe_float(r.get('PnL_Pts', 0))
        x = days.setdefault(d, {'BUY': [0, 0, 0, 0.0], 'SELL': [0, 0, 0, 0.0], 'live': 0.0})
        x[side][0] += 1
        x[side][1] += 1 if pnl > 0 else 0
        x[side][2] += 1 if pnl < 0 else 0
        x[side][3] += pnl
    for t in active_trades or []:
        d = str(t.get('Date', '')).strip()
        if d:
            x = days.setdefault(d, {'BUY': [0, 0, 0, 0.0], 'SELL': [0, 0, 0, 0.0], 'live': 0.0})
            x['live'] += _safe_float(t.get('PnL_Pts', t.get('Live_PnL', 0)))
    cum, out = 0.0, []
    tot = {'BUY': [0, 0, 0, 0.0], 'SELL': [0, 0, 0, 0.0], 'live': 0.0}
    for d in sorted(days):
        x = days[d]
        b, sl = x['BUY'], x['SELL']
        n, w = b[0] + sl[0], b[1] + sl[1]
        net = round(b[3] + sl[3], 2)
        cum = round(cum + net, 2)
        out.append([d, b[0], b[1], b[2], round(b[3], 2), sl[0], sl[1], sl[2], round(sl[3], 2),
                    n, round(100.0 * w / n, 1) if n else 0.0, net, round(x['live'], 2), cum])
        for k in ('BUY', 'SELL'):
            tot[k] = [tot[k][i] + x[k][i] for i in range(4)]
        tot['live'] += x['live']
    out.reverse()
    b, sl = tot['BUY'], tot['SELL']
    n, w = b[0] + sl[0], b[1] + sl[1]
    out.append(['ALL DAYS', b[0], b[1], b[2], round(b[3], 2), sl[0], sl[1], sl[2], round(sl[3], 2),
                n, round(100.0 * w / n, 1) if n else 0.0, round(b[3] + sl[3], 2), round(tot['live'], 2), cum])
    return out


SIDE_SHEET_HEADERS = ['Date', 'Entry_Time', 'Timeframe', 'Symbol', 'Type', 'Strike', 'Entry', 'SL', 'T1',
                      'Risk (Pts)', 'Best Move For Us (Pts)', 'Exit / 3PM LTP', 'Exit_Time', 'Exit Reason',
                      'PnL (Pts)', 'Status']


def side_trades_table(rows, side: str, active_trades=None) -> list:
    """All BUY (or SELL) forward-test trades, newest first: open ones first (live price), then
    closed ones. Trades still open at 3 PM are closed at the 3 PM LTP and show it here."""
    out = []
    def _row(r, live=False):
        e, sl = _safe_float(r.get('Entry_Price', 0)), _safe_float(r.get('Initial_SL') or r.get('SL', 0))
        hi, lo = _safe_float(r.get('Trade_High', e)), _safe_float(r.get('Trade_Low', e))
        best = (hi - e) if side == 'BUY' else (e - lo)
        px = _safe_float(r.get('Current_Price', e)) if live else _safe_float(r.get('Exit_Price', 0))
        return [r.get('Date', ''), r.get('Entry_Time', ''), r.get('Timeframe', ''), r.get('Symbol', ''),
                r.get('Type', ''), r.get('Strike', ''), round(e, 2), round(sl, 2),
                round(_safe_float(r.get('Target_1', 0)), 2), round(abs(e - sl), 2), round(max(0.0, best), 2),
                round(px, 2), '' if live else r.get('Exit_Time', ''),
                'OPEN (live)' if live else r.get('Exit_Reason', ''),
                round(_safe_float(r.get('PnL_Pts', r.get('Live_PnL', 0))), 2), 'ACTIVE' if live else 'CLOSED']
    for t in active_trades or []:
        if str(t.get('Action', '')).upper() == side:
            out.append(_row(t, live=True))
    closed = [r for r in rows or [] if str(r.get('Status', '')).strip() == 'CLOSED'
              and str(r.get('Action', '')).upper() == side]
    closed.sort(key=lambda r: (str(r.get('Date', '')), str(r.get('Entry_Time', ''))), reverse=True)
    out += [_row(r) for r in closed]
    return out


def format_points_bar(title: str, s: dict) -> str:
    """One-line +/- points banner for the top of a sheet."""
    return (f"{title}  |  Trades: {s['trades']}  |  ✅ Wins: {s['wins']} (+{s['plus_pts']:.2f} pts)  |  "
            f"🛑 Losses: {s['losses']} ({s['minus_pts']:.2f} pts)  |  "
            f"{'🟢' if s['net_pts'] >= 0 else '🔴'} NET: {s['net_pts']:+.2f} pts  |  "
            f"Live Open: {s['live_pts']:+.2f}  |  Net incl. Live: {s['net_incl_live']:+.2f}  |  "
            f"Win%: {s['win_rate']:.1f}  |  Avg/Trade: {s['avg_pts']:+.2f}")


def fwd_exit_check(trade, ltp, opt_type=None, strike=None):
    """SL / target ladder for one price of an open forward-test trade (the live tick rules).
    Moves Target_Hit and trails the SL in place. Returns (closed, exit_reason, exit_pnl)."""
    if lot_mode(trade):
        return lot_exit_check(trade, ltp)
    opt_type = trade.get('Type') if opt_type is None else opt_type
    strike = trade.get('Strike') if strike is None else strike
    entry = trade['Entry_Price']
    target_hit = trade.get('Target_Hit', 0)
    _trail = trail_enabled(trade)
    closed, exit_reason, exit_pnl = False, '', 0.0
    if trade['Action'] == 'BUY':
        t_high = max(float(trade.get('Trade_High', entry) or 0.0), ltp)
        if trade['SL'] > 0 and ltp <= trade['SL']:
            closed       = True
            exit_reason  = 'Trailing SL Hit' if trade['SL'] >= entry else 'SL Hit'
            exit_pnl     = round(ltp - entry, 2)
        elif trade.get('Target_5', 0) > 0 and (ltp >= trade['Target_5'] or t_high >= trade['Target_5']):
            closed       = True
            exit_reason  = 'Target 5 Hit'
            exit_pnl     = round(ltp - entry, 2)
            trade['Target_Hit'] = 5
        elif trade.get('Target_4', 0) > 0 and (ltp >= trade['Target_4'] or t_high >= trade['Target_4']):
            if target_hit < 4:
                trade['Target_Hit'] = 4
                if _trail and (trade.get('Target_3', 0) > trade['SL']):
                    trade['SL'] = trade['Target_3']   # trail SL to T3
                print(f"🎯 [FWD TEST] T4 Hit — {trade['Action']} {opt_type} {strike} @ {ltp:.2f} | PnL:+{ltp-entry:.2f} | Support Sustained → Next: T5:{trade.get('Target_5',0):.1f} | SL:{trade['SL']:.1f}")
        elif trade.get('Target_3', 0) > 0 and (ltp >= trade['Target_3'] or t_high >= trade['Target_3']):
            if target_hit < 3:
                trade['Target_Hit'] = 3
                if _trail and (trade.get('Target_2', 0) > trade['SL']):
                    trade['SL'] = trade['Target_2']   # trail SL to T2
                print(f"🎯 [FWD TEST] T3 Hit — {trade['Action']} {opt_type} {strike} @ {ltp:.2f} | PnL:+{ltp-entry:.2f} | Support Sustained → Next: T4:{trade.get('Target_4',0):.1f} | SL:{trade['SL']:.1f}")
        elif trade.get('Target_2', 0) > 0 and (ltp >= trade['Target_2'] or t_high >= trade['Target_2']):
            if target_hit < 2:
                trade['Target_Hit'] = 2
                if _trail and (trade.get('Target_1', 0) > trade['SL']):
                    trade['SL'] = trade['Target_1']   # trail SL to T1
                print(f"🎯 [FWD TEST] T2 Hit — {trade['Action']} {opt_type} {strike} @ {ltp:.2f} | PnL:+{ltp-entry:.2f} | Support Sustained → Next: T3:{trade.get('Target_3',0):.1f} | SL:{trade['SL']:.1f}")
        elif trade.get('Target_1', 0) > 0 and (ltp >= trade['Target_1'] or t_high >= trade['Target_1']):
            if target_hit < 1:
                trade['Target_Hit'] = 1
                if _trail and (entry > trade['SL']):
                    trade['SL'] = round(entry, 2)     # trail SL to Entry (breakeven)
                print(f"🎯 [FWD TEST] T1 Hit — {trade['Action']} {opt_type} {strike} @ {ltp:.2f} | PnL:+{ltp-entry:.2f} | Support Sustained → Next: T2:{trade.get('Target_2',0):.1f} | SL:{trade['SL']:.1f}")
    else:   # SELL
        t_low = min([x for x in (float(trade.get('Trade_Low', entry) or 0.0), ltp) if x > 0]) if (float(trade.get('Trade_Low', 0) or 0) > 0 or ltp > 0) else ltp
        if trade['SL'] > 0 and ltp >= trade['SL']:
            closed       = True
            exit_reason  = 'Trailing SL Hit' if trade['SL'] <= entry else 'SL Hit'
            exit_pnl     = round(entry - ltp, 2)
        elif trade.get('Target_5', 0) > 0 and (ltp <= trade['Target_5'] or t_low <= trade['Target_5']):
            closed       = True
            exit_reason  = 'Target 5 Hit'
            exit_pnl     = round(entry - ltp, 2)
            trade['Target_Hit'] = 5
        elif trade.get('Target_4', 0) > 0 and (ltp <= trade['Target_4'] or t_low <= trade['Target_4']):
            if target_hit < 4:
                trade['Target_Hit'] = 4
                if _trail and (trade['SL'] == 0 or trade.get('Target_3', 0) < trade['SL']):
                    trade['SL'] = trade['Target_3']
                print(f"🎯 [FWD TEST] T4 Hit — {trade['Action']} {opt_type} {strike} @ {ltp:.2f} | PnL:+{entry-ltp:.2f} | Resistance Sustained → Next: T5:{trade.get('Target_5',0):.1f} | SL:{trade['SL']:.1f}")
        elif trade.get('Target_3', 0) > 0 and (ltp <= trade['Target_3'] or t_low <= trade['Target_3']):
            if target_hit < 3:
                trade['Target_Hit'] = 3
                if _trail and (trade['SL'] == 0 or trade.get('Target_2', 0) < trade['SL']):
                    trade['SL'] = trade['Target_2']
                print(f"🎯 [FWD TEST] T3 Hit — {trade['Action']} {opt_type} {strike} @ {ltp:.2f} | PnL:+{entry-ltp:.2f} | Resistance Sustained → Next: T4:{trade.get('Target_4',0):.1f} | SL:{trade['SL']:.1f}")
        elif trade.get('Target_2', 0) > 0 and (ltp <= trade['Target_2'] or t_low <= trade['Target_2']):
            if target_hit < 2:
                trade['Target_Hit'] = 2
                if _trail and (trade['SL'] == 0 or trade.get('Target_1', 0) < trade['SL']):
                    trade['SL'] = trade['Target_1']
                print(f"🎯 [FWD TEST] T2 Hit — {trade['Action']} {opt_type} {strike} @ {ltp:.2f} | PnL:+{entry-ltp:.2f} | Resistance Sustained → Next: T3:{trade.get('Target_3',0):.1f} | SL:{trade['SL']:.1f}")
        elif trade.get('Target_1', 0) > 0 and (ltp <= trade['Target_1'] or t_low <= trade['Target_1']):
            if target_hit < 1:
                trade['Target_Hit'] = 1
                if _trail and (trade['SL'] == 0 or entry < trade['SL']):
                    trade['SL'] = round(entry, 2)
                print(f"🎯 [FWD TEST] T1 Hit — {trade['Action']} {opt_type} {strike} @ {ltp:.2f} | PnL:+{entry-ltp:.2f} | Resistance Sustained → Next: T2:{trade.get('Target_2',0):.1f} | SL:{trade['SL']:.1f}")
    if _trail and not closed and trail_catch_up(trade, ltp):
        print(f"🔒 [FWD TEST] Trailing SL on — {trade['Action']} {opt_type} {strike} SL moved to {trade['SL']:.1f}")
    return closed, exit_reason, exit_pnl


RESTART_FILL_NOTE = " (from 1-min data: app restarted)"


def replay_trade_bars(trade, bars, eod=None):
    """Finish a trade the app stopped watching (it was restarted) from that day's 1-minute
    candles, with the same SL / target / trailing rules as live ticks. Each candle is walked
    open -> low -> high -> close when green, open -> high -> low -> close when red. Fills at the
    SL / T5 level itself unless the candle opened past it. Square-off at 15:00 as live.
    bars: [(datetime, o, h, l, c), ...]. Returns the closed trade, or None while it is still open."""
    entry = trade['Entry_Price']
    try:
        start = datetime.strptime(f"{trade['Date']} {trade['Entry_Time']}", "%Y-%m-%d %H:%M:%S")
    except Exception:
        return None
    start = start.replace(second=0)
    is_buy = trade['Action'] == 'BUY'
    trade.setdefault('Trade_High', entry)
    trade.setdefault('Trade_Low', entry)
    trade.setdefault('Target_Hit', 0)
    last_px, done = None, None
    eod = eod or eod_square_off_time(None, _trade_day(trade))
    for t, o, h, l, c in bars:
        tn = t.replace(tzinfo=None)
        if tn <= start:
            continue                      # the entry minute itself: the part after entry is unknown
        if tn.time() >= eod:
            done = (o, eod.strftime('%H:%M:%S'), (f'EOD {hhmm(eod)} Square-off @ CMP' if hhmm(eod) != '15:00' else 'EOD 3PM Square-off @ CMP'), None)
            break
        path = (o, l, h, c) if c >= o else (o, h, l, c)
        for i, px in enumerate(path):
            trade['Trade_High'] = round(max(trade['Trade_High'], px), 2)
            trade['Trade_Low'] = round(min(trade['Trade_Low'], px) if trade['Trade_Low'] else px, 2)
            sl_before, t5 = trade['SL'], trade.get('Target_5', 0)
            closed, reason, _ = fwd_exit_check(trade, px)
            if closed:
                fill = px
                if i > 0:                 # crossed inside the candle: filled at the level
                    fill = sl_before if 'SL' in reason else (t5 or px)
                done = (fill, tn.strftime('%H:%M:00'), reason, px)
                break
        if done:
            break
        last_px = c
    if not done:
        if last_px is None or not bars or bars[-1][0].replace(tzinfo=None).time() < _t_add(eod, -1):
            return None                   # the day's candles do not reach the exit yet
        done = (last_px, eod.strftime('%H:%M:%S'), (f'EOD {hhmm(eod)} Square-off @ CMP' if hhmm(eod) != '15:00' else 'EOD 3PM Square-off @ CMP'), None)
    fill, when, reason, _ = done
    trade['Trade_High'] = round(max(trade['Trade_High'], fill), 2)
    trade['Trade_Low'] = round(min(trade['Trade_Low'], fill), 2)
    pnl = round((fill - entry) if is_buy else (entry - fill), 2)
    if lot_mode(trade):                     # 5-lot trade: booked lots + the open lots at the fill, per lot
        set_lot_fields(trade, fill, closed=True)
        pnl = trade['Lot_PnL']
    trade['Max_Pts'] = round(max(0.0, (trade['Trade_High'] - entry) if is_buy else (entry - trade['Trade_Low'])), 2)
    trade.update({'Exit_Price': round(fill, 2), 'Exit_Time': when, 'Exit_Reason': reason,
                  'PnL_Pts': pnl, 'Live_PnL': pnl, 'Status': 'CLOSED'})
    return trade


def trade_expiry(trade_id):
    """Contract expiry ('13OCT2026') from a forward-test Trade_ID, or ''."""
    m = re.search(r"_(\d{2}[A-Z]{3}\d{4})_", str(trade_id))
    return m.group(1) if m else ""


def allowed_entry_expiries(curr_exp, next_exp, use_next):
    """Expiries the strategy may open trades/orders on: the current expiry only, plus the next
    expiry while 'Next Expiry ▸ Enable' is ticked. A far (e.g. monthly) expiry never.
    None (no restriction) only while the current expiry is not known yet."""
    curr = str(curr_exp or "").strip()
    nxt = str(next_exp or "").strip()
    if not curr:
        return None
    return [curr, nxt] if (use_next and nxt and nxt != curr) else [curr]


class ForwardTestTracker:
    """
    Logs every forward test trade entry & exit to forward_test_trades.csv.
    Tracks live PnL every tick — SELL PnL = Entry - Current, BUY PnL = Current - Entry.
    Active trades show real-time PnL on every sheet sync.
    Integrates with LiveOrderManager for optional live order execution.
    """
    def __init__(self, filepath=FORWARD_TEST_FILE):
        self.filepath      = filepath
        self.active_trades = {}   # (opt_type, strike) -> trade dict
        self._closed_today = []   # cache closed trades for dashboard
        # Per-day guard: once a trade is CLOSED for a key, block re-entry same day
        # Prevents infinite buy→SL hit→re-buy loop caused by stale pivot drift
        self._closed_keys_today = set()  # {(opt_type, strike, action, date_str)} — action-aware
        self._sl_hit_count      = {}     # {(opt_type, strike, action, date_str) -> int}
        self.paper_only         = False  # True => never route orders to LiveOrderManager
        # Expiries new trades/orders may be opened on (upper-case). None = any expiry, only
        # until the feed knows its current expiry. Current only, plus next when ticked.
        self.allowed_expiries   = None
        # Open trades and today's re-entry guards are saved here, so an app restart
        # (internet drop, crash, Mac sleep) picks up the same trades and keeps watching them.
        self.state_file         = os.path.splitext(filepath)[0] + "_open.json"
        self._snap_ts           = 0.0
        self._seed_closed_cache = None
        self._restored_ids      = self._restore_snapshot()
        self._init_file()
        self._void_early_square_offs()
        self._reopen_trailed_exits()
        self._closed_from_file()

    def set_allowed_expiries(self, expiries):
        """Restrict new entries to these expiries (None or empty = no restriction), and take
        open trades of any other expiry (next / far) off the dashboard."""
        allowed = {str(e).strip().upper() for e in (expiries or []) if str(e or "").strip()}
        self.allowed_expiries = allowed or None
        if self.allowed_expiries:
            self.remove_disallowed_open()

    @staticmethod
    def _has_live_order(t) -> bool:
        oid = str(t.get('Order_ID', '') or '').strip()
        low = oid.lower()
        return bool(oid) and not (low.startswith('no order') or low.startswith('backfilled')
                                  or low.startswith('removed') or low.startswith('caught up')
                                  or 'no broker order' in low or ' cap' in low)

    def remove_disallowed_open(self) -> list:
        """Open trades on an expiry that may not be traded (next / far) are removed: off the
        dashboard and the open-trades snapshot, marked REMOVED in the trade log (not CLOSED, so
        they never count in P&L). A trade with a live broker order is kept, so a real position
        is never left unwatched."""
        removed = []
        for t in self.get_active_trades():
            if self.expiry_allowed(t.get('Expiry', '')):
                continue
            if self._has_live_order(t):
                print(f"⚠️  [FWD TEST] Kept {t.get('Type')} {t.get('Strike')} {t.get('Expiry')}: it has a live order ({t.get('Order_ID')})")
                continue
            t['Status'] = 'REMOVED'
            t['Exit_Reason'] = 'Removed: not current expiry'
            t['Exit_Time'] = datetime.now().strftime('%H:%M:%S')
            for k in [k for k, v in self.active_trades.items() if v is t]:
                del self.active_trades[k]
            self._update_trade_in_file(t)
            removed.append(t)
        if removed:
            self._save_snapshot()
            print(f"🧹 [FWD TEST] Removed {len(removed)} open next/far-expiry trade(s): "
                  + ", ".join(f"{t.get('Type')} {t.get('Strike')} {t.get('Expiry')}" for t in removed))
        return removed

    def expiry_allowed(self, expiry) -> bool:
        if not self.allowed_expiries:
            return True
        return str(expiry or "").strip().upper() in self.allowed_expiries

    @staticmethod
    def _trade_keys(t):
        sym, ot, stk, exp = t.get('Symbol', ''), t.get('Type', ''), t.get('Strike'), t.get('Expiry', '')
        main = (sym, ot, stk, exp) if (sym and exp) else ((ot, stk, exp) if exp else (ot, stk))
        keys = [main]
        if exp:
            keys.append((ot, stk, exp))
        keys.append((ot, stk))
        return keys

    def _save_snapshot(self, force=True):
        """Write open trades + today's guards to disk (atomic). Throttled unless force."""
        if not force and time.time() - self._snap_ts < 3.0:
            return
        self._snap_ts = time.time()
        try:
            data = {"date": datetime.now().strftime('%Y-%m-%d'),
                    "active": self.get_active_trades(),
                    "closed_keys": [list(k) for k in self._closed_keys_today],
                    "sl_counts": [[list(k), n] for k, n in self._sl_hit_count.items()],
                    "closed_today": self._closed_today}
            tmp = self.state_file + ".tmp"
            with open(tmp, "w") as f:
                json.dump(data, f, default=str)
            os.replace(tmp, self.state_file)
        except Exception as e:
            print(f"[FWD TEST] Could not save open trades: {e}")

    def _reopen_trailed_exits(self):
        """Today's trades closed by a trailed SL on an exchange that no longer trails (NIFTY,
        AJ 22 Dec) go back to open at their entry with the LL as SL: the LL was not hit."""
        now = datetime.now()
        day = now.strftime('%Y-%m-%d')
        try:
            with open(self.filepath, 'r', newline='') as f:
                rows = list(csv.DictReader(f))
        except Exception:
            return []
        back = []
        for r in rows:
            if (r.get('Date') != day or r.get('Status') != 'CLOSED'
                    or 'Trailing SL Hit' not in str(r.get('Exit_Reason', ''))):
                continue
            t = dict(r)
            t['Exchange'] = get_symbol_exchange(t.get('Symbol', ''))
            # the file has no Order_ID column: a trade with a broker order keeps its trailed exit
            t['Order_ID'] = next((c.get('Order_ID') for c in self._closed_today
                                  if c.get('Trade_ID') == r.get('Trade_ID') and c.get('Order_ID')), '')
            if trail_enabled(t) or trail_used_on(day) or self._has_live_order(t) or lot_mode(t) \
                    or now.time() >= trade_square_off_time(t):
                continue                  # a real broker position closed at the broker stays closed;
                                          # an exit made while the trailing SL switch was on stays too
            for k in ('Entry_Price', 'SL', 'Target_1', 'Target_2', 'Target_3', 'Target_4', 'Target_5',
                      'Trade_High', 'Trade_Low', 'Max_Pts', 'Exit_Price'):
                t[k] = _safe_float(r.get(k, 0))
            t['Strike'] = int(_safe_float(r.get('Strike', 0)))
            t['Expiry'] = trade_expiry(t.get('Trade_ID'))
            e, ll = t['Entry_Price'], t['SL']          # the CSV keeps the entry SL (the LL)
            if not (0 < ll < e) if t.get('Action') == 'BUY' else not (ll > e > 0):
                continue
            hi = t['Trade_High'] if t.get('Action') == 'BUY' else t['Trade_Low']
            hit = sum(1 for i in range(1, 6) if t.get(f'Target_{i}', 0) > 0 and (
                hi >= t[f'Target_{i}'] if t.get('Action') == 'BUY' else hi <= t[f'Target_{i}']))
            px = t['Exit_Price'] or e
            pnl = round((px - e) if t.get('Action') == 'BUY' else (e - px), 2)
            t.update({'Initial_SL': ll, 'SL': ll, 'Status': 'ACTIVE', 'Target_Hit': min(hit, 4),
                      'Exit_Price': '', 'Exit_Time': '', 'Exit_Reason': '', 'Current_Price': px,
                      'PnL_Pts': pnl, 'Live_PnL': pnl})
            for k in self._trade_keys(t):
                self.active_trades.setdefault(k, t)
            self._update_trade_in_file(t)
            self._closed_today = [c for c in self._closed_today if c.get('Trade_ID') != t.get('Trade_ID')]
            for k in [k for k in self._closed_keys_today
                      if t.get('Type') in k and t['Strike'] in k and t.get('Action') in k and day in k]:
                self._closed_keys_today.discard(k)
            back.append(t)
            print(f"♻️  [FWD TEST] {t.get('Symbol')} {t.get('Action')} {t.get('Type')} {t['Strike']} reopened: it was closed "
                  f"by a trailed SL, but NIFTY does not trail — open again at {e} with SL LL {ll}")
        if back:
            self._save_snapshot()
        return back

    def _void_early_square_offs(self):
        """Undo today's square-offs that came before the trade's own exchange time, such as a
        Crude (MCX) trade closed at NIFTY's 3 PM while MCX still trades until 23:25. The row is
        dropped, so the catch-up adds the trade again from its entry and keeps watching it."""
        now = datetime.now()
        day = now.strftime('%Y-%m-%d')
        try:
            with open(self.filepath, 'r', newline='') as f:
                rows = list(csv.reader(f))
        except Exception:
            return []
        if len(rows) < 2:
            return []
        head = rows[0]
        keep, dropped = [head], []
        live = {t.get('Trade_ID'): t for t in self.get_active_trades()}
        for r in rows[1:]:
            d = dict(zip(head, r))
            if d.get('Trade_ID') in live:     # restored as open: the row goes back to ACTIVE below
                keep.append(r)
                continue
            sq = trade_square_off_time(d)
            why = str(d.get('Exit_Reason', ''))
            if (d.get('Date') == day and d.get('Status') == 'CLOSED' and 'Square-off' in why
                    and now.time() < sq and str(d.get('Exit_Time', '')) < sq.strftime('%H:%M:%S')):
                dropped.append(d)
                continue
            keep.append(r)
        for tid, t in live.items():
            if any(r and r[0] == tid and 'CLOSED' in r for r in rows[1:]):
                self._update_trade_in_file(t)
        if not dropped:
            return []
        try:
            tmp = self.filepath + ".tmp"
            with open(tmp, 'w', newline='') as f:
                csv.writer(f).writerows(keep)
            os.replace(tmp, self.filepath)
        except Exception as e:
            print(f"[FWD TEST] Could not undo early square-offs: {e}")
            return []
        ids = {d.get('Trade_ID') for d in dropped}
        self._closed_today = [c for c in self._closed_today if c.get('Trade_ID') not in ids]
        for d in dropped:
            strike = int(_safe_float(d.get('Strike', 0)))
            for k in [k for k in self._closed_keys_today
                      if d.get('Type') in k and strike in k and d.get('Action') in k and day in k
                      and (len(k) < 5 or not d.get('Symbol') or k[0] == d.get('Symbol'))]:
                self._closed_keys_today.discard(k)
            print(f"♻️  [FWD TEST] {d.get('Symbol')} {d.get('Type')} {d.get('Strike')} was squared off at "
                  f"{d.get('Exit_Time')} before its {trade_square_off_time(d).strftime('%H:%M')} close — "
                  f"undone, the catch-up adds it again from its entry")
        return dropped

    def _restore_snapshot(self):
        """Reload today's open trades after a restart. Returns the restored Trade_IDs."""
        try:
            with open(self.state_file) as f:
                d = json.load(f)
        except Exception:
            return set()
        now = datetime.now()
        same_day = d.get("date") == now.strftime('%Y-%m-%d')
        # Each trade by its own exchange's square-off: NIFTY 15:00, Crude (MCX) 23:25.
        # The app was not running then: close it at the last price seen, so every entry
        # has an exit and the day's points add up.
        still_open = []
        for t in d.get("active", []):
            if t.get('Status') != 'ACTIVE':
                continue
            sq = trade_square_off_time(t)
            if same_day and now.time() < sq:
                still_open.append(t)
                continue
            if same_day and self._has_live_order(t):
                # LIVE, today: never called closed without the broker; watched again, marked to check
                if market_closed_for(t, now):
                    self.flag_attention(t)
                still_open.append(t)
                continue
            e = _safe_float(t.get('Entry_Price', 0))
            px = _safe_float(t.get('Current_Price', 0)) or e
            pnl = round((px - e) if t.get('Action') == 'BUY' else (e - px), 2)
            if lot_mode(t):                 # 5-lot trade: booked lots + the open lots at the last price
                set_lot_fields(t, px, closed=True)
                pnl = t['Lot_PnL']
            t.update({'Exit_Price': round(px, 2), 'Exit_Time': sq.strftime('%H:%M:%S'), 'PnL_Pts': pnl, 'Live_PnL': pnl,
                      'Exit_Reason': f'EOD {hhmm(sq)} Square-off @ last LTP (app off at {hhmm(sq)})', 'Status': 'CLOSED'})
            self._update_trade_in_file(t)
            if same_day:
                d.setdefault("closed_today", []).append(dict(t))
            print(f"⏰ [FWD TEST] {t.get('Action')} {t.get('Type')} {t.get('Strike')} closed at last LTP "
                  f"{px:.2f} (app was off at {hhmm(sq)}) | PnL:{pnl:+.2f}")
        if not still_open:
            if same_day:
                self._closed_today = list(d.get("closed_today", []))
            try:
                os.remove(self.state_file)
            except OSError:
                pass
            return set()
        d["active"] = still_open
        tup = lambda k: tuple(int(x) if isinstance(x, float) and x.is_integer() else x for x in k)
        self._closed_keys_today = {tup(k) for k in d.get("closed_keys", [])}
        self._sl_hit_count = {tup(k): int(n) for k, n in d.get("sl_counts", [])}
        self._closed_today = list(d.get("closed_today", []))
        ids = set()
        try:
            with open(self.filepath, 'r', newline='') as f:
                entry_sl = {r.get('Trade_ID'): _safe_float(r.get('SL', 0)) for r in csv.DictReader(f)}
        except Exception:
            entry_sl = {}
        for t in d.get("active", []):
            if t.get('Status') != 'ACTIVE':
                continue
            if not t.get('Initial_SL'):
                t['Initial_SL'] = entry_sl.get(t.get('Trade_ID')) or t.get('SL', 0)
            _kept = trail_enabled(t) or trail_used_on(t.get('Date'))   # trailing SL switch on (today)
            if lot_mode(t):
                # 5-lot trade: the LL / HH, or T1 for the last lot once T4 was hit
                _saved = _safe_float(t.get('SL', 0))
                _t1 = _safe_float(t.get('Target_1', 0))
                if int(_safe_float(t.get('Target_Hit', 0))) >= 4 and _t1 > 0:
                    t['SL'] = _t1
                elif _safe_float(t.get('Initial_SL', 0)) > 0:
                    t['SL'] = _safe_float(t['Initial_SL'])
                if _kept and _saved > 0 and ((t.get('Action', 'BUY') == 'BUY' and _saved > t['SL'])
                                             or (t.get('Action') == 'SELL' and (t['SL'] == 0 or _saved < t['SL']))):
                    t['SL'] = _saved                     # a SL trailed while the switch was on is kept
            elif not _kept and _safe_float(t.get('Initial_SL', 0)) > 0 and not self._has_live_order(t):
                t['SL'] = _safe_float(t['Initial_SL'])   # a stop trailed before the switch goes back to the LL / HH
            # a real broker position keeps its trailed SL: its Dhan SL order is never loosened back to the LL
            for k in self._trade_keys(t):
                if k not in self.active_trades:
                    self.active_trades[k] = t
            ids.add(t.get('Trade_ID'))
            print(f"♻️  [FWD TEST] Restored open {t.get('Action')} {t.get('Type')} {t.get('Strike')} "
                  f"{t.get('Expiry', '')} @ {t.get('Entry_Price')} | SL:{t.get('SL')} — watching again")
        return ids


    def _init_file(self):
        # Rows still ACTIVE in the file were left by an earlier run: they are no longer
        # tracked in memory, so mark them ABANDONED instead of leaving phantom open trades.
        if os.path.exists(self.filepath):
            try:
                with open(self.filepath, 'r', newline='') as f:
                    rows = list(csv.DictReader(f))
                    fields = list(rows[0].keys()) if rows else None
                restored = getattr(self, "_restored_ids", set())
                if fields and any(r.get('Status') == 'ACTIVE' and r.get('Trade_ID') not in restored for r in rows):
                    for r in rows:
                        if r.get('Status') == 'ACTIVE' and r.get('Trade_ID') not in restored:
                            r['Status'] = 'ABANDONED'
                            r['Exit_Reason'] = r.get('Exit_Reason') or 'App restarted - not tracked'
                    with open(self.filepath, 'w', newline='') as f:
                        w = csv.DictWriter(f, fieldnames=fields)
                        w.writeheader(); w.writerows(rows)
            except Exception as e:
                print(f"Forward test cleanup note: {e}")
        if not os.path.exists(self.filepath):
            try:
                with open(self.filepath, 'w', newline='') as f:
                    writer = csv.writer(f)
                    writer.writerow([
                        'Trade_ID', 'Date', 'Entry_Time', 'Timeframe', 'Symbol', 'Type', 'Strike', 'Action',
                        'Entry_Price', 'SL', 'Target_1', 'Target_2', 'Target_3', 'Target_4', 'Target_5',
                        'Trade_High', 'Trade_Low', 'Max_Pts',
                        'Exit_Price', 'Exit_Time', 'Exit_Reason', 'PnL_Pts', 'Status'
                    ])
            except Exception as e:
                print(f"Forward test init error: {e}")

    def log_entry(self, symbol: str, opt_type: str, strike: int, action: str,
                  entry_price: float, sl: float, t1: float, t2: float,
                  t3: float = 0.0, t4: float = 0.0, t5: float = 0.0,
                  opt_piv: dict = None, timeframe: str = "15M Intraday",
                  token: str = "", exchange: str = "NFO", expiry: str = "", levels=None,
                  bid: float = 0.0, ask: float = 0.0, place_order: bool = True, book_only: bool = False):
        """Log a new trade entry with Timeframe, Expiry, and High/Low tracking.
        book_only=True (TEST only): record a trade the screen already showed, whatever the time,
        so it can be squared off (square_off_unrecorded); never a broker order.
        place_order=False records the trade without a broker order (late-start catch-up).
        opt_piv: option Fibonacci pivots at time of entry (used to record S2/R2 entry zone).
        timeframe: '15M Intraday', '1H Structure' or '15M / 1H'.
        token: Angel One instrument token (needed for live order execution).
        exchange: exchange code e.g. 'NFO', 'BFO'.
        expiry: contract expiry string e.g. '10OCT2024'.
        bid/ask: live L1 market depth for smart limit price calculation.
        """
        trade_key  = (symbol, opt_type, strike, expiry) if (symbol and expiry) else ((opt_type, strike, expiry) if expiry else (opt_type, strike))
        date_str   = datetime.now().strftime('%Y-%m-%d')
        # Key includes action: BUY and SELL are tracked separately
        # Allows same strike to go BUY→target→SELL→target (bidirectional loop)
        closed_key = (symbol, opt_type, strike, expiry, action, date_str) if (symbol and expiry) else ((opt_type, strike, expiry, action, date_str) if expiry else (opt_type, strike, action, date_str))

        if trade_key in self.active_trades:
            return None   # already tracking this strike — do not duplicate
        if book_only:
            place_order = False
        else:
            if not self.expiry_allowed(expiry):
                return None   # Next expiry not enabled — only current-expiry trades/orders
            if os.path.exists(os.path.join(BASE_DIR, ".autopilot_off")):
                return None   # Autopilot OFF on the web dashboard: open trades run to their exit, no new ones
            if not is_live_market_open():
                return None   # Entries strictly allowed during live market hours
            if datetime.now().time() >= eod_square_off_time(exchange or None):
                return None   # No fresh intraday entries after 3:00 PM square-off (MCX: 30 min before close)
            try:
                import deleted_strikes
                if deleted_strikes.is_deleted(symbol, opt_type, strike, expiry, now=datetime.now()):
                    return None   # strike deleted on the dashboard: no new entry until restored
            except Exception as _del_err:
                print(f"[DELETED STRIKES] check note: {_del_err}")
            if closed_key in self._closed_keys_today:
                return None   # same direction already had SL/target close today — no re-entry
        # Entry, SL and targets on the exchange tick (0.05; Crude 0.10): these are the order prices
        _tk = contract_tick(token, symbol, exchange)
        entry_price, sl, t1, t2, t3, t4, t5 = (tick_px(v, tick=_tk) for v in (entry_price, sl, t1, t2, t3, t4, t5))
        # A BUY needs its SL below the entry, a SELL above it — otherwise the trade would
        # close on the very next tick (stale/trailed SL carried into a new entry).
        if sl and entry_price and ((action == "BUY" and sl >= entry_price) or (action == "SELL" and sl <= entry_price)):
            print(f"⚠️  [FWD TEST] Skipped {action} {opt_type} {strike}: SL {sl:.2f} on the wrong side of entry {entry_price:.2f}")
            return None

        now      = datetime.now()
        exp_tag  = f"_{expiry}" if expiry else ""
        trade_id = f"{symbol}_{opt_type}_{strike}{exp_tag}_{now.strftime('%Y%m%d_%H%M%S')}"

        # Record the S2 and R2 values at entry so sheet can show the valid zone
        entry_s2 = round(opt_piv.get('S2', 0), 2) if opt_piv else 0
        entry_r2 = round(opt_piv.get('R2', 0), 2) if opt_piv else 0
        entry_p  = round(opt_piv.get('P',  0), 2) if opt_piv else 0

        trade = {
            'Trade_ID':     trade_id,
            'Date':         now.strftime('%Y-%m-%d'),
            'Entry_Time':   now.strftime('%H:%M:%S'),
            'Timeframe':    timeframe,
            'Symbol':       symbol,
            'Type':         opt_type,
            'Strike':       strike,
            'Expiry':       expiry,
            'Action':       action,          # 'BUY' or 'SELL'
            'Entry_Price':  round(entry_price, 2),
            'SL':           round(sl, 2),
            'Initial_SL':   round(sl, 2),   # the LL / HH at entry; 'SL' trails at the targets
            'Target_1':     round(t1, 2),
            'Target_2':     round(t2, 2),
            'Target_3':     round(t3, 2),
            'Target_4':     round(t4, 2),
            'Target_5':     round(t5, 2),
            'Trade_High':   round(entry_price, 2),  # peak price reached during trade
            'Trade_Low':    round(entry_price, 2),  # lowest price reached during trade
            'Max_Pts':      0.0,                   # maximum profit points reached
            'Entry_S2':     entry_s2,        # option S2 at entry time
            'Entry_R2':     entry_r2,        # option R2 at entry time
            'Entry_P':      entry_p,         # option P at entry time
            'Token':        token,           # instrument token for order placement
            'Exchange':     exchange,        # exchange code
            'Bid':          round(_safe_float(bid), 2) if bid else 0.0,
            'Ask':          round(_safe_float(ask), 2) if ask else 0.0,
            'Order_ID':     '',              # filled by live_order_manager
            'Exit_Price':   '',
            'Exit_Time':    '',
            'Entry_Reason': f"{action} Reclaim ({timeframe})",
            'Exit_Reason':  'ACTIVE',
            'PnL_Pts':      0.0,             # updated every tick
            'Live_PnL':     0.0,             # same — live mirror
            'Current_Price': round(entry_price, 2),  # starts at entry, updated every tick
            'Target_Hit':   0,               # 0=none, 1=T1 hit, 2=T2, 3=T3, 4=T4
            'Status':       'ACTIVE',
        }
        self.active_trades[trade_key] = trade
        if (opt_type, strike, expiry) not in self.active_trades and expiry:
            self.active_trades[(opt_type, strike, expiry)] = trade
        if (opt_type, strike) not in self.active_trades:
            self.active_trades[(opt_type, strike)] = trade
        self._append_row(trade)
        self._save_snapshot()
        zone_str = f"S2:{entry_s2} < LTP:{entry_price:.2f} < R2:{entry_r2}" if entry_s2 else ""
        exp_lbl  = f" | Exp:{expiry}" if expiry else ""
        print(f"📝 [FWD TEST - {timeframe}] {action} {opt_type} {strike}{exp_lbl} @ {entry_price:.2f} "
              f"| SL:{sl:.1f} | T1:{t1:.1f} T2:{t2:.1f} T3:{t3:.1f} T4:{t4:.1f} T5:{t5:.1f} | {zone_str}")

        # ── Live/Paper Order Placement ─────────────────────────────────
        if not self.paper_only and place_order:
            try:
                trade['Order_ID'] = live_order_manager.place_order(trade, levels, bid=bid, ask=ask)
            except Exception as oe:
                print(f"[ORDER] place_order error: {oe}")

        return trade

    def update_tick(self, opt_type: str, strike: int, ltp: float, expiry: str = "", symbol: str = "",
                    bid: float = 0.0, ask: float = 0.0):
        """
        Called every tick for every watched strike.
        Updates live PnL, tracks Trade High & Low, calculates Maximum Results (MFE),
        and checks SL / Target exit conditions.
        Returns closed trade dict if trade exited, else None.
        """
        if not self.paper_only:
            try:     # manual Dhan positions: fresh price, target / SL exits
                live_order_manager.on_contract_tick(symbol, opt_type, strike, expiry, ltp, bid=bid, ask=ask)
            except Exception as _me:
                print(f"[ORDERS] manual tick error: {_me}")
        trade_key = None
        if symbol and expiry and (symbol, opt_type, strike, expiry) in self.active_trades:
            trade_key = (symbol, opt_type, strike, expiry)
        elif expiry and (opt_type, strike, expiry) in self.active_trades:
            trade_key = (opt_type, strike, expiry)
        elif symbol and (symbol, opt_type, strike) in self.active_trades:
            trade_key = (symbol, opt_type, strike)
        elif (opt_type, strike) in self.active_trades:
            trade_key = (opt_type, strike)

        if not trade_key or ltp <= 0:
            return None
        # A tick from ANOTHER expiry of the same strike must never update this trade.
        # (Before: the (type, strike) alias matched e.g. 20OCT CE 23600 @7.30 against a
        #  13OCT CE 23600 trade @1.90 → fake instant "Target 5 Hit" / "SL Hit" exits.)
        _t_exp = self.active_trades[trade_key].get('Expiry', '')
        if expiry and _t_exp and _t_exp != expiry:
            return None

        trade    = self.active_trades[trade_key]
        time_str = datetime.now().strftime('%H:%M:%S')
        if not self.paper_only and trade.get('Order_ID') == "QUEUED":
            _ref = live_order_manager.order_ref(trade.get('Trade_ID'))
            if _ref:
                trade['Order_ID'] = _ref     # broker order id, or why no order was sent

        # A close that already happened at the broker (its SL order filled, the entry was
        # rejected, kill switch, or the position was closed in the broker app) ends this trade now.
        _forced = live_order_manager.pop_forced_close(trade.get('Trade_ID')) if not self.paper_only else None
        if _forced and _forced[0] > 0:
            ltp = _forced[0]          # the broker's fill price

        # ── Track High and Low of trade ──
        entry = trade['Entry_Price']
        cur_high = trade.get('Trade_High', entry)
        cur_low  = trade.get('Trade_Low', entry)
        if ltp > cur_high:
            trade['Trade_High'] = round(ltp, 2)
        if cur_low == 0 or ltp < cur_low:
            trade['Trade_Low'] = round(ltp, 2)

        # ── Calculate Maximum Results (MFE) ──
        # For BUY: high of the trade gives the maximum result!
        # For SELL: low of the trade gives the maximum result!
        if trade['Action'] == 'BUY':
            trade['Max_Pts'] = round(max(0.0, trade['Trade_High'] - entry), 2)
        else:
            trade['Max_Pts'] = round(max(0.0, entry - trade['Trade_Low']), 2)

        # ── Live PnL — computed correctly for BUY and SELL ──────────
        if trade['Action'] == 'BUY':
            live_pnl = round(ltp - entry, 2)
        else:   # SELL: profit when price falls
            live_pnl = round(entry - ltp, 2)

        trade['Live_PnL']      = live_pnl
        trade['PnL_Pts']       = live_pnl
        trade['Current_Price'] = round(ltp, 2)
        closed = False

        # ── Exit checks — cascade through targets T1 → T2 → T3 → T4 → T5 ──
        target_hit = trade.get('Target_Hit', 0)   # how many targets already hit
        if _forced:
            closed       = True
            exit_reason  = _forced[1]
            if exit_reason == "SL Hit (broker)":
                _trailed = (trade['SL'] >= entry) if trade['Action'] == 'BUY' else (0 < trade['SL'] <= entry)
                exit_reason = ('Trailing SL Hit' if _trailed else 'SL Hit') + ' (broker)'
            exit_pnl     = live_pnl
        else:
            closed, exit_reason, exit_pnl = fwd_exit_check(trade, ltp, opt_type, strike)

        if lot_mode(trade):
            set_lot_fields(trade, ltp, closed)
            if not closed:
                trade['Live_PnL'] = trade['PnL_Pts'] = trade['Lot_PnL']
        if not closed and not self.paper_only:
            live_order_manager.on_tick(trade, ltp, bid=bid, ask=ask)    # moves the broker SL order when the SL trails
        if not closed:
            self._save_snapshot(force=trade.get('Target_Hit', 0) != target_hit)

        if closed:
            # Ensure final tick high/low are captured
            if ltp > trade.get('Trade_High', entry):
                trade['Trade_High'] = round(ltp, 2)
            if trade.get('Trade_Low', entry) == 0 or ltp < trade.get('Trade_Low', entry):
                trade['Trade_Low'] = round(ltp, 2)
            if trade['Action'] == 'BUY':
                trade['Max_Pts'] = round(max(0.0, trade['Trade_High'] - entry), 2)
            else:
                trade['Max_Pts'] = round(max(0.0, entry - trade['Trade_Low']), 2)

            trade['Exit_Price']  = round(ltp, 2)
            trade['Exit_Time']   = time_str
            trade['Exit_Reason'] = exit_reason
            trade['PnL_Pts']     = exit_pnl

            # ── Broker exit order ─────────────────────────────────────────
            if not self.paper_only:
                try:
                    live_order_manager.exit_order(trade, exit_reason, ltp, bid=bid, ask=ask)
                except Exception as oe:
                    print(f"[ORDER] exit_order error: {oe}")
            trade['Live_PnL']    = exit_pnl
            trade['Status']      = 'CLOSED'
            for k in list(self.active_trades.keys()):
                if self.active_trades[k] is trade or self.active_trades[k].get('Trade_ID') == trade.get('Trade_ID'):
                    self.active_trades.pop(k, None)

            # If first-time entry SL hit, allow re-entry with new HH/LL SL!
            date_str_close = datetime.now().strftime('%Y-%m-%d')
            exp_val = trade.get('Expiry', '')
            exp_lbl  = f" | Exp:{exp_val}" if exp_val else ""
            close_key = (trade.get('Symbol', ''), opt_type, strike, exp_val, trade['Action'], date_str_close) if exp_val else (trade.get('Symbol', ''), opt_type, strike, trade['Action'], date_str_close)
            
            is_sl_exit = ("SL Hit" in exit_reason)
            if is_sl_exit:
                self._sl_hit_count[close_key] = self._sl_hit_count.get(close_key, 0) + 1
                if self._sl_hit_count[close_key] < 2:
                    # First time SL hit: DO NOT block re-entry — allow taking entry again with new HH/LL SL
                    print(f"🔄 [FWD TEST] First SL Hit for {trade['Action']} {opt_type} {strike}{exp_lbl} — Re-entry ALLOWED when price confirms entry again with new HH/LL SL")
                else:
                    # Re-entry also hit SL: now block for remainder of session
                    if exp_val:
                        self._closed_keys_today.add(close_key)
                    self._closed_keys_today.add((opt_type, strike, trade['Action'], date_str_close))
            else:
                if exp_val:
                    self._closed_keys_today.add(close_key)
                self._closed_keys_today.add((opt_type, strike, trade['Action'], date_str_close))
            self._closed_today.append(dict(trade))
            self._update_trade_in_file(trade)
            self._save_snapshot()
            icon = '✅' if exit_pnl >= 0 else '🛑'
            hl_label = f"High:{trade['Trade_High']:.2f}" if trade['Action'] == 'BUY' else f"Low:{trade['Trade_Low']:.2f}"
            print(f"{icon} [FWD TEST] CLOSED {trade['Action']} {opt_type} {strike}{exp_lbl} "
                  f"| {exit_reason} | PnL:{exit_pnl:+.2f} pts | {hl_label} (Max:{trade['Max_Pts']:+.2f} pts)")
            return trade
        return None

    def _closed_from_file(self):
        """The trade file is the record: a closed trade kept in the saved state but no longer in the
        file (a row that was redone, AJ 22 Dec) is not shown, and the file's values win."""
        try:
            with open(self.filepath, 'r', newline='') as f:
                rows = {r.get('Trade_ID'): r for r in csv.DictReader(f)}
        except Exception:
            return
        kept = []
        for c in self._closed_today:
            r = rows.get(c.get('Trade_ID'))
            if r is None or str(r.get('Status', '')).strip() != 'CLOSED':
                print(f"♻️  [FWD TEST] {c.get('Type')} {c.get('Strike')} @ {c.get('Entry_Price')}: "
                      f"not in the trade file any more, not shown")
                continue
            c = dict(c)
            for k in ('Entry_Time', 'Entry_Price', 'SL', 'Exit_Price', 'Exit_Time', 'Exit_Reason', 'PnL_Pts',
                      'Trade_High', 'Trade_Low', 'Max_Pts', 'Status'):
                if r.get(k) not in (None, ''):
                    c[k] = r[k]
            kept.append(c)
        if len(kept) != len(self._closed_today) or kept != self._closed_today:
            self._closed_today = kept
            self._seed_closed_cache = None
            try:
                self._save_snapshot()
            except Exception:
                pass

    def _today_closed(self):
        """Today's closed trades: the trade log plus this session's closes (by Trade_ID)."""
        today = datetime.now().strftime('%Y-%m-%d')
        out = {}
        try:
            with open(self.filepath, 'r', newline='') as f:
                for r in csv.DictReader(f):
                    if r.get('Date') == today and r.get('Status', '').strip() == 'CLOSED':
                        r = dict(r)
                        r['Expiry'] = trade_expiry(r.get('Trade_ID'))
                        out[r.get('Trade_ID')] = r
        except Exception:
            pass
        for c in self._closed_today:
            if c.get('Date', today) == today and c.get('Trade_ID') not in out:
                out[c.get('Trade_ID')] = c
        return list(out.values())

    def _read_rows(self):
        try:
            with open(self.filepath, 'r', newline='') as f:
                return list(csv.reader(f))
        except Exception:
            return []

    def find_s3_sl_trade(self, symbol, opt_type, strike, expiry, entry, s3, day=None):
        """Today's above-entry BUY of this contract that an earlier build gave SL S3 (not the LL):
        the open trade, or the closed "SL Hit" row. None when there is none."""
        day = day or datetime.now().strftime('%Y-%m-%d')
        strike = int(strike)
        for t in self.get_active_trades():
            if (t.get('Action') == 'BUY' and t.get('Type') == opt_type and int(_safe_float(t.get('Strike', 0))) == strike
                    and (t.get('Expiry', '') or '') == (expiry or '')
                    and abs(_safe_float(t.get('Entry_Price', 0)) - entry) < 0.06
                    and abs(_safe_float(t.get('Initial_SL') or t.get('SL', 0)) - s3) < 0.06):
                return t
        rows = self._read_rows()
        if len(rows) < 2:
            return None
        head = rows[0]
        for r in rows[1:]:
            d = dict(zip(head, r))
            if (d.get('Date') == day and d.get('Action') == 'BUY' and d.get('Type') == opt_type
                    and int(_safe_float(d.get('Strike', 0))) == strike and d.get('Status') == 'CLOSED'
                    and 'SL Hit' in str(d.get('Exit_Reason', ''))
                    and (not expiry or f"_{expiry}_" in str(d.get('Trade_ID', '')))
                    and (not symbol or d.get('Symbol') == symbol)
                    and abs(_safe_float(d.get('Entry_Price', 0)) - entry) < 0.06
                    and abs(_safe_float(d.get('SL', 0)) - s3) < 0.06):
                return d
        return None

    def set_initial_sl(self, trade, sl):
        """Give an open trade a new entry SL (the LL), keeping a trailed SL that is already higher."""
        old = _safe_float(trade.get('Initial_SL') or trade.get('SL', 0))
        sl = tick_px(sl, tick=contract_tick(trade.get('Token', ''), trade.get('Symbol', ''), trade.get('Exchange', '')))
        trade['Initial_SL'] = sl
        if _safe_float(trade.get('SL', 0)) <= old + 0.001:      # not trailed past the old SL
            trade['SL'] = sl
        self._update_trade_in_file(trade)
        self._save_snapshot()
        print(f"♻️  [FWD TEST] {trade.get('Type')} {trade.get('Strike')} open trade: first SL {old} -> whole LL {sl:.2f}")

    def drop_trade_rows(self, ids, opt_type, strike, day=None) -> bool:
        """Remove these closed rows (a copy goes to *_redone.csv first) so the trade can be put back."""
        day = day or datetime.now().strftime('%Y-%m-%d')
        strike = int(strike)
        rows = self._read_rows()
        if len(rows) < 2:
            return False
        keep = [rows[0]] + [r for r in rows[1:] if not (r and r[0] in ids)]
        gone = [r for r in rows[1:] if r and r[0] in ids]
        if not gone:
            return False
        try:
            keep_file = os.path.splitext(self.filepath)[0] + "_redone.csv"
            new = not os.path.exists(keep_file)
            with open(keep_file, 'a', newline='') as f:
                w = csv.writer(f)
                if new:
                    w.writerow(rows[0])
                w.writerows(gone)
            tmp = self.filepath + ".tmp"
            with open(tmp, 'w', newline='') as f:
                csv.writer(f).writerows(keep)
            os.replace(tmp, self.filepath)
        except Exception as e:
            print(f"[FWD TEST] Could not redo {opt_type} {strike}: {e}")
            return False
        self._closed_today = [c for c in self._closed_today if c.get('Trade_ID') not in ids]
        for k in [k for k in self._closed_keys_today if opt_type in k and strike in k and 'BUY' in k and day in k]:
            self._closed_keys_today.discard(k)
        for k in [k for k in self._sl_hit_count if opt_type in k and strike in k and 'BUY' in k and day in k]:
            self._sl_hit_count.pop(k, None)
        print(f"♻️  [FWD TEST] {opt_type} {strike}: old row replaced (a copy is kept in *_redone.csv)")
        self._save_snapshot()
        return True

    def has_trade_today(self, symbol, opt_type, strike, expiry, action="BUY", day=None) -> bool:
        """True when this contract already has a trade on that side today (open or closed)."""
        day = day or datetime.now().strftime('%Y-%m-%d')
        strike = int(strike)
        for t in list(self.active_trades.values()):
            if (t.get('Action') == action and t.get('Type') == opt_type and int(_safe_float(t.get('Strike', 0))) == strike
                    and (t.get('Expiry', '') or '') == (expiry or '') and t.get('Date', day) == day):
                return True
        if (symbol, opt_type, strike, expiry, action, day) in self._closed_keys_today:
            return True
        try:
            with open(self.filepath, 'r', newline='') as f:
                for r in csv.DictReader(f):
                    if (r.get('Date') == day and r.get('Action') == action and r.get('Type') == opt_type
                            and int(_safe_float(r.get('Strike', 0))) == strike
                            and (not expiry or f"_{expiry}_" in str(r.get('Trade_ID', '')))
                            and (not symbol or r.get('Symbol') == symbol)):
                        return True
        except Exception:
            pass
        return False

    def close_replayed(self, trade: dict):
        """Book a trade that replay_trade_bars closed (SL / T5 / square-off already in the candles):
        it leaves the open trades and goes to today's closed trades, the CSV and the snapshot."""
        for k in list(self.active_trades.keys()):
            if self.active_trades[k] is trade or self.active_trades[k].get('Trade_ID') == trade.get('Trade_ID'):
                self.active_trades.pop(k, None)
        day = trade.get('Date') or datetime.now().strftime('%Y-%m-%d')
        sym, ot, stk, exp = trade.get('Symbol', ''), trade.get('Type', ''), trade.get('Strike'), trade.get('Expiry', '')
        close_key = (sym, ot, stk, exp, trade['Action'], day) if exp else (sym, ot, stk, trade['Action'], day)
        # same rule as a live exit: after the first SL one re-entry is allowed, otherwise the side is done
        if "SL Hit" in str(trade.get('Exit_Reason', '')):
            self._sl_hit_count[close_key] = self._sl_hit_count.get(close_key, 0) + 1
            block = self._sl_hit_count[close_key] >= 2
        else:
            block = True
        if block:
            if exp:
                self._closed_keys_today.add(close_key)
            self._closed_keys_today.add((ot, stk, trade['Action'], day))
        self._closed_today.append(dict(trade))
        self._update_trade_in_file(trade)
        self._save_snapshot()

    def seed_state(self, st, symbol=""):
        """A new strike state picks up today's trade on that strike after a restart (same strike,
        side, expiry): an open trade carries on; otherwise the last closed one is shown with its
        entry, SL and exit, and the strike waits for a fresh sweep, as before the restart."""
        side = "BUY" if st.mode == "BUY" else "SELL"
        same = lambda t: (t.get('Action') == side and t.get('Type') == st.opt_type
                          and int(_safe_float(t.get('Strike', 0))) == int(st.strike)
                          and (t.get('Expiry', '') or '') == (st.expiry or '')
                          and (not symbol or not t.get('Symbol') or t.get('Symbol') == symbol))
        if not self._restored_ids:
            if self._seed_closed_cache is None:
                self._seed_closed_cache = self._today_closed()
            done = sorted((c for c in self._seed_closed_cache if same(c)),
                          key=lambda c: (str(c.get('Exit_Time', '')), str(c.get('Entry_Time', ''))))
            if done:
                hits = sum(1 for c in done if 'SL Hit' in str(c.get('Exit_Reason', '')))
                st.seed_from_closed(done[-1], sl_hits=hits, entries=len(done))
            return
        side = "BUY" if st.mode == "BUY" else "SELL"
        for t in self.get_active_trades():
            if (t.get('Trade_ID') in self._restored_ids and t.get('Action') == side
                    and t.get('Type') == st.opt_type and int(_safe_float(t.get('Strike', 0))) == int(st.strike)
                    and (t.get('Expiry', '') or '') == (st.expiry or '')
                    and (not symbol or not t.get('Symbol') or t.get('Symbol') == symbol)):
                hits = sum(1 for c in self._closed_today
                           if c.get('Type') == st.opt_type and int(_safe_float(c.get('Strike', 0))) == int(st.strike)
                           and c.get('Action') == side and (c.get('Expiry', '') or '') == (st.expiry or '')
                           and 'SL Hit' in str(c.get('Exit_Reason', '')))
                st.seed_from_trade(t, sl_hits=hits)
                return
        ids, self._restored_ids = self._restored_ids, set()
        try:
            self.seed_state(st, symbol)            # no open trade on this strike: show its last close
        finally:
            self._restored_ids = ids

    def get_active_trades(self):
        """Return list of all currently active trades with live PnL (de-duplicated)."""
        seen, out = set(), []
        for t in self.active_trades.values():
            if id(t) not in seen:
                seen.add(id(t))
                out.append(t)
        return out

    def eod_square_off(self, reason: str = "EOD 3PM Square-off @ CMP") -> list:
        """
        Close every open trade at its current market price (CMP) — used at 3:00 PM
        for intraday trades whose SL/Target was not hit. Routes exit orders to
        LiveOrderManager unless paper_only. Returns list of closed trade dicts.
        """
        closed = []
        now_t = datetime.now().time()
        for t in self.get_active_trades():
            sq = trade_square_off_time(t)
            if now_t < sq:
                continue      # e.g. a Crude (MCX) trade at NIFTY's 3 PM: it squares off at 23:25
            if not self.paper_only and self._has_live_order(t) and market_closed_for(t):
                # LIVE, its market already closed: an exit order cannot fill now, so the screen must
                # not call the position closed. It stays open, marked for the trader to check.
                if self.flag_attention(t):
                    self._save_snapshot()
                continue
            cmp_px = _safe_float(t.get('Current_Price', 0)) or _safe_float(t.get('Entry_Price', 0))
            opt_type, strike, exp = t.get('Type'), t.get('Strike'), t.get('Expiry', '')
            sym = t.get('Symbol', '')
            why = reason.replace('3PM', hhmm(sq)).replace('3 PM', hhmm(sq))
            res = self.manual_close(opt_type, strike, cmp_px, reason=why, expiry=exp, symbol=sym)
            if res:
                closed.append(res)
        if closed:
            net = sum(_safe_float(c.get('PnL_Pts', 0)) for c in closed)
            print(f"⏰ [EOD 3PM] Squared off {len(closed)} open trade(s) @ CMP | Net: {net:+.2f} pts")
        return closed

    @staticmethod
    def flag_attention(t) -> bool:
        """Mark an open LIVE trade whose market closed before it was squared off (once)."""
        if t.get('Needs_Attention'):
            return False
        t['Needs_Attention'] = (f"Market closed at {hhmm(session_close_time(trade_exchange(t)))} with the broker "
                                f"position still open: check it at the broker")
        print(f"⚠️  [LIVE] {t.get('Symbol')} {t.get('Action')} {t.get('Type')} {t.get('Strike')}: "
              f"{t['Needs_Attention']}")
        return True

    def square_off_unrecorded(self, symbol, st, ltp, exchange="NFO", token="", timeframe="15M Intraday"):
        """TEST only (AJ, 1 Jan: "test trade also needs to be squared off"): a trade the screen showed
        (the strike's confirmed entry, SL and targets) that was never recorded is booked and squared
        off at its last price, so it is listed under Closed with its points. Returns the closed trade."""
        if not self.paper_only or st is None or ltp <= 0 or _safe_float(getattr(st, 'entry_price', 0)) <= 0:
            return None
        side = "BUY" if getattr(st, "mode", "BUY") == "BUY" else "SELL"
        tg = [round(_safe_float(x), 2) for x in list(getattr(st, 'targets', []) or [])[:5]] + [0.0] * 5
        sl = _safe_float(getattr(st, 'entry_sl', 0)) or _safe_float(getattr(st, 'sl', 0))
        t = self.log_entry(symbol, st.opt_type, st.strike, side, st.entry_price, sl, *tg[:5], timeframe=timeframe,
                           token=token, exchange=exchange, expiry=getattr(st, 'expiry', '') or '',
                           place_order=False, book_only=True)
        if not t:
            return None
        rank = {"Target 1 Hit": 1, "Target 2 Hit": 2, "Target 3 Hit": 3, "Target 4 Hit": 4, "Target 5 Hit": 5}
        t.update({'Entry_Time': str(getattr(st, 'entry_time', '') or t['Entry_Time']),
                  'Order_ID': 'NO ORDER (not recorded at entry)',
                  'Entry_Reason': 'Shown on screen, not recorded at entry',
                  'Target_Hit': rank.get(st.trade_status, 0), 'Current_Price': round(ltp, 2)})
        hh, ll = _safe_float(getattr(st, 'post_entry_hh', 0)), _safe_float(getattr(st, 'post_entry_ll', 0))
        if hh > 0:
            t['Trade_High'] = round(max(t['Trade_High'], hh), 2)
        if ll > 0:
            t['Trade_Low'] = round(min(t['Trade_Low'], ll), 2)
        sq = trade_square_off_time(t)
        return self.manual_close(st.opt_type, st.strike, ltp, reason=f"EOD {hhmm(sq)} Square-off @ last LTP (not recorded at entry)",
                                 expiry=t.get('Expiry', ''), symbol=symbol)

    def has_open_on(self, symbol, opt_type, strike, expiry, side) -> bool:
        try:
            stk = int(_safe_float(strike))
        except Exception:
            return False
        return any(t.get('Action') == side and t.get('Type') == opt_type and int(_safe_float(t.get('Strike', 0))) == stk
                   and (not expiry or not t.get('Expiry') or t.get('Expiry') == expiry)
                   and (not symbol or not t.get('Symbol') or t.get('Symbol') == symbol)
                   for t in self.get_active_trades())

    def closed_for_state(self, symbol, opt_type, strike, expiry, side):
        """Today's last closed trade on this strike and side when no trade is open on it (None
        otherwise): the strike's screen row follows the tracker after a square-off."""
        try:
            stk = int(_safe_float(strike))
        except Exception:
            return None
        same = lambda t: (t.get('Action') == side and t.get('Type') == opt_type
                          and int(_safe_float(t.get('Strike', 0))) == stk
                          and (not expiry or not t.get('Expiry') or t.get('Expiry') == expiry)
                          and (not symbol or not t.get('Symbol') or t.get('Symbol') == symbol))
        if any(same(t) for t in self.get_active_trades()):
            return None
        today = datetime.now().strftime('%Y-%m-%d')
        done = [c for c in self._closed_today if same(c) and str(c.get('Date') or today) == today]
        return max(done, key=lambda c: str(c.get('Exit_Time', ''))) if done else None

    def get_closed_trades_from_file(self):
        """Read all CLOSED trades from CSV (full audit log — NOT used for dashboard)."""
        closed = []
        try:
            if not os.path.exists(self.filepath):
                return closed
            with open(self.filepath, 'r', newline='') as f:
                reader = csv.DictReader(f)
                for row in reader:
                    if row.get('Status', '').strip() == 'CLOSED':
                        closed.append(row)
        except Exception as e:
            print(f"Read closed trades error: {e}")
        return closed

    def backfill_abandoned(self, fetch_bars, now=None):
        """Rows marked ABANDONED (the app was restarted while they were open) are finished
        from that day's 1-minute candles, so their SL / target / 3 PM exit reaches the sheet.
        Today's rows wait until after 15:00. fetch_bars(symbol, expiry, strike, opt_type, day).
        Returns the trades that were closed."""
        now = now or datetime.now()
        today = now.strftime('%Y-%m-%d')
        try:
            with open(self.filepath, 'r', newline='') as f:
                rows = [r for r in csv.DictReader(f) if r.get('Status', '').strip() == 'ABANDONED']
        except Exception:
            return []
        done = []
        for r in rows:
            day = r.get('Date', '')
            if day > today or (day == today and now.time() < _t_add(eod_square_off_time(), 1)):
                continue
            exp = trade_expiry(r.get('Trade_ID'))
            if not exp:
                continue
            t = dict(r)
            for k in ('Entry_Price', 'SL', 'Target_1', 'Target_2', 'Target_3', 'Target_4', 'Target_5'):
                t[k] = _safe_float(r.get(k, 0))
            t['Strike'] = int(_safe_float(r.get('Strike', 0)))
            t.update({'Trade_High': t['Entry_Price'], 'Trade_Low': t['Entry_Price'], 'Target_Hit': 0, 'Initial_SL': t['SL']})
            try:
                bars = fetch_bars(t.get('Symbol', ''), exp, t['Strike'], t.get('Type', ''), day)
            except Exception as e:
                print(f"[FWD TEST] 1-min data for {t.get('Type')} {t['Strike']} {exp} unavailable: {e}")
                continue
            res = replay_trade_bars(t, bars or [])
            if not res:
                continue
            res['Exit_Reason'] += RESTART_FILL_NOTE
            self._update_trade_in_file(res)
            done.append(res)
            print(f"♻️  [FWD TEST] {res['Action']} {res['Type']} {res['Strike']} {exp} ({day} {res['Entry_Time']}) "
                  f"finished from 1-min data: {res['Exit_Reason']} @ {res['Exit_Price']} | PnL:{res['PnL_Pts']:+.2f}")
        return done

    def start_new_day(self, today: str):
        """The app kept running past midnight: drop yesterday's closed trades and guards so the
        dashboard and the strikes start the new session clean (open trades are left alone)."""
        self._closed_today = [c for c in self._closed_today if c.get('Date', today) == today]
        self._seed_closed_cache = None
        self._closed_keys_today = {k for k in self._closed_keys_today if k and k[-1] == today}
        self._sl_hit_count = {k: n for k, n in self._sl_hit_count.items() if k and k[-1] == today}
        self._save_snapshot()

    def get_closed_today(self):
        """Return trades closed in the current session only (no CSV bleed-through)."""
        return list(self._closed_today)

    def manual_close(self, opt_type: str, strike: int, ltp: float,
                     reason: str = "Manual Close", expiry: str = "", symbol: str = "") -> dict:
        """
        Forcibly close an active tracked trade at the given LTP with a custom reason.
        Useful for:
          - End-of-day square-off ("Market EOD")
          - Manual exit detected from Angel One position API ("Market Closed")
          - Trader-initiated close from GUI ("Manual Close")
        Returns the closed trade dict, or None if no active trade found.
        """
        trade_key = None
        if symbol and expiry and (symbol, opt_type, strike, expiry) in self.active_trades:
            trade_key = (symbol, opt_type, strike, expiry)
        elif symbol and (symbol, opt_type, strike) in self.active_trades:
            trade_key = (symbol, opt_type, strike)
        elif expiry and (opt_type, strike, expiry) in self.active_trades:
            trade_key = (opt_type, strike, expiry)
        elif (opt_type, strike) in self.active_trades:
            trade_key = (opt_type, strike)

        if not trade_key:
            return None

        trade = self.active_trades[trade_key]
        time_str = datetime.now().strftime('%H:%M:%S')
        entry    = trade['Entry_Price']

        # Update running high/low
        if ltp > trade.get('Trade_High', entry):
            trade['Trade_High'] = round(ltp, 2)
        if trade.get('Trade_Low', entry) == 0 or ltp < trade.get('Trade_Low', entry):
            trade['Trade_Low'] = round(ltp, 2)

        if trade['Action'] == 'BUY':
            exit_pnl = round(ltp - entry, 2)
            trade['Max_Pts'] = round(max(0.0, trade['Trade_High'] - entry), 2)
        else:
            exit_pnl = round(entry - ltp, 2)
            trade['Max_Pts'] = round(max(0.0, entry - trade['Trade_Low']), 2)
        if lot_mode(trade):                 # 5-lot trade: the open lots close here, points per lot
            set_lot_fields(trade, ltp, closed=True)
            exit_pnl = trade['Lot_PnL']

        trade['Exit_Price']  = round(ltp, 2)
        trade['Exit_Time']   = time_str
        trade['Exit_Reason'] = reason
        trade['PnL_Pts']     = exit_pnl
        trade['Live_PnL']    = exit_pnl
        trade['Status']      = 'CLOSED'

        # Broker exit (no-op if the broker position is already closed or was never opened)
        if not self.paper_only:
            try:
                live_order_manager.exit_order(trade, reason, ltp)
            except Exception as oe:
                print(f"[ORDER] exit_order error: {oe}")

        for k in list(self.active_trades.keys()):
            if self.active_trades[k] is trade or self.active_trades[k].get('Trade_ID') == trade.get('Trade_ID'):
                self.active_trades.pop(k, None)

        date_str_mc = datetime.now().strftime('%Y-%m-%d')
        exp_val = trade.get('Expiry', '')
        if exp_val:
            self._closed_keys_today.add((trade.get('Symbol', ''), opt_type, strike, exp_val, trade['Action'], date_str_mc))
        self._closed_keys_today.add((trade.get('Symbol', ''), opt_type, strike, trade['Action'], date_str_mc))
        self._closed_today.append(dict(trade))
        self._update_trade_in_file(trade)
        self._save_snapshot()

        icon = '✅' if exit_pnl >= 0 else '🛑'
        exp_lbl = f" | Exp:{exp_val}" if exp_val else ""
        print(f"{icon} [FWD TEST] MANUAL CLOSE {trade['Action']} {opt_type} {strike}{exp_lbl} "
              f"@ {ltp:.2f} | {reason} | PnL:{exit_pnl:+.2f} pts")
        return trade

    def _append_row(self, trade):
        try:
            with open(self.filepath, 'a', newline='') as f:
                writer = csv.writer(f)
                writer.writerow([
                    trade['Trade_ID'], trade['Date'], trade['Entry_Time'],
                    trade.get('Timeframe', '15M Intraday'),
                    trade['Symbol'], trade['Type'], trade['Strike'],
                    trade['Action'], trade['Entry_Price'],
                    trade['SL'], trade['Target_1'], trade['Target_2'],
                    trade.get('Target_3', 0), trade.get('Target_4', 0), trade.get('Target_5', 0),
                    trade.get('Trade_High', trade['Entry_Price']),
                    trade.get('Trade_Low', trade['Entry_Price']),
                    trade.get('Max_Pts', 0.0),
                    trade.get('Exit_Price', ''), trade.get('Exit_Time', ''),
                    trade.get('Exit_Reason', 'ACTIVE'),
                    trade.get('PnL_Pts', 0.0), trade.get('Status', 'ACTIVE')
                ])
        except Exception as e:
            print(f"Forward test append error: {e}")

    def _update_trade_in_file(self, updated_trade):
        try:
            rows = []
            if os.path.exists(self.filepath):
                with open(self.filepath, 'r', newline='') as f:
                    reader = csv.reader(f)
                    rows = list(reader)

            for i, row in enumerate(rows):
                if row and row[0] == updated_trade['Trade_ID']:
                    tf = updated_trade.get('Timeframe', '15M Intraday')
                    rows[i] = [
                        updated_trade['Trade_ID'], updated_trade['Date'],
                        updated_trade['Entry_Time'], tf,
                        updated_trade['Symbol'],
                        updated_trade['Type'], updated_trade['Strike'],
                        updated_trade['Action'], updated_trade['Entry_Price'],
                        updated_trade.get('Initial_SL') or updated_trade['SL'], updated_trade['Target_1'],
                        updated_trade['Target_2'],
                        updated_trade.get('Target_3', 0),
                        updated_trade.get('Target_4', 0),
                        updated_trade.get('Target_5', 0),
                        updated_trade.get('Trade_High', updated_trade['Entry_Price']),
                        updated_trade.get('Trade_Low', updated_trade['Entry_Price']),
                        updated_trade.get('Max_Pts', 0.0),
                        updated_trade.get('Exit_Price', ''),
                        updated_trade.get('Exit_Time', ''),
                        updated_trade.get('Exit_Reason', 'ACTIVE'),
                        updated_trade.get('PnL_Pts', 0.0),
                        updated_trade.get('Status', 'CLOSED')
                    ]
                    break

            with open(self.filepath, 'w', newline='') as f:
                writer = csv.writer(f)
                writer.writerows(rows)
        except Exception as e:
            print(f"Forward test update error: {e}")



def underlying_instrument(symbol: str):
    """The underlying whose pivots pick the strikes, as
    (app token, Angel exchange, Dhan security id, Dhan segment, Dhan instrument):
    the index for index options, the stock for stock options, the near-month future for MCX."""
    sym = (symbol or "").strip().upper()
    exch = get_symbol_exchange(sym)
    df = Session.scrip_df
    if exch == "MCX":
        if df is None:
            raise RuntimeError("instrument list not loaded")
        fut = df[(df["name"] == sym) & (df["exch_seg"] == "MCX") & (df["instrumenttype"] == "FUTCOM")].copy()
        if fut.empty:
            raise RuntimeError(f"no {sym} future in the instrument list")
        fut["_e"] = pd.to_datetime(fut["expiry"], format="%d%b%Y", errors="coerce")
        fut = fut[fut["_e"] >= pd.Timestamp(datetime.now().date())].sort_values("_e")
        tok = str(fut.iloc[0]["token"])
        return tok, "MCX", tok, "MCX_COMM", "FUTCOM"
    tok, et = get_symbol_spot_token(sym, exch)
    if not tok:
        raise RuntimeError(f"no spot token for {sym}")
    angel_exch = "BSE" if et == 3 else "NSE"
    if sym in DHAN_INDEX_IDS:
        return tok, angel_exch, DHAN_INDEX_IDS[sym], "IDX_I", "INDEX"
    return tok, angel_exch, tok, ("BSE_EQ" if et == 3 else "NSE_EQ"), "EQUITY"


_ANGEL_INTERVAL = {"15": "FIFTEEN_MINUTE", "60": "ONE_HOUR", "D": "ONE_DAY"}


def underlying_bars(symbol: str, interval: str, days: int = 10, now: datetime = None):
    """Candles [(datetime, open, high, low, close), ...] of a symbol's underlying from Dhan first,
    Angel One as the backup (Dhan only when the level source is Dhan). interval: "15", "60" or
    "D". Returns (bars, "Dhan" | "Angel"). Raises with both reasons."""
    now = now or datetime.now()
    tok, aex, did, dseg, dinst = underlying_instrument(symbol)
    errs = []
    for name in _source_order():
        if _source_down(name):
            errs.append(f"{name}: skipped ({_SRC_WHY.get(name) or 'failed recently'})")
            continue
        try:
            if name == "Dhan":
                ad = _dhan_data_login()
                if interval == "D":
                    rows = ad.daily_candles(did, dseg, dinst, days=days, now=now)
                    bars = [(datetime.strptime(r[0], "%Y-%m-%d"),) + tuple(r[1:5]) for r in rows]
                else:
                    bars = dhan_intraday_candles(ad, did, dseg, dinst, interval,
                                                 (now - timedelta(days=days)).replace(hour=9, minute=0, second=0, microsecond=0),
                                                 datetime.combine(now.date(), _t_add(session_close_time(get_symbol_exchange(symbol)), 5)))
            else:
                params = {"exchange": aex, "symboltoken": str(tok), "interval": _ANGEL_INTERVAL[interval],
                          "fromdate": (now - timedelta(days=days)).strftime("%Y-%m-%d ") + hhmm(market_open_time(aex)),
                          "todate": now.strftime("%Y-%m-%d %H:%M")}
                bars = []
                for r in _angel_candle_rows(params):
                    try:
                        bars.append((datetime.strptime(r[0][:19], "%Y-%m-%dT%H:%M:%S"),) + tuple(r[1:5]))
                    except ValueError:
                        continue
            bars = sorted(b for b in bars if b[2] > 0 and b[3] > 0 and b[4] > 0)
            if bars:
                return bars, name
            errs.append(f"{name}: no candles")
        except Exception as e:
            _note_source_error(name, e)
            errs.append(f"{name}: {str(e)[:200]}")
    raise RuntimeError("; ".join(errs))


def get_tv_multi_timeframe_pivots(symbol: str = "NIFTY", force_refresh: bool = False) -> dict:
    """
    Calculates Fibonacci Pivot levels matching TradingView's built-in
    'Pivots Fibonacci Auto' indicator exactly:

    In TradingView 'Pivots Auto' resolution mapping:
      • 5-Min chart  → Auto uses DAILY pivot (previous completed trading day OHLC)
      • 1-Hour chart → Auto uses WEEKLY pivot (previous completed trading week OHLC)
      • Daily (1D)   → Auto uses MONTHLY pivot (previous completed calendar month OHLC)
      • Weekly (1W)  → Auto uses YEARLY pivot (previous completed calendar year OHLC)

    Fibonacci Pivot Formula:
      P  = (High + Low + Close) / 3
      R1 = P + 0.382 * (High - Low)    S1 = P - 0.382 * (High - Low)
      R2 = P + 0.618 * (High - Low)    S2 = P - 0.618 * (High - Low)
      R3 = P + 1.000 * (High - Low)    S3 = P - 1.000 * (High - Low)
    """
    cache_file = os.path.join(DATA_DIR, "tv_pivot_cache.json")
    _now = datetime.now()
    today_str = _now.strftime("%Y-%m-%d")
    # Levels for a trading day are built ONLY from sessions that closed before it.
    # Before 15:30 on a weekday today's (live) bars are excluded, so the levels are
    # identical whenever the app is started that day and never move during the session.
    # After 15:30 (or on weekends) today's completed session is included → next-day levels.
    _st = session_times(get_symbol_exchange(symbol))
    _after_close = _now.weekday() >= 5 or _now.time() >= _st["close"]
    _basis = "post_close" if _after_close else "pre_close"
    _in_session = (not _after_close) and _now.time() >= _st["open"]

    # Fast path: cached levels are reused only if they were built today on the same basis
    cached_pivots = None
    if os.path.exists(cache_file):
        try:
            with open(cache_file, "r") as cf:
                all_cache = json.load(cf)
                s_c = all_cache.get(symbol, {})
                if s_c and "15-Min" in s_c and "1-Hour" in s_c:
                    cached_pivots = {k: s_c[k] for k in ["Weekly", "Daily", "1-Hour", "15-Min"] if k in s_c}
                    fresh = (s_c.get("date") == today_str and s_c.get("basis") == _basis)
                    # During market hours locked levels are never recalculated, even on force_refresh
                    if fresh and (_in_session or not force_refresh):
                        return cached_pivots
        except Exception:
            pass

    def _calc_fib(h, l, c):
        p = (h + l + c) / 3.0
        rng = h - l
        if rng <= 0: rng = max(c * 0.001, 0.01)
        s1 = max(p - 0.382 * rng, 0.05)
        s2 = max(p - 0.618 * rng, 0.05)
        s3 = max(p - 1.000 * rng, 0.05)
        return {
            "H": round(h, 2), "L": round(l, 2), "C": round(c, 2),
            "P":  round(p, 2),
            "R1": round(p + 0.382 * rng, 2),
            "S1": round(s1, 2),
            "R2": round(p + 0.618 * rng, 2),
            "S2": round(s2, 2),
            "R3": round(p + 1.000 * rng, 2),
            "S3": round(s3, 2),
        }

    piv_15m = {}
    piv_1h  = {}
    piv_daily = {}
    piv_weekly = {}
    src_used = []

    # TradingView "Pivots Auto" (Fibonacci): a 15-minute chart uses the DAILY pivot (previous
    # completed session's H/L/C), a 1-hour chart the WEEKLY pivot (previous completed calendar
    # week's H/L/C). So 15M = Daily pivot and 1H = Weekly pivot, from the index's daily candles.
    # (Until 20 Dec the 1H pivot used the last 35 hourly bars, a rolling 5 days, not the
    # calendar week TradingView draws.)
    def _by_session(bars):
        """Completed sessions from intraday bars: [(date, H, L, C)], oldest first."""
        days = {}
        for t, o, h, l, c in bars:
            if h <= 0 or l <= 0 or c <= 0:
                continue
            if not _after_close and t.date() >= _now.date():
                continue
            d = days.setdefault(t.date(), [h, l, c, t])
            d[0], d[1] = max(d[0], h), min(d[1], l)
            if t >= d[3]:
                d[2], d[3] = c, t
        return [(k, v[0], v[1], v[2]) for k, v in sorted(days.items())]

    def _week_done(today_date):
        return today_date.weekday() >= 5 or (today_date.weekday() == 4 and _after_close)

    def _last_week(sessions, today_date):
        """H/L/C of the last completed calendar week from [(date, H, L, C)]."""
        by_wk = {}
        for d, h, l, c in sessions:
            by_wk.setdefault(d.isocalendar()[:2], []).append((d, h, l, c))
        cur_wk = today_date.isocalendar()[:2]
        done = [k for k in sorted(by_wk) if k < cur_wk or (k == cur_wk and _week_done(today_date))]
        if not done:
            return None
        wk = by_wk[done[-1]]
        return max(x[1] for x in wk), min(x[2] for x in wk), wk[-1][3]

    piv_15m = {}
    piv_1h  = {}
    piv_daily = {}
    piv_weekly = {}
    src_used = []
    today_date = _now.date()

    # 1. Daily candles -> Daily pivot (= 15M) and Weekly pivot (= 1H)
    try:
        bars, src = underlying_bars(symbol, "D", days=40)
        sessions = [(t.date(), h, l, c) for t, o, h, l, c in bars
                    if h > 0 and l > 0 and c > 0 and (t.date() < today_date or _after_close)]
        if sessions:
            piv_daily = _calc_fib(*sessions[-1][1:])
            wk = _last_week(sessions, today_date)
            if wk:
                piv_weekly = _calc_fib(*wk)
            src_used.append(f"daily {src} ({sessions[-1][0]})")
    except Exception as e:
        print(f"[PIVOTS] {symbol} daily candles unavailable: {e}")

    # 2. Backup when the daily candles are missing: the same sessions rebuilt from intraday bars
    if not piv_daily:
        try:
            bars, src = underlying_bars(symbol, "15", days=7)
            ses = _by_session(bars)
            if ses:
                piv_daily = _calc_fib(*ses[-1][1:])
                src_used.append(f"15-minute {src} ({ses[-1][0]})")
        except Exception as e:
            print(f"[PIVOTS] {symbol} 15-minute candles unavailable: {e}")
    if not piv_weekly:
        try:
            bars, src = underlying_bars(symbol, "60", days=14)
            wk = _last_week(_by_session(bars), today_date)
            if wk:
                piv_weekly = _calc_fib(*wk)
                src_used.append(f"1-hour {src}")
        except Exception as e:
            print(f"[PIVOTS] {symbol} 1-hour candles unavailable: {e}")
    piv_15m = dict(piv_daily) if piv_daily else {}
    piv_1h = dict(piv_weekly) if piv_weekly else {}

    if src_used:
        print(f"[PIVOTS] {symbol} 15M (daily) / 1H (weekly) pivots from {', '.join(src_used)}")

    # If fetch failed or partial, fallback to cached pivots for this symbol
    if not piv_15m and cached_pivots and "15-Min" in cached_pivots:
        piv_15m = cached_pivots["15-Min"]
    if not piv_1h and cached_pivots and "1-Hour" in cached_pivots:
        piv_1h = cached_pivots["1-Hour"]
    if not piv_daily and cached_pivots and "Daily" in cached_pivots:
        piv_daily = cached_pivots["Daily"]
    if not piv_weekly and cached_pivots and "Weekly" in cached_pivots:
        piv_weekly = cached_pivots["Weekly"]

    if not piv_15m or not piv_1h:
        if cached_pivots:
            return cached_pivots
        return {}

    # Only 15M and 1H drive trades; Weekly/Daily are kept for context display
    results = {
        "Weekly": piv_weekly or piv_1h,
        "Daily":  piv_daily or piv_15m,
        "1-Hour": piv_1h,
        "15-Min": piv_15m,
    }

    # Save to persistent cache
    try:
        all_cache = {}
        if os.path.exists(cache_file):
            with open(cache_file, "r") as cf:
                all_cache = json.load(cf)
        all_cache[symbol] = {
            "date": today_str,
            "basis": _basis,
            "Weekly": results["Weekly"],
            "Daily": results["Daily"],
            "1-Hour": results["1-Hour"],
            "15-Min": results["15-Min"],
        }
        with open(cache_file, "w") as cf:
            json.dump(all_cache, cf, indent=2)
    except Exception:
        pass

    return results


def check_option_entry(ltp: float, pivots: dict, opt_type: str = "CE",
                       ll: float = 0.0, state: str = "WAITING", level: str = "S2",
                       opt_low: float = 0.0) -> dict:
    """
    BUY entry — triggers for CALL (bullish) or PUT (reversal) after support reclaim (S1 or S2).
    SL is strictly the Liquidity Low (LL) of the strike.
    """
    if not pivots or ltp <= 0 or state != "CONFIRMED_BUY":
        return {"entry": False, "zone": "", "detail": "", "T1": 0, "T2": 0, "T3": 0, "T4": 0, "T5": 0, "SL": 0}

    s1, s2, _s3 = pivots["S1"], pivots["S2"], pivots["S3"]
    p,  r1, r2  = pivots["P"],  pivots["R1"], pivots["R2"]
    r3          = pivots.get("R3", round(r2 + (r2 - r1), 2))

    # SL is the whole LL: the lowest of the sweep LL and the day low (MUST be < ltp), never S3
    _lows = [x for x in (ll, opt_low) if 0 < x < ltp]
    if _lows:
        effective_sl = round(min(_lows), 2)
    else:
        effective_sl = round(ltp * 0.90, 2) if ltp > 0 else 0.05

    # BUY target ladder always goes UP through pivot levels:
    # Entry near S2 → T1:S1 → T2:P → T3:R1 → T4:R2 → T5:R3
    # Entry near S1 → T1:P  → T2:R1 → T3:R2 → T4:R3 → T5:R3*ext
    if level == "S1":
        if ltp < s1:
            return {"entry": False, "zone": "", "detail": "", "T1": 0, "T2": 0, "T3": 0, "T4": 0, "T5": 0, "SL": 0}
        zone = "S1 Reclaim"
        # Cascade upward from current LTP position
        levels_up = [l for l in [p, r1, r2, r3] if l > ltp]
        t1 = levels_up[0] if len(levels_up) > 0 else r1
        t2 = levels_up[1] if len(levels_up) > 1 else r2
        t3 = levels_up[2] if len(levels_up) > 2 else r3
        t4 = levels_up[3] if len(levels_up) > 3 else round(r3 * 1.02, 2)
        t5 = round(r3 * 1.05, 2)
    else:
        if ltp < s2:
            return {"entry": False, "zone": "", "detail": "", "T1": 0, "T2": 0, "T3": 0, "T4": 0, "T5": 0, "SL": 0}
        zone = "S2 Reclaim"
        # Full ladder: S1 → P → R1 → R2 → R3
        levels_up = [l for l in [s1, p, r1, r2, r3] if l > ltp]
        t1 = levels_up[0] if len(levels_up) > 0 else s1
        t2 = levels_up[1] if len(levels_up) > 1 else p
        t3 = levels_up[2] if len(levels_up) > 2 else r1
        t4 = levels_up[3] if len(levels_up) > 3 else r2
        t5 = levels_up[4] if len(levels_up) > 4 else r3

    label  = "CE" if opt_type == "CE" else "PE"
    detail = (f"BUY {label} @ {ltp:.2f} [{zone} | LL SL:{effective_sl:.2f}] "
              f"→ T1:{t1} T2:{t2} T3:{t3} T4:{t4} T5:{t5}")
    return {
        "entry": True, "zone": zone, "detail": detail,
        "T1": t1, "T2": t2, "T3": t3, "T4": t4, "T5": t5, "SL": effective_sl
    }


def check_option_sell_entry(ltp: float, pivots: dict, opt_type: str = "PE",
                            hh: float = 0.0, state: str = "WAITING", level: str = "R2",
                            opt_high: float = 0.0) -> dict:
    """
    SELL entry — triggers for PUT (bullish) or CALL (reversal) after resistance rejection (R1 or R2).
    SL is strictly the Liquidity High (HH) of the strike.
    """
    if not pivots or ltp <= 0 or state != "CONFIRMED_SELL":
        return {"entry": False, "zone": "", "detail": "", "T1": 0, "T2": 0, "T3": 0, "T4": 0, "T5": 0, "SL": 0}

    r1, r2, _r3 = pivots["R1"], pivots["R2"], pivots["R3"]
    p,  s1, s2  = pivots["P"],  pivots["S1"], pivots["S2"]
    s3          = pivots.get("S3", max(round(s2 - (s1 - s2), 2), 0.05))

    # SL is strictly the sweep HH (MUST be > ltp); never R3 or a % of the price
    if hh > 0 and hh > ltp:
        effective_sl = round(hh, 2)
    elif opt_high > 0 and opt_high > ltp:
        effective_sl = round(opt_high, 2)
    else:
        return {"entry": False, "zone": "", "detail": "", "T1": 0, "T2": 0, "T3": 0, "T4": 0, "T5": 0, "SL": 0}

    # SELL target ladder always goes DOWN through pivot levels:
    # Entry near R2 → T1:R1 → T2:P → T3:S1 → T4:S2 → T5:S3
    # Entry near R1 → T1:P  → T2:S1 → T3:S2 → T4:S3 → T5:S3*ext
    if level == "R1":
        if ltp > r1:
            return {"entry": False, "zone": "", "detail": "", "T1": 0, "T2": 0, "T3": 0, "T4": 0, "T5": 0, "SL": 0}
        zone = "R1 Rejection"
        # Cascade downward from current LTP position
        levels_dn = [l for l in [p, s1, s2, s3] if l < ltp]
        t1 = levels_dn[0] if len(levels_dn) > 0 else p
        t2 = levels_dn[1] if len(levels_dn) > 1 else s1
        t3 = levels_dn[2] if len(levels_dn) > 2 else s2
        t4 = levels_dn[3] if len(levels_dn) > 3 else s3
        t5 = max(round(s3 * 0.95, 2), 0.05)
    else:
        if ltp > r2:
            return {"entry": False, "zone": "", "detail": "", "T1": 0, "T2": 0, "T3": 0, "T4": 0, "T5": 0, "SL": 0}
        zone = "R2 Rejection"
        # Full ladder: R1 → P → S1 → S2 → S3
        levels_dn = [l for l in [r1, p, s1, s2, s3] if l < ltp]
        t1 = levels_dn[0] if len(levels_dn) > 0 else r1
        t2 = levels_dn[1] if len(levels_dn) > 1 else p
        t3 = levels_dn[2] if len(levels_dn) > 2 else s1
        t4 = levels_dn[3] if len(levels_dn) > 3 else s2
        t5 = levels_dn[4] if len(levels_dn) > 4 else s3

    label  = "PE" if opt_type == "PE" else "CE"
    detail = (f"SELL {label} @ {ltp:.2f} [{zone} | HH SL:{effective_sl:.2f}] "
              f"→ T1:{t1} T2:{t2} T3:{t3} T4:{t4} T5:{t5}")
    return {
        "entry": True, "zone": zone, "detail": detail,
        "T1": t1, "T2": t2, "T3": t3, "T4": t4, "T5": t5, "SL": effective_sl
    }
def _patched_on_close(self, wsapp, close_status_code=None, close_msg=None):
    if self.on_close: self.on_close(wsapp)
def _patched_on_error(self, wsapp, error=None):
    if self.on_error and error: self.on_error(wsapp, error)
SmartWebSocketV2._on_close = _patched_on_close
SmartWebSocketV2._on_error = _patched_on_error

# ═══════════════════════════════════════════════════════════
# GOOGLE SHEETS AUTH
# ═══════════════════════════════════════════════════════════
def get_gspread_client():
    """Authenticate with Google and return a gspread client.
    A service-account key (service_account.json, or GOOGLE_SERVICE_ACCOUNT_FILE in .env) never
    expires and is used when present. Otherwise the OAuth login in token.pickle is used; when
    Google refuses it (expired or revoked), the old file is kept as token.pickle.expired and the
    browser login opens again by itself, so the app never stops on a dead token."""
    creds      = None
    token_file = os.path.join(BASE_DIR, "token.pickle")
    creds_file = os.path.join(BASE_DIR, "credentials.json")
    sa_file    = (os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "") or "").strip() or os.path.join(BASE_DIR, "service_account.json")
    if not os.path.isabs(sa_file):
        sa_file = os.path.join(BASE_DIR, sa_file)

    if os.getenv("PIVOT_SERVER") == "1":
        # Cloud server: its trade files start empty, and the sheet start-up rewrites tabs from them,
        # which would wipe the Mac's Google Sheet. The server reports to the web dashboard instead.
        raise RuntimeError("Google Sheet is kept on the Mac; the cloud server reports to the web dashboard")
    if os.path.exists(sa_file):
        from google.oauth2.service_account import Credentials as _SACreds
        creds = _SACreds.from_service_account_file(sa_file, scopes=SCOPES)
        print(f"[GOOGLE] Using service account {getattr(creds, 'service_account_email', '')} (no expiry)")
    else:
        if os.path.exists(token_file):
            try:
                with open(token_file, "rb") as f:
                    creds = pickle.load(f)
            except Exception as e:
                print(f"[GOOGLE] Saved login unreadable ({type(e).__name__}); logging in again")
                creds = None

        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                try:
                    creds.refresh(Request())
                except Exception as e:
                    _es = str(e)
                    if any(k in _es for k in ("Max retries", "Network is unreachable", "NewConnectionError",
                                              "timed out", "Name or service not known", "nodename nor servname")):
                        # No internet to Google: the login is fine, keep it and let the caller retry later
                        raise
                    print(f"[GOOGLE] Saved login refused ({str(e)[:80]}); opening the Google login again")
                    try:
                        os.replace(token_file, token_file + ".expired")
                    except OSError:
                        pass
                    creds = None
            if not creds or not creds.valid:
                if not os.path.exists(creds_file):
                    raise FileNotFoundError(
                        "credentials.json not found!\n\n"
                        "Steps to create it:\n"
                        "1. Go to https://console.cloud.google.com/\n"
                        "2. Create/select a project\n"
                        "3. Enable 'Google Sheets API'\n"
                        "4. Go to APIs & Services -> Credentials\n"
                        "5. Create Credentials -> OAuth 2.0 Client ID -> Desktop App\n"
                        "6. Download JSON and save as:\n"
                        f"   {creds_file}"
                    )
                if os.getenv("PIVOT_SERVER") == "1":
                    raise RuntimeError("Google login needs a browser; on the server use a service account "
                                       "(GOOGLE_SERVICE_ACCOUNT_FILE) or a valid token.pickle")
                flow  = InstalledAppFlow.from_client_secrets_file(creds_file, SCOPES)
                # access_type=offline + consent: Google always returns a fresh refresh token
                creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")
                print("[GOOGLE] New Google login saved")
            tmp = token_file + ".tmp"
            with open(tmp, "wb") as f:
                pickle.dump(creds, f)
            os.replace(tmp, token_file)

    gc = gspread.authorize(creds)
    # A Sheets call without a timeout can hang the feed loop forever — cap every request
    try:
        gc.set_timeout(20)
    except Exception:
        try:
            gc.session.request = functools.partial(gc.session.request, timeout=20)
        except Exception:
            pass
    return gc

# ═══════════════════════════════════════════════════════════
# SESSION
# ═══════════════════════════════════════════════════════════
class Session:
    obj=auth_token=feed_token=scrip_df=None

    # One Angel One login for every engine on this computer (29 Dec): NIFTY, Crude, SENSEX ... each
    # used to log in at start, and that many logins in a row made Angel refuse the key or the
    # sockets. The first login is saved in .angel_session.json (next to .env, never on GitHub);
    # the other engines use it. A login after a refused session uses a newer saved one if another
    # engine already logged in again, else logs in itself and saves it for the others.
    SHARED_FILE = os.path.join(BASE_DIR, ".angel_session.json")
    SHARED_MAX_AGE_S = 8 * 3600
    _jwt = None

    @classmethod
    def _read_shared(cls):
        try:
            with open(cls.SHARED_FILE) as f:
                d = json.load(f)
        except Exception:
            return None
        saved = float(d.get("saved_at") or 0)
        if (d.get("client_id") != CLIENT_ID or d.get("api_key_tail") != str(API_KEY or "")[-4:]
                or not d.get("jwt") or time.time() - saved > cls.SHARED_MAX_AGE_S
                or datetime.fromtimestamp(saved).date() != datetime.now().date()):
            return None
        return d

    @classmethod
    def _adopt_shared(cls):
        """Use the session another engine saved, when it is today's, for this account, and Angel
        still accepts it (one profile call). True when it is in use."""
        d = cls._read_shared()
        if not d or d["jwt"] == cls._jwt:
            return False                 # nothing saved, or it is the session that was just refused
        try:
            obj = SmartConnect(api_key=API_KEY)
            obj.setAccessToken(d["jwt"])
            obj.setRefreshToken(d.get("refresh") or "")
            obj.setFeedToken(d.get("feed") or "")
            obj.setUserId(CLIENT_ID)
            r = obj.getProfile(d.get("refresh") or "")
            if not (isinstance(r, dict) and r.get("status")):
                return False
        except Exception:
            return False
        cls.obj, cls._jwt = obj, d["jwt"]
        cls.auth_token, cls.feed_token = "Bearer " + d["jwt"], d.get("feed")
        print("   Angel One: using the login another engine on this computer made")
        return True

    @classmethod
    def _save_shared(cls, refresh):
        try:
            tmp = cls.SHARED_FILE + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump({"jwt": cls._jwt, "refresh": refresh, "feed": cls.feed_token, "client_id": CLIENT_ID,
                           "api_key_tail": str(API_KEY or "")[-4:], "saved_at": time.time()}, f)
            os.replace(tmp, cls.SHARED_FILE)
        except Exception as e:
            print(f"   Angel One session not saved for the other engines ({e})")

    # A refused login (wrong key, AG8004, Angel down) is kept for every engine for 5 minutes, so
    # NIFTY, Crude, SENSEX ... don't each try again and again: Angel is asked at most once per
    # 5 minutes for the whole computer, and the app goes on with Dhan meanwhile. A changed API key
    # in .env (and a restart) is tried at once.
    REFUSED_FILE = os.path.join(BASE_DIR, ".angel_refused.json")
    REFUSED_PAUSE_S = 300

    @classmethod
    def _refused_recently(cls):
        try:
            with open(cls.REFUSED_FILE) as f:
                d = json.load(f)
        except Exception:
            return None
        left = cls.REFUSED_PAUSE_S - (time.time() - float(d.get("at") or 0))
        if left <= 0 or d.get("client_id") != CLIENT_ID or d.get("api_key_tail") != str(API_KEY or "")[-4:]:
            return None
        return int(left), str(d.get("why") or "")

    @classmethod
    def _note_refused(cls, why):
        try:
            tmp = cls.REFUSED_FILE + ".tmp"
            with open(tmp, "w") as f:
                json.dump({"at": time.time(), "why": str(why)[:200], "client_id": CLIENT_ID,
                           "api_key_tail": str(API_KEY or "")[-4:]}, f)
            os.replace(tmp, cls.REFUSED_FILE)
        except Exception:
            pass

    @classmethod
    def login(cls):
        shared = os.getenv("ANGEL_SHARED_LOGIN", "1") != "0"
        if shared and cls._adopt_shared():
            return
        if shared:
            r = cls._refused_recently()
            if r:
                raise Exception(f"Angel One refused the login {cls.REFUSED_PAUSE_S - r[0]} s ago ({r[1]}); "
                                f"next try in {r[0]} s (Dhan carries on)")
        from clock_sync import totp_now   # TOTP for the broker's time, even when the PC clock is off
        # The new session goes into Session.obj only once Angel accepts it (AJ, 1 Jan: a refused
        # login left a SmartConnect with no session in Session.obj, so every candle call after it
        # got AG8003 "Token missing" and no new login was tried, as Session.obj was not None)
        try:
            totp=totp_now(TOTP_SECRET)
            obj=SmartConnect(api_key=API_KEY)
            s=obj.generateSession(CLIENT_ID,MPIN,totp)
        except Exception as e:
            cls.obj = None
            if shared:
                cls._note_refused(e)
            raise
        if not (isinstance(s, dict) and s.get("status")):
            cls.obj = None
            msg = s.get("message") if isinstance(s, dict) else str(s)
            if shared:
                cls._note_refused(f"{(s.get('errorcode') if isinstance(s, dict) else '') or ''} {msg or ''}".strip())
            raise Exception(msg or "Angel One login refused")
        cls.obj = obj
        try:
            os.remove(cls.REFUSED_FILE)
        except OSError:
            pass
        cls.auth_token=s["data"]["jwtToken"]
        cls.feed_token=cls.obj.getfeedToken()
        cls._jwt = str(cls.auth_token or "").replace("Bearer ", "", 1)
        cls._save_shared(s["data"].get("refreshToken") or "")

    @classmethod
    def load_scrip(cls):
        """
        Load the Angel One ScripMaster (instrument list) with a local cache (scrip_cache.pkl).

        Why it is needed: the WebSocket subscribes by numeric token, and the token of each
        calculated strike (plus expiries and lot sizes) can only be looked up in this list.

        To keep startup light:
          • the cache is reused for the whole trading day (one download per day, refreshed
            after 08:30 when Angel publishes the new list) — crash/auto-restarts load it in <1s;
          • only what the app uses is kept: NFO/BFO/MCX contracts that have not expired and
            NSE/BSE rows (index and stock spot tokens). Currency/commodity-derivative segments
            and expired contracts are dropped.
          • if the download fails, the last cache is used instead of stopping the app.
        """
        import pickle as _pkl
        cache_path = os.path.join(BASE_DIR, "scrip_cache.pkl")
        now = datetime.now()
        refresh_after = now.replace(hour=8, minute=30, second=0, microsecond=0)

        cached = None
        if os.path.exists(cache_path):
            try:
                with open(cache_path, "rb") as f:
                    cached = _pkl.load(f)
            except Exception as e:
                print(f"   Cache load failed ({e}), fetching fresh...")
            if cached is not None:
                made = datetime.fromtimestamp(os.path.getmtime(cache_path))
                fresh = made.date() == now.date() and (made >= refresh_after or now < refresh_after)
                cached = slim_to_symbols(cached)
                if fresh:
                    cls.scrip_df = cached
                    print(f"   ScripMaster loaded from today's cache ({len(cached)} instruments)")
                    return
                if (now - made).days < 4:
                    # A recent list has every contract the app trades: start with it at once and
                    # fetch today's list in the background (it is large; slow internet would hold
                    # the start for minutes).
                    cls.scrip_df = cached
                    print(f"   ScripMaster: using the {made:%d %b} list ({len(cached)} instruments); "
                          f"today's list downloads in the background")
                    threading.Thread(target=cls._download_scrip, args=(cache_path, now, cached), daemon=True).start()
                    return
        cls._download_scrip(cache_path, now, cached)

    @classmethod
    def _download_scrip(cls, cache_path, now, cached=None):
        import pickle as _pkl
        print("   Downloading ScripMaster from Angel One (once per day)...")
        try:
            resp = requests.get(SCRIP_URL, timeout=60, stream=True)
            resp.raise_for_status()
            keep = keep_symbols()
            if keep:      # small server: drop the rows before they become a DataFrame (less memory)
                rows = [r for r in resp.json() if str(r.get("name", "")).upper() in keep
                        or r.get("instrumenttype") == "AMXIDX"]
                df = pd.DataFrame(rows)
                del rows
            else:
                df = pd.DataFrame(resp.json())
        except Exception as e:
            if cached is not None:
                print(f"   Download failed ({e}) — using the previous cache ({len(cached)} instruments)")
                cls.scrip_df = cached
                return
            raise

        try:
            exp = pd.to_datetime(df["expiry"], format="%d%b%Y", errors="coerce")
            keep = df["exch_seg"].isin(["NFO", "BFO", "MCX", "NSE", "BSE"]) & (
                exp.isna() | (exp >= pd.Timestamp(now.date())))
            slim = df[keep].reset_index(drop=True)
            print(f"   ScripMaster: kept {len(slim)} of {len(df)} instruments (live F&O + spot)")
            df = slim
        except Exception as e:
            print(f"   ScripMaster slimming skipped: {e}")
        cls.scrip_df = df

        try:
            _tmp = f"{cache_path}.{os.getpid()}.tmp"      # NIFTY and Crude engines may save at once
            with open(_tmp, "wb") as f:
                _pkl.dump(df, f)
            os.replace(_tmp, cache_path)
            print(f"   ScripMaster cached → {cache_path}")
        except Exception as e:
            print(f"   Cache save failed: {e}")

# ═══════════════════════════════════════════════════════════
# OPTION STRIKE PIVOT DATA (official daily candles)
# ═══════════════════════════════════════════════════════════
STRIKE_PIVOT_CACHE = os.path.join(DATA_DIR, "strike_pivot_cache.json")             # levels TradingView shows now
STRIKE_PIVOT_NEXT_CACHE = os.path.join(DATA_DIR, "strike_pivot_cache_next.json")   # next session, built after the close

_ANGEL_AUTH_ERRORS = ("AG8001", "AG8002", "AG8003", "AG8004", "AB1010", "AB1011",
                      "INVALID TOKEN", "INVALID API KEY", "TOKEN EXPIRED")
_ANGEL_RELOGIN_AT = 0.0      # when the app last logged in again because Angel refused the session
_ANGEL_RATE_ERRORS = ("AB1004", "AB1019", "EXCEEDING ACCESS RATE", "TOO MANY REQUESTS")




def keep_symbols() -> set:
    """PIVOT_KEEP_SYMBOLS=NIFTY,CRUDEOIL (set on a small cloud server): keep only these underlyings'
    contracts plus the index spot rows in memory. Empty = keep everything (default)."""
    return {x.strip().upper() for x in (os.getenv("PIVOT_KEEP_SYMBOLS", "") or "").split(",") if x.strip()}


def slim_to_symbols(df, keep=None):
    keep = keep if keep is not None else keep_symbols()
    if not keep or df is None:
        return df
    try:
        m = df["name"].astype(str).str.upper().isin(keep) | (df["instrumenttype"].astype(str) == "AMXIDX")
        return df[m].reset_index(drop=True)
    except Exception:
        return df


def pivot_session_date(now: datetime = None, symbol: str = None) -> date:
    """The session the strike levels are for. During the trading day (until 5 minutes after the
    symbol's close, 15:35 for NSE) that is today; after the close, at the weekend or on an
    exchange holiday it is the next trading day (trading_calendar), so every strike already
    shows the levels built from the day that just closed."""
    return tcal.session_date(now or datetime.now(), symbol)


def expiry_is_past(expiry, on_day: date = None) -> bool:
    """True when an option expiry ('03NOV2026') is before on_day (default today): its contracts
    no longer trade, so its levels, setups and orders are stale. Unparsable/blank => False."""
    try:
        return datetime.strptime(str(expiry).strip().upper(), "%d%b%Y").date() < (on_day or datetime.now().date())
    except (TypeError, ValueError):
        return False


def drop_expired(items, on_day: date = None):
    """items without the ones whose 'expiry' is past (list of dicts or {key: dict})."""
    if isinstance(items, dict):
        return {k: v for k, v in items.items()
                if not (isinstance(v, dict) and expiry_is_past(v.get("expiry"), on_day))}
    return [v for v in (items or []) if not (isinstance(v, dict) and expiry_is_past(v.get("expiry"), on_day))]


def prune_plan_expired(plan: dict, on_day: date = None) -> bool:
    """Remove setups / strike levels of expired expiries from a next-day plan in place.
    Returns True when something was removed."""
    changed = False
    for key in ("setups", "strike_levels"):
        v = plan.get(key) if isinstance(plan, dict) else None
        if isinstance(v, (list, dict)):
            kept = drop_expired(v, on_day)
            if len(kept) != len(v):
                plan[key] = kept
                changed = True
    return changed


def prev_weekday(d: date) -> date:
    d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def expected_candle_day(mode: str = "session", now: datetime = None) -> date:
    """The trading day whose candle the levels must come from: the weekday before the session
    (pivot_session_date) for "session"; today (last weekday at the weekend) for "next"."""
    now = now or datetime.now()
    if mode == "next":
        return tcal.last_trading_day(now.date())
    return tcal.prev_trading_day(pivot_session_date(now))


def pick_pivot_candle(rows, mode: str = "session", now: datetime = None, day: date = None):
    """From daily candles [(YYYY-MM-DD, o, h, l, c), ...] pick the candle of exactly the expected
    trading day (expected_candle_day). An older candle is never used in its place: when the
    source has not published that day yet the result is None and the caller rebuilds the day
    from 1-minute candles."""
    now = now or datetime.now()
    if mode == "next" and now.weekday() < 5 and now.time() < session_close_time():
        return None
    want = (day or expected_candle_day(mode, now)).isoformat()
    rows = [r for r in rows if r[0] == want and r[2] > 0 and r[3] > 0 and r[4] > 0]
    return rows[-1] if rows else None


def angel_daily_candles(exch: str, token: str, days: int = 20, now: datetime = None) -> list:
    """Daily candles [(YYYY-MM-DD, open, high, low, close), ...] of one contract from Angel One's
    historical API. Raises with Angel's message when no data comes back."""
    now = now or datetime.now()
    params = {"exchange": exch, "symboltoken": str(token), "interval": "ONE_DAY",
              "fromdate": (now - timedelta(days=days)).strftime("%Y-%m-%d ") + hhmm(market_open_time(exch)),
              "todate": now.strftime("%Y-%m-%d %H:%M")}
    return [(r[0][:10],) + r[1:] for r in _angel_candle_rows(params)]


def angel_intraday_day(exch: str, token: str, day: date):
    """One trading day's candle rebuilt from Angel One's 1-minute candles (09:15-15:29 bars;
    09:00 to the close on MCX): (YYYY-MM-DD, o, h, l, c), or None when the contract did not
    trade that day. Needs no paid data plan, unlike Dhan's historical API."""
    d = day.isoformat()
    st = session_times(exch, day)
    o_s, c_s, last_s = hhmm(st["open"]), hhmm(st["close"]), hhmm(_t_add(st["close"], -1))
    params = {"exchange": exch, "symboltoken": str(token), "interval": "ONE_MINUTE",
              "fromdate": f"{d} {o_s}", "todate": f"{d} {c_s}"}
    bars = sorted(r for r in _angel_candle_rows(params)
                  if r[0][:10] == d and o_s <= r[0][11:16] <= last_s
                  and r[2] > 0 and r[3] > 0 and r[4] > 0)
    if not bars:
        return None
    return (d, bars[0][1], max(b[2] for b in bars), min(b[3] for b in bars), bars[-1][4])


def _angel_candle_rows(params: dict) -> list:
    """Rows [(timestamp, open, high, low, close), ...] from Angel One's getCandleData.
    When Angel refuses the session (it goes stale overnight and answers AG8004
    'Invalid API Key') it logs in again once; on the rate limit it waits and retries.
    Raises with Angel's message when no data comes back."""
    relogged, last = False, ""
    for attempt in range(5):
        try:
            if Session.obj is None:
                Session.login()
            r = Session.obj.getCandleData(dict(params))
        except Exception as e:
            r = {"status": False, "message": str(e)}
        if isinstance(r, dict) and r.get("status") and isinstance(r.get("data"), list):
            out = []
            for x in r["data"]:
                try:
                    out.append((str(x[0]), float(x[1]), float(x[2]), float(x[3]), float(x[4])))
                except Exception:
                    pass
            return out
        if isinstance(r, dict):
            last = f"{r.get('errorcode') or r.get('errorCode') or ''} {r.get('message', '')}".strip()
        else:
            last = str(r)[:120]
        up = last.upper()
        if any(k in up for k in _ANGEL_AUTH_ERRORS):
            global _ANGEL_RELOGIN_AT
            # A fresh login a moment ago did not help: Angel is refusing the key itself, so
            # don't log in again for every strike (that only floods Angel).
            if relogged or time.time() - _ANGEL_RELOGIN_AT < 300:
                last += " (still refused after a fresh login: check the API key / static IP in the SmartAPI dashboard)"
                break
            relogged = True
            _ANGEL_RELOGIN_AT = time.time()
            try:
                Session.login()
                print("[STRIKE MAPPER] Angel session refreshed (it had expired)")
            except Exception as le:
                last += f" (login again failed: {le})"
                break
            continue
        if any(k in up for k in _ANGEL_RATE_ERRORS) or attempt < 2:
            time.sleep(1.0 + attempt)
            continue
        break
    raise RuntimeError(last or "no candle data from Angel One")


_DHAN_DATA = {"ad": None, "fail_at": 0.0, "why": ""}


def dhan_daily_candles(exch: str, token: str, instrument: str = "OPTIDX", now: datetime = None) -> list:
    """Daily candles of one contract from Dhan's historical API (same official exchange OHLC).
    Dhan's F&O security ID is the exchange token, the same number Angel's instrument list has.
    Logs in with the Dhan keys in .env (PIN + TOTP makes a fresh token); a failed login is not
    retried for 5 minutes."""
    from brokers.dhan import _SEG
    st = _DHAN_DATA
    _dhan_data_login()
    try:
        return st["ad"].daily_candles(token, _SEG.get(exch, "NSE_FNO"), instrument, now=now)
    except Exception as e:
        if any(k in str(e).upper() for k in ("DH-901", "DH-902", " 401", "INVALID", "EXPIRED")):
            st["ad"] = None          # token no longer valid: log in again on the next call
        raise


def _dhan_data_login():
    """The shared Dhan market-data session (logs in with the Dhan keys in .env)."""
    from brokers.dhan import DhanAdapter
    st = _DHAN_DATA
    if st["ad"] is None:
        if time.time() - st["fail_at"] < st.get("block_s", 300):
            raise RuntimeError(st["why"])
        creds = {k: (os.getenv(k, "") or "").strip() for k in DhanAdapter.env_keys}
        if not creds.get("DHAN_CLIENT_ID"):
            st["fail_at"], st["why"] = time.time(), "no Dhan keys in .env"
            raise RuntimeError(st["why"])
        ad = DhanAdapter(creds, log=print, cache_dir=BASE_DIR)
        try:
            ad.login()
        except Exception as e:
            # Another engine is logging in to Dhan right now (one PIN + TOTP login every 2 minutes for
            # the whole Mac): its token is shared through the token file, so try again in 20 s instead
            # of failing every strike for 5 minutes (AJ, 29 Dec: no next-day levels after the close).
            busy = any(k in str(e).lower() for k in ("waits", "another part of the app", "once every 2 minutes"))
            st["fail_at"], st["block_s"], st["why"] = time.time(), (20 if busy else 300), f"Dhan login failed: {e}"
            raise RuntimeError(st["why"])
        st["ad"], st["block_s"] = ad, 300
    return st["ad"]


def dhan_minute_bars(symbol, expiry, strike, opt_type, day):
    """1-minute candles of one option contract for one day, from Dhan."""
    ad = _dhan_data_login()
    exch = get_symbol_exchange(symbol)
    inst = ad.resolve({"symbol": symbol, "expiry": expiry, "strike": strike, "opt_type": opt_type,
                       "exchange": exch, "tsym": f"{symbol} {expiry} {strike} {opt_type}"})
    try:
        # MCX (Crude Oil) options are "OPTFUT" at Dhan, index options "OPTIDX" (AJ, 28 Dec)
        return ad.intraday_bars(inst["inst_id"], day, inst["segment"],
                                "OPTFUT" if inst.get("segment") == "MCX_COMM" else "OPTIDX")
    except Exception as e:
        if any(k in str(e).upper() for k in ("DH-901", "DH-902", " 401", "INVALID", "EXPIRED")):
            _DHAN_DATA["ad"] = None
        raise


def dhan_intraday_day(exch: str, token: str, day: date, instrument: str = "OPTIDX"):
    """One trading day's candle rebuilt from Dhan's 1-minute candles (09:15-15:30 trades):
    (YYYY-MM-DD, o, h, l, c), or None when the contract did not trade that day."""
    from brokers.dhan import _SEG
    dhan_daily_candles(exch, token, instrument)          # makes sure the Dhan login is up
    m = _DHAN_DATA["ad"].intraday_day_ohlc(token, day.isoformat(), _SEG.get(exch, "NSE_FNO"), instrument)
    if not m:
        return None
    return (day.isoformat(), m[0], m[1], m[2], m[3])


def expiry_before(expiry, day) -> bool:
    """True when an expiry like '29DEC2026' is before day (that contract cannot trade on day)."""
    try:
        return datetime.strptime(str(expiry).strip().upper(), "%d%b%Y").date() < day
    except (TypeError, ValueError):
        return False


def official_strike_candle(exch: str, token: str, instrument: str, mode: str, now: datetime):
    """The candle a strike's levels are built from, always of the expected trading day:
    the official daily candle when the source has it, otherwise the same day rebuilt from the
    1-minute candles (the daily candle is often published late in the evening). Sources are
    Dhan and Angel One only, the selected one first (get_level_source).
    A weekday with no trades at all (exchange holiday) is skipped back to the day before.
    Returns (candle, source, day) or (None, reason, day)."""
    day = expected_candle_day(mode, now)
    rows, src = [], ""
    try:
        rows, src = strike_daily_candles(exch, token, instrument, now=now)
    except Exception as e:
        src = f"daily candles unavailable ({e})"
    for _ in range(6):
        c = pick_pivot_candle(rows, mode, now, day=day)
        if c:
            return c, src, day
        if mode == "next" and now.weekday() < 5 and now.time() < session_close_time(exch):
            return None, "today's candle is not complete yet", day
        c, src1, errs = None, "", []
        fns = {"Dhan": ("Dhan 1-min", lambda: dhan_intraday_day(exch, token, day, instrument)),
               "Angel": ("Angel 1-min", lambda: angel_intraday_day(exch, token, day))}
        for name in _source_order():
            label, fn = fns[name]
            if _source_down(name):
                errs.append(f"{name}: skipped ({_SRC_WHY.get(name) or 'failed recently'})")
                continue
            try:
                c = fn()
            except Exception as e:
                _note_source_error(name, e)
                errs.append(f"{name}: {e}")
                c = None
                continue
            src1 = label                              # a broker answered
            if c:
                break
        if c:
            return c, src1, day
        if not src1:                                  # neither source answered
            return None, f"no candle for {day} yet ({'; '.join(errs)})", day
        day = prev_weekday(day)                       # no trades that day: market holiday
    return None, "no candle found", day


# Market data comes from Dhan and Angel One only: the selected one first, the other as backup.
LEVEL_SOURCES = {"DHAN": "Dhan (Angel backup)", "ANGEL": "Angel (Dhan backup)"}
_DATA_SETTINGS_FILE = os.path.join(BASE_DIR, "data_settings.json")
_SRC_DOWN = {"Dhan": 0.0, "Angel": 0.0}   # when a source last failed (skip it for 2 minutes)
_SRC_WHY = {"Dhan": "", "Angel": ""}

# Live prices: Dhan's WebSocket (Angel One's WebSocket takes over when Dhan fails) or Angel's.
LIVE_SOURCES = {"DHAN": "Dhan WebSocket (Angel backup)", "ANGEL": "Angel WebSocket"}
DHAN_FAILOVER_FAILS = int(os.getenv("DHAN_FAILOVER_FAILS", "3"))  # failed Dhan connects before Angel takes over
FEED_STALE_S = float(os.getenv("FEED_STALE_S", "20"))   # no price this long in session: the feed is down
CONTRACT_STALE_S = float(os.getenv("CONTRACT_STALE_S", "120"))  # an open trade's contract silent this long
                                                                # while the feed ticks: warn and resubscribe

# Angel One's socket numbers BSE differently from the app (AJ, 29 Dec: SENSEX options froze for
# hours on the Angel backup). The app keeps BFO options as exchange type 7, which Dhan's feed maps
# to BSE_FNO; on Angel's SmartWebSocketV2, 7 is ncx_fo and bse_fo is 4. The app's BSE index spots
# ("1" = SENSEX, "500112" = BANKEX) are 99919000 / 99919012 on Angel. Translated only at the Angel
# socket: subscriptions out, tick tokens back.
ANGEL_WS_EXCHANGE = {7: 4}
ANGEL_BSE_INDEX = {"1": "99919000", "500112": "99919012"}
ANGEL_TOKEN_BACK = {v: k for k, v in ANGEL_BSE_INDEX.items()}


def angel_token_list(token_list):
    """The app's [{"exchangeType", "tokens"}] as Angel One's socket wants it (see ANGEL_WS_EXCHANGE)."""
    out = []
    for item in token_list or []:
        et = item.get("exchangeType", 2)
        toks = [str(t) for t in item.get("tokens", [])]
        if et == 3:
            toks = [ANGEL_BSE_INDEX.get(t, t) for t in toks]
        out.append({"exchangeType": ANGEL_WS_EXCHANGE.get(et, et), "tokens": toks})
    return out


def angel_backup_allowed() -> bool:
    """Angel One's WebSocket as the live-price backup when Dhan fails. OFF by default since 29 Dec
    (AJ: "do everything with Dhan"): live prices come only from Dhan, which reconnects by itself
    (shared socket, growing waits, a pause after a 429) while entries, SL and targets wait for
    prices. ANGEL_BACKUP=1 brings the Angel backup and the "Angel WebSocket" choice back."""
    return (os.getenv("ANGEL_BACKUP") or "").strip() == "1"


if not angel_backup_allowed():
    LIVE_SOURCES.pop("ANGEL", None)       # a saved "Angel WebSocket" choice now means Dhan
    LIVE_SOURCES["DHAN"] = "Dhan WebSocket (auto-reconnect)"


def get_live_source() -> str:
    d = read_json_file(_DATA_SETTINGS_FILE)
    # A choice saved before Dhan + Angel only (NSE / Angel era) does not count: Dhan goes first
    v = str((d.get("live_source") if d.get("live_v") == 2 else "") or os.getenv("LIVE_SOURCE") or "DHAN").upper()
    return v if v in LIVE_SOURCES else "DHAN"


def set_live_source(v: str):
    d = read_json_file(_DATA_SETTINGS_FILE)
    d["live_source"] = v if v in LIVE_SOURCES else "DHAN"
    d["live_v"] = 2
    write_json_file(_DATA_SETTINGS_FILE, d)


ONE_MIN_SOURCES = ("Angel 1-min", "Dhan 1-min")   # provisional same-day candles
# Dhan answers DH-902 when the account has no Data APIs plan: that will not change during
# the day, so Dhan data is skipped for 6 hours instead of being asked again for every strike.
_PLAN_ERRORS = ("DH-902", "DATA APIS PLAN", "NOT SUBSCRIBED")
_PLAN_SKIP_SECS = 6 * 3600


def _source_down(name: str) -> bool:
    return time.time() - _SRC_DOWN[name] < 120


def _note_source_error(name: str, e) -> None:
    """Skip a broker for a while after an error that will repeat for every strike."""
    up = str(e).upper()
    if any(k in up for k in _PLAN_ERRORS):
        if not _source_down(name):
            print(f"[STRIKE MAPPER] {name} historical data needs a paid data plan — using the other broker for the next 6 hours")
        _SRC_DOWN[name] = time.time() + _PLAN_SKIP_SECS - 120
        _SRC_WHY[name] = "no data plan"
    elif any(k in up for k in ("INVALID API KEY", "AG8004", "AG8001", "DH-901", "401", "UNAUTHORIZED")):
        if not _source_down(name):
            print(f"[STRIKE MAPPER] {name} refused the login: {str(e)[:200]} — skipping {name} for 2 minutes")
        _SRC_DOWN[name] = time.time()
        # the broker's own words, not only "refused" (AJ, 1 Jan: Crude's plan said only "login
        # refused in the last 2 minutes" for both brokers, so the cause could not be seen)
        _SRC_WHY[name] = f"login refused in the last 2 minutes: {str(e)[:160]}"


def get_level_source() -> str:
    """Which broker's candles the levels come from first: DHAN (default) or ANGEL."""
    v = str(read_json_file(_DATA_SETTINGS_FILE).get("level_source") or os.getenv("LEVELS_SOURCE") or "DHAN").upper()
    return v if v in LEVEL_SOURCES else "DHAN"


def set_level_source(v: str):
    d = read_json_file(_DATA_SETTINGS_FILE)
    d["level_source"] = v if v in LEVEL_SOURCES else "DHAN"
    write_json_file(_DATA_SETTINGS_FILE, d)


def _source_order() -> list:
    return ["Angel", "Dhan"] if get_level_source() == "ANGEL" else ["Dhan", "Angel"]


def _source_fns(exch, token, instrument, now):
    return {"Dhan": lambda: dhan_daily_candles(exch, token, instrument, now=now),
            "Angel": lambda: angel_daily_candles(exch, token, now=now)}


def strike_daily_candles(exch: str, token: str, instrument: str = "OPTIDX", now: datetime = None):
    """Official daily candles of one option from the selected broker first (get_level_source),
    the other broker as the backup. Returns (rows, source). Raises with every reason."""
    fns = _source_fns(exch, token, instrument, now)
    errs = []
    for name in _source_order():
        if _source_down(name):
            errs.append(f"{name}: skipped ({_SRC_WHY.get(name) or 'failed recently'})")
            continue
        try:
            rows = fns[name]()
            if rows:
                return rows, name
            errs.append(f"{name}: no candles")
        except Exception as e:
            # Only skip a broker on errors that repeat for every strike (login refused, no data
            # plan), not on rate throttles or single-strike contract gaps
            _note_source_error(name, e)
            errs.append(f"{name}: {e}")
    raise RuntimeError("; ".join(errs))


def cross_check_candle(exch: str, token: str, instrument: str, used: str, cndl, mode: str, now: datetime):
    """Compare the candle the levels were built from with the other broker's candle for the same
    day. Returns ("MATCH" | "MISMATCH" | "NOT CHECKED", detail)."""
    other = "Angel" if used != "Angel" else "Dhan"
    if _source_down(other):
        return "NOT CHECKED", f"{other} unavailable"
    try:
        rows = _source_fns(exch, token, instrument, now)[other]()
    except Exception as e:
        _note_source_error(other, e)
        if not _source_down(other):
            _SRC_DOWN[other] = time.time()
        return "NOT CHECKED", f"{other}: {e}"
    o = next((r for r in rows if r[0] == cndl[0]), None)
    if not o:
        return "NOT CHECKED", f"{other} has no candle for {cndl[0]}"
    diff = max(abs(o[2] - cndl[2]), abs(o[3] - cndl[3]), abs(o[4] - cndl[4]))
    if diff <= 0.05 + 1e-9:
        return "MATCH", ""
    return "MISMATCH", (f"{used} H/L/C {cndl[2]}/{cndl[3]}/{cndl[4]} vs {other} {o[2]}/{o[3]}/{o[4]}")


def read_json_file(path: str) -> dict:
    try:
        with open(path, "r") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def write_json_file(path: str, data: dict):
    """Write through a temp file so a reader never sees half a file.
    Windows refuses os.replace while another thread, the antivirus or OneDrive has the file open
    (PermissionError): retry for ~2 s, then write in place. The temp name is per thread, so two
    writers never share one."""
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
    for _ in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.1)
    try:
        with open(path, "w") as f:
            json.dump(data, f, indent=2)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def load_next_day_plan(symbol: str, now: datetime = None) -> dict:
    """The next-day plan (orders) of a symbol for the session the app is showing now
    (pivot_session_date: today until the close, the next trading day after it), from
    next_day_plans.json or next_day_plan_*.json.
    Until 21 Dec this returned the FIRST plan of the symbol in the file, which is the oldest
    one, so the dashboard showed the orders and levels of an old session. A plan for an
    earlier session than today is never returned now."""
    now = now or datetime.now()
    want = pivot_session_date(now, symbol).isoformat()
    today = now.date().isoformat()
    sym = str(symbol or "").upper()
    cands = []          # (session date, plan)
    try:
        nd_file = os.path.join(DATA_DIR, "next_day_plans.json")
        if os.path.exists(nd_file):
            with open(nd_file, "r") as f:
                all_plans = json.load(f)
            for k, plan in (all_plans or {}).items():
                if not isinstance(plan, dict):
                    continue
                if str(plan.get("symbol", "")).upper() == sym or k.upper().startswith(f"{sym}_"):
                    d = str(plan.get("target_trading_date") or k.rsplit("_", 1)[-1])[:10]
                    cands.append((d, plan))
        import glob
        for fpath in glob.glob(os.path.join(DATA_DIR, "next_day_plan_*.json")):
            try:
                with open(fpath, "r") as f:
                    data = json.load(f)
            except Exception:
                continue
            if str(data.get("symbol", "")).upper() == sym:
                cands.append((str(data.get("for_date") or data.get("target_trading_date") or "")[:10], data))
    except Exception as e:
        print(f"[PLAN] Error loading next day plan for {symbol}: {e}")
    # the session's own plan first (one with orders before one without), else the latest
    # plan that is not for a past session
    cands = [c for c in cands if c[0] >= today]
    cands.sort(key=lambda c: (c[0] == want, c[0], bool(c[1].get("setups"))), reverse=True)
    if not cands:
        return {}
    plan = cands[0][1]
    prune_plan_expired(plan)   # never show orders of an expiry that has passed
    return replan_for_entry_levels(plan, sym)


def _strike_step_of(strikes: dict) -> int:
    """The strike step of a symbol from its own strike levels (the largest step every strike is on),
    so a stock's plan never falls back to NIFTY's 50 when the instrument list is not loaded."""
    try:
        from math import gcd
        ks = sorted({int(round(_safe_float(v.get("strike")))) for v in (strikes or {}).values()
                     if isinstance(v, dict) and _safe_float(v.get("strike")) > 0})
        g = 0
        for a, b in zip(ks, ks[1:]):
            g = gcd(g, b - a)
        return g
    except Exception:
        return 0


def _plan_step(symbol: str, mtf: dict, strikes: dict) -> int:
    """The strike step that picked a saved plan's strikes. With the instrument list loaded it is the
    symbol's step; without it (after the close) the step whose 15M / 1H strikes all have levels in
    the saved strike levels (they were mapped with the real step), from the largest step the saved
    strikes allow down. Never NIFTY's 50 for a stock."""
    if Session.scrip_df is not None:
        return get_symbol_step(symbol, get_symbol_exchange(symbol))
    have = {(str(v.get("opt_type")), int(round(_safe_float(v.get("strike"))))) for v in (strikes or {}).values()
            if isinstance(v, dict)}
    g = _strike_step_of(strikes)
    for st in sorted((d for d in range(1, g + 1) if g % d == 0), reverse=True):
        f = select_daily_4_focus_strikes(mtf, st)
        pairs = {(str(o), int(k)) for tf in ("15M", "1H") for o, k in (f.get(tf) or {}).get("buy_pairs", []) or []}
        if pairs and pairs <= have:
            return st
    return g or get_symbol_step(symbol, get_symbol_exchange(symbol))


def replan_for_entry_levels(plan: dict, symbol: str) -> dict:
    """A stored plan keeps the entry levels it was built with. When they have changed since (AJ,
    28 Dec: SELL switched on after the close, and the next session's plan still had no SELL
    orders), its orders are built again from the same levels and strikes with the current entry
    levels, and the stored plan is updated. Without the strike levels it is shown as stored."""
    try:
        el = get_entry_levels()
        if not plan:
            return plan
        same_el = {k: str(v).upper() for k, v in (plan.get("entry_levels") or {}).items()
                   if k in ENTRY_LEVEL_CHOICES} == el
        has_focus = isinstance(plan.get("focus_pairs"), dict) and any(plan["focus_pairs"].values())
        # also rebuilt: a plan saved before its strikes were kept (29 Dec: one rebuilt on NIFTY's
        # 50-point step lost a stock's strikes, so it showed no BUY / SELL orders), and a plan
        # still waiting for strike levels that may be in by now
        if same_el and has_focus and not plan.get("missing_levels"):
            return plan
        target = str(plan.get("target_trading_date") or "")[:10]
        strikes = {}
        for f, basis in ((STRIKE_PIVOT_NEXT_CACHE, f"{target}:next"), (STRIKE_PIVOT_CACHE, f"{target}:session")):
            d = read_json_file(f)
            if d.get("symbol") == symbol and d.get("basis_key") == basis and d.get("strikes"):
                strikes = d["strikes"]
                break
        if not strikes:
            return plan
        live = drop_expired(strikes, datetime.now().date())
        if has_focus:
            fp = plan["focus_pairs"]
            focus = {tf: {"buy_pairs": [tuple(x) for x in (fp.get(tf) or [])]} for tf in ("15M", "1H")}
        else:      # a plan from before 29 Dec: the same strikes again from its index levels
            mtf = {"15-Min": plan.get("levels_15m") or {}, "1-Hour": plan.get("levels_1h") or {}}
            if not _safe_float(mtf["15-Min"].get("P")) or not _safe_float(mtf["1-Hour"].get("P")):
                return plan
            focus = select_daily_4_focus_strikes(mtf, _plan_step(symbol, mtf, live))
        setups, missing = next_day_orders.build_setups(symbol, target, plan.get("expiry") or "", focus,
                                                       live, el)
        if same_el and has_focus and missing == plan.get("missing_levels") and setups == plan.get("setups"):
            return plan     # still waiting for the same strike levels: nothing new to save
        if not same_el or len(setups) >= len(plan.get("setups") or []):
            plan = dict(plan, setups=setups, missing_levels=missing, entry_levels=dict(el),
                        focus_pairs={tf: [list(x) for x in (focus.get(tf) or {}).get("buy_pairs", []) or []]
                                     for tf in ("15M", "1H")})
            print(f"[NEXT-DAY ORDERS] {symbol} {target}: {len(setups)} order(s) rebuilt with the current entry levels "
                  f"(SELL {el.get('SELL')})" + (f", waiting for levels of {', '.join(missing)}" if missing else ""))
        else:
            return plan     # same entry levels and the rebuild found fewer orders: keep the saved plan
        nd_file = os.path.join(DATA_DIR, "next_day_plans.json")
        plans = read_json_file(nd_file)
        key = f"{symbol}_{target}"
        if isinstance(plans.get(key), dict):
            plans[key] = plan
            write_json_file(nd_file, plans)
    except Exception as e:
        print(f"[NEXT-DAY ORDERS] {symbol}: could not rebuild for the new entry levels: {e}")
    return plan


# ═══════════════════════════════════════════════════════════
# FEED ENGINE
# ═══════════════════════════════════════════════════════════
def option_minute_bars(symbol, expiry, strike, opt_type, day, token="", exch=None, now=None):
    """Today's 1-minute candles of one option, from the session open: Dhan first, Angel One
    (by exchange token) as the backup. [(datetime, o, h, l, c), ...] oldest first."""
    errs = []
    exch = exch or get_symbol_exchange(symbol)
    st = session_times(exch)
    late = _t_add(st["open"], 60)
    dhan = []
    try:
        bars = dhan_minute_bars(symbol, expiry, strike, opt_type, day)
        dhan = [(t.replace(tzinfo=None) if getattr(t, "tzinfo", None) else t, o, h, l, c) for t, o, h, l, c in (bars or [])]
        # a whole session only (AJ, 28 Dec: Crude came back with one candle, so the catch-up never
        # saw the morning): candles that start well after the open are not used when Angel One
        # has the day; otherwise they are, and the caller sees where they start
        if dhan and dhan[0][0].time() <= late:
            return dhan
        if dhan:
            errs.append(f"Dhan: candles start at {dhan[0][0]:%H:%M}, not at the open {hhmm(st['open'])}")
    except Exception as e:
        errs.append(f"Dhan: {e}")
    if token:
        to = (now or datetime.now()).strftime("%H:%M") if day == datetime.now().strftime("%Y-%m-%d") else hhmm(st["close"])
        params = {"exchange": exch, "symboltoken": str(token), "interval": "ONE_MINUTE",
                  "fromdate": f"{day} {hhmm(st['open'])}", "todate": f"{day} {to}"}
        try:
            out = []
            for r in _angel_candle_rows(params):
                try:
                    out.append((datetime.strptime(r[0][:19], "%Y-%m-%dT%H:%M:%S"),) + tuple(r[1:5]))
                except ValueError:
                    continue
            if out and (not dhan or len(out) > len(dhan)):
                return sorted(out)
        except Exception as e:
            errs.append(f"Angel: {e}")
    if dhan:
        print(f"[1-MIN] {opt_type} {strike} {expiry}: only part of the day ({'; '.join(errs)[:160]})")
        return dhan
    if errs:
        raise RuntimeError("; ".join(errs))
    return []


CATCH_UP_NOTE = "CAUGHT UP: entry {t} before START (rule replay of 1-min candles, no broker order)"
# AJ, 21 Dec: at START a ticked BUY strike already trading above its entry level, whose setup did
# not fire today (price never swept the level), is also added to the live trades from that entry
# price: SL = S3, targets as for the level, no broker order. False = only setups that fired.
CATCH_UP_ABOVE_ENTRY = True
# Exchanges where an above-entry catch-up needs a minute that traded at the entry price, after the
# first minute of the session: NIFTY from 09:16, Crude (MCX) from 09:01 too (AJ, 22 Dec). A strike
# that stayed above its entry level all day gets no trade at a price it never had.
ABOVE_ENTRY_TOUCH_EXCHANGES = {"NFO", "BFO", "MCX"}
ABOVE_ENTRY_NOTE = "ADDED ABOVE ENTRY at START {t} (no sweep today, SL at the LL, no broker order)"


def replay_buy_fire(st, bars, piv):
    """Replay 1-minute candles (t, o, h, l, c) through a BUY StrategyStrikeState as the live feed
    would: green candle o, l, h, c; red o, h, l, c. A confirmed BUY counts only where the live loop
    would record it (buy_entry_ok: inside the entry band / chase room, below T1; price inside the
    S2 - R2 zone); otherwise the setup keeps waiting, as live. Returns (bar index, price that
    traded when it fired, state steps) or (None, 0.0, steps). (AJ, 29 Dec: 25500 CE.)"""
    dh = dl = 0.0
    steps, last = [], st.state
    for i, (t, o, h, l, c) in enumerate(bars):
        dh = max(dh, h)
        dl = l if not dl else min(dl, l)
        for px in ((o, l, h, c) if c >= o else (o, h, l, c)):
            st.update_tick(px, piv, t, opt_high=dh, opt_low=dl)
            if st.state != last:
                steps.append(f"{t:%H:%M} {px} {st.state}")
                last = st.state
            if st.state == "CONFIRMED_BUY":
                fp = getattr(st, "frozen_pivots", None) or piv
                in_zone = (_safe_float(fp.get("S2", 0)) * 0.95 <= px <= _safe_float(fp.get("R2", 0)) * 1.05) \
                    if _safe_float(fp.get("R2", 0)) > 0 else True
                if in_zone and buy_entry_ok(px, st.entry_price, st.sl, st.targets[0] if st.targets else 0.0):
                    return i, round(px, 2), steps
                st.unconfirm_buy(quiet=True)       # not where the live loop buys: keep watching
                last = st.state
    return None, 0.0, steps


def post_entry_extreme(tracker, st, action: str, symbol: str, opt_type: str, strike, expiry) -> float:
    """HH (BUY) / LL (SELL) of a strike's trade AFTER its entry: the open trade's Trade_High /
    Trade_Low, else the strategy state's post-entry high / low. 0 when no trade was entered."""
    t = None
    try:
        for k in ((symbol, opt_type, strike, expiry), (opt_type, strike, expiry), (opt_type, strike)):
            t = tracker.active_trades.get(k) if tracker else None
            if t and t.get('Action') == action:
                break
            t = None
    except Exception:
        t = None
    if t:
        return round(_safe_float(t.get('Trade_High' if action == 'BUY' else 'Trade_Low', 0))
                     or _safe_float(t.get('Entry_Price', 0)), 2)
    if st is None or _safe_float(getattr(st, "entry_price", 0)) <= 0 or st.trade_status in ("Waiting", "", None):
        return 0.0
    return round(_safe_float(st.post_entry_hh if action == 'BUY' else st.post_entry_ll), 2)


def above_entry_sl(bars, upto: int, entry: float, s3: float = 0.0) -> float:
    """SL of an above-entry BUY is the LL, never S3 (AJ, 21 Dec): the lowest low of the day's
    candles up to the entry minute; else the day's lowest low so far, when below the entry.
    A strike that never traded below its entry has no LL under it: SL 10% under the entry
    (the live rule's last fallback)."""
    def _ll(rows):
        lows = [_safe_float(b[3]) for b in rows if _safe_float(b[3]) > 0]
        return round(min(lows), 2) if lows else 0.0
    for ll in (_ll((bars or [])[:upto + 1]), _ll(bars or [])):
        if 0 < ll < entry:
            return ll
    return round(entry * 0.90, 2)


def above_entry_plan(piv: dict, opt_type: str, price: float = 0.0):
    """(level, entry, S3, [T1..T5]) for a BUY taken straight from the strike's entry level
    (the CE / PE BUY entry level; S1 for "S1 then S2"). The SL is the day's LL below the entry
    (above_entry_sl); S3 only when the strike never traded below its entry. None when BUYs are
    off or the levels are missing."""
    lvl = entry_level(opt_type)
    if lvl == "OFF":
        return None
    lvl = "S1" if lvl == "S1S2" else lvl
    g = lambda k: round(_safe_float((piv or {}).get(k, 0)), 2)
    if lvl == "S1" and price > 0 and price <= g("S1") and g("S2") > 0.05 and price > g("S2"):
        lvl = "S2"      # below S1 but still running above S2: the trade is from S2 (AJ, 21 Dec)
    entry, s3 = g(lvl), g("S3")
    if entry <= 0.05:
        return None
    ladder = ["S1", "P", "R1", "R2", "R3"] if lvl == "S2" else ["P", "R1", "R2", "R3"]
    tg = [g(k) for k in ladder if g(k) > entry]
    if not tg:
        return None
    while len(tg) < 5:
        tg.append(round(tg[-1] * 1.05, 2))
    return lvl, entry, s3, tg[:5]


def catch_up_log(msg: str):
    """Print a catch-up line and keep it in catch_up.log in the data folder (AJ, 28 Dec), so the
    result per strike can be read without searching the Terminal window."""
    print(msg)
    try:
        with open(os.path.join(DATA_DIR, "catch_up.log"), "a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")
    except OSError:
        pass


class FeedEngine:
    def __init__(self):
        self.live_data          = {}
        self.token_to_meta      = {}
        self.spot_price         = {}
        self.spot_prev_price    = {}     # previous tick to detect P-cross
        self.spot_token         = {}
        self.spot_ohlc          = {}
        self.spot_pivots        = {}
        self.spot_zone          = {}
        self.market_direction   = {}     # {symbol -> direction dict}
        self.h1_bias            = {}     # {symbol -> 1H bias dict}
        self.reversal_alerts    = []
        self.s1_s2_watchlist    = []
        self.ce_sup_watchlist   = []
        self.pe_res_watchlist   = []
        self.daily_focus        = {}        # primary focus strikes (15M intraday)
        self.focus_15m          = {}        # 15-Min Intraday focus strikes
        self.focus_1h           = {}        # 1-Hour Structure focus strikes
        self.nearby_pivot_strikes = set()   # nearby strikes of all CE and PE pivots
        self.next_day_plan      = {}        # {symbol -> plan dict}
        self.spot_candles       = {}        # {sym -> {'15m': candle, '1h': candle}}
        self.mtf_pivots         = {}        # {Weekly/Daily/1-Hour/15-Min/5-Min -> pivot dict}
        self._focus_date        = None      # track when focus strikes were last set
        self._alert_strikes     = set()     # rate-limit touch alerts per strike+level
        self.lock               = threading.Lock()
        self.sws                = None
        self.token_list         = []
        self.ws                 = None   # gspread Worksheet
        self.running            = False
        self.oi_data            = {}
        self.strategy_states    = {}        # (opt_type, strike) -> StrategyStrikeState
        self.alert_mgr          = AlertManager()
        self.forward_tracker    = ForwardTestTracker()
        self.forward_test_sheet = None
        self.orders_sheet       = None             # "Orders Log" tab (mirror of live_orders_log.csv)
        self._last_orders_sync_ts = 0.0
        self._orders_sync_busy  = False
        self.multi_symbol_sheet = None
        self.calculated_symbols_cache = {}
        self._load_calculated_symbols_cache()
        self.strike_pivots      = {}        # {token / (opt_type, strike) -> {P, S1, S2, S3, R1, R2, R3, H, L, C}}
        self.ft_timeframe_filter = "ALL"        # Timeframe filter: ALL, 15M Intraday, 1H Structure
        self.exchange           = "NFO"          # current exchange (set during prepare)
        self._sheet_write_lock  = threading.Lock()  # prevent concurrent sheet writes
        self._ft_b2_cache       = "ALL"            # cached B2 filter from sheet
        self._ft_b2_last_read   = 0.0              # timestamp of last B2 read
        self._last_ft_format_ts = 0.0              # timestamp of last formatting call (quota guard)
        self._last_ft_sync_ts   = 0.0              # timestamp of last forward test sheet write
        self._last_multi_sync_ts = 0.0             # timestamp of last multi-symbol sheet write
        self._last_sheet_write_ts = 0.0            # timestamp of last option chain sheet write
        self._quota_backoff_until = 0.0            # 429 quota backoff pause timestamp
        self.status_cb          = None             # UI status bar notification callback
        self._last_tick_time    = time.time()      # timestamp of last received live tick
        self._is_connected      = False            # WebSocket connection state
        self._ws_watchdog_thread = None            # background health monitor thread
        self._last_reconnect_time = 0.0            # rate-limit reconnects
        self._ws_reconnect_lock = threading.Lock() # lock for clean reconnects
        self.data_source        = "DHAN"           # live prices now: "DHAN" or "ANGEL" WebSocket
        self.dhan_backup_on     = False            # Angel WebSocket running because Dhan failed
        self.dhan_error         = ""               # why Dhan's feed failed last

    def prepare(self, exchange, symbol, expiries, n_strikes):
        """
        Prepare tokens for one OR multiple expiries.
        expiries: str  (single) or list[str]  (multi-expiry)
        """
        if isinstance(expiries, str):
            expiries = [expiries]
        self._prep_args = (exchange, symbol, list(expiries), n_strikes)
        set_active_exchange(exchange)   # NSE 09:15-15:30 or MCX 09:00-23:30/23:55 session clock

        cfg    = EXCHANGE_CONFIG.get(exchange, EXCHANGE_CONFIG["NFO"])
        step   = get_symbol_step(symbol, exchange)
        extype = cfg["exchange_type"]
        stok, spot_exch_type = get_symbol_spot_token(symbol, exchange)

        seg_candidates = [exchange]
        if exchange == "BFO": seg_candidates = ["BFO", "BSE"]
        if exchange == "MCX": seg_candidates = ["MCX"]

        all_filter_dfs = []
        primary_atm    = None

        df = Session.scrip_df
        if df is None:
            Session.load_scrip()
            df = Session.scrip_df

        for expiry in expiries:
            base = df[
                (df["name"] == symbol) &
                (df["exch_seg"].isin(seg_candidates)) &
                (df["instrumenttype"].isin(cfg["inst_types"])) &
                (df["expiry"] == expiry)
            ].copy()

            if base.empty:
                base = df[
                    (df["name"] == symbol) &
                    (df["exch_seg"].isin(seg_candidates)) &
                    (df["expiry"] == expiry)
                ].copy()

            if base.empty:
                print(f"[WARN] No data for {symbol}/{exchange}/{expiry} — skipping")
                continue

            base["strike_int"] = base["strike"].astype(float).div(100).astype(int)
            base["opt_type"]   = base["symbol"].str.strip().str[-2:].str.upper()
            bad = ~base["opt_type"].isin(["CE", "PE"])
            if bad.any():
                base.loc[bad, "opt_type"] = (
                    base.loc[bad, "optiontype"].str.strip().str.upper().str[-2:]
                )

            all_s = sorted(base["strike_int"].unique())
            if not step or step <= 0:
                diffs = [s2 - s1 for s1, s2 in zip(all_s[:-1], all_s[1:]) if s2 - s1 > 0]
                if diffs:
                    from collections import Counter
                    step = Counter(diffs).most_common(1)[0][0]
                else:
                    step = 50

            # ATM from live spot (only computed once — same for all expiries of same symbol)
            atm = all_s[len(all_s) // 2]
            live_spot = self.spot_price.get(symbol, 0)
            if live_spot > 0:
                atm = int(round(live_spot / step) * step)
            else:
                cached_tv = get_tv_multi_timeframe_pivots(symbol)
                p_ref = (
                    cached_tv.get("15-Min", {}).get("P")
                    or cached_tv.get("Daily", {}).get("P")
                    or cached_tv.get("15-Min", {}).get("C")
                )
                if p_ref and p_ref > 0:
                    atm = int(round(p_ref / step) * step)
            if primary_atm is None:
                primary_atm = atm

            # WebSocket instruments = ONLY the strikes calculated from 15M and 1H pivot levels
            # (15M R1/R2 + S1/S2 and 1H R1/R2 + S1/S2 snapped to the strike step).
            # No ATM band, no Daily/Weekly/plan "nearby" strikes.
            targets = set()
            pairs = set()          # (CE/PE, strike): CE only on R1/R2 strikes, PE only on S1/S2 strikes
            mtf_for_focus = get_tv_multi_timeframe_pivots(symbol)
            if mtf_for_focus:
                self.mtf_pivots = mtf_for_focus
                # Same day + same symbol: keep the strikes already chosen (levels frozen for the session)
                if (self.daily_focus and self._focus_date == datetime.now().strftime("%Y-%m-%d")
                        and getattr(self, "_focus_symbol", None) == symbol
                        and getattr(self, "_focus_zones", None) == strike_zones_sig()):
                    f_calc = self.daily_focus
                else:
                    f_calc = select_daily_4_focus_strikes(mtf_for_focus, step)
                self.daily_focus = f_calc
                self.focus_15m = f_calc.get("15M", {})
                self.focus_1h = f_calc.get("1H", {})
                self._focus_date = datetime.now().strftime("%Y-%m-%d")
                self._focus_symbol = symbol
                self._focus_zones = strike_zones_sig()
                for _s in f_calc.get("all_focus", []):
                    if _s > 0: targets.add(_s)
                pairs = {(str(t), int(k)) for t, k in (f_calc.get("focus_pairs") or []) if k}
            if not targets:
                print(f"[WARN] No 15M/1H pivots for {symbol} — falling back to ATM ±{n_strikes} strikes")
                targets = set(atm + i * step for i in range(-n_strikes, n_strikes + 1))
            print(f"[WS] {symbol} {expiry}: subscribing pivot strikes only → {sorted(targets)}")

            nd_plan = load_next_day_plan(symbol)
            if nd_plan:
                self.next_day_plan[symbol] = nd_plan
            self.nearby_pivot_strikes = set()

            filter_df = base[
                base["strike_int"].isin(targets) &
                base["opt_type"].isin(["CE", "PE"])
            ].copy()
            if pairs:
                keep = [(ot, int(k)) in pairs for ot, k in zip(filter_df["opt_type"], filter_df["strike_int"])]
                filter_df = filter_df[keep].copy()
            filter_df["expiry_tag"] = expiry   # carry expiry through

            if not filter_df.empty:
                all_filter_dfs.append(filter_df)

        if not all_filter_dfs:
            raise ValueError(
                f"No strikes found for {symbol}/{exchange} in expiries: {expiries}"
            )

        combined = pd.concat(all_filter_dfs, ignore_index=True)

        # Build token_to_meta (includes expiry tag per token)
        self.token_to_meta = {
            str(r["token"]): {
                "symbol":   symbol,
                "strike":   r["strike_int"],
                "opt_type": r["opt_type"],
                "expiry":   r["expiry_tag"],
                "token":    str(r["token"]),   # store token for order placement
            }
            for _, r in combined.iterrows()
        }

        option_tokens = combined["token"].astype(str).tolist()
        # Every open trade's contract is subscribed too, focus strike today or not (AJ, 30 Dec:
        # BANKNIFTY 61600 PE stayed open with a frozen price because its strike was not in today's
        # subscription): its SL, targets and price on screen need its ticks
        for tok, meta in self.open_trade_contracts(symbol, exchange).items():
            if tok not in self.token_to_meta:
                self.token_to_meta[tok] = meta
                option_tokens.append(tok)

        self.spot_token = {symbol: stok} if stok else {}
        self.token_list = [{"exchangeType": extype, "tokens": option_tokens}]
        if stok:
            self.token_list.append({
                "exchangeType": spot_exch_type,
                "tokens": [stok]
            })

        # Load TradingView aligned daily Fibonacci pivots for option strikes
        self.load_or_fetch_strike_pivots(symbol, option_tokens, self.token_to_meta)

        # Record symbol into Multi-Symbol Tracker tab
        if self.mtf_pivots and self.daily_focus:
            try:
                self.record_calculated_symbol(
                    sym=symbol,
                    exch=exchange,
                    spot=self.spot_price.get(symbol, 0.0),
                    step=step,
                    lot=get_symbol_lot_size(symbol, exchange),
                    expiry=expiries[0] if expiries else "",
                    mtf_pivots=self.mtf_pivots,
                    focus=self.daily_focus
                )
            except Exception as _rc_err:
                print(f"[PREPARE] record_calculated_symbol error: {_rc_err}")

        # Return primary (first) expiry filter_df for backwards compat
        self.exchange = exchange   # store for log_entry calls
        # Started after the open: setups that already fired today go into the live trades
        if is_live_market_open() and datetime.now().time() > _t_add(market_open_time(), 1):
            self._catch_up_day = datetime.now().strftime("%Y-%m-%d")
            self.catch_up_async(symbol)
        return all_filter_dfs[0], primary_atm, step

    # ── Reversal order mapping helpers ─────────────────────────────────────
    def get_strike_ltp(self, opt_type: str, strike: int, expiry: str = None) -> float:
        """Live LTP for (opt_type, strike) from the WebSocket feed (the given expiry, else nearest
        expiry first). Falls back to the last close in strike_pivots, cached strikes, or theoretical
        option price so LTP is always available."""
        try:
            stk_int = int(float(strike))
        except (ValueError, TypeError):
            stk_int = strike
        ot = (str(opt_type) or "").upper().strip()
        exp_clean = (str(expiry) or "").strip().upper() if expiry else None

        with self.lock:
            # Match tokens in token_to_meta
            metas = []
            for tok, m in self.token_to_meta.items():
                if (m.get("opt_type") or "").upper().strip() != ot:
                    continue
                try:
                    m_stk = int(float(m.get("strike", 0)))
                except (ValueError, TypeError):
                    m_stk = m.get("strike")
                if m_stk != stk_int:
                    continue
                m_exp = (m.get("expiry") or "").strip().upper()
                if exp_clean and m_exp and exp_clean not in m_exp and m_exp not in exp_clean:
                    continue
                metas.append((tok, m))

            live = dict(self.live_data)

            # Check live tick first for matched tokens
            def _exp_key(item):
                try:
                    return datetime.strptime(item[1].get("expiry", ""), "%d%b%Y")
                except Exception:
                    return datetime.max
            for tok, _m in sorted(metas, key=_exp_key):
                v = live.get(tok, {}).get("ltp", 0) or 0
                if float(v) > 0:
                    return float(v)

            # Check strike_pivots
            sp = None
            if exp_clean:
                sp = self.strike_pivots.get((ot, stk_int, exp_clean))
            if not sp:
                sp = self.strike_pivots.get((ot, stk_int))
            # Also check tokens from metas in strike_pivots
            if not sp:
                for tok, _m in metas:
                    sp_tok = self.strike_pivots.get(str(tok))
                    if sp_tok and (float(sp_tok.get("prev_c", 0) or 0) > 0 or float(sp_tok.get("close", 0) or 0) > 0):
                        sp = sp_tok
                        break

            # Search in strike_pivots values by opt_type and strike
            if not sp:
                for v in self.strike_pivots.values():
                    if isinstance(v, dict):
                        try:
                            v_stk = int(float(v.get("strike", 0)))
                        except (ValueError, TypeError):
                            v_stk = 0
                        if v.get("opt_type") == ot and v_stk == stk_int:
                            if not exp_clean or (v.get("expiry") or "").strip().upper() == exp_clean:
                                sp = v
                                break

        if sp:
            for k in ("prev_c", "close", "last_price", "ltp", "c"):
                val = float(sp.get(k, 0) or 0)
                if val > 0:
                    return val

        # Fallback to strike_pivot_cache.json on disk if memory cache missed
        try:
            cache_file = os.path.join(DATA_DIR, "strike_pivot_cache.json")
            if os.path.exists(cache_file):
                with open(cache_file, "r") as cf:
                    cd = json.load(cf)
                    for _tok, s_info in cd.get("strikes", {}).items():
                        try:
                            s_stk = int(float(s_info.get("strike", 0)))
                        except (ValueError, TypeError):
                            s_stk = 0
                        if s_info.get("opt_type") == ot and s_stk == stk_int:
                            c_exp = (s_info.get("expiry") or "").strip().upper()
                            if not exp_clean or c_exp == exp_clean or exp_clean in c_exp:
                                val = float(s_info.get("prev_c", 0) or s_info.get("close", 0) or 0)
                                if val > 0:
                                    return val
        except Exception:
            pass

        # Final fallback: theoretical option price from spot
        try:
            sym = getattr(self, "symbol", "") or "NIFTY"
            spot = float(self.spot_price.get(sym, 0) or 0)
            if spot > 0:
                intrinsic = max(spot - stk_int, 0.0) if ot == "CE" else max(stk_int - spot, 0.0)
                cfg = EXCHANGE_CONFIG.get(getattr(self, "exchange", "NFO"), {})
                step = cfg.get("steps", {}).get(sym, 50)
                return round(intrinsic + max(step * 0.40, 4.0), 2)
        except Exception:
            pass

        return 0.0

    def get_strike_depth(self, opt_type: str, strike: int, expiry: str = None) -> dict:
        """Live LTP, Bid, and Ask depth for (opt_type, strike)."""
        try:
            stk_int = int(float(strike))
        except (ValueError, TypeError):
            stk_int = strike
        ot = (str(opt_type) or "").upper().strip()
        exp_clean = (str(expiry) or "").strip().upper() if expiry else None

        with self.lock:
            for tok, m in self.token_to_meta.items():
                if (m.get("opt_type") or "").upper().strip() != ot:
                    continue
                try:
                    m_stk = int(float(m.get("strike", 0)))
                except (ValueError, TypeError):
                    m_stk = m.get("strike")
                if m_stk != stk_int:
                    continue
                m_exp = (m.get("expiry") or "").strip().upper()
                if exp_clean and m_exp and exp_clean not in m_exp and m_exp not in exp_clean:
                    continue
                d = self.live_data.get(tok, {})
                ltp = float(d.get("ltp", 0.0) or 0.0)
                bid = float(d.get("bid", 0.0) or 0.0)
                ask = float(d.get("ask", 0.0) or 0.0)
                return {"ltp": ltp, "bid": bid, "ask": ask}
        ltp = self.get_strike_ltp(opt_type, stk_int, expiry)
        return {"ltp": ltp, "bid": 0.0, "ask": 0.0}

    def compute_ce_on_support(self, ce_strikes: list) -> bool:
        """
        Reversal pairing rule for one timeframe's 2 CE + 2 PE strikes:
          • CE on support (CE LTP at/below its own Fib P, heading to S2)
                → BUY CE from S2  +  SELL PE from R2
          • CE at resistance (CE LTP above its own Fib P, heading to R2)
                → SELL CE from R2 +  BUY PE from S2
        A confirmed / in-progress CE trade always wins over the LTP check.
        """
        if not ce_strikes:
            return True
        with self.lock:
            states = {s: self.strategy_states.get(("CE", s)) for s in ce_strikes}
            pivs   = {s: (self.strike_pivots.get(("CE", s)) or {}) for s in ce_strikes}
        # 1. Active CE trade decides the side
        for s in ce_strikes:
            st = states.get(s)
            if not st:
                continue
            state = getattr(st, "state", "WAITING") or "WAITING"
            if state in ("CONFIRMED_BUY",) or state.startswith("RECLAIM_S") or state.startswith("SWEEP_S"):
                return True
            if state in ("CONFIRMED_SELL",) or state.startswith("RECLAIM_R") or state.startswith("SWEEP_R"):
                return False
        # 2. Otherwise compare CE LTP with its own pivot P
        votes_sup, votes_res = 0, 0
        for s in ce_strikes:
            p = float(pivs[s].get("P", 0) or 0)
            ltp = self.get_strike_ltp("CE", s)
            if p <= 0 or ltp <= 0:
                continue
            if ltp <= p:
                votes_sup += 1
            else:
                votes_res += 1
        return votes_sup >= votes_res

    def _nearest_expiry(self, expiries) -> str:
        """Nearest not-yet-expired expiry (DDMONYYYY) of the given list."""
        today = datetime.now().date()
        best = None
        for e in set(expiries or []):
            try:
                d = datetime.strptime(str(e).upper(), "%d%b%Y").date()
            except Exception:
                continue
            if d >= today and (best is None or d < best[0]):
                best = (d, e)
        return best[1] if best else ""

    def _store_strike_pivot(self, s_info: dict, nearest_expiry: str):
        """Index one strike's levels by token and (type, strike, expiry). The short (type, strike)
        key is kept for the nearest expiry only, so one expiry's levels never show under another.
        The levels are kept on the contract's tick, so the screen, the entry / SL / target checks,
        the trade record and the order all use the same tradable price (exact levels under 'raw')."""
        s_info = tick_levels(s_info, contract_tick(s_info.get("token"), s_info.get("symbol", ""), self.exchange))
        self.strike_pivots[str(s_info["token"])] = s_info
        if s_info.get("expiry"):
            self.strike_pivots[(s_info["opt_type"], s_info["strike"], s_info["expiry"])] = s_info
        if not s_info.get("expiry") or not nearest_expiry or s_info["expiry"] == nearest_expiry:
            self.strike_pivots[(s_info["opt_type"], s_info["strike"])] = s_info

    def load_or_fetch_strike_pivots(self, symbol: str, option_tokens: list, token_to_meta: dict):
        """
        Loads the daily Fibonacci pivots of the option strikes for the session TradingView is
        showing (see pivot_session_date), built from the previous day's official daily candle.
        Anything missing is fetched, and a background check keeps retrying until every
        focus strike has its levels and rebuilds them when the session date changes.
        """
        basis_key = f"{pivot_session_date().isoformat()}:session"
        nearest = self._nearest_expiry(m.get("expiry") for m in token_to_meta.values())
        cdata = read_json_file(STRIKE_PIVOT_CACHE)
        strikes_map = cdata.get("strikes", {}) if (cdata.get("basis_key") == basis_key
                                                    and cdata.get("symbol") == symbol) else {}
        if cdata and not strikes_map:
            print("[STRIKE PIVOTS] Cache is from another session — rebuilding from the official daily candles")
        with self.lock:
            for s_info in strikes_map.values():
                self._store_strike_pivot(s_info, nearest)
            self._pivot_basis = basis_key
        print(f"[STRIKE PIVOTS] Loaded {len(strikes_map)} strike pivots for {basis_key[:10]} from {STRIKE_PIVOT_CACHE}")

        missing = [t for t in option_tokens if t not in self.strike_pivots]
        all_expiries = {token_to_meta[t]["expiry"] for t in option_tokens if t in token_to_meta and token_to_meta[t].get("expiry")}
        jobs = dict(getattr(self, "_pivot_jobs", {}))
        for exp in (sorted(all_expiries) or [None]):
            if (symbol, exp) not in jobs:
                jobs[(symbol, exp)] = set()
        self._pivot_jobs = jobs
        if missing:
            missing_expiries = {token_to_meta[t]["expiry"] for t in missing if t in token_to_meta and token_to_meta[t].get("expiry")}
            for exp in (sorted(missing_expiries) or [None]):
                self.fetch_and_map_all_strikes(symbol, expiry=exp, force_fetch=False)
        self._start_pivot_watchdog()

    def _start_pivot_watchdog(self):
        """Every minute: refetch focus strikes that still have no levels (Angel refused or had no
        data), and rebuild all levels when a new session starts while the app keeps running."""
        if getattr(self, "_pivot_watchdog_on", False):
            return
        self._pivot_watchdog_on = True

        def _loop():
            while True:
                time.sleep(60)
                try:
                    now = datetime.now()
                    in_session = is_live_market_open(now) and now.time() >= market_open_time()
                    basis_key = f"{pivot_session_date(now).isoformat()}:session"
                    jobs = dict(getattr(self, "_pivot_jobs", {}))   # (symbol, expiry) -> missing tokens
                    # a contract that expired today has no next session: stop fetching it after the close
                    # (AJ, 29 Dec: BANKNIFTY kept mapping 29DEC2026 for the 30 Dec session)
                    live_jobs = {k: v for k, v in jobs.items() if not expiry_before(k[1], pivot_session_date(now))}
                    if len(live_jobs) != len(jobs):
                        for k in jobs:
                            if k not in live_jobs:
                                print(f"[STRIKE PIVOTS] {k[0]} {k[1]} has expired: no more level fetches for it")
                        jobs = live_jobs
                        self._pivot_jobs = dict(live_jobs)
                    if basis_key != getattr(self, "_pivot_basis", basis_key) and not in_session:
                        print(f"[STRIKE PIVOTS] New session {basis_key[:10]} — rebuilding strike levels")
                        with self.lock:
                            self.strike_pivots.clear()
                            self._pivot_basis = basis_key
                        for (sym, exp) in jobs:
                            self.fetch_and_map_all_strikes(sym, exp, force_fetch=True)
                        continue
                    if time.time() - getattr(self, "_last_1min_refresh", 0) > 900:
                        with self.lock:
                            rebuilt = any(isinstance(v, dict) and v.get("source") in ONE_MIN_SOURCES
                                          for v in self.strike_pivots.values())
                        if rebuilt:
                            self._last_1min_refresh = time.time()
                            print("[STRIKE PIVOTS] Checking whether the official daily candle is out for levels built from 1-minute candles")
                            for (sym, exp) in jobs:
                                self.fetch_and_map_all_strikes(sym, exp, force_fetch=True)
                            continue
                    if self.upgrade_next_session_levels(now):
                        continue
                    for (sym, exp), miss in jobs.items():
                        if miss:
                            print(f"[STRIKE PIVOTS] Retrying {len(miss)} strike(s) without levels ({sym} {exp})")
                            self.fetch_and_map_all_strikes(sym, exp, force_fetch=False)
                except Exception as e:
                    print(f"[STRIKE PIVOTS] watchdog notice: {e}")

        threading.Thread(target=_loop, daemon=True, name="pivot-watchdog").start()

    def upcoming_expiries(self, symbol: str, n: int = 2, from_day: date = None) -> list:
        """The first n option expiries of the symbol that are still open on from_day (default today),
        nearest first, as the instrument list writes them (e.g. '13OCT2026')."""
        df = Session.scrip_df
        if df is None:
            return []
        exch = get_symbol_exchange(symbol)
        o = df[(df['name'] == symbol) & (df['exch_seg'] == exch)
               & (df['instrumenttype'].isin(['OPTIDX', 'OPTSTK', 'OPTFUT']))]     # OPTFUT = MCX options
        day = pd.Timestamp(from_day or datetime.now().date())
        exps = {}
        for e in o['expiry'].dropna().unique():
            try:
                d = pd.to_datetime(e, format='%d%b%Y')
            except Exception:
                continue
            if d >= day:
                exps[e] = d
        return sorted(exps, key=exps.get)[:n]

    def roll_day(self, today_date: str) -> bool:
        """Once per calendar day: drop the previous day's strike states and closed-trade cache.
        Returns True when a previous day's state was cleared."""
        prev = getattr(self, "_states_date", None)
        self._states_date = today_date
        if prev is None or prev == today_date:
            return False
        with self.lock:
            kept = {k: st for k, st in self.strategy_states.items()
                    if getattr(st, "trade_status", "") == "Active"}
            self.strategy_states = kept
        self.forward_tracker.start_new_day(today_date)
        print(f"[NEW DAY] {today_date}: cleared {prev} strike states ({len(kept)} open-trade state(s) kept)")
        return True

    def build_next_day_levels(self, symbol: str):
        """After the close (15:45): the next session's strike levels, built from today's candle,
        for the current AND the next expiry, then eod_planner.py, which takes its strike levels
        from them. Runs once a day, whichever of the two 15:45 timers gets here first."""
        today = datetime.now().strftime("%Y-%m-%d")
        with self.lock:
            if getattr(self, "_next_levels_date", None) == today:
                return
            self._next_levels_date = today
        try:
            print(f"\n[EOD] ⏰ {symbol} closed → Calculating NEXT-DAY levels and orders...")
            _mtf = get_tv_multi_timeframe_pivots(symbol, force_refresh=True)
            if _mtf:
                with self.lock:
                    self.mtf_pivots = _mtf
            nd = tcal.next_trading_day(datetime.now().date(), symbol)
            # Daily plan: the CURRENT expiry only (next / far expiry orders only on request)
            exps = (self.upcoming_expiries(symbol, 1, from_day=nd) or [None])[:1]
            for exp in exps:
                _mapped = self.fetch_and_map_all_strikes(symbol, exp, force_fetch=True, mode="next")
                print(f"[EOD] ✅ Next-day strike levels {symbol} {exp or 'nearest'}: {len(_mapped or {})} strikes "
                      f"→ strike_pivot_cache_next.json")
                self.build_next_day_orders(symbol, exp, _mtf)
            self._next_orders_job = (symbol, exps[0])
            self.retry_next_session_levels(symbol, exps[0])
        except Exception as _nd_err:
            print(f"[EOD] next-day level calc error: {_nd_err}")
        try:
            if get_symbol_exchange(symbol) != "NFO":
                raise RuntimeError(f"skipped for {symbol} (eod_planner.py plans NIFTY only)")
            import subprocess as _sp
            _planner = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'eod_planner.py')
            _sp.Popen([sys.executable or 'python3', _planner], cwd=os.path.dirname(_planner),
                      stdout=open(os.path.join(DATA_DIR, 'eod_planner_output.log'), 'w'), stderr=_sp.STDOUT)
            print("[EOD] eod_planner.py started (output: eod_planner_output.log)\n")
        except Exception as _ep_err:
            print(f"[EOD] eod_planner auto-run error: {_ep_err}")

    def retry_next_session_levels(self, symbol: str, expiry=None, every_s: float = None, tries: int = 48):
        """Next-session strikes still without levels after Generate / the 15:45 build (AJ, 29 Dec: NIFTY,
        SENSEX, BANKNIFTY "waiting for levels" with 0 orders): fetch only those again every 5 minutes
        (the official daily candle, else the day rebuilt from 1-minute candles, Dhan then Angel) and
        rebuild the orders, until every strike has its levels or the next session opens. One loop per
        symbol; it starts nothing else and changes no order setting."""
        every_s = float(os.getenv("NEXT_LEVELS_RETRY_S", "300")) if every_s is None else every_s
        loops = getattr(self, "_next_retry", None)
        if loops is None:
            loops = self._next_retry = {}
        if loops.get(symbol):
            return False
        plan = (self.next_day_plan or {}).get(symbol) or {}
        if plan and not plan.get("missing_levels"):
            return False
        loops[symbol] = True

        def run():
            try:
                for i in range(tries):
                    time.sleep(every_s)
                    if not tcal.is_after_close(datetime.now(), symbol):
                        return                       # the next session has started (or it is before the open)
                    plan = (self.next_day_plan or {}).get(symbol) or {}
                    miss = plan.get("missing_levels") or []
                    if plan and not miss:
                        return
                    print(f"[NEXT-DAY ORDERS] {symbol}: {len(miss) or 'all'} strike(s) still without next-session levels — "
                          f"fetching them again (try {i + 1})")
                    self.fetch_and_map_all_strikes(symbol, expiry, force_fetch=False, mode="next")
                    plan = self.build_next_day_orders(symbol, expiry) or {}
                    if plan and not plan.get("missing_levels"):
                        print(f"[NEXT-DAY ORDERS] ✅ {symbol}: every strike has its levels now ({len(plan.get('setups') or [])} order(s))")
                        return
            finally:
                loops[symbol] = False
        threading.Thread(target=run, name=f"next-levels-retry-{symbol}", daemon=True).start()
        return True

    def build_pre_open_plan(self, symbol: str, now: datetime = None) -> dict:
        """Generate between midnight and the open (AJ, 29 Dec 00:01: "why not now for tomorrow"): the
        coming session is today, and its levels come from the last completed session's candle, the
        same ones the evening build made. The plan is built from the saved next-session levels when
        they are this session's; otherwise today's session levels are mapped first (never from an
        unfinished candle: the session's levels use the day before it)."""
        now = now or datetime.now()
        mtf = self.mtf_pivots or get_tv_multi_timeframe_pivots(symbol)
        if mtf:
            with self.lock:
                self.mtf_pivots = mtf
        exps = (self.upcoming_expiries(symbol, 1, from_day=now.date()) or [None])[:1]
        plan = self.build_next_day_orders(symbol, exps[0], mtf)
        if plan and not plan.get("missing_levels"):
            return plan
        self.fetch_and_map_all_strikes(symbol, exps[0], force_fetch=False, mode="session")
        return self.build_next_day_orders(symbol, exps[0], mtf) or plan

    def upgrade_next_session_levels(self, now: datetime = None, min_gap: float = 900) -> bool:
        """After the close (checked by the pivot watchdog, at most every 15 minutes): next-session
        levels that were rebuilt from 1-minute candles, or are still missing, are fetched again;
        as soon as the official daily candle is out they are replaced by it and the next-day
        orders are rebuilt, so both end up exactly TradingView's. True when it ran."""
        now = now or datetime.now()
        job = getattr(self, "_next_orders_job", None)
        if not job or not tcal.is_after_close(now, job[0]):
            return False
        if time.time() - getattr(self, "_last_next_upgrade", 0) <= min_gap:
            return False
        nj = read_json_file(STRIKE_PIVOT_NEXT_CACHE)
        prov = [v for v in (nj.get("strikes") or {}).values()
                if isinstance(v, dict) and v.get("source") in ONE_MIN_SOURCES]
        missing = (self.next_day_plan.get(job[0]) or {}).get("missing_levels")
        if nj.get("symbol") != job[0] or not (prov or missing):
            return False
        self._last_next_upgrade = time.time()
        print(f"[NEXT-DAY ORDERS] {job[0]}: {len(prov)} provisional / {len(missing or [])} missing "
              "next-session level(s) — checking for the official daily candle")
        self.fetch_and_map_all_strikes(job[0], job[1], force_fetch=False, mode="next")
        self.build_next_day_orders(job[0], job[1])
        return True

    def build_next_day_orders(self, symbol: str, expiry=None, mtf: dict = None) -> dict:
        """The next session's orders for symbol, from the next-session strike levels
        (strike_pivot_cache_next.json, the official daily candle of the day that just closed)
        and the next session's 15M / 1H focus strikes, with the current Entry levels. Stored in
        next_day_plans.json as {symbol}_{session}, which the Next-Day Plan shows. Runs after
        the close and again whenever provisional levels are upgraded to the official candle."""
        try:
            now = datetime.now()
            target = tcal.next_trading_day(now.date(), symbol) if tcal.is_after_close(now, symbol) \
                else now.date()
            nj = read_json_file(STRIKE_PIVOT_NEXT_CACHE)
            if nj.get("symbol") != symbol or nj.get("basis_key") != f"{target.isoformat()}:next":
                # before the open (after midnight): the session's own levels are the same levels,
                # from the same completed candle (strike_pivot_cache.json)
                sj = read_json_file(STRIKE_PIVOT_CACHE)
                if (target == now.date() and sj.get("symbol") == symbol
                        and sj.get("basis_key") == f"{target.isoformat()}:session" and sj.get("strikes")):
                    nj = sj
                else:
                    print(f"[NEXT-DAY ORDERS] {symbol}: no next-session levels for {target} yet")
                    return {}
            mtf = mtf or self.mtf_pivots or get_tv_multi_timeframe_pivots(symbol)
            step = get_symbol_step(symbol, get_symbol_exchange(symbol))
            focus = select_daily_4_focus_strikes(mtf, step)
            plan = next_day_orders.build_plan(
                symbol, target.isoformat(), expiry or nj.get("expiry") or "", mtf, focus,
                drop_expired(nj.get("strikes") or {}, target), get_entry_levels(),
                spot=self.spot_price.get(symbol, 0.0) or _safe_float((mtf.get("Daily") or {}).get("C")), now=now)
            nd_file = os.path.join(DATA_DIR, "next_day_plans.json")
            plans = read_json_file(nd_file)
            keep_from = (now.date() - timedelta(days=7)).isoformat()
            plans = {k: v for k, v in plans.items()
                     if isinstance(v, dict) and str(v.get("target_trading_date", "9999"))[:10] >= keep_from}
            plans[f"{symbol}_{target.isoformat()}"] = plan
            write_json_file(nd_file, plans)
            with self.lock:
                self.next_day_plan[symbol] = plan
            print(f"[NEXT-DAY ORDERS] ✅ {symbol} {target}: {len(plan['setups'])} order(s) stored"
                  + (f", waiting for levels of {', '.join(plan['missing_levels'])}" if plan["missing_levels"] else ""))
            return plan
        except Exception as e:
            print(f"[NEXT-DAY ORDERS] {symbol} error: {e}")
            return {}

    def fetch_and_map_all_strikes(self, symbol=None, expiry=None, force_fetch=True, mode="session") -> dict:
        """
        Fibonacci pivots (P, R1-R3, S1-S3) of the focus option strikes, exactly as TradingView's
        'Pivot Points Standard' (Type Fibonacci, timeframe Daily) draws them:
        P = (H + L + C) / 3 of the previous day's official daily candle (Dhan historical API,
        Angel One's as the backup).

        mode="session": levels of the session TradingView shows now (pivot_session_date). Saved to
                        strike_pivot_cache.json and used by the dashboard, alerts and orders.
                        During market hours they are locked; only missing strikes are filled.
        mode="next":    after the close, the next session's levels from today's completed candle.
                        Saved to strike_pivot_cache_next.json for planning; the live levels are
                        not touched.
        No level is ever made up: a strike without an official candle gets no levels and is
        retried every minute.
        """
        symbol = symbol or "NIFTY"
        try:
            if not Session.auth_token or not Session.feed_token:
                try:
                    Session.login()
                except Exception as _le:
                    # Angel One unreachable (the cloud server cannot reach it): the levels come
                    # from Dhan's daily candles, which need no Angel login
                    print(f"[STRIKE MAPPER] Angel One login not available ({str(_le)[:80]}); using Dhan")
            if Session.scrip_df is None:
                Session.load_scrip()
            df = Session.scrip_df
            if df is None:
                self.mapper_note = f"{datetime.now():%H:%M} no instrument list"
                return {}

            exch = get_symbol_exchange(symbol)
            opts = df[(df['name'] == symbol) & (df['exch_seg'] == exch) & (df['instrumenttype'].isin(['OPTIDX', 'OPTSTK', 'OPTFUT']))].copy()
            if opts.empty:
                opts = df[(df['name'] == symbol) & (df['strike'].astype(float) > 0)].copy()
                if not opts.empty:
                    exch = opts.iloc[0]['exch_seg']
            opts['exp_dt'] = pd.to_datetime(opts['expiry'], format='%d%b%Y')
            now_ts = pd.Timestamp(datetime.now())
            fut_exp = opts[opts['exp_dt'] >= now_ts.floor('D')]
            if fut_exp.empty:
                fut_exp = opts
            if fut_exp.empty:
                return {}
            nearest_expiry = fut_exp.sort_values('exp_dt').iloc[0]['expiry']
            target_expiry = expiry or nearest_expiry

            sub = opts[opts['expiry'] == target_expiry].copy()
            sub['strike_int'] = (sub['strike'].astype(float) / 100).astype(int)

            # Determine ATM strike
            spot_val = self.spot_price.get(symbol, 0)
            if spot_val <= 0:
                mtf = self.mtf_pivots.get("Daily", {})
                spot_val = mtf.get("C", 0)
            step = get_symbol_step(symbol, exch)
            if spot_val <= 0:
                u_s = sorted(sub['strike_int'].unique())
                spot_val = u_s[len(u_s)//2] if u_s else 1000
            atm = int(round(spot_val / step) * step)

            # Only calculate strikes which are required as per timeframe levels (4 to max 6 strikes)
            target_strike_set = set()
            try:
                mtf_all = self.mtf_pivots or get_tv_multi_timeframe_pivots(symbol)
                focus_calc = select_daily_4_focus_strikes(mtf_all, step)
                target_strike_set.update(focus_calc.get("all_focus", []))   # only traded 15M/1H strikes
            except Exception as e_foc:
                print(f"[STRIKE MAPPER] Focus calculation notice: {e_foc}")

            if not target_strike_set:
                target_strike_set = {atm - 2*step, atm - step, atm, atm + step, atm + 2*step}
            # every strike on the dashboard for this expiry gets its levels too (also after the
            # close, when the 15M/1H focus moves to the next day's strikes)
            for _m in list(getattr(self, "token_to_meta", {}).values()):
                if _m.get("expiry") == target_expiry and _m.get("strike"):
                    target_strike_set.add(int(_m["strike"]))

            focus_df = sub[sub['strike_int'].isin(target_strike_set)].copy()
            if focus_df.empty:
                min_s = atm - 4 * step
                max_s = atm + 4 * step
                focus_df = sub[(sub['strike_int'] >= min_s) & (sub['strike_int'] <= max_s)].copy()
            tokens = focus_df['token'].astype(str).tolist()

            meta_map = {}
            for _, r in focus_df.iterrows():
                meta_map[str(r['token'])] = {
                    'token': str(r['token']),
                    'symbol': r['symbol'],
                    'strike': int(r['strike_int']),
                    'opt_type': 'CE' if r['symbol'].endswith('CE') else 'PE',
                    'expiry': target_expiry,
                    'itype': (str(r.get('instrumenttype', '')) if str(r.get('instrumenttype', '')) in ('OPTSTK', 'OPTFUT')
                              else 'OPTIDX'),
                }

            _now = datetime.now()
            _after_close = tcal.is_after_close(_now, symbol)
            _in_session = (not _after_close) and _now.time() >= tcal.market_open_time(symbol)
            if mode == "next":
                if not _after_close:
                    print(f"[STRIKE MAPPER] Next-session levels are built after the {tcal.market_close_time(symbol):%H:%M} "
                          "close (today's candle is not complete yet)")
                    return {}
                cache_file = STRIKE_PIVOT_NEXT_CACHE
                level_date = tcal.next_trading_day(_now.date(), symbol)
            else:
                cache_file = STRIKE_PIVOT_CACHE
                level_date = pivot_session_date(_now, symbol)
            basis_key = f"{level_date.isoformat()}:{mode}"

            cd = read_json_file(cache_file)
            cached = cd.get("strikes", {}) if (cd.get("basis_key") == basis_key and cd.get("symbol") == symbol) else {}

            # Check if any cached tokens are provisional 1-minute data that can be upgraded when market is not in session
            provisional_tokens = [t for t in tokens if cached.get(t, {}).get("source") in ONE_MIN_SOURCES]
            has_provisional = bool(provisional_tokens) and not _in_session

            # Reuse a complete set: always during market hours (levels are locked), otherwise
            # unless a fresh fetch was asked for or provisional 1-min levels need upgrading.
            if cached and all(t in cached for t in tokens) and (_in_session or (not force_fetch and not has_provisional)):
                if mode == "session":
                    with self.lock:
                        for t in tokens:
                            if _in_session and t in self.strike_pivots:
                                continue
                            self._store_strike_pivot(cached[t], nearest_expiry)
                        self._pivot_basis = basis_key
                self._pivot_jobs = {**getattr(self, "_pivot_jobs", {}), (symbol, target_expiry): set()} if mode == "session" else getattr(self, "_pivot_jobs", {})
                return {t: cached[t] for t in tokens}

            if _in_session and mode == "session":
                # Locked strikes stay as they are; only compute what is missing
                fetch_tokens = [t for t in tokens if t not in self.strike_pivots and t not in cached]
                for t in tokens:
                    if t in cached and t not in self.strike_pivots:
                        with self.lock:
                            self._store_strike_pivot(cached[t], nearest_expiry)
            elif not force_fetch and not has_provisional:
                fetch_tokens = [t for t in tokens if t not in cached]
            elif has_provisional and not force_fetch:
                # Upgrade only the provisional 1-min tokens if official daily candles are out
                fetch_tokens = [t for t in tokens if t not in cached or t in provisional_tokens]
            else:
                fetch_tokens = list(tokens)

            mapped, failed, checks = {}, {}, {}
            for tok in fetch_tokens:
                m = meta_map[tok]
                try:
                    cndl, src, _cday = official_strike_candle(exch, tok, m.get('itype', 'OPTIDX'), mode, _now)
                    if not cndl:
                        failed[tok] = src
                    else:
                        c_date, _o, h, l, c = cndl
                        chk, chk_note = (cross_check_candle(exch, tok, m.get('itype', 'OPTIDX'), src, cndl, mode, _now)
                                         if src in ("Dhan", "Angel") else ("NOT CHECKED", "rebuilt from the day's live data"))
                        if chk == "MISMATCH":
                            print(f"[STRIKE MAPPER] ⚠️ {m['strike']} {m['opt_type']} {target_expiry} candle {c_date}: "
                                  f"sources differ ({chk_note}) — levels use {src}")
                        checks[chk] = checks.get(chk, 0) + 1
                        piv = calc_fib_pivots(h, l, c)
                        if not piv:
                            failed[tok] = f"bad candle {c_date} H={h} L={l} C={c}"
                        else:
                            mapped[tok] = {
                                'token': tok,
                                'symbol': m['symbol'],
                                'opt_type': m['opt_type'],
                                'strike': m['strike'],
                                'expiry': m['expiry'],
                                'candle_date': c_date,          # day whose H/L/C built these levels
                                'source': src,                  # Dhan or Angel
                                'cross_check': chk,             # other broker's candle: MATCH / MISMATCH / NOT CHECKED
                                'level_date': level_date.isoformat(),
                                'prev_h': round(h, 2),
                                'prev_l': round(l, 2),
                                'prev_c': round(c, 2),
                                **piv
                            }
                except Exception as he:
                    failed[tok] = str(he)
                time.sleep(0.35)   # SmartAPI historical rate limit (~3 req/s)

            for tok, why in failed.items():
                m = meta_map[tok]
                print(f"[STRIKE MAPPER] ⚠️ {m['strike']} {m['opt_type']} {target_expiry}: no levels ({why}) — will retry")
            # why each strike has no levels, for the Generate table (AJ, 29 Dec: "waiting" with no reason)
            fails = dict(getattr(self, "mapper_failed", {}) or {})
            fails[(symbol, mode)] = {f"{meta_map[t]['strike']} {meta_map[t]['opt_type']}": str(w)[:200] for t, w in failed.items()}
            self.mapper_failed = fails

            # Merge with what is already saved for this session (all expiries are kept, by token)
            cd = read_json_file(cache_file)
            existing = cd.get("strikes", {}) if (cd.get("basis_key") == basis_key and cd.get("symbol") == symbol) else {}
            mapped = {t: tick_levels(v, contract_tick(t, v.get("symbol", ""), self.exchange)) for t, v in mapped.items()}
            existing.update(mapped)     # levels on each contract's tick; exact ones under 'raw'
            existing = drop_expired(existing, level_date)   # contracts expired before this session
            try:
                write_json_file(cache_file, {
                    'date': level_date.isoformat(),
                    'basis_key': basis_key,
                    'symbol': symbol,
                    'expiry': nearest_expiry,
                    'updated_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                    'strikes': existing,
                })
            except Exception as _we:
                # The levels are still used from memory; only the file copy is missing.
                print(f"[STRIKE MAPPER] ⚠️ could not save {os.path.basename(cache_file)}: {_we}")

            if mode == "session":
                with self.lock:
                    for tok, s_info in mapped.items():
                        if _in_session and str(tok) in self.strike_pivots:
                            continue   # locked for the session
                        self._store_strike_pivot(s_info, nearest_expiry)
                    self._pivot_basis = basis_key
                    still = {t for t in tokens if t not in self.strike_pivots}
                jobs = dict(getattr(self, "_pivot_jobs", {}))
                jobs[(symbol, target_expiry)] = still
                self._pivot_jobs = jobs

            label = "next session" if mode == "next" else "session"
            _fw = next(iter(failed.values()), "")
            self.mapper_note = (f"{datetime.now():%H:%M} {symbol} {target_expiry} {mode}: {len(mapped)} mapped, "
                                f"{len(failed)} without data, {len(fetch_tokens)} fetched of {len(tokens)}"
                                + (f" (e.g. {str(_fw)[:120]})" if _fw else ""))
            print(f"[STRIKE MAPPER] ✅ {len(mapped)} strike(s) mapped for {symbol} {target_expiry} "
                  f"({label} {level_date.isoformat()}, {len(failed)} without data)"
                  + (f" | cross-source check: {checks.get('MATCH', 0)} match, {checks.get('MISMATCH', 0)} differ, "
                     f"{checks.get('NOT CHECKED', 0)} not checked" if checks else ""))
            self.level_check_summary = dict(checks)
            return {t: existing[t] for t in tokens if t in existing}
        except Exception as ex:
            self.mapper_note = f"{datetime.now():%H:%M} error: {str(ex)[:160]}"
            print(f"[STRIKE MAPPER] Error: {ex}")
            return {}

    # ── WebSocket ──────────────────────────────────────────
    def on_data(self, wsapp, message):
        # Never let one bad tick raise into the websocket thread (that closes the socket)
        try:
            self._on_data_impl(wsapp, message)
        except Exception as e:
            now = time.time()
            if now - getattr(self, "_last_tick_err", 0) > 30:
                self._last_tick_err = now
                print(f"[WS] tick processing error (feed continues): {e}")

    def _on_data_impl(self, wsapp, message):
        self._last_tick_time = time.time()
        self._last_real_tick = self._last_tick_time     # never reset by a reconnect (feed_fresh)
        if isinstance(message, dict) and message.get("source") == "DHAN" and getattr(self, "data_source", "") == "DHAN":
            self._dhan_got_tick, self._dhan_drops = True, 0
        self._is_connected = True
        if not isinstance(message,dict): return
        token=str(message.get("token",""))
        if not token: return
        if token in ANGEL_TOKEN_BACK and getattr(self, "data_source", "") == "ANGEL":
            token = ANGEL_TOKEN_BACK[token]          # Angel's BSE index token -> the app's ("1" = SENSEX)
        ltp    = message.get("last_traded_price",       0)/100
        oi     = message.get("open_interest",            0)
        vol    = message.get("volume_trade_for_the_day", 0)
        close  = message.get("closed_price",             0)/100
        high   = message.get("high_price_of_the_day",    0)/100
        low    = message.get("low_price_of_the_day",     0)/100
        open_p = message.get("open_price_of_the_day",    0)/100
        chg    = round(((ltp-close)/close*100),2) if close else 0

        now_str = datetime.now().strftime("%H:%M:%S")

        with self.lock:
            curr = self.live_data.get(token, {})
            # Rolling fallback in case exchange high/low is not yet published
            r_high  = max(curr.get("high", ltp), ltp, high)
            r_low_c = curr.get("low", ltp)
            r_low   = min(filter(lambda x: x>0, [r_low_c, ltp, low if low>0 else ltp])) if ltp>0 else 0
            r_close = close if close>0 else curr.get("close", ltp)
            r_open  = open_p if open_p>0 else curr.get("open", ltp)

            # Today's traded range, used by the setups. Before the first trade of the day the
            # feed still carries yesterday's close and high/low; those must never count as a
            # sweep or an entry. A tick counts only when the exchange says its last trade was
            # today after 09:15 (or, if the feed gives no trade time, when the price has moved
            # during market hours).
            today_s = datetime.now().strftime("%Y-%m-%d")
            if curr.get("s_date") != today_s:
                s_live, s_high, s_low = False, 0.0, 0.0
            else:
                s_live, s_high, s_low = curr.get("s_live", False), curr.get("s_high", 0.0), curr.get("s_low", 0.0)
            traded_now = traded_today_tick(message, ltp, curr.get("ltp", 0) if curr.get("s_date") == today_s else 0)
            if traded_now and ltp > 0:
                # built from traded prices only (AJ, 22 Dec): at 09:15 the packet's day high / low
                # can still be yesterday's or the pre-open's, which made fake sweeps and instant
                # BUYs at 09:15:00 with an SL that was not a real LL
                hi_c = [ltp] + ([s_high] if s_high > 0 else [])
                lo_c = [ltp] + ([s_low] if s_low > 0 else [])
                s_high, s_low, s_live = max(hi_c), min(lo_c), True
            elif s_live and ltp > 0:
                s_high, s_low = max(s_high, ltp), min(s_low, ltp) if s_low > 0 else ltp
            # The exchange's own day high / low (in the packet) once the session is a few
            # minutes old: by then it is today's, and it holds the lows and highs traded before
            # this app started (a restart or deploy mid-session) or between two feed updates.
            # Before (AJ, 28 Dec) LL only counted the prices this app saw itself, so after a
            # restart it showed the low since the restart, not the day's low.
            if s_live and session_range_ok(message, ltp, low, high):
                s_low = min(s_low, low) if s_low > 0 else low
                s_high = max(s_high, high)

            best_bid = 0.0
            best_ask = 0.0
            b5_buy = message.get("best_5_buy_data")
            if b5_buy and isinstance(b5_buy, list) and len(b5_buy) > 0:
                best_bid = float(b5_buy[0].get("price", 0) or 0) / 100.0
            elif "buy_price" in message:
                best_bid = float(message.get("buy_price", 0) or 0) / 100.0
            elif "bid" in message:
                best_bid = float(message.get("bid", 0) or 0)

            b5_sell = message.get("best_5_sell_data")
            if b5_sell and isinstance(b5_sell, list) and len(b5_sell) > 0:
                best_ask = float(b5_sell[0].get("price", 0) or 0) / 100.0
            elif "sell_price" in message:
                best_ask = float(message.get("sell_price", 0) or 0) / 100.0
            elif "ask" in message:
                best_ask = float(message.get("ask", 0) or 0)

            self.live_data[token] = {
                "s_date": today_s, "s_live": s_live, "s_high": s_high, "s_low": s_low,
                "ltp":   ltp,
                "bid":   best_bid if best_bid > 0 else curr.get("bid", 0.0),
                "ask":   best_ask if best_ask > 0 else curr.get("ask", 0.0),
                "oi":    oi,
                "vol":   vol,
                "chg":   chg,
                "high":  r_high,
                "low":   r_low,
                "close": r_close,
                "open":  r_open,
                "time":  now_str,
                "ts":    self._last_real_tick,      # when this contract last ticked (contract_stale)
            }

            # Strike levels come only from the official daily candles (fetch_and_map_all_strikes),
            # never from ticks.

            for sym,stok in self.spot_token.items():
                if token==stok:
                    prev = self.spot_price.get(sym, 0)
                    if prev > 0:
                        self.spot_prev_price[sym] = prev
                    self.spot_price[sym] = ltp
                    self.spot_ohlc[sym]  = {"high": r_high, "low": r_low, "close": r_close, "open": r_open}
                    sp_piv = calc_fib_pivots(r_high, r_low, r_close)
                    if sp_piv:
                        self.spot_pivots[sym] = sp_piv
                        self.spot_zone[sym]   = get_pivot_zone(ltp, sp_piv)

                    # ── Live 15M & 1H timeframe candle tracking ──────────
                    now_dt = datetime.now()
                    b_15m = (now_dt.hour, now_dt.minute // 15)
                    b_1h  = now_dt.hour

                    sc = self.spot_candles.setdefault(sym, {
                        "15m": {"bucket": b_15m, "open": ltp, "high": ltp, "low": ltp, "close": ltp},
                        "1h":  {"bucket": b_1h,  "open": ltp, "high": ltp, "low": ltp, "close": ltp}
                    })

                    c15 = sc["15m"]
                    if c15["bucket"] != b_15m:
                        if c15["high"] > 0 and c15["low"] > 0:
                            # 15M candle completed: store in candle history for liquidity sweep checks
                            sc.setdefault("history_15m", []).append({
                                "bucket": c15["bucket"],
                                "open": round(c15["open"], 2),
                                "high": round(c15["high"], 2),
                                "low": round(c15["low"], 2),
                                "close": round(c15["close"], 2),
                            })
                            # Keep last 50 completed candles
                            if len(sc["history_15m"]) > 50:
                                sc["history_15m"] = sc["history_15m"][-50:]
                        c15["open"] = c15["high"] = c15["low"] = c15["close"] = ltp
                        c15["bucket"] = b_15m
                    else:
                        c15["high"]  = max(c15["high"], ltp)
                        c15["low"]   = min(c15["low"], ltp) if c15["low"] > 0 else ltp
                        c15["close"] = ltp

                    c1h = sc["1h"]
                    if c1h["bucket"] != b_1h:
                        if c1h["high"] > 0 and c1h["low"] > 0:
                            # 1H candle completed: store in candle history
                            sc.setdefault("history_1h", []).append({
                                "bucket": c1h["bucket"],
                                "open": round(c1h["open"], 2),
                                "high": round(c1h["high"], 2),
                                "low": round(c1h["low"], 2),
                                "close": round(c1h["close"], 2),
                            })
                            if len(sc["history_1h"]) > 24:
                                sc["history_1h"] = sc["history_1h"][-24:]
                        c1h["open"] = c1h["high"] = c1h["low"] = c1h["close"] = ltp
                        c1h["bucket"] = b_1h
                    else:
                        c1h["high"]  = max(c1h["high"], ltp)
                        c1h["low"]   = min(c1h["low"], ltp) if c1h["low"] > 0 else ltp
                        c1h["close"] = ltp

    def on_open(self, wsapp):
        self._is_connected = True
        self._last_tick_time = time.time()
        print("[WS] ✅ WebSocket connected! Subscribing tokens in batches...")
        total_tokens = 0
        # Angel One numbers BSE differently (bse_fo = 4, SENSEX spot 99919000): translated here
        lists = angel_token_list(self.token_list) if getattr(self, "data_source", "") == "ANGEL" else self.token_list
        for item in lists:
            tokens = item.get("tokens", [])
            extype = item.get("exchangeType", 2)
            total_tokens += len(tokens)
            chunk_size = 50
            for i in range(0, len(tokens), chunk_size):
                chunk = tokens[i:i + chunk_size]
                try:
                    self.sws.subscribe("oc001", 3, [{"exchangeType": extype, "tokens": chunk}])
                    time.sleep(0.05)
                except Exception as e:
                    print(f"[WS] Subscription error for chunk: {e}")
        print(f"[WS] ✅ Subscribed to {total_tokens} tokens across {len(self.token_list)} exchange types.")
        if self.status_cb:
            try: self.status_cb(f"● LIVE WS Connected ({total_tokens} tokens)", "#3fb950")
            except Exception: pass
        if not is_live_market_open():
            # Market closed: the socket sends nothing, so show the last traded prices instead
            threading.Thread(target=self.seed_closed_prices, daemon=True).start()

    def _closed_from_candles(self, ad, seg, ids):
        """{security id: {"last_price", "ohlc"}} from the last daily candle of each contract."""
        # options first, then the future (Crude's price at the top comes from its MCX future)
        insts = {"IDX_I": ("INDEX",), "NSE_FNO": ("OPTIDX", "FUTIDX"), "BSE_FNO": ("OPTIDX", "FUTIDX"),
                 "MCX_COMM": ("OPTFUT", "FUTCOM")}.get(seg, ("OPTIDX",))
        out = {}
        for sid in ids:
            bars = []
            for inst in insts:
                try:
                    bars = ad.daily_candles(sid, segment=seg, instrument=inst, days=12)
                except Exception:
                    bars = []
                if bars:
                    break
            if bars:
                d, o, h, l, c = bars[-1]
                prev = bars[-2][4] if len(bars) > 1 else c
                out[str(sid)] = {"last_price": c, "ohlc": {"open": o, "high": h, "low": l, "close": prev}}
            time.sleep(0.25)                             # historical API: a few requests a second
        return out

    def seed_closed_prices(self):
        """Market closed (night, weekend, holiday): one Dhan quote request for every subscribed
        token, fed in like ticks so the watchlist, spot and strikes show the last prices.
        Their trade time is left at 0, so they never count as today's trading (no setups, no
        entries; entries are also blocked outside market hours)."""
        self.closed_note = "loading last prices"
        try:
            import dhan_data as _dd
            ad = _dhan_data_login()
        except Exception as e:
            self.closed_note = f"Dhan login: {str(e)[:100]}"
            print(f"[CLOSED] Last prices not loaded ({self.closed_note})")
            return
        req, back = {}, {}
        for item in self.token_list:
            et = item.get("exchangeType", 2)
            for t in item.get("tokens", []):
                t = str(t)
                if t in _dd.ANGEL_INDEX_TO_DHAN:
                    seg, sid = "IDX_I", _dd.ANGEL_INDEX_TO_DHAN[t]
                else:
                    seg, sid = _dd.EXCHANGE_TYPE_TO_SEG.get(et, "NSE_FNO"), t
                try:
                    req.setdefault(seg, []).append(int(sid))
                except ValueError:
                    continue
                back[(seg, str(sid))] = t
        n = 0
        segs = list(req.items())
        for i, (seg, ids) in enumerate(segs):
            for j in range(0, len(ids), 900):            # Dhan: up to 1000 instruments a request
                if n or j:
                    time.sleep(1.1)                      # quote API: 1 request a second
                data, why = {}, ""
                # full quote first (last price + day OHLC + OI); the plain last price if it is refused
                for kind in ("quote", "ltp", "quote"):
                    try:
                        r = ad._http.post(f"https://api.dhan.co/v2/marketfeed/{kind}", json={seg: ids[j:j + 900]},
                                          headers=ad._headers(), timeout=15)
                        try:
                            data = ((r.json() or {}).get("data") or {}).get(seg) or {}
                        except ValueError:
                            data = {}
                        if data:
                            break
                        why = f"{kind} HTTP {r.status_code} {r.text[:140]!r}"
                    except Exception as e:
                        why = f"{kind}: {str(e)[:100]}"
                    time.sleep(2.5)                      # 429 / busy: wait and try again
                if not data:
                    # Dhan's quote service is often down when the market is closed (HTTP 502 on
                    # weekends): take each contract's last daily candle from the historical API
                    data = self._closed_from_candles(ad, seg, ids[j:j + 900])
                if not data:
                    self.closed_note = f"{seg}: {why}"
                    print(f"[CLOSED] Last prices for {seg} not loaded: {why}")
                    continue
                for sid, q in data.items():
                    tok = back.get((seg, str(sid)))
                    if not tok or not isinstance(q, dict):
                        continue
                    ohlc = q.get("ohlc") or {}
                    lp = float(q.get("last_price") or 0)
                    if lp <= 0:
                        continue
                    tick = {"token": tok, "source": "DHAN_CLOSED", "last_traded_price": lp * 100,
                            "closed_price": float(ohlc.get("close") or 0) * 100,
                            "open_price_of_the_day": float(ohlc.get("open") or 0) * 100,
                            "high_price_of_the_day": float(ohlc.get("high") or 0) * 100,
                            "low_price_of_the_day": float(ohlc.get("low") or 0) * 100,
                            "open_interest": int(q.get("oi") or 0),
                            "volume_trade_for_the_day": int(q.get("volume") or 0),
                            "last_traded_timestamp": 0}
                    try:
                        self._on_data_impl(None, tick)
                        n += 1
                    except Exception as e:
                        print(f"[CLOSED] tick {tok}: {str(e)[:80]}")
        if n or not getattr(self, "closed_note", "").startswith(("NSE", "IDX", "MCX", "BSE")):
            self.closed_note = f"last prices loaded for {n} of {len(back)} contracts"
        print(f"[CLOSED] Market closed: {self.closed_note}")
        if self.status_cb and n:
            try: self.status_cb(f"● Market closed: showing last prices ({n} contracts)", "#d29922")
            except Exception: pass

    def on_error(self, wsapp, error, gen=None):
        print(f"[WS] ⚠️ Error: {error}")
        self._is_connected = False
        self._schedule_reconnect(reason=f"error: {error}", gen=gen)

    def on_close(self, wsapp, gen=None):
        print("[WS] ⚠️ Connection closed.")
        self._is_connected = False
        self._schedule_reconnect(reason="socket closed", gen=gen)

    def _ws_session_open(self, dt: datetime = None) -> bool:
        """True while the exchange of the running feed is in session (watchdog only forces reconnects then)."""
        dt = dt or datetime.now()
        if os.getenv("FORCE_MARKET_OPEN") == "1":
            return True
        if dt.weekday() >= 5:
            return False
        st = session_times(getattr(self, "exchange", "NFO"), dt.date())
        return st["open"] <= dt.time() <= st["close"]

    def _make_socket(self, src):
        """A Dhan or Angel One WebSocket (same callbacks either way)."""
        if src == "DHAN" and os.getenv("PIVOT_FEED_HUB"):
            # NIFTY and Crude share the dashboard's one Dhan socket (feed_hub.py, AJ 28 Dec)
            from feed_hub import HubFeed
            return HubFeed(os.getenv("PIVOT_FEED_HUB"), name=(os.getenv("PIVOT_SYMBOL") or "NIFTY") + " engine")
        if src == "DHAN":
            ad = _dhan_data_login()
            h = ad._headers()
            return DhanFeed(ad.creds.get("DHAN_CLIENT_ID", ""), h.get("access-token", ""))
        if os.getenv("PIVOT_ANGEL_HUB"):
            # every symbol shares the dashboard's one Angel One socket: Angel refuses more than a few
            # per account (429 "Connection Limit Exceeded", AJ 29 Dec)
            from feed_hub import HubFeed
            return HubFeed(os.getenv("PIVOT_ANGEL_HUB"), name=(os.getenv("PIVOT_SYMBOL") or "NIFTY") + " engine")
        if Session.obj is None or not Session.feed_token:
            Session.login()
        return SmartWebSocketV2(Session.auth_token, API_KEY, CLIENT_ID, Session.feed_token, max_retry_attempt=0)

    def feed_fresh(self, now: float = None) -> bool:
        """False while the live feed is down in market hours: no price at all for FEED_STALE_S
        (the spot index ticks every second while the socket is up). The prices on screen are then
        the last ones before the drop, so setups, entries, targets and SL exits wait for the feed
        (a LIVE trade keeps its stop-loss order at the broker meanwhile)."""
        if not self._ws_session_open():
            return True
        last = getattr(self, "_last_real_tick", 0.0)
        return bool(last) and ((now or time.time()) - last) <= FEED_STALE_S

    def _new_ws(self):
        """
        Build the live-price socket of the current source (Dhan or Angel) whose callbacks only
        act while it is the CURRENT socket. Late close/error events from a socket we already
        replaced are ignored, so they can no longer tear down the healthy replacement.
        """
        self._ws_gen = getattr(self, "_ws_gen", 0) + 1
        gen = self._ws_gen
        self._dhan_got_tick = False          # set by the first Dhan price on this socket
        try:
            sws = self._make_socket(self.data_source)
        except Exception as e:
            if self.data_source != "DHAN":
                raise
            self._dhan_failed(f"login: {e}")
            sws = self._make_socket(self.data_source)

        def _cur():
            return gen == self._ws_gen and self.running

        def _open(wsapp):
            if _cur():
                self._ws_fail_count = 0
                self.on_open(wsapp)

        def _data(wsapp, message):
            if gen == self._ws_gen:
                self.on_data(wsapp, message)

        def _err(wsapp, error=None, *a):
            if _cur():
                self.on_error(wsapp, error, gen=gen)

        def _close(wsapp, *a):
            if _cur():
                self.on_close(wsapp, gen=gen)

        sws.on_open, sws.on_data, sws.on_error, sws.on_close = _open, _data, _err, _close

        def _run():
            try:
                sws.connect()
            except Exception as e:
                print(f"[WS] connect() raised: {e}")
            # run_forever returned: if this is still the live socket, the link is gone
            if _cur():
                self._is_connected = False
                self._schedule_reconnect(reason="connect loop ended", gen=gen)

        threading.Thread(target=_run, daemon=True).start()
        return sws

    def _dhan_plan_ok(self) -> bool:
        """Ask Dhan for one price over REST before opening its WebSocket: with no Data APIs plan
        it answers 806 / DH-902 at once, and Angel takes over without a reconnect loop."""
        try:
            ad = _dhan_data_login()
            r = ad._http.post("https://api.dhan.co/v2/marketfeed/ltp", json={"IDX_I": [13]},
                              headers=ad._headers(), timeout=8)
            txt = r.text[:300]
            if is_dhan_plan_error(txt) or r.status_code in (401, 403):
                self._dhan_failed(f"no Data APIs plan ({txt[:120]})")
                return False
        except Exception as e:
            if is_dhan_plan_error(e) or "login" in str(e).lower():
                self._dhan_failed(e)
                return False
        return True

    def _dhan_failed(self, why):
        """Dhan's feed cannot be used (no Data APIs plan, login refused, or it kept failing):
        Angel One's WebSocket takes over until the feed is restarted."""
        self.dhan_error = str(why)[:300]
        if self.data_source == "DHAN" and not angel_backup_allowed():
            # the cloud server cannot reach Angel One: switching would leave no prices at all,
            # so keep reconnecting to Dhan (fresh login every 3rd try, waits up to 30 s)
            print(f"[FEED] Dhan live feed failing ({self.dhan_error}): no Angel backup here, retrying Dhan")
            self._ws_fail_count = 0
            self._dhan_drops = 0
            if self.status_cb:
                try: self.status_cb("⚠ Dhan feed dropped: reconnecting", "#f0883e")
                except Exception: pass
            return
        if self.data_source == "DHAN":
            print(f"[FEED] Dhan live feed unavailable ({self.dhan_error}) — Angel One WebSocket takes over")
            self.data_source = "ANGEL"
            self.dhan_backup_on = True
            self._ws_fail_count = 0
            if self.status_cb:
                try: self.status_cb("⚠ Dhan feed unavailable: using Angel One (backup)", "#f0883e")
                except Exception: pass

    def _schedule_reconnect(self, reason="", gen=None):
        if not self.running or getattr(self, "_switch_idle", False):
            return
        lk = self.__dict__.setdefault("_sched_lock", threading.Lock())
        with lk:
            # An event from a socket that was already replaced (gen is stale) must not
            # start another reconnect — checked under the lock to avoid a check-then-act race.
            if gen is not None and gen != getattr(self, "_ws_gen", 0):
                return
            if getattr(self, "_reconnect_pending", False):
                return   # one reconnect at a time; duplicate error+close events collapse here
            self._reconnect_pending = True
        threading.Thread(target=self._reconnect_ws, args=(reason,), daemon=True).start()

    def _reconnect_ws(self, reason=""):
        try:
            with self._ws_reconnect_lock:
                if not self.running:
                    return
                fails = getattr(self, "_ws_fail_count", 0)
                if self.data_source == "DHAN" and not getattr(self, "_dhan_got_tick", False):
                    # Dhan accepts the socket and then drops it when the account has no Data
                    # APIs plan: count drops with no price in between (a connect resets fails)
                    self._dhan_drops = getattr(self, "_dhan_drops", 0) + 1
                if self.data_source == "ANGEL" and getattr(self, "dhan_backup_on", False) \
                        and fails + 1 >= DHAN_FAILOVER_FAILS:
                    # the Angel backup keeps failing too: go back to Dhan rather than stay stuck
                    print("[FEED] Angel One backup not connecting: back to the Dhan WebSocket")
                    self.data_source = "DHAN"
                    self.dhan_backup_on = False
                    self._dhan_drops = 0
                    self._dhan_got_tick = False
                    fails = 0
                elif self.data_source == "DHAN" and (fails + 1 >= DHAN_FAILOVER_FAILS or is_dhan_plan_error(reason)
                                                   or getattr(self, "_dhan_drops", 0) >= DHAN_FAILOVER_FAILS):
                    self._dhan_failed(reason)
                    fails = 0
                # Back-off: 2s, 4s, 8s ... capped at 30s; 30s at once when Angel refuses the socket
                # for too many connections (429): retrying sooner only keeps the limit hit
                delay = min(2 ** (fails + 1), 30)
                if "429" in str(reason) or "connection limit" in str(reason).lower():
                    delay = 30
                since = time.time() - self._last_reconnect_time
                if since < delay:
                    time.sleep(delay - since)
                if not self.running or getattr(self, "_switch_idle", False):
                    return
                self._last_reconnect_time = time.time()
                self._ws_fail_count = fails + 1
                print(f"[WS] 🔄 Auto-reconnecting {self.data_source} WebSocket ({reason}) — attempt {self._ws_fail_count}...")
                if self.status_cb:
                    if is_live_market_open():
                        msg = f"🔄 Live feed dropped, reconnecting (try {self._ws_fail_count}): {reason}"
                    else:
                        msg = (f"🔄 Market closed: live feed reconnecting (try {self._ws_fail_count}). "
                               "No trades affected; last prices stay on screen")
                    try: self.status_cb(msg, "#f0883e")
                    except Exception: pass

                old = self.sws
                self._ws_gen = getattr(self, "_ws_gen", 0) + 1   # invalidate old socket's callbacks first
                try:
                    if old:
                        old.close_connection()
                except Exception:
                    pass

                # Every 3rd failed attempt, refresh the login: an expired token makes every
                # reconnect fail until the session is renewed.
                if self._ws_fail_count % 3 == 0:
                    try:
                        if self.data_source == "DHAN":
                            print("[WS] 🔑 Refreshing the Dhan session before reconnect...")
                            _DHAN_DATA["ad"] = None
                        elif os.getenv("PIVOT_ANGEL_HUB"):
                            pass     # the shared Angel socket's hub refreshes its own login
                        else:
                            print("[WS] 🔑 Refreshing Angel One session before reconnect...")
                            Session.login()
                    except Exception as le:
                        print(f"[WS] Session refresh failed: {le}")

                self._last_tick_time = time.time()
                try:
                    self.sws = self._new_ws()
                    print("[WS] 🚀 Reconnect thread spawned.")
                except Exception as e:
                    print(f"[WS] Reconnection attempt failed: {e}")
        finally:
            self._reconnect_pending = False

    def _open_option_trades(self) -> bool:
        """An option trade is still open here (paper tracker, or a broker position)."""
        try:
            if self.forward_tracker.get_active_trades():
                return True
        except Exception:
            return True               # cannot tell: keep the prices flowing
        try:
            eng = live_order_manager.engine
            if any(p.get("state") in ("OPENING", "OPEN", "CLOSING") for p in eng.positions.values()):
                return True
        except Exception:
            pass
        return False

    def options_idle(self) -> bool:
        """Options trading switched OFF (Settings -> Orders) and no option trade open: this scanner
        keeps no live-price connection (AJ, 29 Dec). An open trade keeps it until the trade closes."""
        try:
            import trading_switches
            if trading_switches.options_on():
                return False
        except Exception:
            return False
        return not self._open_option_trades()

    def _apply_options_switch(self) -> bool:
        """Close or reopen the live-price connection when the Options switch (or the last open
        trade) changes it. True while idle."""
        idle = self.options_idle()
        if idle == getattr(self, "_switch_idle", False):
            return idle
        self._switch_idle = idle
        if idle:
            print("[FEED] Options trading OFF and no open option trade: live-price connection closed")
            self._close_ws()
            self.sws = None
            self._is_connected = False
            if self.status_cb:
                try: self.status_cb("⏸ Options trading OFF: no new entries, live prices off", "#d29922")
                except Exception: pass
        else:
            print("[FEED] Options trading ON (or a trade is open): live-price connection opening")
            self._last_tick_time = time.time()
            self._ws_fail_count = 0
            self._reconnect_pending = False
            try:
                self.sws = self._new_ws()
            except Exception as e:
                print(f"[FEED] connect failed ({e}): the reconnect takes over")
                self._schedule_reconnect(reason=f"switch on: {e}")
        return idle

    def open_trade_contracts(self, symbol: str = None, exchange: str = None) -> dict:
        """{token: meta} of this engine's open trades (paper tracker and broker positions) on its
        symbol and exchange, in token_to_meta's shape."""
        symbol = str(symbol or (self._prep_args[1] if getattr(self, "_prep_args", None) else "")).upper()
        exchange = str(exchange or getattr(self, "exchange", "") or "").upper()
        trades = []
        try:
            trades += list(self.forward_tracker.get_active_trades())
        except Exception:
            pass
        try:                          # broker positions too (a manual order on any strike)
            for p in live_order_manager.engine.positions.values():
                if p.get("state") in ("OPENING", "OPEN", "CLOSING"):
                    i = p.get("inst") or {}
                    trades.append({"Token": i.get("token"), "Symbol": i.get("symbol"), "Exchange": i.get("exchange"),
                                   "Strike": i.get("strike"), "Type": i.get("opt_type"), "Expiry": i.get("expiry")})
        except Exception:
            pass
        out = {}
        for t in trades:
            tok = str(t.get("Token", "") or "").strip()
            if not tok or str(t.get("Symbol", "") or "").upper() != symbol:
                continue
            ex = str(t.get("Exchange", "") or "").upper()
            if ex and exchange and ex != exchange:
                continue
            try:
                strike = int(float(t.get("Strike", 0) or 0))
            except (TypeError, ValueError):
                continue
            ot = str(t.get("Type", "") or "").upper()
            if strike <= 0 or ot not in ("CE", "PE"):
                continue
            out[tok] = {"symbol": symbol, "strike": strike, "opt_type": ot,
                        "expiry": str(t.get("Expiry", "") or ""), "token": tok, "open_trade": True}
        return out

    def _ensure_open_trades_subscribed(self):
        """Watchdog step: a trade opened on a contract this scanner does not subscribe (a manual
        order, a strike dropped from today's focus, another expiry) gets its ticks within 5 s."""
        if not getattr(self, "_prep_args", None) or not self.token_list:
            return []
        exchange, symbol = self._prep_args[0], self._prep_args[1]
        added = []
        with self.lock:
            # new objects, never changed in place: the strike loop may be iterating the old ones
            metas = dict(self.token_to_meta)
            for tok, meta in self.open_trade_contracts(symbol, exchange).items():
                if tok in metas:
                    continue
                metas[tok] = meta
                added.append(tok)
            if not added:
                return []
            extype = EXCHANGE_CONFIG.get(exchange, EXCHANGE_CONFIG["NFO"])["exchange_type"]
            lists = [dict(item) for item in self.token_list]
            for item in lists:
                if item.get("exchangeType") == extype:
                    item["tokens"] = list(item.get("tokens", [])) + added
                    break
            else:
                lists.insert(0, {"exchangeType": extype, "tokens": list(added)})
            self.token_to_meta, self.token_list = metas, lists
        names = ", ".join(f"{metas[t]['strike']} {metas[t]['opt_type']}" for t in added)
        print(f"[WS] Open trade(s) not subscribed yet, adding: {names}")
        lst = [{"exchangeType": extype, "tokens": added}]
        try:
            if self.sws is not None and getattr(self, "_is_connected", False):
                self.sws.subscribe("oc001", 3, angel_token_list(lst) if getattr(self, "data_source", "") == "ANGEL" else lst)
        except Exception as e:
            print(f"[WS] subscribe for open trade(s) failed ({e}): next reconnect subscribes them")
        return added      # no levels needed: the strike loop exits an open trade without them

    def stale_open_contracts(self, now: float = None) -> list:
        """[(token, label, seconds silent)] for each open trade whose contract has had no price for
        CONTRACT_STALE_S while the feed itself ticks (other contracts or the spot): its SL and
        targets cannot act on a price that does not move. Empty outside market hours or while the
        whole feed is down (feed_fresh covers that)."""
        now = now or time.time()
        if not self._ws_session_open() or not self.feed_fresh(now):
            return []
        try:
            trades = self.forward_tracker.get_active_trades()
        except Exception:
            return []
        out, seen = [], set()
        with self.lock:
            for t in trades:
                tok = str(t.get("Token", "") or "")
                if not tok or tok in seen:
                    continue
                seen.add(tok)
                d = self.live_data.get(tok) or {}
                last = float(d.get("ts") or 0) or getattr(self, "_feed_started", 0.0)
                if last and now - last > CONTRACT_STALE_S:
                    label = f"{t.get('Symbol', '')} {t.get('Strike', '')} {t.get('Type', '')}".strip()
                    out.append((tok, label, int(now - last)))
        return out

    def _check_open_contracts(self):
        """Watchdog step: an open trade's contract went silent while the feed ticks: say so on the
        page and log, and resubscribe (reconnect) at most every 5 minutes."""
        stale = self.stale_open_contracts()
        key = tuple(sorted(t for t, _, _ in stale))
        if not stale:
            if getattr(self, "_stale_key", ()):
                print("[FEED] Every open trade's contract is ticking again")
                if self.status_cb:
                    try: self.status_cb("● Live prices: every open trade's contract is ticking", "#3fb950")
                    except Exception: pass
            self._stale_key = ()
            return
        names = ", ".join(f"{lbl} ({secs // 60}m)" for _, lbl, secs in stale[:4])
        if key != getattr(self, "_stale_key", ()):
            self._stale_key = key
            print(f"[FEED] ⚠️ No live price for open trade(s): {names}. Their SL and targets cannot act "
                  "until prices arrive; resubscribing")
            if self.status_cb:
                try: self.status_cb(f"⚠ No live price for open trade: {names}. SL / targets wait; resubscribing",
                                    "#f0883e")
                except Exception: pass
        now = time.time()
        if now - getattr(self, "_stale_resub_at", 0.0) >= 300:
            self._stale_resub_at = now
            self._schedule_reconnect(reason="open trade's contract has no live price")

    def _ws_watchdog_loop(self):
        while self.running:
            time.sleep(5)
            if not self.running:
                break
            if not self.token_list:
                continue
            if self._apply_options_switch():
                continue              # Options trading OFF: no connection to watch
            try:
                self._ensure_open_trades_subscribed()
                self._check_open_contracts()
            except Exception as e:
                print(f"[WS WATCHDOG] open-trade price check: {e}")
            now = time.time()
            no_tick = now - self._last_tick_time
            last_pong = getattr(self.sws, "last_pong_timestamp", None) if self.sws else None
            pong_age = (now - last_pong) if last_pong else None
            if self._ws_session_open():
                # In session the spot index ticks every second: 30s of silence = dead feed
                if no_tick > 30.0:
                    print(f"[WS WATCHDOG] ⚠️ No ticks for {int(no_tick)}s in market hours. Reconnecting...")
                    self._schedule_reconnect(reason="watchdog stalled ticks")
            else:
                # Outside session no ticks is normal; only reconnect if heartbeat is dead too
                if pong_age is not None and pong_age > 60.0 and no_tick > 60.0:
                    print(f"[WS WATCHDOG] ⚠️ Heartbeat lost ({int(pong_age)}s). Reconnecting...")
                    self._schedule_reconnect(reason="watchdog heartbeat lost")

    def start_ws(self):
        """Start the live prices: Dhan's WebSocket (default; Angel One's takes over when Dhan
        fails) or Angel One's WebSocket."""
        self._last_tick_time = time.time()
        self._ws_fail_count = 0
        self._reconnect_pending = False
        self.dhan_backup_on = False
        self._dhan_drops = 0
        self._dhan_got_tick = False
        self.data_source = get_live_source()
        self._feed_started = time.time()
        if self.data_source == "DHAN":
            self._dhan_plan_ok()           # no Data APIs plan -> Angel at once
        self._switch_idle = self.options_idle()
        if self._switch_idle:
            # Options trading OFF: the scanner runs (levels, setups on screen) with no connection
            print("[FEED] Options trading OFF: no live-price connection (switch it on in Settings -> Orders)")
            self.sws = None
        else:
            print(f"[FEED] Live prices from the {self.data_source.title()} WebSocket")
            self.sws = self._new_ws()
        if not self._ws_watchdog_thread or not self._ws_watchdog_thread.is_alive():
            self._ws_watchdog_thread = threading.Thread(target=self._ws_watchdog_loop, daemon=True)
            self._ws_watchdog_thread.start()

    def _close_ws(self):
        self._ws_gen = getattr(self, "_ws_gen", 0) + 1   # late events of the old socket are ignored
        try:
            if self.sws: self.sws.close_connection()
        except Exception: pass

    def stop_ws(self):
        self.running = False
        self._close_ws()

    def restart_live_feed(self):
        """Switch the running feed to the live source now selected (get_live_source)."""
        if not self.running:
            return
        self._close_ws()
        self.start_ws()

    def setup_sheet(self, symbol, strikes):
        """Set up Google Sheet with 21 columns including all Fibonacci Pivots on both CE and PE."""
        gc          = get_gspread_client()
        spreadsheet = gc.open_by_key(SPREADSHEET_ID)
        if SHEET_SUFFIX.strip():
            # second instance (Crude Oil): its own scanner tab, the first tab stays NIFTY's
            _title = sheet_tab(f"{symbol} Scanner")
            ws = next((x for x in spreadsheet.worksheets() if x.title == _title), None)
            if ws is None:
                ws = spreadsheet.add_worksheet(title=_title, rows=200, cols=26)
        else:
            ws = spreadsheet.get_worksheet(0)

        # Rename sheet tab if needed
        try:
            if not SHEET_SUFFIX.strip() and ws.title != f"{symbol} Scanner":
                # update_title also renames the local worksheet object: writes go to the tab's
                # range by its title, so a stale title fails with "Unable to parse range"
                ws.update_title(f"{symbol} Scanner")
        except Exception as e:
            print(f"Sheet rename note: {e}")

        self.ws = ws
        self._spreadsheet = spreadsheet

        # One-time fresh start: wipe every tab once (old forward-test / order data was inaccurate).
        # The marker is shared by every instance (BASE_DIR), and a second instance (Crude, its own
        # data folder) never wipes: on 21 Dec the Crude engine's first start cleared NIFTY's tabs.
        _reset_marker = os.path.join(BASE_DIR, ".sheet_reset_done")
        _reset_tag = "fresh_20261007"
        try:
            _done = open(_reset_marker).read().strip() if os.path.exists(_reset_marker) else ""
        except Exception:
            _done = ""
        if _done != _reset_tag and not SHEET_SUFFIX.strip() and DATA_DIR == BASE_DIR:
            try:
                for _s in spreadsheet.worksheets():
                    _s.clear()
                with open(_reset_marker, "w") as _f:
                    _f.write(_reset_tag)
                print("[Sheet] All tabs cleared for a fresh start")
            except Exception as _rst_err:
                print(f"[Sheet] fresh-start clear failed: {_rst_err}")

        col_headers = [
            "Expiry", "Type", "Strike", "LTP", "OI", "Volume", "Trading Zone", "Pivot P", "S1", "S2", "R1", "R2",
            "5M State", "LL / HH", "Signal", "SL", "T1", "T2", "T3", "Status", "Updated"
        ]

        row1 = [f"⚡ FIBONACCI PIVOT OPTION SCANNER | {symbol} | Connecting to Angel One WebSocket..."] + [""] * 21
        row2 = ["⏱️ 15-MIN INTRADAY: Initializing Fibonacci Pivot levels & Strike Selection..."] + [""] * 21
        row3 = ["⏳ 1-HOUR STRUCTURE: Initializing 1H Fibonacci Pivots & Structure Strikes..."] + [""] * 21
        row4 = ["🚨 REVERSAL STRATEGY: S2 Reclaim (BUY) & R2 Rejection (SELL) — Waiting for first data..."] + [""] * 21
        row5 = ["📊 OI SUMMARY: Waiting for data..."] + [""] * 21
        row6 = [""] * 22
        row7_ce_hdr  = ["📗 CALL (CE) SECTION — BUY ZONE ▲"] + [""] * 21
        row8_ce_cols = col_headers

        all_rows = [row1, row2, row3, row4, row5, row6, row7_ce_hdr, row8_ce_cols]
        ws.update(values=all_rows, range_name=f"A1:W{len(all_rows)}")

        # ── Background thread for formatting & Forward Test tab so START is instant ──
        def _setup_sheet_bg():
            try:
                from gspread_formatting import format_cell_ranges, CellFormat, Color, TextFormat, set_frozen
                banner_formats = [
                    ("A1:W1", CellFormat(backgroundColor=Color(0.05, 0.07, 0.11), textFormat=TextFormat(foregroundColor=Color(1, 0.84, 0), bold=True, fontSize=12), horizontalAlignment="LEFT")),
                    ("A2:W2", CellFormat(backgroundColor=Color(0.04, 0.18, 0.20), textFormat=TextFormat(foregroundColor=Color(0.3, 0.9, 0.8), bold=True, fontSize=10), horizontalAlignment="LEFT")),
                    ("A3:W3", CellFormat(backgroundColor=Color(0.12, 0.08, 0.24), textFormat=TextFormat(foregroundColor=Color(0.8, 0.6, 1.0), bold=True, fontSize=10), horizontalAlignment="LEFT")),
                    ("A4:W4", CellFormat(backgroundColor=Color(0.06, 0.14, 0.24), textFormat=TextFormat(foregroundColor=Color(0.48, 0.75, 1.0), bold=True, fontSize=10), horizontalAlignment="LEFT")),
                    ("A5:W5", CellFormat(backgroundColor=Color(0.08, 0.12, 0.08), textFormat=TextFormat(foregroundColor=Color(0.7, 1.0, 0.7), bold=True, fontSize=10), horizontalAlignment="LEFT")),
                    ("A7:W7", CellFormat(backgroundColor=Color(0.05, 0.22, 0.10), textFormat=TextFormat(foregroundColor=Color(0.4, 1.0, 0.5), bold=True, fontSize=10), horizontalAlignment="LEFT")),
                    ("A8:W8", CellFormat(backgroundColor=Color(0.13, 0.17, 0.23), textFormat=TextFormat(foregroundColor=Color(1, 1, 1), bold=True), horizontalAlignment="CENTER")),
                ]
                format_cell_ranges(ws, banner_formats)
                print("[BG] Header formatting applied (1 batch request)")

                # Forward Test sheet setup
                ft_ws = None
                for s in spreadsheet.worksheets():
                    if s.title == sheet_tab("Forward Test"):
                        ft_ws = s
                        break
                if not ft_ws:
                    ft_ws = spreadsheet.add_worksheet(title=sheet_tab("Forward Test"), rows=350, cols=24)
                elif ft_ws.col_count < 24:
                    try:
                        ft_ws.add_cols(24 - ft_ws.col_count)
                    except Exception:
                        pass

                try:
                    set_frozen(ft_ws, rows=2)
                except Exception:
                    pass

                # Dropdown validation on B2
                try:
                    req = {
                        "setDataValidation": {
                            "range": {"sheetId": ft_ws.id, "startRowIndex": 1, "endRowIndex": 2, "startColumnIndex": 1, "endColumnIndex": 2},
                            "rule": {
                                "condition": {
                                    "type": "ONE_OF_LIST",
                                    "values": [
                                        {"userEnteredValue": "ALL"},
                                        {"userEnteredValue": "15M Intraday"},
                                        {"userEnteredValue": "1H Structure"},
                                    ],
                                },
                                "inputMessage": "Select Timeframe to filter Forward Test trades (ALL, 15M, 1H)",
                                "showCustomUi": True,
                                "strict": False,
                            },
                        }
                    }
                    spreadsheet.batch_update({"requests": [req]})
                except Exception as dverr:
                    print(f"Data validation setup note: {dverr}")

                self.forward_test_sheet = ft_ws
                try:
                    dp_ws = None
                    for s in spreadsheet.worksheets():
                        if s.title == sheet_tab("Daily PnL"):
                            dp_ws = s
                            break
                    if not dp_ws:
                        dp_ws = spreadsheet.add_worksheet(title=sheet_tab("Daily PnL"), rows=400, cols=len(DAILY_PNL_HEADERS))
                    self.daily_pnl_sheet = dp_ws
                    self.side_sheets = {}
                    for _side in ("BUY", "SELL"):
                        _title = sheet_tab(f"{_side} Trades")
                        _ws = next((x for x in spreadsheet.worksheets() if x.title == _title), None)
                        if not _ws:
                            _ws = spreadsheet.add_worksheet(title=_title, rows=600, cols=len(SIDE_SHEET_HEADERS))
                        self.side_sheets[_side] = _ws
                except Exception as dperr:
                    print(f"[DAILY PNL] sheet setup note: {dperr}")
                self.sync_forward_test_to_sheet()
                self.backfill_abandoned_async()

                # Orders Log tab: mirror of live_orders_log.csv (rewritten from the CSV at start, then appended live)
                try:
                    ord_ws = None
                    for s in spreadsheet.worksheets():
                        if s.title == sheet_tab("Orders Log"):
                            ord_ws = s
                            break
                    if not ord_ws:
                        ord_ws = spreadsheet.add_worksheet(title=sheet_tab("Orders Log"), rows=1000, cols=12)
                    rows = []
                    try:
                        with open(ORDER_LOG_FILE, newline='') as f:
                            rows = [r for r in csv.reader(f) if r]
                    except Exception:
                        pass
                    if not rows:
                        rows = [['Timestamp', 'Mode', 'Symbol', 'Type', 'Strike', 'Token', 'Action',
                                 'Qty', 'Price', 'Order_ID', 'Status', 'Remark']]
                    with live_order_manager.sheet_lock:
                        live_order_manager.sheet_queue.clear()   # CSV already holds every queued row
                    ord_ws.clear()
                    if ord_ws.row_count < len(rows) + 200:
                        ord_ws.add_rows(len(rows) + 200 - ord_ws.row_count)
                    ord_ws.update(values=rows, range_name="A1")
                    try:
                        set_frozen(ord_ws, rows=1)
                        format_cell_ranges(ord_ws, [("A1:L1", CellFormat(
                            backgroundColor=Color(0.13, 0.17, 0.23),
                            textFormat=TextFormat(foregroundColor=Color(1, 1, 1), bold=True),
                            horizontalAlignment="CENTER"))])
                    except Exception:
                        pass
                    self.orders_sheet = ord_ws
                    print(f"✅ Orders Log worksheet ready ({len(rows) - 1} rows)")
                except Exception as ord_err:
                    print(f"[Orders Log] setup error: {ord_err}")
                print("✅ Forward Test worksheet ready with Timeframe Filter")

                # Multi-Symbol Tracker sheet setup removed as requested
                self.multi_symbol_sheet = None
            except Exception as bg_err:
                print(f"[BG Setup Error] {bg_err}")

        threading.Thread(target=_setup_sheet_bg, daemon=True).start()

    # ────────────────────────────────────────────────────────────────────────
    # MULTI-SYMBOL TRACKER & FORWARD TESTING ENGINE
    # ────────────────────────────────────────────────────────────────────────
    def _load_calculated_symbols_cache(self):
        try:
            if os.path.exists(MULTI_LEVELS_FILE):
                with open(MULTI_LEVELS_FILE, "r") as f:
                    self.calculated_symbols_cache = json.load(f)
        except Exception:
            self.calculated_symbols_cache = {}

    def _save_calculated_symbols_cache(self):
        try:
            with open(MULTI_LEVELS_FILE, "w") as f:
                json.dump(self.calculated_symbols_cache, f, indent=2)
        except Exception:
            pass

    def record_calculated_symbol(self, sym: str, exch: str, spot: float, step: int, lot: int,
                                 expiry: str, mtf_pivots: dict, focus: dict, pipeline_rows: list = None):
        """Records any calculated symbol and its levels into cache and syncs to Multi-Symbol Tracker sheet."""
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.calculated_symbols_cache[sym] = {
            "symbol": sym,
            "exchange": exch,
            "spot": spot,
            "step": step,
            "lot_size": lot,
            "expiry": expiry,
            "calculated_at": now_str,
            "mtf_pivots": mtf_pivots,
            "focus": focus,
            "pipeline_rows": pipeline_rows or []
        }
        self._save_calculated_symbols_cache()
        threading.Thread(target=self.sync_multi_symbol_sheet, daemon=True).start()

    def sync_multi_symbol_sheet(self):
        """Multi-Symbol sheet removed — no-op."""
        return

    # ────────────────────────────────────────────────────────────────────────
    # FORWARD TEST DASHBOARD — Google Sheets redesign with TIMEFRAME FILTER
    # Layout:
    #   Row 1   : Dashboard summary bar + Multi-timeframe PnL breakdown
    #   Row 2   : 🎯 Interactive TIMEFRAME FILTER toolbar (cell B2 dropdown)
    #   Row 3   : 🟡 ACTIVE TRADES section header (filtered)
    #   Row 4   : Column headers (including Timeframe)
    #   Row 5..n: Active trade rows (live PnL injected from memory)
    #   Row n+1 : Blank spacer
    #   Row n+2 : ✅ CLOSED TRADES section header (filtered)
    #   Row n+3 : Column headers
    #   Row n+4+: Closed rows (newest first, PnL color-coded)
    # ────────────────────────────────────────────────────────────────────────
    def sync_orders_to_sheet(self):
        """Append queued order-log rows to the "Orders Log" tab (background, throttled to 5s)."""
        if not self.orders_sheet or self._orders_sync_busy:
            return
        now_ts = time.time()
        if now_ts < getattr(self, '_quota_backoff_until', 0.0) or now_ts - self._last_orders_sync_ts < 5.0:
            return
        with live_order_manager.sheet_lock:
            if not live_order_manager.sheet_queue:
                return
            rows = list(live_order_manager.sheet_queue)
            live_order_manager.sheet_queue.clear()
        self._last_orders_sync_ts = now_ts
        self._orders_sync_busy = True

        def _bg():
            try:
                self.orders_sheet.append_rows(rows, value_input_option="USER_ENTERED")
            except Exception as e:
                print(f"[Orders Log] append failed, will retry: {e}")
                with live_order_manager.sheet_lock:
                    live_order_manager.sheet_queue[:0] = rows
                if "429" in str(e):
                    self._quota_backoff_until = time.time() + 60
            finally:
                self._orders_sync_busy = False
        threading.Thread(target=_bg, daemon=True).start()

    def catch_up_missed_entries(self, symbol: str, now: datetime = None, fetch_bars=None) -> list:
        """Late START (the app started after the open): every traded BUY strike's 1-minute candles
        from the open are replayed through the same StrategyStrikeState rules. A setup that
        already fired is added to the live trades at its entry price, with its SL and targets,
        then walked through the candles after the entry, so a trade that already hit its SL / T5
        is booked as closed and one still running carries on live from here.
        No broker order is sent for it: the price has already moved away from the entry.
        Returns the trades it recorded."""
        now = now or datetime.now()
        if not is_live_market_open(now) or now.time() >= eod_square_off_time():
            return []
        fetch_bars = fetch_bars or option_minute_bars
        day = now.strftime("%Y-%m-%d")
        tracker = self.forward_tracker
        daily_focus = self.daily_focus or {}
        f15 = self.focus_15m or daily_focus.get("15M", {}) or {}
        f1h = self.focus_1h or daily_focus.get("1H", {}) or {}
        f15_set = set(f15.get("all_4", []) + f15.get("all_6", []))
        f1h_set = set(f1h.get("all_4", []) + f1h.get("all_6", []))
        pairs = {(str(t), int(k)) for t, k in (daily_focus.get("focus_pairs") or []) if k}
        done = []
        for tok, meta in list(self.token_to_meta.items()):
            opt, stk, exp = meta.get("opt_type"), int(meta.get("strike") or 0), meta.get("expiry", "") or ""
            if opt not in ("CE", "PE") or not stk or (pairs and (opt, stk) not in pairs):
                continue
            tf = ("15M / 1H" if stk in f15_set and stk in f1h_set else
                  "15M Intraday" if stk in f15_set else "1H Structure" if stk in f1h_set else "")
            if not tf or not tracker.expiry_allowed(exp):
                continue
            if mapped_strikes_mgr and mapped_strikes_mgr.is_restricted_mode() \
                    and not mapped_strikes_mgr.is_strike_active(symbol, stk, opt):
                continue
            # the contract's levels by token, else by (type, strike, expiry) as the dashboard finds
            # them (AJ, 28 Dec: Crude 7550 / 7900 CE showed levels on the page, the catch-up had none)
            piv = (self.strike_pivots.get(str(tok)) or self.strike_pivots.get((opt, stk, exp))
                   or (self.strike_pivots.get((opt, stk)) if self.strike_pivots.get((opt, stk), {}).get("expiry", exp) == exp else None))
            redo, widen = None, False
            if tracker.has_trade_today(symbol, opt, stk, exp, "BUY", day):
                # an above-entry trade an earlier build gave SL S3, not the LL: fixed below, once the
                # candles are in. Nothing is removed unless the trade is put back.
                plan0 = above_entry_plan(piv, opt) if (piv and CATCH_UP_ABOVE_ENTRY) else None
                redo = tracker.find_s3_sl_trade(symbol, opt, stk, exp, plan0[1], plan0[2], day) \
                    if (plan0 and plan0[2] > 0) else None
                widen = False
                if not redo:
                    # an open BUY not past T1: its first SL becomes the whole LL (day low before the
                    # entry) when that is lower than the SL it has (AJ, 21 Dec)
                    redo = next((t for t in tracker.get_active_trades()
                                 if t.get('Action') == 'BUY' and t.get('Type') == opt
                                 and int(_safe_float(t.get('Strike', 0))) == stk
                                 and (t.get('Expiry', '') or '') == exp and not int(t.get('Target_Hit', 0) or 0)), None)
                    widen = True
                if not redo:
                    continue
            if not piv:
                if not getattr(self, "_cu_nolevel_logged", set()) >= {(opt, stk, exp)}:
                    self._cu_nolevel_logged = getattr(self, "_cu_nolevel_logged", set()) | {(opt, stk, exp)}
                    catch_up_log(f"[CATCH-UP] {opt} {stk} {exp}: no levels yet, caught up once they are in")
                continue
            try:
                bars = fetch_bars(symbol, exp, stk, opt, day, tok, getattr(self, "exchange", None))
            except Exception as e:
                catch_up_log(f"[CATCH-UP] {opt} {stk} {exp}: 1-min candles unavailable ({str(e)[:120]})")
                bars = []
            o_t = market_open_time()
            bars = [b for b in (bars or []) if b[0].strftime("%Y-%m-%d") == day
                    and o_t <= b[0].time() and b[0] <= now]
            if redo and redo.get('Status') == 'ACTIVE':
                # still open with SL S3: only the SL changes, to the LL (the trade stays as it is)
                e0 = _safe_float(redo.get('Entry_Price', 0))
                ll_sl = above_entry_sl(bars, len(bars) - 1, e0) if bars else 0.0
                for i0, b0 in enumerate(bars):
                    if b0[0].strftime('%H:%M:%S') >= str(redo.get('Entry_Time', '')):
                        ll_sl = above_entry_sl(bars, i0, e0)
                        break
                cur0 = _safe_float(redo.get('Initial_SL') or redo.get('SL', 0))
                if 0 < ll_sl < e0 and (not widen or ll_sl < cur0 - 0.001):
                    tracker.set_initial_sl(redo, ll_sl)
                continue
            if bars and bars[0][0].time() > _t_add(o_t, 60) and now.time() > _t_add(o_t, 75):
                catch_up_log(f"[CATCH-UP] {opt} {stk} {exp}: ⚠️ the 1-min candles start at {bars[0][0]:%H:%M}, "
                             f"not at the open {hhmm(o_t)}: not replayed (the morning is missing)")
                continue
            if not bars:
                # no candles: a strike whose live price is above its entry level still joins
                ltp = _safe_float((self.live_data.get(str(tok)) or {}).get("ltp", 0))
                if CATCH_UP_ABOVE_ENTRY and ltp > 0:
                    bars = [(now.replace(second=0, microsecond=0), ltp, ltp, ltp, ltp)]
                else:
                    continue
            st = StrategyStrikeState(opt, stk, expiry=exp, mode="BUY")
            fire_i, fire_px, _ = replay_buy_fire(st, bars, piv)
            note = CATCH_UP_NOTE
            if fire_i is None or not st.targets:
                catch_up_log(f"[CATCH-UP] {opt} {stk} {exp}: no setup fired in the candles "
                             f"{bars[0][0]:%H:%M}-{bars[-1][0]:%H:%M} (low {min(b[3] for b in bars)}, ends {st.state})")
                # no setup today: a strike already above its entry level joins from that price
                plan = above_entry_plan(piv, opt, bars[-1][4]) if CATCH_UP_ABOVE_ENTRY else None
                if not plan:
                    continue
                lvl, entry, s3_px, tg = plan
                # from the first minute that traded at/above the entry (the open when it opened above)
                _warm = _t_add(market_open_time(), ENTRY_WARMUP_MIN)     # not in the opening minute
                if str(getattr(self, "exchange", "") or ACTIVE_EXCHANGE).upper() in ABOVE_ENTRY_TOUCH_EXCHANGES:
                    # NIFTY (AJ, 22 Dec): only a minute that really traded AT the entry price counts;
                    # a strike that stayed above its entry gets no trade at a price it never had
                    fire_i = next((i for i, b in enumerate(bars) if b[0].time() >= _warm
                                   and b[3] <= entry <= b[2] and b[4] >= entry), None)
                else:
                    fire_i = next((i for i, b in enumerate(bars) if b[0].time() >= _warm
                                   and (b[4] >= entry or b[1] >= entry)), None)
                if fire_i is None:
                    continue
                sl_px = above_entry_sl(bars, fire_i, entry, s3_px)   # the LL, as the live setups
                t_fire = bars[fire_i][0]
                note = ABOVE_ENTRY_NOTE
                st.trigger_level = f"{lvl} (above entry)"
            else:
                t_fire = bars[fire_i][0]
                entry = round(fire_px or st.entry_price, 2)    # the price that traded when it fired
                tg = (list(st.targets) + [0.0] * 5)[:5]
                sl_px = st.entry_sl or st.sl
            if t_fire.time() >= eod_square_off_time():
                continue
            if redo and not tracker.drop_trade_rows({redo.get('Trade_ID')}, opt, stk, day):
                continue
            trade = tracker.log_entry(symbol, opt, stk, "BUY", entry, sl_px, *tg,
                                      opt_piv=piv, timeframe=tf, token=str(tok),
                                      exchange=getattr(self, "exchange", "NFO"), expiry=exp,
                                      levels=strike_levels_tf(stk, f15, f1h), place_order=False)
            if not trade:
                continue
            trade['Entry_Time'] = t_fire.strftime('%H:%M:%S')
            trade['Order_ID'] = note.format(t=t_fire.strftime('%H:%M'))
            trade['Entry_Reason'] = f"BUY {st.trigger_level or ''} Reclaim ({tf}) - caught up after START".replace("  ", " ")
            walk = dict(trade)
            res = replay_trade_bars(walk, bars[fire_i:], eod=trade_square_off_time(trade))
            if res:
                trade.update({k: res[k] for k in ('Trade_High', 'Trade_Low', 'Max_Pts', 'Target_Hit', 'SL', 'Exit_Price',
                                                  'Exit_Time', 'Exit_Reason', 'PnL_Pts', 'Live_PnL', 'Status') if k in res})
                tracker.close_replayed(trade)
                catch_up_log(f"⏪ [CATCH-UP] BUY {opt} {stk} {exp} [{tf}] {st.trigger_level or ''} @ {trade['Entry_Price']} SL {trade.get('Initial_SL') or trade['SL']} at {trade['Entry_Time']}: "
                      f"already closed, {trade['Exit_Reason']} @ {trade['Exit_Price']} | PnL {trade['PnL_Pts']:+.2f}")
            else:
                last = bars[-1][4]
                for k in ('Trade_High', 'Trade_Low', 'Target_Hit', 'SL', 'Status'):
                    if k in walk:
                        trade[k] = walk[k]
                trade['Current_Price'] = round(last, 2)
                trade['Live_PnL'] = trade['PnL_Pts'] = round(last - trade['Entry_Price'], 2)
                trade['Max_Pts'] = round(max(0.0, trade.get('Trade_High', entry) - entry), 2)
                tracker._update_trade_in_file(trade)
                tracker._save_snapshot()
                catch_up_log(f"⏪ [CATCH-UP] BUY {opt} {stk} {exp} [{tf}] {st.trigger_level or ''} @ {trade['Entry_Price']} SL {trade.get('Initial_SL') or trade['SL']} at {trade['Entry_Time']} added to live trades "
                      f"(SL {trade['SL']}, T1 {tg[0]}, now {last}) - no broker order")
            with self.lock:     # the live state picks the trade up (seed_state) instead of a fresh setup
                for key in ((opt, stk, exp, "BUY"), (opt, stk, exp), (opt, stk)):
                    self.strategy_states.pop(key, None)
            done.append(trade)
        if done:
            self._last_ft_sync_ts = 0.0
        return done

    def catch_up_contract(self, symbol, opt, stk, exp, levels=None, now=None, fetch_bars=None) -> dict:
        """One contract's catch-up, asked for by hand (AJ, 28 Dec: Crude 7550 / 7900 CE). Same
        replay as catch_up_missed_entries (1-minute candles from the open through the
        StrategyStrikeState rules), without the watchlist filters. levels: {"P", "S1", "S2", ...}
        when the app has none for it (P + S1 are enough: the rest follow the Fibonacci pivots).
        A trade it records is paper only (no broker order), marked CAUGHT UP. Returns
        {"result": "added" | "closed" | "none" | "skip", "why": ..., "trade": {...}}."""
        now = now or datetime.now()
        fetch_bars = fetch_bars or option_minute_bars
        day = now.strftime("%Y-%m-%d")
        opt, stk, exp = str(opt).upper(), int(stk), str(exp or "").upper()
        tracker = self.forward_tracker
        tok = next((t for t, m in self.token_to_meta.items() if m.get("opt_type") == opt
                    and int(m.get("strike") or 0) == stk and (m.get("expiry", "") or "") == exp), "")
        if tracker.has_trade_today(symbol, opt, stk, exp, "BUY", day):
            return {"result": "skip", "why": "already has a trade today"}
        piv = (self.strike_pivots.get(str(tok)) if tok else None) or self.strike_pivots.get((opt, stk, exp))
        if not piv and levels:
            g = {k.upper(): _safe_float(v) for k, v in levels.items()}
            p, s1 = g.get("P", 0), g.get("S1", 0)
            if p > s1 > 0:
                rng = (p - s1) / 0.382
                piv = {"P": p, "S1": s1, "S2": g.get("S2") or round(p - 0.618 * rng, 2), "S3": round(p - rng, 2),
                       "R1": round(p + 0.382 * rng, 2), "R2": round(p + 0.618 * rng, 2), "R3": round(p + rng, 2)}
        if not piv:
            return {"result": "skip", "why": "no levels for this contract"}
        try:
            bars = fetch_bars(symbol, exp, stk, opt, day, tok, getattr(self, "exchange", None))
        except Exception as e:
            return {"result": "skip", "why": f"1-min candles unavailable: {str(e)[:160]}"}
        o_t = market_open_time()
        bars = [b for b in (bars or []) if b[0].strftime("%Y-%m-%d") == day and o_t <= b[0].time() and b[0] <= now]
        if not bars:
            return {"result": "skip", "why": "no 1-min candles today"}
        if bars[0][0].time() > _t_add(o_t, 60) and now.time() > _t_add(o_t, 75):
            return {"result": "skip", "why": f"the 1-min candles start at {bars[0][0]:%H:%M}, not at the open "
                                             f"{hhmm(o_t)} (the morning is missing): not replayed"}
        st = StrategyStrikeState(opt, stk, expiry=exp, mode="BUY")
        fire_i, fire_px, steps = replay_buy_fire(st, bars, piv)
        if fire_i is None or not st.targets:
            return {"result": "none", "steps": steps[-12:],
                    "why": f"no setup fired {bars[0][0]:%H:%M}-{bars[-1][0]:%H:%M} (day low {min(b[3] for b in bars)}, "
                           f"S1 {piv.get('S1')}, S2 {piv.get('S2')}; ends {st.state}: {str(st.signal)[:120]})"}
        t_fire = bars[fire_i][0]
        entry = round(fire_px or st.entry_price, 2)    # the price that traded when it fired
        tg = (list(st.targets) + [0.0] * 5)[:5]
        sl_px = st.entry_sl or st.sl
        trade = tracker.log_entry(symbol, opt, stk, "BUY", entry, sl_px, *tg, opt_piv=piv,
                                  timeframe="15M / 1H", token=str(tok), exchange=getattr(self, "exchange", "NFO"),
                                  expiry=exp, place_order=False)
        if not trade:
            return {"result": "skip", "why": "the trade log refused it (see the log line above)", "steps": steps[-12:]}
        trade['Entry_Time'] = t_fire.strftime('%H:%M:%S')
        trade['Order_ID'] = f"CAUGHT UP by hand: entry {t_fire:%H:%M} (rule replay of 1-min candles, no broker order)"
        trade['Entry_Reason'] = f"BUY {st.trigger_level or ''} Reclaim - caught up by hand"
        walk = dict(trade)
        res = replay_trade_bars(walk, bars[fire_i:], eod=trade_square_off_time(trade))
        if res:
            trade.update({k: res[k] for k in ('Trade_High', 'Trade_Low', 'Max_Pts', 'Target_Hit', 'SL', 'Exit_Price',
                                              'Exit_Time', 'Exit_Reason', 'PnL_Pts', 'Live_PnL', 'Status') if k in res})
            tracker.close_replayed(trade)
            out = "closed"
        else:
            lastpx = bars[-1][4]
            for k in ('Trade_High', 'Trade_Low', 'Target_Hit', 'SL', 'Status'):
                if k in walk:
                    trade[k] = walk[k]
            trade['Current_Price'] = round(lastpx, 2)
            trade['Live_PnL'] = trade['PnL_Pts'] = round(lastpx - entry, 2)
            trade['Max_Pts'] = round(max(0.0, trade.get('Trade_High', entry) - entry), 2)
            tracker._update_trade_in_file(trade)
            tracker._save_snapshot()
            out = "added"
        with self.lock:
            for key in ((opt, stk, exp, "BUY"), (opt, stk, exp), (opt, stk)):
                self.strategy_states.pop(key, None)
        self._last_ft_sync_ts = 0.0
        keep = ('Entry_Time', 'Entry_Price', 'SL', 'Target_1', 'Target_2', 'Target_3', 'Target_4', 'Target_5',
                'Status', 'Exit_Price', 'Exit_Time', 'Exit_Reason', 'PnL_Pts')
        r = {"result": out, "trade": {k: trade.get(k) for k in keep}, "steps": steps[-12:]}
        catch_up_log(f"[CATCH-UP] {opt} {stk} {exp} by hand: {out} {r['trade']}")
        return r

    def redo_exits_ll(self, symbol, now=None, fetch_bars=None) -> list:
        """Today's paper trades on an exchange whose SL no longer trails (Crude, AJ 28 Dec: "open till
        target 5 hit") are walked again from their entry through today's 1-minute candles with the
        SL kept at the LL / HH: each one ends at the LL, Target 5 or the square-off, whichever came
        first, or stays open. Covers trades closed by a trailed SL and open trades; a trade with a
        real broker order is left as it is. The exits it replaces are kept in replaced_exits.csv.
        Returns [{"contract", "result": "open" | "closed" | "same" | "skip", "why"}]."""
        now = now or datetime.now()
        fetch_bars = fetch_bars or option_minute_bars
        day = now.strftime("%Y-%m-%d")
        tracker = self.forward_tracker
        try:
            with open(tracker.filepath, 'r', newline='') as f:
                rows = list(csv.DictReader(f))
        except Exception as e:
            return [{"contract": "-", "result": "skip", "why": f"trade file: {e}"}]
        live_by_id = {t.get('Trade_ID'): t for t in tracker.active_trades.values()}
        # the trade file has no Order_ID column: a closed trade's broker order is in today's closed list
        oid_by_id = {c.get('Trade_ID'): c.get('Order_ID') for c in tracker._closed_today if c.get('Order_ID')}
        out = []
        for r in rows:
            st_ = str(r.get('Status', '')).strip()
            if (r.get('Date') != day or str(r.get('Symbol', '')).upper() != str(symbol).upper()
                    or not (st_ == 'ACTIVE' or (st_ == 'CLOSED' and 'Trailing SL Hit' in str(r.get('Exit_Reason', ''))))):
                continue
            t = dict(live_by_id.get(r.get('Trade_ID')) or r)
            t['Exchange'] = get_symbol_exchange(t.get('Symbol', ''))
            name = f"{r.get('Action')} {r.get('Type')} {r.get('Strike')} @ {r.get('Entry_Price')} ({r.get('Entry_Time')})"
            if trail_enabled(t) or trail_used_on(day) or str(t['Exchange']).upper() != 'MCX':
                continue                       # NIFTY keeps its exits as they are (only Crude changed, 28 Dec)
            if not t.get('Order_ID') and oid_by_id.get(t.get('Trade_ID')):
                t['Order_ID'] = oid_by_id[t.get('Trade_ID')]
            if tracker._has_live_order(t):
                out.append({"contract": name, "result": "skip", "why": "has a real broker order: left as it is"})
                continue
            for k in ('Entry_Price', 'Target_1', 'Target_2', 'Target_3', 'Target_4', 'Target_5'):
                t[k] = _safe_float(r.get(k, 0))
            stk = t['Strike'] = int(_safe_float(r.get('Strike', 0)))
            exp = t['Expiry'] = trade_expiry(t.get('Trade_ID'))
            opt, buy, e = str(r.get('Type', '')).upper(), r.get('Action') == 'BUY', t['Entry_Price']
            ll = _safe_float(r.get('SL', 0))         # the file keeps the entry SL (the LL / HH)
            if not ((0 < ll < e) if buy else (ll > e > 0)):
                out.append({"contract": name, "result": "skip", "why": f"no LL / HH SL on the other side of the entry ({ll})"})
                continue
            tok = next((k for k, m in self.token_to_meta.items() if m.get("opt_type") == opt
                        and int(m.get("strike") or 0) == stk and (m.get("expiry", "") or "") == exp), "")
            try:
                bars = fetch_bars(symbol, exp, stk, opt, day, tok, getattr(self, "exchange", None))
            except Exception as ex:
                out.append({"contract": name, "result": "skip", "why": f"1-min candles unavailable: {str(ex)[:120]}"})
                continue
            bars = [b for b in (bars or []) if b[0].strftime("%Y-%m-%d") == day and b[0].replace(tzinfo=None) <= now]
            if not bars:
                out.append({"contract": name, "result": "skip", "why": "no 1-min candles today"})
                continue
            walk = dict(t)
            walk.update({'SL': ll, 'Initial_SL': ll, 'Target_Hit': 0, 'Trade_High': e, 'Trade_Low': e,
                         'Status': 'ACTIVE', 'Exit_Price': '', 'Exit_Time': '', 'Exit_Reason': ''})
            res = replay_trade_bars(walk, bars, eod=trade_square_off_time(walk))
            old = (r.get('Exit_Reason') or 'open', r.get('Exit_Price'), r.get('Exit_Time'), r.get('PnL_Pts'))
            if res:
                if st_ == 'CLOSED' and res['Exit_Reason'] == r.get('Exit_Reason') and \
                        abs(_safe_float(res['Exit_Price']) - _safe_float(r.get('Exit_Price'))) < 0.01:
                    out.append({"contract": name, "result": "same", "why": f"{res['Exit_Reason']} @ {res['Exit_Price']}"})
                    continue
                res['Status'] = 'CLOSED'
                if st_ == 'ACTIVE' and r.get('Trade_ID') in live_by_id:
                    live = live_by_id[r.get('Trade_ID')]
                    live.update({k: res[k] for k in ('SL', 'Initial_SL', 'Target_Hit', 'Trade_High', 'Trade_Low', 'Max_Pts',
                                                     'Exit_Price', 'Exit_Time', 'Exit_Reason', 'PnL_Pts', 'Live_PnL', 'Status')})
                    tracker.close_replayed(live)
                else:
                    tracker._update_trade_in_file(res)
                    tracker._closed_today = [c for c in tracker._closed_today if c.get('Trade_ID') != res.get('Trade_ID')]
                    tracker._closed_today.append(dict(res))
                    for k in tracker._trade_keys(res):
                        if tracker.active_trades.get(k, {}).get('Trade_ID') == res.get('Trade_ID'):
                            tracker.active_trades.pop(k, None)
                new = f"{res['Exit_Reason']} @ {res['Exit_Price']} at {res['Exit_Time']} | PnL {res['PnL_Pts']:+.2f}"
                out.append({"contract": name, "result": "closed", "why": new, "was": old})
            else:
                px = round(bars[-1][4], 2)
                pnl = round((px - e) if buy else (e - px), 2)
                walk.update({'Current_Price': px, 'PnL_Pts': pnl, 'Live_PnL': pnl,
                             'Max_Pts': round(max(0.0, (walk['Trade_High'] - e) if buy else (e - walk['Trade_Low'])), 2)})
                live = live_by_id.get(r.get('Trade_ID'))
                if live is not None:
                    live.update({k: walk[k] for k in ('SL', 'Initial_SL', 'Target_Hit', 'Trade_High', 'Trade_Low', 'Max_Pts',
                                                      'Status', 'Exit_Price', 'Exit_Time', 'Exit_Reason', 'Current_Price',
                                                      'PnL_Pts', 'Live_PnL')})
                    walk = live
                else:
                    for k in list(tracker.active_trades.keys()):
                        if tracker.active_trades[k].get('Trade_ID') == walk.get('Trade_ID'):
                            tracker.active_trades.pop(k, None)
                    for k in tracker._trade_keys(walk):
                        tracker.active_trades[k] = walk
                tracker._update_trade_in_file(walk)
                tracker._closed_today = [c for c in tracker._closed_today if c.get('Trade_ID') != walk.get('Trade_ID')]
                for k in [k for k in tracker._closed_keys_today if opt in k and stk in k and r.get('Action') in k and day in k]:
                    tracker._closed_keys_today.discard(k)
                for k in [k for k in tracker._sl_hit_count if opt in k and stk in k and day in k]:
                    tracker._sl_hit_count.pop(k, None)
                out.append({"contract": name, "result": "open",
                            "why": f"open with SL {ll} (LL kept), {walk['Target_Hit']} target(s) reached "
                                   f"(high {walk['Trade_High']}), now {px} | PnL {pnl:+.2f}", "was": old})
            with self.lock:
                for key in ((opt, stk, exp, r.get('Action')), (opt, stk, exp), (opt, stk)):
                    self.strategy_states.pop(key, None)
        changed = [o for o in out if o.get("was") and o["result"] in ("open", "closed")]
        if changed:
            path = os.path.join(DATA_DIR, "replaced_exits.csv")
            new_file = not os.path.exists(path)
            try:
                with open(path, "a", newline="") as f:
                    w = csv.writer(f)
                    if new_file:
                        w.writerow(["When", "Trade", "Old exit", "Old price", "Old time", "Old PnL", "New"])
                    for o in changed:
                        w.writerow([now.strftime("%Y-%m-%d %H:%M:%S"), o["contract"], *o["was"], f"{o['result']}: {o['why']}"])
            except Exception as ex:
                print(f"[REDO EXITS] could not keep replaced_exits.csv: {ex}")
        tracker._save_snapshot()
        self._last_ft_sync_ts = 0.0
        for o in out:
            catch_up_log(f"[REDO EXITS] {symbol} {o['contract']}: {o['result']}: {o['why']}"
                         + (f" (was {o['was'][0]} @ {o['was'][1]} {o['was'][2]})" if o.get("was") else ""))
        if not out:
            catch_up_log(f"[REDO EXITS] {symbol}: no trade to walk again today")
        return out

    def catch_up_async(self, symbol: str, wait_s: int = 180):
        """Run catch_up_missed_entries in the background once the strike levels are loaded."""
        if getattr(self, "_catch_up_running", False):
            return
        self._catch_up_running = True

        def _run():
            try:
                t0 = time.time()
                while time.time() - t0 < wait_s:
                    toks = [t for t, m in self.token_to_meta.items() if m.get("symbol", symbol) == symbol]
                    if toks and all(str(t) in self.strike_pivots for t in toks):
                        break
                    time.sleep(5)
                done = self.catch_up_missed_entries(symbol)
                try:
                    self.redo_exits_ll(symbol)       # SL kept at the LL / HH where it no longer trails
                except Exception as e:
                    catch_up_log(f"[REDO EXITS] note: {e}")
                catch_up_log(f"[CATCH-UP] {symbol}: {len(done)} setup(s) that fired before START added from their entry price"
                      if done else f"[CATCH-UP] {symbol}: no setup fired before START")
                # Strikes whose levels arrive later (AJ, 28 Dec: Crude 7550 / 7900 CE had no levels
                # yet when the catch-up ran, so it skipped them) are caught up as soon as their levels
                # are in: checked every 30 s for 30 min. A strike already traded today is skipped, so
                # running it again never adds a trade twice.
                def _have():
                    return {t for t, m in self.token_to_meta.items()
                            if m.get("symbol", symbol) == symbol and (
                                str(t) in self.strike_pivots
                                or (m.get("opt_type"), int(m.get("strike") or 0), m.get("expiry", "") or "") in self.strike_pivots)}
                seen = _have()
                t1 = time.time()
                while self.running and time.time() - t1 < 1800:
                    time.sleep(30)
                    now_have = _have()
                    if now_have - seen:
                        more = self.catch_up_missed_entries(symbol)
                        catch_up_log(f"[CATCH-UP] {symbol}: levels came in for {len(now_have - seen)} more strike(s): "
                              f"{len(more)} setup(s) added" if more else
                              f"[CATCH-UP] {symbol}: levels came in for {len(now_have - seen)} more strike(s): no setup had fired")
                        seen = now_have
            except Exception as e:
                catch_up_log(f"[CATCH-UP] note: {e}")
            finally:
                self._catch_up_running = False
        threading.Thread(target=_run, daemon=True).start()

    def backfill_abandoned_async(self, delay=0):
        """Finish trades left ABANDONED by an app restart from Dhan 1-minute candles (background)."""
        if getattr(self, "_backfill_running", False):
            return
        self._backfill_running = True

        def _run():
            try:
                if delay:
                    time.sleep(delay)
                done = self.forward_tracker.backfill_abandoned(dhan_minute_bars)
                if done:
                    self._last_ft_sync_ts = 0.0
                    self.sync_forward_test_to_sheet()
            except Exception as e:
                print(f"[FWD TEST] restart backfill note: {e}")
            finally:
                self._backfill_running = False
        threading.Thread(target=_run, daemon=True).start()

    def sync_forward_test_to_sheet(self):
        """
        Syncs forward test trades to the dashboard sheet with TIMEFRAME FILTER.
        Runs in a background thread — never blocks the main tick loop.
        Throttled to at most once per 8s to prevent Google Sheets 429 quota exhaustion.
        """
        now_ts = time.time()
        if now_ts < getattr(self, '_quota_backoff_until', 0.0):
            return
        if now_ts - getattr(self, '_last_ft_sync_ts', 0.0) < 8.0:
            return
        self._last_ft_sync_ts = now_ts
        if not self.forward_test_sheet:
            return
        # Run in background thread to not block the 1s tick
        threading.Thread(target=self._sync_ft_sheet_bg, daemon=True).start()

    def _sync_ft_sheet_bg(self):
        """Background worker for sync_forward_test_to_sheet."""
        if not self._sheet_write_lock.acquire(blocking=False):
            return   # already a sheet write in progress — skip this cycle
        try:
            self._do_sync_ft_sheet()
        finally:
            self._sheet_write_lock.release()

    def _sync_daily_pnl_sheet(self, active_mem=None):
        """Date-wise BUY / SELL points on the 'Daily PnL' tab (every closed trade, all days).
        Rewritten when a trade closes, otherwise at most once a minute (open live points)."""
        ws = getattr(self, "daily_pnl_sheet", None)
        if not ws:
            return
        try:
            rows = []
            if os.path.exists(FORWARD_TEST_FILE):
                with open(FORWARD_TEST_FILE, 'r', newline='') as f:
                    rows = [r for r in csv.DictReader(f) if str(r.get('Status', '')).strip() == 'CLOSED']
            sig = len(rows)
            if sig == getattr(self, "_dp_last_sig", None) and time.time() - getattr(self, "_dp_last_ts", 0) < 60:
                return
            table = daily_pnl_table(rows, active_mem)
            now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            grid = ([[f"📅 DATE-WISE PnL (POINTS) — BUY vs SELL — closed forward-test trades — Updated: {now_str}"]
                     + [''] * (len(DAILY_PNL_HEADERS) - 1), DAILY_PNL_HEADERS] + table)
            if ws.row_count < len(grid) + 10:
                ws.add_rows(len(grid) + 10 - ws.row_count)
            ws.update(values=grid, range_name="A1")
            prev = getattr(self, "_dp_last_len", None)
            if prev is not None and prev > len(grid):
                ws.batch_clear([f"A{len(grid) + 1}:N{prev}"])
            self._dp_last_len = len(grid)
            for _side, _ws in (getattr(self, "side_sheets", None) or {}).items():
                _t = side_trades_table(rows, _side, active_mem)
                _pts = compute_points_summary([{"PnL_Pts": r[14]} for r in _t if r[15] == 'CLOSED'],
                                              [{"PnL_Pts": r[14]} for r in _t if r[15] == 'ACTIVE'])
                _g = ([[format_points_bar(f"{'🟢' if _side == 'BUY' else '🔴'} {_side} TRADES — ALL DAYS", _pts)
                        + f"  |  Updated: {now_str}"] + [''] * (len(SIDE_SHEET_HEADERS) - 1),
                       SIDE_SHEET_HEADERS] + _t)
                if _ws.row_count < len(_g) + 10:
                    _ws.add_rows(len(_g) + 10 - _ws.row_count)
                _ws.update(values=_g, range_name="A1")
                _prev = getattr(self, f"_side_last_len_{_side}", None)
                if _prev is not None and _prev > len(_g):
                    _ws.batch_clear([f"A{len(_g) + 1}:P{_prev}"])
                setattr(self, f"_side_last_len_{_side}", len(_g))
            self._dp_last_sig, self._dp_last_ts = sig, time.time()
        except Exception as e:
            print(f"[DAILY PNL] sheet update note: {e}")

    def _do_sync_ft_sheet(self):
        """Actual sheet sync logic (runs in background thread)."""
        if not self.forward_test_sheet:
            return
        try:
            # ── Step 0: Read B2 filter — cached for 30s to avoid extra API call ──
            now_ts = time.time()
            if now_ts - self._ft_b2_last_read > 30:
                try:
                    b2_val = self.forward_test_sheet.acell('B2').value
                    if b2_val:
                        b2_u = b2_val.strip().upper()
                        if "15" in b2_u:
                            self._ft_b2_cache = "15M Intraday"
                        elif "1H" in b2_u or "HOUR" in b2_u:
                            self._ft_b2_cache = "1H Structure"
                        elif "ALL" in b2_u:
                            self._ft_b2_cache = "ALL"
                    self._ft_b2_last_read = now_ts
                except Exception:
                    pass

            # Use GUI filter if set, otherwise use cached sheet B2 value
            current_filter = self.ft_timeframe_filter or self._ft_b2_cache or "ALL"

            # Focus strikes sets for classifying timeframes
            with self.lock:
                f15 = self.focus_15m or self.daily_focus.get("15M", {})
                f1h = self.focus_1h or self.daily_focus.get("1H", {})
            focus_15m_strikes = set(f15.get("all_4", []))
            focus_1h_strikes  = set(f1h.get("all_4", []))

            def _get_trade_tf(item):
                tf = item.get('Timeframe', '').strip()
                if tf:
                    return tf
                try:
                    stk = int(float(item.get('Strike', 0)))
                except:
                    stk = 0
                if stk in focus_15m_strikes and stk in focus_1h_strikes:
                    return "15M / 1H"
                elif stk in focus_15m_strikes:
                    return "15M Intraday"
                elif stk in focus_1h_strikes:
                    return "1H Structure"
                else:
                    return "Other"

            def _matches_filter(tf, filt):
                if not filt or filt == "ALL":
                    return True
                tf_u = (tf or "").upper()
                fl_u = filt.upper()
                if "15" in fl_u:
                    return "15M" in tf_u or "15-MIN" in tf_u
                if "1H" in fl_u or "HOUR" in fl_u:
                    return "1H" in tf_u or "HOUR" in tf_u
                return True

            # ── Step 1: Get live active trades from memory (100% fresh PnL) ──
            active_mem = self.forward_tracker.get_active_trades()  # list of dicts

            # ── Step 2: Read CSV to get CLOSED rows — TODAY ONLY ─────────────
            # Only show today's closed trades to avoid showing historical paper
            # simulation data from previous runs (avoids 800+ phantom trades).
            closed_rows_raw = []
            today_date_str = datetime.now().strftime('%Y-%m-%d')
            if os.path.exists(FORWARD_TEST_FILE):
                try:
                    with open(FORWARD_TEST_FILE, 'r', newline='') as f:
                        reader = csv.DictReader(f)
                        for row in reader:
                            status = row.get('Status', '').strip()
                            row_date = row.get('Date', '').strip()
                            if status == 'CLOSED' and row_date == today_date_str:
                                closed_rows_raw.append(row)
                except Exception as csv_err:
                    print(f"CSV read error: {csv_err}")

            now_str = datetime.now().strftime('%H:%M:%S')

            def _fmt_pnl(pnl_val, suffix=" pts"):
                if pnl_val is None:
                    return "—"
                try:
                    v = float(pnl_val)
                    em = "🟢" if v >= 0 else "🔴"
                    sign = "+" if v >= 0 else ""
                    return f"{em} {sign}{v:.2f}{suffix}"
                except:
                    return str(pnl_val)

            def _active_row(t):
                live_pnl = t.get('PnL_Pts', t.get('Live_PnL', 0.0))
                cur_px   = t.get('Current_Price', t.get('Entry_Price', 0))
                tf       = _get_trade_tf(t)
                action   = t.get('Action', 'BUY')
                entry    = _safe_float(t.get('Entry_Price', 0))
                t_high   = _safe_float(t.get('Trade_High', entry))
                t_low    = _safe_float(t.get('Trade_Low', entry))

                if action == 'BUY':
                    max_pts = round(max(0.0, t_high - entry), 2)
                else:
                    max_pts = round(max(0.0, entry - t_low), 2)
                hh_str = f"{t_high:.2f}" if t_high > 0 else "-"
                ll_str = f"{t_low:.2f}" if t_low > 0 else "-"
                max_str = f"🔥 +{max_pts:.2f}" if max_pts > 0 else "0.00"

                entry_reason = t.get('Entry_Reason') or f"{action} Reclaim ({tf})"
                exit_status  = (f"🎯 T{t.get('Target_Hit', 0)} Hit — SL {t.get('SL', 0)}" if t.get('Target_Hit', 0) > 0
                                else f"⚡ LIVE — SL {t.get('SL', 0)} / T1 {t.get('Target_1', 0)}")

                return [
                    t.get('Date', ''),
                    t.get('Entry_Time', ''),
                    tf,
                    t.get('Symbol', ''),
                    t.get('Type', ''),
                    t.get('Strike', ''),
                    action,
                    entry,
                    round(float(cur_px), 2) if cur_px else '',
                    _fmt_pnl(live_pnl),
                    hh_str,       # Highest price since entry (HH after entry)
                    ll_str,       # Lowest price since entry (LL after entry)
                    max_str,      # Max Result points
                    (t.get('Initial_SL') or t.get('SL', 0)),
                    t.get('Target_1', 0),
                    t.get('Target_2', 0),
                    t.get('Target_3', 0),
                    t.get('Target_4', 0),
                    t.get('Target_5', 0),
                    entry_reason,
                    exit_status,
                    '🟡 ACTIVE',
                    t.get('Trade_ID', ''),
                ]

            def _closed_row(r):
                try:
                    pnl_val = float(r.get('PnL_Pts', 0))
                except:
                    pnl_val = 0.0
                exit_reason = r.get('Exit_Reason', '')
                win_icon = '✅' if pnl_val >= 0 else '🛑'
                tf = _get_trade_tf(r)
                action = r.get('Action', 'BUY')
                entry  = _safe_float(r.get('Entry_Price', 0))
                exit_p = _safe_float(r.get('Exit_Price', entry))

                t_high = _safe_float(r.get('Trade_High', 0))
                t_low  = _safe_float(r.get('Trade_Low', 0))

                if action == 'BUY':
                    if t_high == 0:
                        t_high = max(entry, exit_p, _safe_float(r.get('Target_1', 0)) if 'Target' in exit_reason else entry)
                    max_pts = round(max(0.0, t_high - entry, pnl_val), 2)
                else:
                    if t_low == 0:
                        t_low = min(entry, exit_p, _safe_float(r.get('Target_1', entry)) if 'Target' in exit_reason else entry)
                    max_pts = round(max(0.0, entry - t_low, pnl_val), 2)

                max_str = f"🔥 +{max_pts:.2f}" if max_pts > 0 else "0.00"
                hh_c = t_high if t_high > 0 else max(entry, exit_p)
                ll_c = t_low if t_low > 0 else min(entry, exit_p)
                entry_reason = r.get('Entry_Reason') or f"{action} Reclaim ({tf})"

                return [
                    r.get('Date', ''),
                    r.get('Entry_Time', ''),
                    tf,
                    r.get('Symbol', ''),
                    r.get('Type', ''),
                    r.get('Strike', ''),
                    action,
                    entry,
                    r.get('Exit_Price', ''),
                    _fmt_pnl(pnl_val),
                    f"{hh_c:.2f}",   # HH after entry
                    f"{ll_c:.2f}",   # LL after entry
                    max_str,      # Max Result points
                    r.get('SL', 0),
                    r.get('Target_1', 0),
                    r.get('Target_2', 0),
                    r.get('Target_3', 0),
                    r.get('Target_4', 0),
                    r.get('Target_5', 0),
                    entry_reason,
                    exit_reason,
                    f"{win_icon} CLOSED",
                    r.get('Trade_ID', ''),
                ]

            all_active_rows = [_active_row(t) for t in active_mem]
            all_closed_rows = [_closed_row(r) for r in reversed(closed_rows_raw)]  # newest first

            # ── Filter rows by selected Timeframe ───────────────────────────
            active_sheet_rows = [r for r in all_active_rows if _matches_filter(r[2], current_filter)]
            closed_sheet_rows = [r for r in all_closed_rows if _matches_filter(r[2], current_filter)]

            # ── Step 4: Statistics Breakdown by Timeframe & Max Results ─────
            def _calc_max_pts(row):
                act = row.get('Action', 'BUY')
                ent = _safe_float(row.get('Entry_Price', 0))
                th  = _safe_float(row.get('Trade_High', 0))
                tl  = _safe_float(row.get('Trade_Low', 0))
                pnl = _safe_float(row.get('PnL_Pts', 0))
                if act == 'BUY':
                    return max(0.0, th - ent, pnl) if th > 0 else max(0.0, pnl)
                else:
                    return max(0.0, ent - tl, pnl) if tl > 0 else max(0.0, pnl)

            sum(_safe_float(r.get('PnL_Pts', 0)) for r in closed_rows_raw)
            total_max_pts_all = sum(_calc_max_pts(r) for r in closed_rows_raw)
            sum(t.get('PnL_Pts', t.get('Live_PnL', 0.0)) for t in active_mem)

            pnl_15m = sum(_safe_float(r.get('PnL_Pts', 0)) for r in closed_rows_raw if _matches_filter(_get_trade_tf(r), "15M Intraday"))
            pnl_1h  = sum(_safe_float(r.get('PnL_Pts', 0)) for r in closed_rows_raw if _matches_filter(_get_trade_tf(r), "1H Structure"))

            filt_closed_cnt = len(closed_sheet_rows)
            filt_active_cnt = len(active_sheet_rows)
            filt_wins       = sum(1 for r in closed_sheet_rows if str(r[9]).startswith('🟢'))
            filt_losses     = filt_closed_cnt - filt_wins
            filt_net_pnl    = sum(_safe_float(r.get('PnL_Pts', 0)) for r in closed_rows_raw if _matches_filter(_get_trade_tf(r), current_filter))
            filt_max_pts    = sum(_calc_max_pts(r) for r in closed_rows_raw if _matches_filter(_get_trade_tf(r), current_filter))
            filt_live_pnl   = sum(t.get('PnL_Pts', t.get('Live_PnL', 0.0)) for t in active_mem if _matches_filter(_get_trade_tf(t), current_filter))

            col_headers = [
                'Date', 'Entry_Time', 'Timeframe', 'Symbol', 'Type', 'Strike', 'Action',
                'Entry_Price', 'Exit/Current_Px', 'PnL_Pts',
                'HH After Entry', 'LL After Entry', 'Max Result (Pts)',
                'SL', 'T1', 'T2', 'T3', 'T4', 'T5',
                'Entry Reason', 'Exit Reason', 'Status', 'Trade_ID'
            ]
            n_cols = len(col_headers)
            col_letter = chr(ord('A') + n_cols - 1)   # 'W'

            # ── Step 5: Assemble the full grid ──────────────────────────────
            pnl_icon = "🟢" if filt_net_pnl >= 0 else "🔴"
            live_icon = "🟢" if filt_live_pnl >= 0 else "🔴"

            pts_today = compute_points_summary(closed_rows_raw, active_mem)
            dash_row = [
                format_points_bar("📊 FORWARD TEST (TODAY) ± POINTS", pts_today) + "  |  "
                f"Max Potential: 🔥 {total_max_pts_all:+.2f} pts  |  "
                f"15M: {pnl_15m:+.2f}  |  1H: {pnl_1h:+.2f}  |  "
                f"Filter: {current_filter}  |  Updated: {now_str}"
            ] + [''] * (n_cols - 1)

            filter_bar = [
                "🎯 TIMEFRAME FILTER:",
                current_filter,
                "👈 Click/Select dropdown in B2 (ALL | 15M Intraday | 1H Structure)",
                f"Showing: {filt_active_cnt} Active, {filt_closed_cnt} Closed",
                f"Wins: {filt_wins}  Losses: {filt_losses}",
                f"Filtered Closed PnL: {pnl_icon} {filt_net_pnl:+.2f} pts",
                f"Filtered Max Result: 🔥 +{filt_max_pts:+.2f} pts",
                f"Filtered Live: {live_icon} {filt_live_pnl:+.2f} pts"
            ] + [''] * max(0, n_cols - 8)

            active_hdr = [f"🟡 ACTIVE TRADES ({filt_active_cnt}) — [Timeframe: {current_filter}] — Live PnL updates every ~6s"] + [''] * (n_cols - 1)
            closed_hdr = [f"✅ CLOSED TRADES ({filt_closed_cnt}) — [Timeframe: {current_filter}] — Newest First"] + [''] * (n_cols - 1)

            grid = (
                [dash_row, filter_bar]
                + [active_hdr]
                + [col_headers]
                + (active_sheet_rows if active_sheet_rows else [['— No active trades matching timeframe filter —'] + [''] * (n_cols - 1)])
                + [[''] * n_cols]
                + [closed_hdr]
                + [col_headers]
                + (closed_sheet_rows if closed_sheet_rows else [['— No closed trades matching timeframe filter —'] + [''] * (n_cols - 1)])
            )

            self.forward_test_sheet.update(
                values=grid,
                range_name=f"A1:{col_letter}{len(grid)}"
            )
            # Wipe any rows left below the grid (old/deleted trades must not linger in the sheet)
            _prev_len = getattr(self, "_ft_last_grid_len", None)
            if _prev_len is None or _prev_len > len(grid):
                try:
                    _last_row = max(self.forward_test_sheet.row_count, len(grid) + 1)
                    self.forward_test_sheet.batch_clear([f"A{len(grid) + 1}:{col_letter}{_last_row}"])
                except Exception as _clr_err:
                    print(f"[FT SHEET] clear-below note: {_clr_err}")
            self._ft_last_grid_len = len(grid)
            self._sync_daily_pnl_sheet(active_mem)

            # ── Step 6: Apply colour formatting (atomic batch call to preserve quota) ──
            try:
                from gspread_formatting import format_cell_ranges, CellFormat, Color, TextFormat

                # Only format once per filter selection AND at most every 300 seconds
                # to avoid exceeding Google Sheets 429 quota (write limit: 60 req/min)
                _last_fmt_filter = getattr(self, '_last_ft_formatted_filter', None)
                _last_fmt_ts     = getattr(self, '_last_ft_format_ts', 0)
                _fmt_stale       = (time.time() - _last_fmt_ts) > 300
                if _last_fmt_filter != current_filter or _fmt_stale:
                    formats = [
                        (f"A1:{col_letter}1", CellFormat(
                            backgroundColor=Color(0.04, 0.08, 0.16),
                            textFormat=TextFormat(foregroundColor=Color(1.0, 0.84, 0.0),
                                                  bold=True, fontSize=10)
                        )),
                        (f"A2:{col_letter}2", CellFormat(
                            backgroundColor=Color(0.06, 0.12, 0.20),
                            textFormat=TextFormat(foregroundColor=Color(0.65, 0.85, 1.0), fontSize=9)
                        )),
                        ("A2:A2", CellFormat(
                            backgroundColor=Color(0.06, 0.12, 0.20),
                            textFormat=TextFormat(foregroundColor=Color(1.0, 0.84, 0.0), bold=True, fontSize=9)
                        )),
                        ("B2:B2", CellFormat(
                            backgroundColor=Color(0.12, 0.25, 0.40),
                            textFormat=TextFormat(foregroundColor=Color(0.2, 1.0, 0.6), bold=True, fontSize=10)
                        )),
                        (f"A3:{col_letter}3", CellFormat(
                            backgroundColor=Color(0.07, 0.20, 0.09),
                            textFormat=TextFormat(foregroundColor=Color(0.4, 1.0, 0.5), bold=True)
                        )),
                        (f"A4:{col_letter}4", CellFormat(
                            backgroundColor=Color(0.10, 0.16, 0.10),
                            textFormat=TextFormat(foregroundColor=Color(0.8, 1.0, 0.8), bold=True)
                        )),
                    ]

                    # Add closed headers
                    closed_hdr_r = 5 + len(active_sheet_rows) + 2
                    closed_col_r = closed_hdr_r + 1
                    formats.append((f"A{closed_hdr_r}:{col_letter}{closed_hdr_r}", CellFormat(
                        backgroundColor=Color(0.16, 0.08, 0.04),
                        textFormat=TextFormat(foregroundColor=Color(1.0, 0.75, 0.3), bold=True)
                    )))
                    formats.append((f"A{closed_col_r}:{col_letter}{closed_col_r}", CellFormat(
                        backgroundColor=Color(0.14, 0.10, 0.06),
                        textFormat=TextFormat(foregroundColor=Color(1.0, 0.9, 0.6), bold=True)
                    )))

                    # Send all formats in 1 single API call
                    format_cell_ranges(self.forward_test_sheet, formats)
                    self._last_ft_formatted_filter = current_filter
                    self._last_ft_format_ts        = time.time()

            except Exception as fmt_err:
                print(f"FT sheet format error: {fmt_err}")

        except Exception as e:
            if "429" in str(e) or "Quota" in str(e):
                self._quota_backoff_until = time.time() + 60.0
                print("[SHEET] Google Sheets 429 quota limit hit — pausing sheet updates for 60s (Local GUI & trading run unaffected)")
            else:
                print(f"Forward test sync error: {e}")

    def update_sheet_loop(self, symbol, strikes, status_cb=None, risk_free=0.065):
        """Continuously push live option chain and Fibonacci Pivot data to Google Sheets."""
        sorted_strikes = sorted(strikes)
        len(sorted_strikes)
        strike_to_idx  = {s: i for i, s in enumerate(sorted_strikes)}

        # Grid row indices for strikes (0-based inside strike_rows list)
        # Column mapping (28 columns total):
        # 0: CE Signal, 1: CE S3, 2: CE S2, 3: CE S1, 4: CE Pivot, 5: CE R1, 6: CE R2, 7: CE R3, 8: CE LTP, 9: CE OI, 10: CE Vol, 11: CE IV, 12: CE Delta
        # 13: STRIKE
        # 14: PE Delta, 15: PE IV, 16: PE Vol, 17: PE OI, 18: PE LTP, 19: PE R3, 20: PE R2, 21: PE R1, 22: PE Pivot, 23: PE S1, 24: PE S2, 25: PE S3, 26: PE Signal
        # 27: Updated

        self.running = True
        loop = 0
        today_focus_date        = None
        # ── Next-day plan: loaded from eod_planner.py JSON (display-only, no logic) ──
        _nd_plan_date  = None
        _nd_plan_pivots = {}    # {"S2":x,"S1":x,"P":x,"R1":x,"R2":x} from saved plan   # reset focus strikes each new day
        _mkt_open_refresh_date  = None   # track if 09:16 AM refresh already done today

        while self.running:
            try:
                with self.lock:
                    snapshot = dict(self.live_data)
                    spot     = self.spot_price.get(symbol, 0)
                    self.spot_pivots.get(symbol)
                    sp_zone  = self.spot_zone.get(symbol, "Monitoring")

                # ── Daily 4-strike focus selection (PDF Section 3 & 4) ──────────
                # Refreshes on:
                #   (a) New calendar date (first loop of the day / app restart)
                #   (b) 09:16 AM sharp — ensures fresh previous-day OHLC after market open
                now_dt       = datetime.now()
                today_date   = now_dt.strftime("%Y-%m-%d")
                _market_open = False   # levels are locked for the session — no 09:16 re-calculation
                _zones_changed = getattr(self, "_focus_zones", None) not in (None, strike_zones_sig())
                _need_refresh = (
                    today_date != today_focus_date                           # new day
                    or (_market_open and _mkt_open_refresh_date != today_date)  # 09:16 AM trigger
                    or _zones_changed                                        # strike zones changed
                )

                # New session while the app kept running (overnight or STOP/START): clear every
                # strike's state from the previous day, so yesterday's trades (entry, SL, EOD exit,
                # SL-hit counts) are not shown or carried into today's setups.
                self.roll_day(today_date)

                if _need_refresh:
                    try:
                        print(f"[PIVOT] Fetching multi-timeframe pivots @ {now_dt.strftime('%H:%M:%S')} (TradingView alignment)...")
                        mtf = get_tv_multi_timeframe_pivots(symbol)
                        step = get_symbol_step(symbol, getattr(self, "exchange", "NFO"))
                        # Retain existing focus if already computed for today (stops 1H strikes from shifting)
                        same_day = (self.daily_focus and self._focus_date == today_date
                                    and getattr(self, "_focus_symbol", symbol) == symbol
                                    and not _zones_changed)
                        if _zones_changed:
                            print("[STRIKE ZONES] Strike zones changed — picking the strikes again")
                        if same_day:
                            focus = self.daily_focus
                        else:
                            focus = select_daily_4_focus_strikes(mtf, step)
                        with self.lock:
                            self.mtf_pivots     = mtf
                            self.daily_focus    = focus
                            self.focus_15m      = focus.get("15M", {})
                            self.focus_1h       = focus.get("1H", {})
                            self._focus_date    = today_date
                            self._focus_symbol  = symbol
                            self._focus_zones   = strike_zones_sig()
                            self._alert_strikes = set()
                        # New day (or new strike zones) while running: subscribe the new pivot strikes
                        new_set = {x for x in focus.get("all_focus", []) if x > 0}
                        new_pairs = {(str(t), int(k)) for t, k in (focus.get("focus_pairs") or [])}
                        subscribed = {m["strike"] for m in self.token_to_meta.values()}
                        sub_pairs = {(m["opt_type"], int(m["strike"])) for m in self.token_to_meta.values()}
                        if (not same_day and new_set and (not new_set.issubset(subscribed) or new_pairs != sub_pairs)
                                and getattr(self, "_prep_args", None)):
                            try:
                                print(f"[PIVOT] New session strikes {sorted(new_set)} — re-subscribing WebSocket")
                                self.prepare(*self._prep_args)
                                self._schedule_reconnect(reason="new session pivot strikes")
                            except Exception as rp_err:
                                print(f"[PIVOT] Re-subscribe error: {rp_err}")
                        today_focus_date       = today_date
                        if _market_open:
                            _mkt_open_refresh_date = today_date
                            print(f"[PIVOT] ✅ 09:16 AM market-open pivot refresh complete for {symbol}")
                            trigger_immediate_alert(
                                f"📐 {symbol} Pivots Refreshed @ 09:16 AM",
                                f"New pivots applied: P={mtf.get('15-Min', {}).get('P','-')} | R1={mtf.get('15-Min', {}).get('R1','-')} R2={mtf.get('15-Min', {}).get('R2','-')} | S1={mtf.get('15-Min', {}).get('S1','-')} S2={mtf.get('15-Min', {}).get('S2','-')}",
                                sound=True
                            )
                        f15 = focus.get("15M", {})
                        f1h = focus.get("1H", {})
                        print(f"[PIVOT] 15M strikes: BUY CE {f15.get('ce_strikes')} (zones {f15.get('ce_level')}) | BUY PE {f15.get('pe_strikes')} (zones {f15.get('pe_level')})")
                        print(f"[PIVOT] 1H strikes:  BUY CE {f1h.get('ce_strikes')} (zones {f1h.get('ce_level')}) | BUY PE {f1h.get('pe_strikes')} (zones {f1h.get('pe_level')})")
                        focus_msg = (
                            f"15M Focus: CE {f15.get('CE1')},{f15.get('CE2')} | PE {f15.get('PE1')},{f15.get('PE2')} -- "
                            f"1H: CE {f1h.get('CE1')},{f1h.get('CE2')} | PE {f1h.get('PE1')},{f1h.get('PE2')}"
                        )
                        if not _market_open and is_live_market_open(now_dt):  # avoid double alert at 09:16 and only in live market
                            trigger_immediate_alert(f"📌 {symbol} 15M & 1H Focus Strikes", focus_msg, sound=False)
                    except Exception as fe:
                        print(f"[PIVOT] Daily focus error: {fe}")

                # ── Load next-day plan once per day (display-only filter column) ──
                if today_date != _nd_plan_date:
                    _nd_plan_date = today_date
                    try:
                        nd_p = load_next_day_plan(symbol)
                        if nd_p:
                            self.next_day_plan[symbol] = nd_p
                            _nd_plan_pivots = nd_p.get("levels_15m") or nd_p.get("pivots") or {}
                            print(f"[PLAN] ✅ Loaded next-day plan for {symbol}: S2={_nd_plan_pivots.get('S2',0):.1f} "
                                  f"P={_nd_plan_pivots.get('P',0):.1f} R2={_nd_plan_pivots.get('R2',0):.1f} ({len(nd_p.get('setups',[]))} setups)")
                        else:
                            _nd_plan_pivots = {}
                    except Exception as _p_err:
                        print(f"[PLAN] Plan loading note: {_p_err}")
                        _nd_plan_pivots = {}

                with self.lock:
                    daily_focus  = dict(self.daily_focus)
                    focus_15m    = dict(self.focus_15m or daily_focus.get("15M", {}))
                    focus_1h     = dict(self.focus_1h or daily_focus.get("1H", {}))
                    set(daily_focus.get("all_focus", daily_focus.get("all_4", [])))
                    mtf          = dict(self.mtf_pivots)
                    prev_spot    = self.spot_prev_price.get(symbol, 0)

                # ── Market Direction (Daily P rule) & 15M / 1H Zones ──────────────────────────
                daily_piv_mtf = mtf.get("Daily", {})
                h1_piv_mtf    = mtf.get("1-Hour", {})
                piv_15m_mtf   = mtf.get("15-Min", {})
                mkt_dir  = get_market_direction(spot, piv_15m_mtf or daily_piv_mtf, prev_spot)
                h1_trade = get_1h_trade_bias(spot, h1_piv_mtf)
                z15m     = get_pivot_zone_detail(spot, piv_15m_mtf).get("zone", "Monitoring") if piv_15m_mtf and spot > 0 else "Monitoring"
                z1h      = get_pivot_zone_detail(spot, h1_piv_mtf).get("zone", "Monitoring") if h1_piv_mtf and spot > 0 else "Monitoring"

                with self.lock:
                    self.market_direction[symbol] = mkt_dir
                    self.h1_bias[symbol]          = h1_trade

                # Reversal pairing per timeframe (2 CE + 2 PE each):
                #   CE on support  -> BUY CE @S2  + SELL PE @R2
                #   CE at resist.  -> SELL CE @R2 + BUY PE @S2
                _ce15 = [s for s in focus_15m.get("ce_strikes", [focus_15m.get("CE1"), focus_15m.get("CE2")]) if s][:2]
                _pe15 = [s for s in focus_15m.get("pe_strikes", [focus_15m.get("PE1"), focus_15m.get("PE2")]) if s][:2]
                _ce1h = [s for s in focus_1h.get("ce_strikes", [focus_1h.get("CE1"), focus_1h.get("CE2")]) if s][:2]
                _pe1h = [s for s in focus_1h.get("pe_strikes", [focus_1h.get("PE1"), focus_1h.get("PE2")]) if s][:2]
                ce_sup_15m = self.compute_ce_on_support(_ce15)
                self.compute_ce_on_support(_ce1h) if _ce1h else ce_sup_15m


                # ── MTF zone map (all timeframes) ─────────────────────────
                mtf_zones = {}
                for tf, tp in mtf.items():
                    mtf_zones[tf] = get_pivot_zone_detail(spot, tp)

                # Time to expiry (years)
                try:
                    exp_str = list(self.token_to_meta.values())[0]["expiry"]
                    _cl = session_close_time(getattr(self, "exchange", "NFO"))
                    exp_dt  = datetime.strptime(exp_str, "%d%b%Y").replace(hour=_cl.hour, minute=_cl.minute)
                    max((exp_dt - datetime.now()).total_seconds() / (365.25*24*3600), 1e-6)
                except:
                    pass

                # OI tracking — key on (strike, expiry) to avoid dual-expiry overwrite
                oi_by_strike_exp = {}   # {(strike, expiry): {"CE":oi, "PE":oi}}
                for token, meta in self.token_to_meta.items():
                    if token not in snapshot: continue
                    s   = meta["strike"]
                    ot  = meta["opt_type"]
                    exp = meta.get("expiry", "-")
                    key = (s, exp)
                    oi_by_strike_exp.setdefault(key, {"CE": 0, "PE": 0})
                    oi_by_strike_exp[key][ot] = snapshot[token]["oi"]

                # Collapse to plain {strike: {CE/PE}} per expiry for max-OI header
                # (use primary expiry = first expiry loaded)
                oi_by_strike = {}   # legacy: needed for _refresh_display compat
                oi_by_exp    = {}   # {expiry: {strike: {CE, PE}}}
                for (s, exp), vals in oi_by_strike_exp.items():
                    oi_by_strike.setdefault(s, {"CE": 0, "PE": 0})
                    # accumulate — CE/PE from the expiry with higher OI wins
                    for ot in ("CE", "PE"):
                        if vals[ot] > oi_by_strike[s][ot]:
                            oi_by_strike[s][ot] = vals[ot]
                    oi_by_exp.setdefault(exp, {})
                    oi_by_exp[exp].setdefault(s, {"CE": 0, "PE": 0})
                    for ot in ("CE", "PE"):
                        oi_by_exp[exp][s][ot] = max(oi_by_exp[exp][s][ot], vals[ot])

                max_ce_oi = max((v["CE"] for v in oi_by_strike.values()), default=0)
                max_pe_oi = max((v["PE"] for v in oi_by_strike.values()), default=0)
                self.oi_data = {"max_ce_oi": max_ce_oi, "max_pe_oi": max_pe_oi,
                                "oi_by_strike": oi_by_strike,
                                "oi_by_exp": oi_by_exp}

                spot if spot > 0 else (min(strikes)+max(strikes))//2
                now_str = datetime.now().strftime("%H:%M:%S")
                # Feed down in market hours: the snapshot holds the last prices before the drop, so
                # no setup, entry, target or SL exit acts on them until prices flow again (AJ, 29 Dec)
                _feed_ok = self.feed_fresh()
                # Options trading switch (Settings -> Orders): OFF = no new option entries; open
                # trades keep their targets and SL exits (AJ, 29 Dec)
                try:
                    import trading_switches
                    _options_on = trading_switches.options_on()
                except Exception:
                    _options_on = True
                if getattr(self, "_switch_idle", False):
                    _feed_ok = False          # no connection on purpose: nothing to act on, nothing to warn
                    self._feed_ok_last = True
                if _feed_ok != getattr(self, "_feed_ok_last", True):
                    self._feed_ok_last = _feed_ok
                    if _feed_ok:
                        print("[FEED] Live prices back: setups, entries, targets and SL exits resume")
                    else:
                        print(f"[FEED] ⚠️ No live prices for {int(FEED_STALE_S)}s+: entries, targets and SL exits "
                              "paused until the feed is back (a LIVE trade keeps its stop-loss order at the broker)")
                        if status_cb:
                            try: status_cb("⚠ Live feed down: entries, targets and SL exits paused until prices return",
                                           "#f0883e")
                            except Exception: pass

                active_alerts = []
                all_watch     = []
                ce_sup_watch  = []
                pe_res_watch  = []

                # Fill grid from live snapshot (or strike_pivots cache when market is closed)
                for token, meta in self.token_to_meta.items():
                    strike   = meta["strike"]
                    opt_type = meta["opt_type"]
                    strike_to_idx.get(strike)

                    d = snapshot.get(token, {})
                    ltp = 0.0
                    if token in snapshot:
                        ltp       = float(d.get("ltp", 0.0) or 0.0)
                        opt_high  = float(d.get("high", ltp) or ltp)
                        opt_low   = float(d.get("low", ltp) or ltp)
                        opt_close = float(d.get("close", ltp) or ltp)

                    # If WebSocket hasn't received ticks yet or market is closed, resolve from strike_pivots
                    if ltp <= 0:
                        sp = (self.strike_pivots.get(token)
                              or (self.strike_pivots.get((opt_type, strike, meta.get("expiry"))) if meta.get("expiry") else None)
                              or self.strike_pivots.get((opt_type, strike)))
                        if sp and (float(sp.get("prev_c", 0) or 0) > 0 or float(sp.get("close", 0) or 0) > 0):
                            ltp       = float(sp.get("prev_c", 0.0) or sp.get("close", 0.0))
                            opt_high  = float(sp.get("prev_h", ltp) or ltp)
                            opt_low   = float(sp.get("prev_l", ltp) or ltp)
                            opt_close = ltp
                        else:
                            ltp = self.get_strike_ltp(opt_type, strike, meta.get("expiry"))
                            opt_high = opt_low = opt_close = ltp

                    if opt_high <= 0: opt_high = ltp
                    if opt_low <= 0:  opt_low  = ltp
                    if opt_close <= 0: opt_close = ltp

                    # Option Fibonacci Pivots (P, S1-S3, R1-R3) — TradingView Aligned
                    strike_piv = (self.strike_pivots.get(token)
                                  or (self.strike_pivots.get((opt_type, strike, meta.get("expiry"))) if meta.get("expiry") else None)
                                  or self.strike_pivots.get((opt_type, strike)))
                    if not strike_piv:
                        # No official-candle levels for this strike yet. An open trade on it (a strike
                        # added only because a trade is open there) still exits at its SL / targets.
                        if (token in snapshot and d.get("s_live") and _feed_ok
                                and d.get("s_date") == datetime.now().strftime("%Y-%m-%d")):
                            closed_np = self.forward_tracker.update_tick(
                                opt_type, strike, ltp, expiry=meta.get("expiry", ""), symbol=symbol,
                                bid=_safe_float(d.get("bid", 0.0)), ask=_safe_float(d.get("ask", 0.0)))
                            if closed_np:
                                self.alert_mgr.send_exit_alert(closed_np)
                        continue
                    opt_piv = strike_piv

                    # Level label for display column
                    level_info  = check_option_levels(ltp, opt_piv, opt_type)
                    level_info["signal"]

                    # ── Dual State Machine tracking (BUY on S2/S1, SELL on R2/R1) ──
                    exp = meta.get("expiry", "")
                    with self.lock:
                        buy_key  = (opt_type, strike, exp, "BUY") if exp else (opt_type, strike, "BUY")
                        sell_key = (opt_type, strike, exp, "SELL") if exp else (opt_type, strike, "SELL")
                        st_buy   = self.strategy_states.get(buy_key)
                        if not st_buy:
                            st_buy = StrategyStrikeState(opt_type, strike, expiry=exp, mode="BUY")
                            self.forward_tracker.seed_state(st_buy, symbol)
                            self.strategy_states[buy_key] = st_buy
                        st_sell  = self.strategy_states.get(sell_key)
                        if not st_sell:
                            st_sell = StrategyStrikeState(opt_type, strike, expiry=exp, mode="SELL")
                            self.forward_tracker.seed_state(st_sell, symbol)
                            self.strategy_states[sell_key] = st_sell

                        legacy_key = (opt_type, strike, exp) if exp else (opt_type, strike)
                        self.strategy_states[legacy_key] = st_buy if st_buy.state != "WAITING" else (st_sell if st_sell.state != "WAITING" else st_buy)
                        if (opt_type, strike) not in self.strategy_states:
                            self.strategy_states[(opt_type, strike)] = self.strategy_states[legacy_key]

                    now_tick = datetime.now()
                    # Setups move only on real trades from today's session, with today's
                    # traded high/low. Yesterday's close/high (what the feed shows before the
                    # first trade, or the saved candle) must never look like a sweep.
                    live_tick = bool(token in snapshot and d.get("s_live")
                                     and d.get("s_date") == now_tick.strftime("%Y-%m-%d")
                                     and _feed_ok)
                    # not an open trade before this tick ("Waiting", or an earlier trade's "… Closed")
                    _buy_was_waiting = st_buy.trade_status not in OPEN_TRADE_STATUSES
                    _buy_recorded = False
                    _sell_was_waiting, _sell_prev_state = st_sell.trade_status not in OPEN_TRADE_STATUSES, st_sell.state
                    _sell_recorded = False
                    if live_tick:
                        sm_high = d.get("s_high", 0) or ltp
                        sm_low  = d.get("s_low", 0) or ltp
                        st_buy.update_tick(ltp, opt_piv, now_tick, opt_high=sm_high, opt_low=sm_low)
                        st_sell.update_tick(ltp, opt_piv, now_tick, opt_high=sm_high, opt_low=sm_low)

                    # Check support reclaim (BUY) and resistance rejection (SELL) entries
                    buy_entry     = check_option_entry(ltp, opt_piv, opt_type,
                                                       ll=st_buy.ll, state=st_buy.state,
                                                       level=st_buy.trigger_level,
                                                       opt_low=opt_low)
                    sell_entry    = check_option_sell_entry(ltp, opt_piv, opt_type,
                                                            hh=st_sell.hh, state=st_sell.state,
                                                            level=st_sell.trigger_level,
                                                            opt_high=opt_high)
                    get_detailed_strike_zone(ltp, opt_piv)

                    # Market context tags for all 4 directions
                    sell_ctx = "Mkt Bullish ↑" if opt_type == "PE" else "Mkt Bearish ↓"
                    buy_ctx  = "Mkt Bullish ↑" if opt_type == "CE" else "Mkt Bearish ↓"

                    # Determine timeframe category for this strike setup
                    f15_focus = self.focus_15m or daily_focus.get("15M", {})
                    f1h_focus = self.focus_1h or daily_focus.get("1H", {})
                    f15_set = set(f15_focus.get("all_4", []) + f15_focus.get("all_6", []))
                    f1h_set = set(f1h_focus.get("all_4", []) + f1h_focus.get("all_6", []))
                    if strike in f15_set and strike in f1h_set:
                        trade_tf = "15M / 1H"
                    elif strike in f15_set:
                        trade_tf = "15M Intraday"
                    elif strike in f1h_set:
                        trade_tf = "1H Structure"
                    else:
                        trade_tf = ""   # not a 15M/1H pivot strike → never traded


                    # 1H Structure confluence for active trades
                    h1_buy_action = ""
                    h1_sell_action = ""
                    if h1_trade:
                        h1_bias_dir = h1_trade.get("bias", "NEUTRAL")
                        if opt_type == "CE":
                            h1_buy_action = "🟢 1H Buy Zone: Hold for Big Targets (T3-T5)" if h1_bias_dir == "CE" else ("⚠️ 1H Resistance: Safe Exit / Book Profit" if h1_bias_dir == "PE" else "")
                            h1_sell_action = "🔴 1H Sell Zone: Hold for Big Targets (T3-T5)" if h1_bias_dir == "PE" else ("⚠️ 1H Support: Safe Exit / Book Profit" if h1_bias_dir == "CE" else "")
                        elif opt_type == "PE":
                            h1_buy_action = "🔴 1H Sell Zone: Hold for Big Targets (T3-T5)" if h1_bias_dir == "PE" else ("⚠️ 1H Support: Safe Exit / Book Profit" if h1_bias_dir == "CE" else "")
                            h1_sell_action = "🟢 1H Buy Zone: Hold for Big Targets (T3-T5)" if h1_bias_dir == "CE" else ("⚠️ 1H Resistance: Safe Exit / Book Profit" if h1_bias_dir == "PE" else "")

                    # Entries & Alerts strictly restricted to LIVE MARKET, 15M / 1H FOCUS strikes & nearby pivot strikes
                    is_15m_focus = (strike in daily_focus.get("all_15m", [])) or (strike in f15_set)
                    is_1h_focus  = (strike in daily_focus.get("all_1h", []))  or (strike in f1h_set)
                    # Only 15M and 1H setups are traded / recorded
                    is_focus_strike = bool(trade_tf) and (is_15m_focus or is_1h_focus)
                    if mapped_strikes_mgr and mapped_strikes_mgr.is_restricted_mode():
                        is_focus_strike = is_focus_strike and mapped_strikes_mgr.is_strike_active(symbol, strike, opt_type)
                    mkt_open = is_live_market_open(now_tick)

                    # ── Evaluate SELL Entry ──
                    fp_sell = getattr(st_sell, "frozen_pivots", None) or opt_piv
                    if (sell_entry["entry"] and mkt_open and is_focus_strike and live_tick and sell_enabled()
                            and _options_on and at_entry_price(ltp, st_sell.entry_price, "SELL")):
                        in_sell_zone = (fp_sell["S2"] * 0.95 <= ltp <= fp_sell["R2"] * 1.05)
                        if in_sell_zone:
                            lvl = st_sell.trigger_level
                            exp_tag = f" {exp}" if exp else ""
                            re_lbl = f" [RE-ENTRY #{st_sell.entry_count} New HH SL]" if st_sell.sl_hit_count > 0 else ""
                            sig_act = f"SELL {opt_type}{exp_tag}{re_lbl}"
                            active_alerts.append(
                                f"{sig_act} @ {ltp:.2f} | {sell_ctx} | {lvl} Reject "
                                f"→ T1:{sell_entry['T1']} T2:{sell_entry['T2']} T3:{sell_entry['T3']} T4:{sell_entry['T4']} T5:{sell_entry['T5']} | SL:{sell_entry['SL']} "
                                f"| Zone: Above S2({fp_sell['S2']:.1f}) Below R2({fp_sell['R2']:.1f})"
                            )
                            self._last_ft_sync_ts = 0.0   # push the new entry to the sheet right away
                            _b_val = _safe_float(d.get("bid", 0.0))
                            _a_val = _safe_float(d.get("ask", 0.0))
                            _new_trade = self.forward_tracker.log_entry(
                                symbol, opt_type, strike, "SELL",
                                round(ltp, 2),          # Live market data entry price (LTP)
                                st_sell.sl,                   # HH locked at sweep
                                st_sell.targets[0] if len(st_sell.targets) > 0 else sell_entry['T1'],
                                st_sell.targets[1] if len(st_sell.targets) > 1 else sell_entry['T2'],
                                st_sell.targets[2] if len(st_sell.targets) > 2 else sell_entry['T3'],
                                st_sell.targets[3] if len(st_sell.targets) > 3 else sell_entry['T4'],
                                st_sell.targets[4] if len(st_sell.targets) > 4 else sell_entry['T5'],
                                opt_piv=opt_piv, timeframe=trade_tf,
                                token=token, exchange=self.exchange,
                                expiry=exp, levels=strike_levels_tf(strike, f15_focus, f1h_focus),
                                bid=_b_val, ask=_a_val
                            )
                            _sell_recorded = bool(_new_trade)
                            if _new_trade:   # alert only when a trade was actually recorded
                                self.alert_mgr.send_alert_once(
                                    symbol, opt_type, strike, sig_act, ltp,
                                    f"{sell_ctx} | {lvl} Reject | New HH SL:{sell_entry['SL']:.1f}",
                                    sell_entry['SL'], sell_entry['T1']
                                )

                    # A SELL confirmed on this tick but not recorded (after the 3 PM entry cutoff, not a
                    # traded strike, outside the zone, or the tracker refused it) must not leave the strike
                    # shown as an open trade that no tracker, square-off or broker order follows.
                    if _sell_was_waiting and st_sell.trade_status == "Active" and not _sell_recorded:
                        st_sell.unconfirm_sell(_sell_prev_state)

                    # ── Evaluate BUY Entry ──
                    fp_buy = getattr(st_buy, "frozen_pivots", None) or opt_piv
                    if (buy_entry["entry"] and mkt_open and is_focus_strike and live_tick and _options_on
                            and buy_entry_ok(ltp, st_buy.entry_price, st_buy.sl,
                                             st_buy.targets[0] if st_buy.targets else 0.0)):
                        in_buy_zone = (fp_buy["S2"] * 0.95 <= ltp <= fp_buy["R2"] * 1.05)
                        if in_buy_zone:
                            lvl = st_buy.trigger_level
                            re_lbl = f" [RE-ENTRY #{st_buy.entry_count} New LL SL]" if st_buy.sl_hit_count > 0 else ""
                            exp_tag = f" {exp}" if exp else ""
                            sig_act = f"BUY {opt_type}{exp_tag}{re_lbl}"
                            active_alerts.append(
                                f"{sig_act} @ {ltp:.2f} | {buy_ctx} | {lvl} Reclaim "
                                f"→ T1:{buy_entry['T1']} T2:{buy_entry['T2']} T3:{buy_entry['T3']} T4:{buy_entry['T4']} T5:{buy_entry['T5']} | SL:{buy_entry['SL']} "
                                f"| Zone: Above S2({fp_buy['S2']:.1f}) Below R2({fp_buy['R2']:.1f})"
                            )
                            self._last_ft_sync_ts = 0.0   # push the new entry to the sheet right away
                            _b_val = _safe_float(d.get("bid", 0.0))
                            _a_val = _safe_float(d.get("ask", 0.0))
                            _new_trade = self.forward_tracker.log_entry(
                                symbol, opt_type, strike, "BUY",
                                round(ltp, 2),          # Live market data entry price (LTP)
                                st_buy.sl,                   # LL locked at sweep
                                st_buy.targets[0] if len(st_buy.targets) > 0 else buy_entry['T1'],
                                st_buy.targets[1] if len(st_buy.targets) > 1 else buy_entry['T2'],
                                st_buy.targets[2] if len(st_buy.targets) > 2 else buy_entry['T3'],
                                st_buy.targets[3] if len(st_buy.targets) > 3 else buy_entry['T4'],
                                st_buy.targets[4] if len(st_buy.targets) > 4 else buy_entry['T5'],
                                opt_piv=opt_piv, timeframe=trade_tf,
                                token=token, exchange=self.exchange,
                                expiry=exp, levels=strike_levels_tf(strike, f15_focus, f1h_focus),
                                bid=_b_val, ask=_a_val
                            )
                            _buy_recorded = bool(_new_trade)
                            if _new_trade:   # alert only when a trade was actually recorded
                                self.alert_mgr.send_alert_once(
                                    symbol, opt_type, strike, sig_act, ltp,
                                    f"{buy_ctx} | {lvl} Reclaim | New LL SL:{buy_entry['SL']:.1f}",
                                    buy_entry['SL'], buy_entry['T1']
                                )

                    # A BUY the state machine confirmed on this tick but that was not recorded (strike
                    # not traded, price outside the zone, or the tracker refused it) must not leave the
                    # strike stuck as "Active" with no trade: go back to watching the break.
                    if _buy_was_waiting and st_buy.trade_status == "Active" and not _buy_recorded:
                        st_buy.unconfirm_buy()

                    _s2_raw = opt_piv.get("S2", 0)
                    _blvl_d = entry_level(opt_type)
                    is_s1_buy = (_blvl_d == "S1" or _s2_raw <= 0.05 or st_buy.trigger_level == "S1")

                    # BUY Signal text:
                    if st_buy.state == "CONFIRMED_BUY" and (st_buy.trade_status == "Active" or "Target" in st_buy.trade_status):
                        lvl = st_buy.trigger_level
                        ep  = st_buy.entry_price
                        h1_tag = f" | {h1_buy_action}" if h1_buy_action else ""
                        tg_tag = f" | {st_buy.trade_status}" if st_buy.trade_status != "Active" else ""
                        signal_buy = f"★ BUY {opt_type} [{buy_ctx} | {lvl} Reclaim | Entry@{lvl}:{ep:.2f} | SL:{st_buy.sl:.1f}{tg_tag}{h1_tag}]"
                    elif st_buy.state == "TRADING_IN_FAVOR_BUY":
                        _lvl = "S1" if is_s1_buy else "S2"
                        signal_buy = f"★ {opt_type} {_lvl} Push In Favour [{buy_ctx}] — Confirming Buy Entry"
                    elif st_buy.state.startswith("RETEST_S"):
                        _lvl = "S1" if ("S1" in st_buy.state or is_s1_buy) else "S2"
                        signal_buy = f"★ {opt_type} RETEST {_lvl} [{buy_ctx}] LL:{st_buy.ll:.1f} — Watching Retest Hold"
                    elif st_buy.state.startswith("SWEEP_S"):
                        _lvl = "S1" if ("S1" in st_buy.state or is_s1_buy) else "S2"
                        signal_buy = f"★ {opt_type} SWEEP {_lvl} [{buy_ctx}] LL:{st_buy.ll:.1f} — Watching for reclaim"
                    elif st_buy.state.startswith("RECLAIM_S"):
                        _lvl = "S1" if ("S1" in st_buy.state or is_s1_buy) else "S2"
                        signal_buy = f"★ {opt_type} RECLAIM {_lvl} [{buy_ctx}] — Awaiting bullish candle close"
                    else:
                        if is_s1_buy:
                            _b_lvl = "S1"
                            _b_ep  = round(st_buy.entry_price if st_buy.entry_price > 0 else st_buy.conf_high if st_buy.conf_high > 0 else (st_buy.frozen_s1 or opt_piv.get("S1", 0)), 2)
                            signal_buy = f"★ BUY {opt_type} [Entry@S1:{_b_ep:.1f} | LL SL ({'S1 setting' if _blvl_d == 'S1' else ('S2<=0' if _s2_raw <= 0.05 else 'S1 first')})]"
                        else:
                            _b_lvl = "S2"
                            _b_ep  = round(st_buy.entry_price if st_buy.entry_price > 0 else st_buy.conf_high if st_buy.conf_high > 0 else (st_buy.frozen_s2 or _s2_raw), 2)
                            signal_buy = f"★ BUY {opt_type} [Entry@S2:{_b_ep:.1f} | LL SL]"

                    # SELL Signal text:
                    if st_sell.state == "CONFIRMED_SELL" and (st_sell.trade_status == "Active" or "Target" in st_sell.trade_status):
                        lvl = st_sell.trigger_level
                        ep  = st_sell.entry_price
                        h1_tag = f" | {h1_sell_action}" if h1_sell_action else ""
                        tg_tag = f" | {st_sell.trade_status}" if st_sell.trade_status != "Active" else ""
                        signal_sell = f"▼ SELL {opt_type} [{sell_ctx} | {lvl} Reject | Entry@{lvl}:{ep:.2f} | SL:{st_sell.sl:.1f}{tg_tag}{h1_tag}]"
                    elif st_sell.state == "TRADING_IN_FAVOR_SELL":
                        signal_sell = f"▼ {opt_type} R2 Drop In Favour [{sell_ctx}] — Confirming Sell Entry"
                    elif st_sell.state == "RETEST_R2":
                        signal_sell = f"▼ {opt_type} RETEST R2 [{sell_ctx}] HH:{st_sell.hh:.1f} — Watching Retest Hold"
                    elif st_sell.state == "SWEEP_R2":
                        signal_sell = f"▼ {opt_type} SWEEP R2 [{sell_ctx}] HH:{st_sell.hh:.1f} — Watching for rejection"
                    elif st_sell.state == "RECLAIM_R2":
                        signal_sell = f"▼ {opt_type} REJECT R2 [{sell_ctx}] — Awaiting bearish candle close"
                    else:
                        _s_ep = round(st_sell.frozen_r2 or opt_piv.get("R2", 0) or opt_piv.get("R1", 0), 2)
                        _s_lvl = "R2" if (st_sell.frozen_r2 or opt_piv.get("R2", 0)) > 1.0 else "R1"
                        signal_sell = f"▼ SELL {opt_type} [Entry@{_s_lvl}:{_s_ep:.1f} | HH SL]"

                    # Update forward test tick tracking for target/SL exit
                    # (only real trades from today can hit a target or SL)
                    _b_val = _safe_float(d.get("bid", 0.0))
                    _a_val = _safe_float(d.get("ask", 0.0))
                    closed_t = (self.forward_tracker.update_tick(opt_type, strike, ltp, expiry=exp, symbol=symbol, bid=_b_val, ask=_a_val)
                                if live_tick else None)

                    if closed_t:
                        self.alert_mgr.send_exit_alert(closed_t)
                        # Keep the setup state machine in step with the tracker: the trade is over,
                        # so the strike waits for a FRESH sweep before any new entry (no instant re-entry
                        # on the same confirmation with a stale, already-trailed SL).
                        _st_done = st_buy if closed_t.get("Action") == "BUY" else st_sell
                        _st_done.trade_status = f"{closed_t.get('Exit_Reason', 'Exit')} Closed"
                        _st_done.state = "WAITING"
                        if "SL" in str(closed_t.get("Exit_Reason", "")):
                            _st_done.sl_hit_count += 1   # labels the next entry as a re-entry (and alerts it)
                        self._last_ft_sync_ts = 0.0   # record SL/target exit immediately
                        self.sync_forward_test_to_sheet()
                        self.sync_multi_symbol_sheet()

                    # A trade the tracker closed elsewhere (3 PM square-off, restart, manual exit)
                    # leaves the strike's open-trade status: the row moves to "Done today"
                    for _st_inst in (st_buy, st_sell):
                        sync_state_closed(_st_inst, self.forward_tracker, symbol, ltp=_safe_float(d.get("ltp", 0)), exchange=self.exchange,
                                          token=token, timeframe=trade_tf or "15M Intraday")

                    # Stale-reset hook: sync ForwardTestTracker with state machines
                    for _st_inst in (st_buy, st_sell):
                        if _st_inst.stale_reset:
                            _st_inst.stale_reset = False
                            closed_stale = self.forward_tracker.manual_close(
                                opt_type, strike, ltp, reason="Stale Entry Reset", expiry=exp, symbol=symbol
                            )
                            if closed_stale:
                                _stale_date = datetime.now().strftime('%Y-%m-%d')
                                _stale_key  = (symbol, opt_type, strike, exp, closed_stale['Action'], _stale_date) if exp else (symbol, opt_type, strike, closed_stale['Action'], _stale_date)
                                self.forward_tracker._closed_keys_today.discard(_stale_key)
                                self.forward_tracker._closed_keys_today.discard((opt_type, strike, exp, closed_stale['Action'], _stale_date))
                                self.forward_tracker._closed_keys_today.discard((opt_type, strike, closed_stale['Action'], _stale_date))
                                print(f"⚠️  [STALE RESET] {symbol} {opt_type} {strike}{' ' + exp if exp else ''}: "
                                      f"old entry={closed_stale['Entry_Price']:.2f} cleared | fresh signal will re-form")
                                self.sync_forward_test_to_sheet()
                                self.sync_multi_symbol_sheet()

                    # ── Assemble Paired Watch Items (BUY + SELL) ──
                    if opt_piv and ltp > 0:
                        tok_meta = self.token_to_meta.get(token, {})
                        _ctk = contract_tick(token, symbol, self.exchange)   # this contract's tick
                        is_15m_focus = (strike in daily_focus.get("all_15m", []))
                        is_1h_focus  = (strike in daily_focus.get("all_1h", []))
                        strike_tag = ""
                        if is_15m_focus and is_1h_focus:
                            strike_tag = "[⭐15M & ⏳1H]"
                        elif is_15m_focus:
                            strike_tag = "[⭐15M Focus]"
                        elif is_1h_focus:
                            strike_tag = "[⏳1H Focus]"

                        tok_oi  = d.get("oi",  0)
                        tok_vol = d.get("vol", 0)
                        eff_ll  = (st_buy.day_low or st_sell.day_low) if (st_buy.day_low or st_sell.day_low) > 0 else round(opt_low if opt_low > 0 else ltp, 2)
                        eff_hh  = (st_buy.day_high or st_sell.day_high) if (st_buy.day_high or st_sell.day_high) > 0 else round(opt_high if opt_high > 0 else ltp, 2)
                        # Once a trade is taken, HH (BUY) / LL (SELL) is the high / low reached AFTER
                        # the entry, not the strike's day high / low from before it (AJ, 21 Dec).
                        hh_buy = post_entry_extreme(self.forward_tracker, st_buy, "BUY", symbol, opt_type, strike, exp) or eff_hh
                        ll_sell = post_entry_extreme(self.forward_tracker, st_sell, "SELL", symbol, opt_type, strike, exp) or eff_ll

                        # BUY Watch Item (S2 or S1 Buyer Area)
                        disp_s3_b = round(max(fp_buy.get('S3', opt_piv['S3']), 0.05), 2)
                        disp_s2_b = round(max(fp_buy.get('S2', opt_piv['S2']), 0.05), 2)
                        disp_s1_b = round(max(fp_buy.get('S1', opt_piv['S1']), 0.05), 2)
                        disp_p_b  = round(fp_buy.get('P',  opt_piv['P']),  2)
                        disp_r1_b = round(fp_buy.get('R1', opt_piv['R1']), 2)
                        disp_r2_b = round(fp_buy.get('R2', opt_piv['R2']), 2)
                        disp_r3_b = round(fp_buy.get('R3', opt_piv['R3']), 2)

                        is_s1_buy = (entry_level(opt_type) == "S1" or opt_piv.get('S2', 0) <= 0.05 or disp_s2_b <= 0.05 or st_buy.trigger_level == "S1")
                        if is_s1_buy:
                            calc_ep_b = round(st_buy.entry_price if st_buy.entry_price > 0 else st_buy.conf_high if st_buy.conf_high > 0 else (st_buy.frozen_s1 if st_buy.frozen_s1 > 0 else disp_s1_b), 2)
                            _s1_why = "S1 setting" if entry_level(opt_type) == "S1" else "S2<=0" if (opt_piv.get('S2', 0) <= 0.05 or disp_s2_b <= 0.05) else "S1 first"
                            zone_text = f"{strike_tag} Buy Zone Above S1 ({calc_ep_b:.1f}) [{_s1_why}]".strip()
                            plan_buy_zone = f"BUY S1={disp_s1_b:.1f} ({_s1_why}) | T1:{disp_p_b:.1f} T2:{disp_r1_b:.1f}"
                            tgts_b = list(st_buy.targets) if st_buy.targets else [disp_p_b, disp_r1_b, disp_r2_b, disp_r3_b, round(disp_r3_b * 1.05, 2)]
                        else:
                            calc_ep_b = round(st_buy.entry_price if st_buy.entry_price > 0 else st_buy.conf_high if st_buy.conf_high > 0 else (st_buy.frozen_s2 if st_buy.frozen_s2 > 0 else disp_s2_b), 2)
                            zone_text = f"{strike_tag} Buy Zone Above S2 ({calc_ep_b:.1f})".strip()
                            plan_buy_zone = f"BUY S2={disp_s2_b:.1f} | T1:{disp_s1_b:.1f} P:{disp_p_b:.1f}"
                            tgts_b = list(st_buy.targets) if st_buy.targets else [disp_s1_b, disp_p_b, disp_r1_b, disp_r2_b, disp_r3_b]

                        if st_buy.sl > 0:
                            calc_sl_b = round(st_buy.sl, 2)
                        elif st_buy.trade_status in OPEN_TRADE_STATUSES or "RECLAIM" in st_buy.state or "CONFIRMED_BUY" in st_buy.state:
                            calc_sl_b = eff_ll if (0 < eff_ll < calc_ep_b) else round(calc_ep_b * 0.90, 2)
                        else:
                            calc_sl_b = 0.0

                        watch_buy = {
                            "side":         "BUY",
                            "type":         opt_type,
                            "strike":       strike,
                            "ltp":          ltp,
                            "high":         opt_high,
                            "low":          opt_low,
                            "oi":           tok_oi,
                            "vol":          tok_vol,
                            "zone":         zone_text,
                            "expiry":       tok_meta.get("expiry", "-"),
                            "is_15m":       is_15m_focus,
                            "is_1h":        is_1h_focus,
                            "is_nearby":    False,
                            "s3":           disp_s3_b,
                            "s2":           disp_s2_b,
                            "s1":           disp_s1_b,
                            "p":            disp_p_b,
                            "r1":           disp_r1_b,
                            "r2":           disp_r2_b,
                            "r3":           disp_r3_b,
                            "category":     "CE_SUP" if opt_type == "CE" else "PE_SUP",
                            "status":       signal_buy,
                            "m5_state":     st_buy.state,
                            "trigger":      st_buy.trigger_level,
                            "trade_status": st_buy.trade_status,
                            "ll":           eff_ll,
                            "hh":           hh_buy,
                            "sl":           tick_px(calc_sl_b, tick=_ctk),
                            "entry_sl":     tick_px(st_buy.entry_sl, tick=_ctk),
                            "entry_price":  tick_px(calc_ep_b, tick=_ctk),
                            "targets":      [tick_px(v, tick=_ctk) for v in tgts_b],
                            "target":       tick_px(tgts_b[0], tick=_ctk) if tgts_b else 0.0,
                            "t1":           tick_px(tgts_b[0], tick=_ctk) if len(tgts_b) > 0 else 0.0,
                            "t2":           tick_px(tgts_b[1], tick=_ctk) if len(tgts_b) > 1 else 0.0,
                            "t3":           tick_px(tgts_b[2], tick=_ctk) if len(tgts_b) > 2 else 0.0,
                            "t4":           tick_px(tgts_b[3], tick=_ctk) if len(tgts_b) > 3 else 0.0,
                            "plan_s2":      round(max(opt_piv.get("S2", 0), 0.05), 2),
                            "plan_s1":      round(max(opt_piv.get("S1", 0), 0.05), 2),
                            "plan_p":       round(opt_piv.get("P",  0), 2),
                            "plan_r1":      round(opt_piv.get("R1", 0), 2),
                            "plan_r2":      round(opt_piv.get("R2", 0), 2),
                            "plan_buy_zone":  plan_buy_zone,
                            "plan_sell_zone": (f"SELL R1={opt_piv.get('R1',0):.1f} | T1:{opt_piv.get('P',0):.1f} S1:{opt_piv.get('S1',0):.1f}" if (entry_level("SELL") == "R1" or (entry_level("SELL") == "R1R2" and st_sell.trigger_level != "R2")) else f"SELL R2={opt_piv.get('R2',0):.1f} | T1:{opt_piv.get('R1',0):.1f} P:{opt_piv.get('P',0):.1f}"),
                        }

                        # SELL Watch Item (R2 Seller Area)
                        disp_s3_s = round(fp_sell.get('S3', opt_piv['S3']), 2)
                        disp_s2_s = round(fp_sell.get('S2', opt_piv['S2']), 2)
                        disp_s1_s = round(fp_sell.get('S1', opt_piv['S1']), 2)
                        disp_p_s  = round(fp_sell.get('P',  opt_piv['P']),  2)
                        disp_r1_s = round(fp_sell.get('R1', opt_piv['R1']), 2)
                        disp_r2_s = round(fp_sell.get('R2', opt_piv['R2']), 2)
                        disp_r3_s = round(fp_sell.get('R3', opt_piv['R3']), 2)

                        calc_ep_s = round(st_sell.entry_price if st_sell.entry_price > 0 else st_sell.conf_low if st_sell.conf_low > 0 else (disp_r1_s if (st_sell.trigger_level == "R1" or disp_r2_s <= 1.0) else disp_r2_s), 2)
                        if st_sell.sl > 0:
                            calc_sl_s = round(st_sell.sl, 2)
                        elif st_sell.trade_status in OPEN_TRADE_STATUSES or "REJECT" in st_sell.state or "CONFIRMED_SELL" in st_sell.state:
                            calc_sl_s = eff_hh if (eff_hh > calc_ep_s) else round(calc_ep_s * 1.10, 2)
                        else:
                            calc_sl_s = 0.0

                        tgts_s = list(st_sell.targets) if st_sell.targets else [disp_r1_s, disp_p_s, disp_s1_s, disp_s2_s, disp_s3_s]

                        watch_sell = {
                            "side":         "SELL",
                            "type":         opt_type,
                            "strike":       strike,
                            "ltp":          ltp,
                            "high":         opt_high,
                            "low":          opt_low,
                            "oi":           tok_oi,
                            "vol":          tok_vol,
                            "zone":         f"{strike_tag} Sell Area Below R2 ({calc_ep_s:.1f})".strip(),
                            "expiry":       tok_meta.get("expiry", "-"),
                            "is_15m":       is_15m_focus,
                            "is_1h":        is_1h_focus,
                            "is_nearby":    False,
                            "s3":           disp_s3_s,
                            "s2":           disp_s2_s,
                            "s1":           disp_s1_s,
                            "p":            disp_p_s,
                            "r1":           disp_r1_s,
                            "r2":           disp_r2_s,
                            "r3":           disp_r3_s,
                            "category":     "PE_RES" if opt_type == "PE" else "CE_RES",
                            "status":       signal_sell,
                            "m5_state":     st_sell.state,
                            "trade_status": st_sell.trade_status,
                            "ll":           ll_sell,
                            "hh":           eff_hh,
                            "sl":           tick_px(calc_sl_s, tick=_ctk),
                            "entry_sl":     tick_px(st_sell.entry_sl, tick=_ctk),
                            "entry_price":  tick_px(calc_ep_s, tick=_ctk),
                            "targets":      [tick_px(v, tick=_ctk) for v in tgts_s],
                            "target":       tick_px(tgts_s[0], tick=_ctk) if tgts_s else 0.0,
                            "t1":           tick_px(tgts_s[0], tick=_ctk) if len(tgts_s) > 0 else 0.0,
                            "t2":           tick_px(tgts_s[1], tick=_ctk) if len(tgts_s) > 1 else 0.0,
                            "t3":           tick_px(tgts_s[2], tick=_ctk) if len(tgts_s) > 2 else 0.0,
                            "t4":           tick_px(tgts_s[3], tick=_ctk) if len(tgts_s) > 3 else 0.0,
                            "plan_s2":      round(opt_piv.get("S2", 0), 2),
                            "plan_s1":      round(opt_piv.get("S1", 0), 2),
                            "plan_p":       round(opt_piv.get("P",  0), 2),
                            "plan_r1":      round(opt_piv.get("R1", 0), 2),
                            "plan_r2":      round(opt_piv.get("R2", 0), 2),
                            "plan_buy_zone":  f"BUY S2={opt_piv.get('S2',0):.1f} | T1:{opt_piv.get('S1',0):.1f} P:{opt_piv.get('P',0):.1f}",
                            "plan_sell_zone": (f"SELL R1={opt_piv.get('R1',0):.1f} | T1:{opt_piv.get('P',0):.1f} S1:{opt_piv.get('S1',0):.1f}" if (entry_level("SELL") == "R1" or (entry_level("SELL") == "R1R2" and st_sell.trigger_level != "R2")) else f"SELL R2={opt_piv.get('R2',0):.1f} | T1:{opt_piv.get('R1',0):.1f} P:{opt_piv.get('P',0):.1f}"),
                        }

                        all_watch.append(watch_buy)
                        if sell_enabled():           # SELL strikes stay hidden until SELL is on
                            all_watch.append(watch_sell)
                            pe_res_watch.append(watch_sell)

                # Update live watchlist for UI
                with self.lock:
                    self.reversal_alerts  = active_alerts
                    self.s1_s2_watchlist  = all_watch
                    self.ce_sup_watchlist = ce_sup_watch
                    self.pe_res_watchlist = pe_res_watch

                # ── Construct Google Sheet Scanner rows — split CE / PE ────
                datetime.now().strftime("%d-%b-%Y %H:%M")
                all_focus_set = set(daily_focus.get("all_focus", daily_focus.get("all_4", [])))

                col_headers = [
                    "Expiry", "Type", "Strike", "Side", "LTP", "OI", "Volume", "Trading Zone", "Pivot P", "S1", "S2", "R1", "R2",
                    "5M State", "LL", "HH", "Signal", "SL", "Entry", "T1", "T2", "T3", "Status", "Updated"
                ]

                def _make_row(w):
                    # LL = day's running lowest low; HH = day's running highest high
                    # These come from st_state.day_low/day_high and must NOT fall back to opt_high/low
                    ll_val  = w.get("ll", 0)   # day_low: strict running min
                    hh_val  = w.get("hh", 0)   # day_high: strict running max
                    w.get("type", "CE")
                    sig_txt = w.get("status", "")
                    m5_st   = w.get("m5_state", "")
                    w.get("zone", "")
                    w.get("category", "")
                    sl_val  = w.get("sl", 0)

                    # Determine setup side: BUY (from S2) or SELL (from R2) — decided once in the
                    # reversal pairing step and stored on the watch item as "side".
                    is_buy = (w.get("side", "BUY") == "BUY")
                    side_badge = "🟢 BUY" if is_buy else "🔴 SELL"

                    ll_str = f"{ll_val:.2f}" if ll_val > 0 else "-"
                    hh_str = f"{hh_val:.2f}" if hh_val > 0 else "-"

                    trade_st_row = w.get("trade_status", "Waiting")
                    s2_raw = w.get("s2", 0)
                    s1_raw = w.get("s1", 0)
                    is_s1_buy = (s2_raw <= 0.05 or "S1" in m5_st or "S1" in sig_txt)

                    if is_buy:
                        planned_ep = round(s1_raw if is_s1_buy else s2_raw, 2)
                        # SL is calculated AFTER entry: LL when price reclaims S1/S2 and candle close gives entry
                        sl_str = display_sl(trade_st_row, m5_st, sl_val, True, planned_ep, ll=ll_val, entry_sl=w.get("entry_sl", 0))
                    else:
                        planned_ep = round(w.get("r2", 0) if w.get("r2", 0) > 1.0 else w.get("r1", 0), 2)
                        # SL is calculated AFTER entry: HH when price rejects R2 and candle close gives entry
                        sl_str = display_sl(trade_st_row, m5_st, sl_val, False, planned_ep, hh=hh_val, entry_sl=w.get("entry_sl", 0))

                    # Targets T1 / T2 / T3 from the full target ladder
                    tgts = w.get("targets", [])
                    if len(tgts) > 0 and tgts[0] > 0:
                        t1_str = f"{tgts[0]:.2f}"
                        t2_str = f"{tgts[1]:.2f}" if len(tgts) > 1 and tgts[1] > 0 else "-"
                        t3_str = f"{tgts[2]:.2f}" if len(tgts) > 2 and tgts[2] > 0 else "-"
                    elif is_buy and is_s1_buy:
                        t1_str = f"{w.get('p', 0):.2f}"
                        t2_str = f"{w.get('r1', 0):.2f}"
                        t3_str = f"{w.get('r2', 0):.2f}"
                    elif is_buy:
                        t1_str = f"{w.get('s1', 0):.2f}"
                        t2_str = f"{w.get('p', 0):.2f}"
                        t3_str = f"{w.get('r1', 0):.2f}"
                    else:
                        t1_str = f"{w.get('r1', 0):.2f}"
                        t2_str = f"{w.get('p', 0):.2f}"
                        t3_str = f"{w.get('s1', 0):.2f}"

                    # Format OI and Volume in K / L for readability
                    oi_val  = w.get("oi",  0)
                    vol_val = w.get("vol", 0)
                    oi_str  = (f"{oi_val/100000:.1f}L"  if oi_val  >= 100000 else
                               (f"{oi_val/1000:.1f}K"   if oi_val  >= 1000   else str(oi_val)))
                    vol_str = (f"{vol_val/100000:.1f}L" if vol_val >= 100000 else
                               (f"{vol_val/1000:.1f}K"  if vol_val >= 1000   else str(vol_val)))

                    ep_val = w.get("entry_price", 0)
                    entry_str = f"{ep_val:.2f}" if ep_val and ep_val > 0 else "-"

                    return [
                        w.get("expiry", "-"),
                        w["type"],
                        w["strike"],
                        side_badge,
                        round(w["ltp"], 2),
                        oi_str,
                        vol_str,
                        w.get("zone", "-"),
                        round(w.get("p",  0.0), 2),
                        round(w.get("s1", 0.0), 2),
                        round(w.get("s2", 0.0), 2),
                        round(w.get("r1", 0.0), 2),
                        round(w.get("r2", 0.0), 2),
                        w.get("m5_state", "WAITING"),
                        ll_str,   # LL of the day
                        hh_str,   # HH of the day
                        w.get("status", "-"),
                        sl_str,   # SL column
                        entry_str,  # Entry Price
                        t1_str,   # T1
                        t2_str,   # T2
                        t3_str,   # T3
                        w.get("trade_status", "Waiting"),
                        now_str
                    ]

                # Separate CE and PE watch items, each sorted: expiry, focus first, strike asc, side BUY before SELL
                ce_items = sorted(
                    [w for w in all_watch if w["type"] == "CE"],
                    key=lambda w: (
                        w.get("expiry", ""),
                        0 if w["strike"] in all_focus_set else 1,
                        w["strike"],
                        0 if w.get("side") == "BUY" else 1
                    )
                )
                pe_items = sorted(
                    [w for w in all_watch if w["type"] == "PE"],
                    key=lambda w: (
                        w.get("expiry", ""),
                        0 if w["strike"] in all_focus_set else 1,
                        w["strike"],
                        0 if w.get("side") == "BUY" else 1
                    )
                )

                def _rows_with_expiry_dividers(items):
                    """Insert a 1-row expiry header between expiry groups."""
                    rows  = []
                    cur_exp = None
                    for w in items:
                        exp = w.get("expiry", "-")
                        if exp != cur_exp:
                            cur_exp = exp
                            divrow = [f"── Expiry: {exp} ──"] + [""] * 23
                            rows.append(divrow)
                        rows.append(_make_row(w))
                    return rows

                ce_rows = _rows_with_expiry_dividers(ce_items)
                pe_rows = _rows_with_expiry_dividers(pe_items)

                # Pad each section (24 columns: includes Side & Entry Price)
                min_rows = max(len(sorted_strikes), 1)
                ce_rows += [[""] * 24 for _ in range(max(0, min_rows - len(ce_rows)))]
                pe_rows += [[""] * 24 for _ in range(max(0, min_rows - len(pe_rows)))]

                # ── ROW 1: Spot + Market Direction + Live Time ─────────────
                r1_text = f"⚡ {symbol} SPOT: {spot:.2f}  |  Market: {mkt_dir.get('direction','-')}  |  15M Zone: {z15m}  |  1H Zone: {z1h}  |  Live: {now_str}"

                # ── ROW 2: 15-Minute Intraday Section Banner ────────────────
                f15 = self.focus_15m or daily_focus.get("15M", {})
                r2_text = (
                    f"⏱️ 15-MIN INTRADAY PIVOTS: P={piv_15m_mtf.get('P','-')} S1={piv_15m_mtf.get('S1','-')} S2={piv_15m_mtf.get('S2','-')} R1={piv_15m_mtf.get('R1','-')} R2={piv_15m_mtf.get('R2','-')}  ||  "
                    f"15M FOCUS STRIKES ➜ CE1: {f15.get('CE1','-')}  CE2: {f15.get('CE2','-')} (Resistance) | P: {'/'.join(str(x) for x in f15.get('p_strikes', [])) or f15.get('P_STRIKE','-')} (CE+PE) | "
                    f"PE1: {f15.get('PE1','-')}  PE2: {f15.get('PE2','-')} (Support)"
                )

                # ── ROW 3: 1-Hour Timeframe Section Banner ──────────────────
                f1h = self.focus_1h or daily_focus.get("1H", {})
                r3_text = (
                    f"⏳ 1-HOUR TIMEFRAME PIVOTS: P={h1_piv_mtf.get('P','-')} S1={h1_piv_mtf.get('S1','-')} S2={h1_piv_mtf.get('S2','-')} R1={h1_piv_mtf.get('R1','-')} R2={h1_piv_mtf.get('R2','-')}  ||  "
                    f"1H STRUCTURE STRIKES ➜ CE1: {f1h.get('CE1','-')}  CE2: {f1h.get('CE2','-')} (Resistance) | P: {'/'.join(str(x) for x in f1h.get('p_strikes', [])) or f1h.get('P_STRIKE','-')} (CE+PE) | "
                    f"PE1: {f1h.get('PE1','-')}  PE2: {f1h.get('PE2','-')} (Support)"
                )

                # ── ROW 4: Strategy Alerts Banner ───────────────────────────
                if active_alerts:
                    r4_text = f"🚨 ENTRY ALERTS ({len(active_alerts)}): " + "  |  ".join(active_alerts[:3])
                else:
                    r4_text = "REVERSAL STRATEGY: S2 Reclaim (BUY) & R2 Rejection (SELL) Active across All Timeframes"

                # ── Max OI per expiry header lines ────────────────────────────
                oi_by_exp_snap = self.oi_data.get("oi_by_exp", {})
                oi_header_parts = []
                for exp_k, exp_oi in sorted(oi_by_exp_snap.items()):
                    if not exp_oi: continue
                    mc_s = max(exp_oi, key=lambda s: exp_oi[s].get("CE", 0), default=None)
                    mp_s = max(exp_oi, key=lambda s: exp_oi[s].get("PE", 0), default=None)
                    mc_v = exp_oi[mc_s]["CE"] if mc_s else 0
                    mp_v = exp_oi[mp_s]["PE"] if mp_s else 0
                    mc_fmt = f"{mc_v/100000:.1f}L" if mc_v >= 100000 else f"{mc_v/1000:.0f}K"
                    mp_fmt = f"{mp_v/100000:.1f}L" if mp_v >= 100000 else f"{mp_v/1000:.0f}K"
                    oi_header_parts.append(f"{exp_k}: CE MaxOI@{mc_s}({mc_fmt})  PE MaxOI@{mp_s}({mp_fmt})")
                oi_header_text = "📊 OI SUMMARY: " + "  ||  ".join(oi_header_parts) if oi_header_parts else "📊 OI SUMMARY: Waiting for data..."

                # ── Section banners ──────────────────────────────────────────
                ce_banner = [f"📗 CALL (CE) — BUY & SELL DUAL SCANNER  |  {len(ce_items)} active  |  15M Focus: {f15.get('CE1','-')}, {f15.get('CE2','-')}  |  1H Focus: {f1h.get('CE1','-')}, {f1h.get('CE2','-')}"] + [""] * 23
                pe_banner = [f"📕 PUT (PE)  — BUY & SELL DUAL SCANNER  |  {len(pe_items)} active  |  15M Focus: {f15.get('PE1','-')}, {f15.get('PE2','-')}  |  1H Focus: {f1h.get('PE1','-')}, {f1h.get('PE2','-')}"] + [""] * 23
                divider   = ["─" * 20] + [""] * 23

                full_grid = (
                    [[r1_text] + [""] * 23,
                     [r2_text] + [""] * 23,
                     [r3_text] + [""] * 23,
                     [r4_text] + [""] * 23,
                     [oi_header_text] + [""] * 23,
                     [""] * 24,
                     ce_banner,
                     col_headers]
                    + ce_rows
                    + [divider, pe_banner, col_headers]
                    + pe_rows
                )

                # ── Non-blocking sheet write in background thread (throttled to 6s) ─────────────
                _grid_to_write = full_grid   # capture for closure
                _ws             = self.ws
                def _write_grid(grid=_grid_to_write, ws=_ws):
                    try:
                        if ws is None:
                            return
                        now_t = time.time()
                        if now_t < getattr(self, '_quota_backoff_until', 0.0):
                            return
                        if now_t - getattr(self, '_last_sheet_write_ts', 0.0) < 6.0:
                            return
                        self._last_sheet_write_ts = now_t
                        ws.update(values=grid, range_name="A1")
                    except Exception as ex:
                        if "Unable to parse range" in str(ex):
                            # the tab was renamed (NIFTY <-> CRUDEOIL Scanner): pick it up by its id
                            try:
                                fresh = self._spreadsheet.get_worksheet_by_id(ws.id)
                                if fresh is not None:
                                    self.ws = fresh
                                    fresh.update(values=grid, range_name="A1")
                                    print(f"[SHEET] scanner tab is now '{fresh.title}' — writing there")
                                    return
                            except Exception as ex2:
                                ex = ex2
                        if "429" in str(ex) or "Quota" in str(ex):
                            self._quota_backoff_until = time.time() + 60.0
                            print("[SHEET] Google Sheets 429 quota reached — pausing sheet updates for 60s")
                        else:
                            print(f"Sheet write error: {ex}")
                threading.Thread(target=_write_grid, daemon=True).start()

                loop += 1

                # ── Apply conditional banner colours (only on loop 1 to preserve API quota) ──
                if loop == 1:
                    try:
                        from gspread_formatting import format_cell_range, CellFormat, Color, TextFormat
                        ce_start_row = 9
                        format_cell_range(self.ws, "A7:X7", CellFormat(
                            backgroundColor=Color(0.05, 0.22, 0.10),
                            textFormat=TextFormat(foregroundColor=Color(0.4, 1.0, 0.5), bold=True)))
                        pe_banner_row = ce_start_row + len(ce_rows) + 1
                        format_cell_range(self.ws, f"A{pe_banner_row}:X{pe_banner_row}", CellFormat(
                            backgroundColor=Color(0.22, 0.05, 0.08),
                            textFormat=TextFormat(foregroundColor=Color(1.0, 0.4, 0.4), bold=True)))
                    except Exception:
                        pass

                # Sync Forward Test in background (throttled)
                _n_active = len(self.forward_tracker.active_trades)
                if _n_active != getattr(self, "_ft_last_n_active", 0):
                    self._ft_last_n_active = _n_active
                    self._last_ft_sync_ts = 0.0          # new entry / exit → write sheet now
                    self.sync_forward_test_to_sheet()
                elif (_n_active > 0 and loop % 30 == 0) or loop % 100 == 0:
                    self.sync_forward_test_to_sheet()   # throttled non-blocking
                self.sync_orders_to_sheet()             # push new paper/live order rows
                if loop % 20 == 0 and status_cb:
                    status_cb(
                        f"● LIVE | spot:{spot:.2f} ({sp_zone}) | {len(all_watch)} active watch | {now_str}"
                    )

                # ── Catch-up once a session (also when the scanner was already running before an
                #    update): setups that fired / strikes already above entry join the live trades
                if (getattr(self, "_catch_up_day", None) != today_date and is_live_market_open(now_dt)
                        and now_dt.time() < eod_square_off_time() and self.strike_pivots):
                    self._catch_up_day = today_date
                    self.catch_up_async(symbol)

                # ── 3:00 PM intraday square-off: close all open trades at CMP ──
                _is_weekday = now_dt.weekday() < 5
                # each open trade at its own exchange's time (NIFTY 15:00, Crude 23:25)
                if (_is_weekday and loop % 10 == 0 and any(
                        now_dt.time() >= trade_square_off_time(t) for t in self.forward_tracker.get_active_trades())):
                    self._eod_sq_done_date = today_date
                    try:
                        _sq = self.forward_tracker.eod_square_off("EOD 3PM Square-off @ CMP")
                        for _c in _sq:
                            self.alert_mgr.send_exit_alert(_c)
                        if status_cb:
                            status_cb(f"⏰ Square-off — {len(_sq)} trade(s) closed at CMP")
                        self._last_ft_sync_ts = 0.0
                        self.sync_forward_test_to_sheet()
                    except Exception as _sq_err:
                        print(f"[EOD 3PM] square-off error: {_sq_err}")
                    self.backfill_abandoned_async(delay=120)   # 1-min data up to 15:00 is in by then

                # ── 3:45 PM: next-day levels + eod_planner.py (once per day, non-blocking) ──
                _after_close = tcal.is_next_day_build_time(now_dt, symbol)
                if _after_close and getattr(self, '_eod_planner_done_date', None) != today_date:
                    self._eod_planner_done_date = today_date

                    threading.Thread(target=self.build_next_day_levels, args=(symbol,), daemon=True).start()

                time.sleep(0.1)   # 100ms ultra-fast tick processing — maximum speed

            except Exception as e:
                if not self.running: break
                import traceback
                err_str = str(e)
                print(f"Sheet loop error: {err_str}")
                traceback.print_exc()
                # Exponential backoff for Google Sheets 429 quota exhaustion
                if "429" in err_str or "Quota" in err_str:
                    time.sleep(15)   # reduced from 30s
                else:
                    time.sleep(2)    # reduced from 5s

feed = FeedEngine()

# Modern fixed-width font with high legibility on macOS / Windows
GUI_FONT = "Menlo" if sys.platform == "darwin" else "Consolas"

# ═══════════════════════════════════════════════════════════
# DARK THEME BUTTON (macOS & Linux high-contrast custom widget)
# ═══════════════════════════════════════════════════════════
class DarkButton(tk.Label):
    """
    High-contrast dark-theme button for macOS & Linux Tkinter.
    Avoids macOS native Aqua engine rendering buttons as white/light-gray pills
    which drowns out white typography. Renders sharp, rich colors and crisp fonts.
    """
    def __init__(self, parent, text="", command=None, bg="#21262d", fg="#ffffff",
                 activebackground=None, activeforeground="#ffffff",
                 disabledbackground="#21262d", disabledforeground="#8b949e",
                 font=(GUI_FONT, 9, "bold"), padx=12, pady=6,
                 relief="flat", cursor="hand2", **kwargs):
        kwargs.pop("highlightbackground", None)
        kwargs.pop("bd", None)
        super().__init__(parent, text=text, bg=bg, fg=fg, font=font,
                         padx=padx, pady=pady, cursor=cursor, relief=relief, **kwargs)
        self.command = command
        self._bg = bg
        self._fg = fg
        self._active_bg = activebackground or bg
        self._active_fg = activeforeground or fg
        self._disabled_bg = disabledbackground
        self._disabled_fg = disabledforeground
        self._state = kwargs.get("state", "normal")
        if self._state == "disabled":
            super().configure(bg=self._disabled_bg, fg=self._disabled_fg, cursor="arrow")

        self.bind("<Button-1>", self._on_click)
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)

    def _on_click(self, event=None):
        if self._state == "normal" and self.command:
            self.command()

    def _on_enter(self, event=None):
        if self._state == "normal":
            super().configure(bg=self._active_bg, fg=self._active_fg)

    def _on_leave(self, event=None):
        if self._state == "normal":
            super().configure(bg=self._bg, fg=self._fg)

    def config(self, **kwargs):
        kwargs.pop("highlightbackground", None)
        kwargs.pop("bd", None)
        if "bg" in kwargs:
            self._bg = kwargs["bg"]
        if "fg" in kwargs:
            self._fg = kwargs["fg"]
        if "activebackground" in kwargs:
            self._active_bg = kwargs.pop("activebackground")
        if "activeforeground" in kwargs:
            self._active_fg = kwargs.pop("activeforeground")

        if "state" in kwargs:
            self._state = kwargs.pop("state")
            if self._state == "disabled":
                cur_bg = kwargs.pop("bg", self._disabled_bg)
                cur_fg = kwargs.pop("fg", self._disabled_fg)
                super().configure(cursor="arrow", bg=cur_bg, fg=cur_fg)
            else:
                cur_bg = kwargs.pop("bg", self._bg)
                cur_fg = kwargs.pop("fg", self._fg)
                super().configure(cursor="hand2", bg=cur_bg, fg=cur_fg)
        super().config(**kwargs)

    configure = config

# ═══════════════════════════════════════════════════════════
# CONTROL PANEL
# ═══════════════════════════════════════════════════════════
# Dashboard multi-select filter groups: within a group ticks are OR'ed, groups are AND'ed.
# A group with nothing ticked does not filter.
DASH_FILTER_GROUPS = [
    ("Side",  [("BUY", "🟢 Buy"), ("SELL", "🔴 Sell")]),
    ("Type",  [("CE", "CE"), ("PE", "PE")]),
    ("TF",    [("15M", "⭐ 15M only"), ("1H", "⏳ 1H only"), ("BOTH", "⭐⏳ 15M + 1H")]),
    ("Level", [("RS", "R/S strikes"), ("P", "🔷 P strike"), ("PN", "Next to P")]),
    ("State", [("WAIT", "Waiting"), ("SETUP", "⚡ Setup forming"), ("TRADE", "🟢 In trade"), ("DONE", "Closed")]),
]


def dash_row_flags(w: dict, ce_15m, pe_15m, ce_1h, pe_1h, p_15m, p_1h, p_exact=None) -> dict:
    """Classify one dashboard row for the filters and colouring.
    Level: "P" = the strike nearest a 15M/1H pivot P (coloured 🔷), "PN" = the strike next to it
    (traded on CE+PE but not coloured), "RS" = an R1/R2 (CE) or S1/S2 (PE) strike."""
    ot  = w.get("type", "CE")
    stk = w.get("strike", 0)
    rs_15 = (ot == "CE" and stk in ce_15m) or (ot == "PE" and stk in pe_15m)
    rs_1h = (ot == "CE" and stk in ce_1h) or (ot == "PE" and stk in pe_1h)
    p15, p1h = stk in p_15m, stk in p_1h
    in15 = stk in set(ce_15m) | set(pe_15m) | set(p_15m)
    in1h = stk in set(ce_1h) | set(pe_1h) | set(p_1h)
    if p_exact is None:
        p_exact = set(p_15m) | set(p_1h)
    is_exact_p = stk in p_exact
    ts = str(w.get("trade_status", "") or "")
    m5 = str(w.get("m5_state", "") or "")
    if ts in ("Active", "Target 1 Hit", "Target 2 Hit", "Target 3 Hit", "Target 4 Hit"):
        state = "TRADE"
    elif "Target" in ts or "SL" in ts or "Exit" in ts or "Closed" in ts:
        state = "DONE"
    elif any(k in m5 for k in ("CONFIRMED", "RECLAIM", "REJECT", "TRADING_IN_FAVOR", "SWEEP", "RETEST")):
        state = "SETUP"
    else:
        state = "WAIT"
    return {
        "Side": {w.get("side", "BUY")},
        "Type": {ot},
        # each strike sits in exactly one TF box: 15M only, 1H only, or both (never mixed in).
        # A strike counts for a timeframe when it is on that timeframe's plan for CE or PE,
        # the same rule the trades use ("15M Intraday" / "1H Structure" / "15M / 1H").
        "TF": ({"BOTH"} if (in15 and in1h) else {"15M"} if in15 else {"1H"} if in1h else set()),
        "Level": ({"RS"} if (rs_15 or rs_1h) else set())
                 | ({"P"} if is_exact_p else set())
                 | ({"PN"} if ((p15 or p1h) and not is_exact_p) else set()),
        "State": {state},
        "is_p": is_exact_p,
        "is_15m": in15,
        "is_1h": in1h,
        "on_plan": rs_15 or p15 or rs_1h or p1h,     # this CE/PE row is on a 15M or 1H plan
    }


def dash_row_passes(flags: dict, selected: dict) -> bool:
    """selected: {group: set(ticked keys)}. Empty group = no filtering on that group."""
    for grp, ticked in selected.items():
        if ticked and not (flags.get(grp, set()) & ticked):
            return False
    return True


class ControlPanel:
    def __init__(self,root):
        self.root=root
        # Tk is not thread-safe: background threads (feed loop, WS callbacks) call
        # root.after(...). Route those through a queue that the Tk main thread drains,
        # so the macOS dashboard can't freeze or crash from cross-thread Tk calls.
        import queue as _queue
        self._ui_q = _queue.Queue()
        self._tk_after = root.after
        _main_thread = threading.main_thread()
        def _safe_after(ms, func=None, *args):
            if threading.current_thread() is _main_thread:
                return self._tk_after(ms, func, *args)
            self._ui_q.put((ms, func, args))
            return None
        root.after = _safe_after
        def _pump():
            try:
                for _ in range(500):
                    ms, func, args = self._ui_q.get_nowait()
                    self._tk_after(ms, func, *args)
            except _queue.Empty:
                pass
            except Exception as _pe:
                print(f"[UI] queue pump note: {_pe}")
            self._last_ui_pump = time.time()
            self._tk_after(50, _pump)
        self._last_ui_pump = time.time()
        self._tk_after(50, _pump)
        def _ui_hang_watchdog():
            # If the Tk main thread is stuck for 2 minutes the window is dead: exit with
            # code 3 so run_option_chain.command restarts the app (and the feed) cleanly.
            while True:
                time.sleep(10)
                if time.time() - self._last_ui_pump > 120:
                    print("[UI] ❌ Dashboard frozen for 120s — exiting for auto-restart")
                    os._exit(3)
        threading.Thread(target=_ui_hang_watchdog, daemon=True).start()
        root.title("Angel One — Live Option Chain & Fibonacci Pivot Reversal")
        root.geometry("1440x820")
        root.minsize(1200, 680)
        root.configure(bg="#0d1117")
        root.resizable(True,True)

        self.exchange_var  = tk.StringVar(value=(get_symbol_exchange(DEFAULT_SYMBOL) if DEFAULT_SYMBOL else "NFO"))
        self.symbol_var    = tk.StringVar(value=DEFAULT_SYMBOL or "NIFTY")
        self.expiry_var    = tk.StringVar()
        self.next_exp_var  = tk.StringVar()          # next expiry
        self.use_next_exp  = tk.BooleanVar(value=False)  # current expiry orders only by default
        self.strikes_var   = tk.IntVar(value=10)
        self.status_var    = tk.StringVar(value="Ready")
        self.max_oi_info   = tk.StringVar(value="")
        self.spot_info     = tk.StringVar(value="Spot: -- | Zone: --")
        self.pivots_info   = tk.StringVar(value="Pivots: Initializing...")
        self.sec_15m_info  = tk.StringVar(value="⏱️ 15M Intraday: Loading levels & strikes...")
        self.sec_1h_info   = tk.StringVar(value="⏳ 1H Structure: Loading levels & strikes...")
        self.expiry_filter_var = tk.StringVar(value="ALL")  # "ALL", "CURRENT", or "NEXT"

        self._style_ttk()
        self._build_ui()
        self._on_exchange_change()

    def _style_ttk(self):
        s=ttk.Style(self.root)
        s.theme_use("clam")
        for w in ["TCombobox"]:
            s.configure(w,fieldbackground="#21262d",background="#21262d",
                        foreground="#f0f6fc",selectbackground="#388bfd",
                        selectforeground="#fff",bordercolor="#30363d",
                        lightcolor="#30363d",darkcolor="#30363d",arrowcolor="#8b949e")
            s.map(w,fieldbackground=[("readonly","#21262d")],
                  foreground=[("readonly","#f0f6fc")])

        # Style Treeview with proper line spacing and modern colors
        s.configure("Treeview",
                    background="#0d1117",
                    foreground="#f0f6fc",
                    fieldbackground="#0d1117",
                    font=(GUI_FONT, 9),
                    rowheight=25)
        s.configure("Treeview.Heading",
                    background="#161b22",
                    foreground="#58a6ff",
                    font=(GUI_FONT, 9, "bold"),
                    relief="flat")
        s.map("Treeview", background=[("selected", "#1f6feb")])
        # NOTE: tag_configure is called after self.tree is created in _build_ui

    def _build_ui(self):
        r=self.root
        tk.Label(r,text="FIBONACCI PIVOT OPTION CHAIN & REVERSAL STRATEGY",bg="#0d1117",fg="#58a6ff",
                 font=(GUI_FONT,15,"bold")).pack(pady=(12,2))
        tk.Label(r,text="1H Support/Resistance Strikes  •  5M Liquidity Sweep & Reclaim  •  Live Alerts & Google Sheets",
                 bg="#0d1117",fg="#8b949e",font=(GUI_FONT,9)).pack()

        sep=tk.Frame(r,bg="#21262d",height=1)
        sep.pack(fill="x",padx=16,pady=8)

        # ── Controls Frame ──────────────────────────────────
        frame=tk.Frame(r,bg="#161b22",highlightthickness=1,highlightbackground="#30363d")
        frame.pack(fill="x",padx=16,pady=2)
        frame.columnconfigure(1,weight=1)

        def lbl(p,t,row,col=0,**kw):
            tk.Label(p,text=t,bg="#161b22",fg="#8b949e",
                     font=("Consolas",9),anchor="w",**kw).grid(
                         row=row,column=col,padx=10,pady=6,sticky="w")

        def cb(p,var,vals,row,cmd=None):
            c=ttk.Combobox(p,textvariable=var,values=vals,
                           state="readonly",width=22,font=("Consolas",10))
            if cmd: c.bind("<<ComboboxSelected>>",lambda e:cmd())
            c.grid(row=row,column=1,padx=10,pady=6,sticky="ew")
            return c

        lbl(frame,"Exchange",0)
        cb(frame,self.exchange_var,list(EXCHANGE_CONFIG.keys()),0,self._on_exchange_change)

        lbl(frame, "Symbol", 1)
        sym_f = tk.Frame(frame, bg="#161b22")
        sym_f.grid(row=1, column=1, padx=10, pady=6, sticky="ew")
        self.sym_cb = ttk.Combobox(sym_f, textvariable=self.symbol_var, values=[],
                                   width=14, font=("Consolas", 10))
        self.sym_cb.pack(side="left", fill="x", expand=True)
        self.sym_cb.bind("<<ComboboxSelected>>", lambda e: self._load_expiries())
        self.sym_cb.bind("<Return>", lambda e: self._on_symbol_entered())

        lbl(frame, "Expiry (Current)", 2)
        self.exp_cb = cb(frame, self.expiry_var, [], 2, cmd=self._on_expiry_selected)

        # ── Next Expiry row ─────────────────────────────────
        lbl(frame, "Next Expiry", 3)
        nf = tk.Frame(frame, bg="#161b22")
        nf.grid(row=3, column=1, padx=10, pady=6, sticky="ew")
        self.next_exp_cb = ttk.Combobox(
            nf, textvariable=self.next_exp_var, values=[],
            state="readonly", width=18, font=("Consolas", 10))
        self.next_exp_cb.bind("<<ComboboxSelected>>", lambda e: self._on_next_expiry_selected())
        self.next_exp_cb.pack(side="left", fill="x", expand=True)
        tk.Checkbutton(
            nf, text="Enable", variable=self.use_next_exp,
            bg="#161b22", fg="#58a6ff", selectcolor="#21262d",
            activebackground="#161b22", activeforeground="#58a6ff",
            font=("Consolas", 9), command=self._on_use_next_exp_toggled
        ).pack(side="left", padx=6)

        lbl(frame, "Strikes (ATM +/-)", 4)
        sf = tk.Frame(frame, bg="#161b22")
        sf.grid(row=4, column=1, padx=10, pady=6, sticky="ew")
        self.slbl = tk.Label(sf, text="10", bg="#161b22", fg="#58a6ff",
                             font=("Consolas", 10, "bold"), width=3)
        self.slbl.pack(side="left")
        tk.Scale(sf, from_=3, to=50, orient="horizontal", variable=self.strikes_var,
                 bg="#161b22", fg="#8b949e", troughcolor="#21262d",
                 highlightthickness=0, bd=0, showvalue=False,
                 command=lambda v: self.slbl.config(text=str(int(float(v))))).pack(
                     side="left", fill="x", expand=True)

        # ── Top Feed / Live Scanner Control Unit ────────────
        top_ctrl = tk.Frame(frame, bg="#161b22", highlightthickness=1, highlightbackground="#30363d")
        top_ctrl.grid(row=0, column=2, rowspan=5, padx=(20, 10), pady=6, sticky="nsew")

        tk.Label(top_ctrl, text="⚡ LIVE SCANNER CONTROL", bg="#161b22", fg="#ffd700",
                 font=(GUI_FONT, 9, "bold")).pack(padx=12, pady=(8, 4), anchor="w")

        self.top_start_btn = DarkButton(top_ctrl, text="▶ START LIVE SCANNER", command=self.start_feed,
                                        bg="#238636", fg="#ffffff", activebackground="#2ea043",
                                        font=(GUI_FONT, 10, "bold"), padx=14, pady=7)
        self.top_start_btn.pack(fill="x", padx=10, pady=2)

        self.top_stop_btn = DarkButton(top_ctrl, text="⏹ STOP", command=self.stop_feed,
                                       bg="#21262d", fg="#8b949e", activebackground="#da3633",
                                       disabledbackground="#21262d", disabledforeground="#8b949e",
                                       state="disabled", font=(GUI_FONT, 10, "bold"), padx=14, pady=7)
        self.top_stop_btn.pack(fill="x", padx=10, pady=2)

        # ── Spot & Fibonacci Pivot Monitor Frame ────────────
        sp_frame = tk.Frame(r, bg="#161b22", highlightthickness=1, highlightbackground="#30363d")
        sp_frame.pack(side="top", fill="x", padx=16, pady=2)

        tk.Label(sp_frame, text="⚡ UNDERLYING, 15M INTRADAY & 1H STRUCTURE STATUS", bg="#161b22", fg="#ffd700",
                 font=(GUI_FONT, 9, "bold")).pack(anchor="w", padx=10, pady=(3, 1))

        self.spot_lbl = tk.Label(sp_frame, textvariable=self.spot_info,
                                 bg="#161b22", fg="#58a6ff", font=(GUI_FONT, 10, "bold"), anchor="w")
        self.spot_lbl.pack(fill="x", padx=10, pady=1)

        # ── 15-Minute Intraday Section Display ──────────────
        self.sec_15m_lbl = tk.Label(sp_frame, textvariable=self.sec_15m_info,
                                    bg="#161b22", fg="#38d9a9", font=(GUI_FONT, 9, "bold"), anchor="w")
        self.sec_15m_lbl.pack(fill="x", padx=10, pady=1)

        # ── 1-Hour Timeframe Section Display ────────────────
        self.sec_1h_lbl = tk.Label(sp_frame, textvariable=self.sec_1h_info,
                                   bg="#161b22", fg="#ffd43b", font=(GUI_FONT, 9, "bold"), anchor="w")
        self.sec_1h_lbl.pack(fill="x", padx=10, pady=1)

        # ── Multi-Timeframe Fibonacci Pivot Levels (Weekly, Daily, 1 Hr, 15 Min, 5 Min with S1-S3 & R1-R3) ──
        mtf_card = tk.Frame(sp_frame, bg="#0d1117", highlightthickness=1, highlightbackground="#30363d")
        mtf_card.pack(fill="x", padx=8, pady=(2, 3))

        self.mtf_vars = {
            "Weekly":  tk.StringVar(value="[WEEKLY]   ZONE: --        │ P:      -- │ S1:      --  S2:      --  S3:      -- │ R1:      --  R2:      --  R3:      --"),
            "Daily":   tk.StringVar(value="[DAILY]    ZONE: --        │ P:      -- │ S1:      --  S2:      --  S3:      -- │ R1:      --  R2:      --  R3:      --"),
            "1-Hour":  tk.StringVar(value="[1-HOUR]   ZONE: --        │ P:      -- │ S1:      --  S2:      --  S3:      -- │ R1:      --  R2:      --  R3:      --"),
            "15-Min":  tk.StringVar(value="[15-MIN]   ZONE: --        │ P:      -- │ S1:      --  S2:      --  S3:      -- │ R1:      --  R2:      --  R3:      --"),
        }

        tf_palette = [
            ("Weekly", "#d2a8ff"),  # Vibrant lavender / purple
            ("Daily",  "#79c0ff"),  # Bright sky blue
            ("1-Hour", "#ffd700"),  # Electric gold
            ("15-Min", "#7ee787"),  # Vibrant spring mint
        ]

        self.mtf_lbls = {}
        for tf, col in tf_palette:
            lbl = tk.Label(mtf_card, textvariable=self.mtf_vars[tf],
                           bg="#0d1117", fg=col, font=(GUI_FONT, 9, "bold"),
                           anchor="w", justify="left")
            lbl.pack(fill="x", padx=8, pady=0)
            self.mtf_lbls[tf] = lbl

        self.mtf_info = tk.StringVar(value="")

        # ── Reversal Strategy Watchlist (Live Dashboard from Strategy PDF) ───
        rev_frame=tk.Frame(r,bg="#161b22",highlightthickness=1,highlightbackground="#30363d")
        # NOTE: packed with side='top', expand=True AFTER bottom pinned controls

        rev_hdr=tk.Frame(rev_frame,bg="#161b22")
        rev_hdr.pack(fill="x",padx=10,pady=(4,2))
        tk.Label(rev_hdr,text="LIVE FIBONACCI REVERSAL DASHBOARD (15M Intraday & 1H Structure Sweeps)",bg="#161b22",fg="#3fb950",
                 font=("Consolas",8,"bold")).pack(side="left")

        # Filter buttons
        rf = tk.Frame(rev_frame, bg="#161b22")
        rf.pack(fill="x", padx=8, pady=(0, 4))
        # Multi-select filters: tick any combination. Within a group ticks are OR'ed, groups are AND'ed;
        # a group with nothing ticked shows everything for that group.
        self.dash_filter_vars = {}
        _cb_kw = dict(bg="#161b22", fg="#ffffff", selectcolor="#0d1117",
                      activebackground="#161b22", activeforeground="#58a6ff",
                      highlightthickness=0, bd=0, font=("Consolas", 9, "bold"),
                      command=self._on_dash_filter_changed)
        rf2 = tk.Frame(rev_frame, bg="#161b22")
        rf2.pack(fill="x", padx=8, pady=(0, 4))
        _rows = [rf, rf, rf, rf2, rf2]
        for (grp, opts), parent in zip(DASH_FILTER_GROUPS, _rows):
            tk.Label(parent, text=f" {grp}:", bg="#161b22", fg="#8b949e",
                     font=("Consolas", 9, "bold")).pack(side="left", padx=(6, 1))
            for key, txt in opts:
                v = tk.BooleanVar(value=False)
                self.dash_filter_vars[(grp, key)] = v
                fg = "#7fd4ff" if key == "P" else _cb_kw["fg"]
                tk.Checkbutton(parent, text=txt, variable=v, **{**_cb_kw, "fg": fg}).pack(side="left", padx=2)
            tk.Label(parent, text="│", bg="#161b22", fg="#30363d").pack(side="left", padx=2)

        # Expiry: tick Current and/or Next (none ticked = both)
        tk.Label(rf, text=" 📅 Expiry:", bg="#161b22", fg="#ffd700",
                 font=("Consolas", 9, "bold")).pack(side="left", padx=(6, 1))
        self.exp_cur_var  = tk.BooleanVar(value=False)
        self.exp_next_var = tk.BooleanVar(value=False)
        tk.Checkbutton(rf, text="⚡ Current", variable=self.exp_cur_var, **{**_cb_kw, "fg": "#3fb950"}).pack(side="left", padx=2)
        tk.Checkbutton(rf, text="⏭ Next", variable=self.exp_next_var, **{**_cb_kw, "fg": "#58a6ff"}).pack(side="left", padx=2)

        self.show_plan_cols_var = tk.BooleanVar(value=False)
        tk.Checkbutton(rf2, text="📅 Show plan columns", variable=self.show_plan_cols_var, **_cb_kw).pack(side="left", padx=(6, 2))
        tk.Button(rf2, text="✖ Clear filters", command=self._clear_dash_filters,
                  bg="#21262d", fg="#c9d1d9", activebackground="#30363d", activeforeground="#ffffff",
                  relief="flat", font=("Consolas", 9, "bold"), padx=6).pack(side="left", padx=6)
        self.dash_filter_info = tk.StringVar(value="")
        tk.Label(rf2, textvariable=self.dash_filter_info, bg="#161b22", fg="#8b949e",
                 font=("Consolas", 9)).pack(side="left", padx=6)

        # Treeview for strikes near Support / Resistance
        tree_frame = tk.Frame(rev_frame, bg="#161b22")
        tree_frame.pack(fill="both", expand=True, padx=8, pady=(0, 6))

        cols = ("Expiry", "Type", "Strike", "Side", "LTP", "OI", "Vol", "Trading Zone", "S3", "S2", "S1", "P", "R1", "R2", "R3", "5M State", "LL", "HH", "Signal", "SL", "Entry", "T1", "T2", "T3", "T4", "T5", "Status", "Order",
                "Plan S2", "Plan P", "Plan R2", "Plan Signal", "vs Plan")
        self.tree = ttk.Treeview(tree_frame, columns=cols, show="headings", height=10)

        col_configs = {
            "Expiry":       {"width": 80,  "anchor": "center", "minwidth": 60},
            "Type":         {"width": 45,  "anchor": "center", "minwidth": 40},
            "Strike":       {"width": 70,  "anchor": "center", "minwidth": 60},
            "Side":         {"width": 80,  "anchor": "center", "minwidth": 70},
            "LTP":          {"width": 68,  "anchor": "e",      "minwidth": 55},
            "OI":           {"width": 62,  "anchor": "e",      "minwidth": 50},
            "Vol":          {"width": 62,  "anchor": "e",      "minwidth": 50},
            "Trading Zone": {"width": 180, "anchor": "w",      "minwidth": 120},
            "S3":           {"width": 55,  "anchor": "e",      "minwidth": 45},
            "R3":           {"width": 55,  "anchor": "e",      "minwidth": 45},
            "P":            {"width": 55,  "anchor": "e",      "minwidth": 45},
            "S1":           {"width": 55,  "anchor": "e",      "minwidth": 45},
            "S2":           {"width": 55,  "anchor": "e",      "minwidth": 45},
            "R1":           {"width": 55,  "anchor": "e",      "minwidth": 45},
            "R2":           {"width": 55,  "anchor": "e",      "minwidth": 45},
            "5M State":     {"width": 130, "anchor": "center", "minwidth": 100},
            "LL":           {"width": 58,  "anchor": "e",      "minwidth": 45},
            "HH":           {"width": 58,  "anchor": "e",      "minwidth": 45},
            "Signal":       {"width": 250, "anchor": "w",      "minwidth": 160},
            "SL":           {"width": 65,  "anchor": "e",      "minwidth": 50},
            "Entry":        {"width": 65,  "anchor": "e",      "minwidth": 50},
            "T1":           {"width": 58,  "anchor": "e",      "minwidth": 45},
            "T2":           {"width": 58,  "anchor": "e",      "minwidth": 45},
            "T3":           {"width": 58,  "anchor": "e",      "minwidth": 45},
            "T4":           {"width": 58,  "anchor": "e",      "minwidth": 45},
            "T5":           {"width": 58,  "anchor": "e",      "minwidth": 45},
            "Status":       {"width": 95,  "anchor": "center", "minwidth": 75},
            "Order":        {"width": 80,  "anchor": "center", "minwidth": 60},   # broker order: Pending / Filled / Closed / Rejected
            # Today's Levels plan columns (shown only in TODAY_LEVELS filter)
            "Plan S2":      {"width": 65,  "anchor": "e",      "minwidth": 50},
            "Plan P":       {"width": 65,  "anchor": "e",      "minwidth": 50},
            "Plan R2":      {"width": 65,  "anchor": "e",      "minwidth": 50},
            "Plan Signal":  {"width": 160, "anchor": "w",      "minwidth": 110},
            "vs Plan":      {"width": 90,  "anchor": "center", "minwidth": 70},
        }
        for c in cols:
            cfg_c = col_configs.get(c, {"width": 65, "anchor": "center", "minwidth": 50})
            self.tree.heading(c, text=c)
            self.tree.column(c, width=cfg_c["width"], anchor=cfg_c["anchor"], minwidth=cfg_c["minwidth"])

        # Pivot levels S3..R3 shown on the right, after Status / Order (row values keep their order)
        _lv = ("S3", "S2", "S1", "P", "R1", "R2", "R3")
        _plan = ("Plan S2", "Plan P", "Plan R2", "Plan Signal", "vs Plan")
        self.tree["displaycolumns"] = ([c for c in cols if c not in _lv and c not in _plan]
                                       + list(_lv) + list(_plan))

        self.tree.grid(row=0, column=0, sticky="nsew")
        tree_scroll_y = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        tree_scroll_y.grid(row=0, column=1, sticky="ns")
        tree_scroll_x = ttk.Scrollbar(tree_frame, orient="horizontal", command=self.tree.xview)
        tree_scroll_x.grid(row=1, column=0, sticky="ew")
        self.tree.configure(yscrollcommand=tree_scroll_y.set, xscrollcommand=tree_scroll_x.set)
        tree_frame.columnconfigure(0, weight=1)
        tree_frame.rowconfigure(0, weight=1)

        # Row colour tags: professional high-contrast dark theme for rapid trader scanning
        self.tree.tag_configure("buy_row",     background="#091811", foreground="#c0e8cf")  # Muted forest green
        self.tree.tag_configure("sell_row",    background="#1a0b11", foreground="#f4c0c8")  # Muted plum red
        self.tree.tag_configure("ready_buy",   background="#062b19", foreground="#3bf586")  # Bright neon green setup ready
        self.tree.tag_configure("ready_sell",  background="#330810", foreground="#ff6b81")  # Bright neon red setup ready
        self.tree.tag_configure("active_buy",  background="#084224", foreground="#ffffff")  # High contrast in-trade BUY
        self.tree.tag_configure("active_sell", background="#540c17", foreground="#ffffff")  # High contrast in-trade SELL
        self.tree.tag_configure("target",      background="#382903", foreground="#ffd700")  # Gold target hit
        self.tree.tag_configure("sl",          background="#380e0e", foreground="#ff7070")  # Maroon SL hit
        # P-level strikes: blue / violet family so they stand out from the R/S strikes
        self.tree.tag_configure("p_buy_row",   background="#0b1f3a", foreground="#9fd3ff")
        self.tree.tag_configure("p_sell_row",  background="#22123a", foreground="#d6b8ff")
        self.tree.tag_configure("p_ready_buy", background="#0d3263", foreground="#4fc3ff")
        self.tree.tag_configure("p_ready_sell",background="#3a1666", foreground="#c792ff")

        # ── PINNED BOTTOM FRAMES (Anchored with side='bottom' so NEVER pushed off screen) ──
        # 1. Status bar (absolute bottom)
        sb = tk.Frame(r, bg="#161b22", highlightthickness=1, highlightbackground="#30363d")
        sb.pack(side="bottom", fill="x", padx=16, pady=(2, 6))
        self.status_lbl = tk.Label(sb, textvariable=self.status_var,
                                  bg="#161b22", fg="#3fb950",
                                  font=(GUI_FONT, 9), anchor="w")
        self.status_lbl.pack(fill="x", padx=8, pady=3)

        # 2. Main Live Scanner Start / Stop Action Buttons (PROMINENT, PINNED AT BOTTOM)
        bf = tk.Frame(r, bg="#0d1117")
        bf.pack(side="bottom", fill="x", padx=16, pady=4)
        self.start_btn = DarkButton(bf, text="▶ START LIVE SCANNER & FEED", command=self.start_feed,
                                    bg="#238636", fg="#ffffff",
                                    activebackground="#2ea043", activeforeground="#ffffff",
                                    disabledbackground="#21262d", disabledforeground="#8b949e",
                                    font=(GUI_FONT, 12, "bold"), pady=8)
        self.start_btn.pack(side="left", fill="x", expand=True, padx=(0, 4))

        self.stop_btn = DarkButton(bf, text="⏹ STOP", command=self.stop_feed,
                                   bg="#21262d", fg="#8b949e",
                                   activebackground="#da3633", activeforeground="#ffffff",
                                   disabledbackground="#21262d", disabledforeground="#8b949e",
                                   state="disabled",
                                   font=(GUI_FONT, 12, "bold"), pady=8)
        self.stop_btn.pack(side="left", fill="x", expand=True, padx=(4, 0))

        # Register button pairs so both top and bottom toggle together
        self._start_buttons = [self.start_btn, getattr(self, "top_start_btn", self.start_btn)]
        self._stop_buttons  = [self.stop_btn, getattr(self, "top_stop_btn", self.stop_btn)]

        # 3. Strike tools toolbar
        tool_frame = tk.Frame(r, bg="#0d1117")
        tool_frame.pack(side="bottom", fill="x", padx=16, pady=2)

        DarkButton(tool_frame, text="📋 Next-Day Plan & Focus Strikes",
                   command=self._show_next_day_plan_window,
                   bg="#1f6feb", fg="#ffffff",
                   activebackground="#388bfd", activeforeground="#ffffff",
                   font=(GUI_FONT, 9, "bold"),
                   padx=14, pady=5).pack(side="left", padx=(0, 6))

        DarkButton(tool_frame, text="📐 Map Strike Levels (TV Exact)",
                   command=self._on_map_strike_levels_click,
                   bg="#196c2e", fg="#ffffff",
                   activebackground="#2ea043", activeforeground="#ffffff",
                   font=(GUI_FONT, 9, "bold"),
                   padx=14, pady=5).pack(side="left", padx=6)

        tk.Label(tool_frame, text="Levels from:", bg="#0d1117", fg="#8b949e",
                 font=(GUI_FONT, 9)).pack(side="left", padx=(6, 2))
        self.level_source_var = tk.StringVar(value=LEVEL_SOURCES[get_level_source()])
        _src_cb = ttk.Combobox(tool_frame, textvariable=self.level_source_var, state="readonly",
                               values=list(LEVEL_SOURCES.values()), width=19)
        _src_cb.pack(side="left", padx=(0, 6))
        _src_cb.bind("<<ComboboxSelected>>", lambda e: self._on_level_source_change())

        tk.Label(tool_frame, text="Live prices:", bg="#0d1117", fg="#8b949e",
                 font=(GUI_FONT, 9)).pack(side="left", padx=(6, 2))
        self.live_source_var = tk.StringVar(value=LIVE_SOURCES[get_live_source()])
        _live_cb = ttk.Combobox(tool_frame, textvariable=self.live_source_var, state="readonly",
                                values=list(LIVE_SOURCES.values()), width=27)
        _live_cb.pack(side="left", padx=(0, 6))
        _live_cb.bind("<<ComboboxSelected>>", lambda e: self._on_live_source_change())

        DarkButton(tool_frame, text="⚡ Gap Check (09:16 AM)",
                   command=self._on_gap_check_click,
                   bg="#6e40c9", fg="#ffffff",
                   activebackground="#8957e5", activeforeground="#ffffff",
                   font=(GUI_FONT, 9, "bold"),
                   padx=14, pady=5).pack(side="left", padx=6)

        # 4. Live order bar (slim). All order settings live in the ⚙ Settings window.
        order_frame = tk.Frame(r, bg="#0d1117", highlightthickness=1, highlightbackground="#30363d")
        order_frame.pack(side="bottom", fill="x", padx=16, pady=2)
        self._build_order_bar(order_frame)

        # 5. Google Sheet link & Forward Test filter toolbar
        row_b = tk.Frame(r, bg="#0d1117")
        row_b.pack(side="bottom", fill="x", padx=16, pady=2)

        sheet_url = f"https://docs.google.com/spreadsheets/d/{SPREADSHEET_ID}/edit"
        DarkButton(row_b, text="📊 Open Google Sheet ↗",
                   command=lambda: __import__("webbrowser").open(sheet_url),
                   bg="#1f6feb", fg="#ffffff",
                   activebackground="#388bfd", activeforeground="#ffffff",
                   font=(GUI_FONT, 9, "bold"),
                   padx=12, pady=4).pack(side="left")

        tk.Label(row_b, text="🎯 FT Filter:", bg="#0d1117", fg="#ffd700",
                 font=(GUI_FONT, 8, "bold")).pack(side="left", padx=(12, 3))
        self.ft_tf_filter_var = tk.StringVar(value="ALL")

        def _on_ft_filter_selected(v):
            feed.ft_timeframe_filter = v
            threading.Thread(target=feed.sync_forward_test_to_sheet, daemon=True).start()

        for val, txt in [
            ("ALL", "ALL"),
            ("15M Intraday", "15M"),
            ("1H Structure", "1H"),
        ]:
            tk.Radiobutton(row_b, text=txt, value=val, variable=self.ft_tf_filter_var,
                           bg="#0d1117", fg="#ffffff", selectcolor="#161b22",
                           activebackground="#0d1117", activeforeground="#58a6ff",
                           highlightbackground="#0d1117",
                           font=(GUI_FONT, 9, "bold"),
                           command=lambda v=val: _on_ft_filter_selected(v)).pack(side="left", padx=3)

        self.oi_lbl = tk.Label(row_b, textvariable=self.max_oi_info,
                               bg="#0d1117", fg="#ffd700", font=(GUI_FONT, 8))
        self.oi_lbl.pack(side="right")

        # 6. Main Scanner & Strategy View (Packed directly as primary workspace)
        self.rev_frame = rev_frame
        self.rev_frame.pack(side="top", fill="both", expand=True, padx=16, pady=4)

    def _on_exchange_change(self):
        exch=self.exchange_var.get()
        syms=list(EXCHANGE_CONFIG.get(exch, {}).get("symbols", []))
        if Session.scrip_df is not None:
            try:
                df = Session.scrip_df
                seg_candidates = [exch]
                if exch == "BFO": seg_candidates = ["BFO", "BSE"]
                inst = EXCHANGE_CONFIG.get(exch, {}).get("inst_types", ["OPTIDX", "OPTSTK", "OPTFUT"])
                extra_syms = sorted(df[(df["exch_seg"].isin(seg_candidates)) & (df["instrumenttype"].isin(inst))]["name"].dropna().unique().tolist())
                for s in extra_syms:
                    if s not in syms:
                        syms.append(s)
            except Exception:
                pass
        self.sym_cb["values"]=syms
        if syms:
            cur = (self.symbol_var.get() or "").strip().upper()
            self.symbol_var.set(cur if cur in syms else syms[0])   # keep CRUDEOIL / NIFTY when it is listed
        self._load_expiries()

    def _on_symbol_entered(self):
        sym = (self.symbol_var.get() or "").strip().upper()
        if not sym:
            return
        self.symbol_var.set(sym)
        detected_exch = get_symbol_exchange(sym)
        if detected_exch and self.exchange_var.get() != detected_exch:
            self.exchange_var.set(detected_exch)
            syms = list(EXCHANGE_CONFIG.get(detected_exch, {}).get("symbols", []))
            if Session.scrip_df is not None:
                try:
                    df = Session.scrip_df
                    seg_candidates = [detected_exch]
                    if detected_exch == "BFO": seg_candidates = ["BFO", "BSE"]
                    inst = EXCHANGE_CONFIG.get(detected_exch, {}).get("inst_types", ["OPTIDX", "OPTSTK", "OPTFUT"])
                    extra_syms = sorted(df[(df["exch_seg"].isin(seg_candidates)) & (df["instrumenttype"].isin(inst))]["name"].dropna().unique().tolist())
                    for s in extra_syms:
                        if s not in syms:
                            syms.append(s)
                except Exception:
                    pass
            self.sym_cb["values"] = syms
        self._load_expiries()

    def _on_live_source_change(self):
        label = self.live_source_var.get()
        key = next((k for k, v in LIVE_SOURCES.items() if v == label), "DHAN")
        set_live_source(key)
        if feed.running:
            self._set_status(f"Live prices: {label}. Switching the running feed...", "#58a6ff")
            threading.Thread(target=feed.restart_live_feed, daemon=True).start()
        else:
            self._set_status(f"Live prices: {label}. Used when the feed starts.", "#58a6ff")

    def _on_level_source_change(self):
        label = self.level_source_var.get()
        key = next((k for k, v in LEVEL_SOURCES.items() if v == label), "DHAN")
        set_level_source(key)
        if is_live_market_open():
            # levels are locked during the session; the new source is used from the next session
            self._set_status(f"Levels source: {label}. Today's levels stay locked; used from the next session.", "#ffd700")
        else:
            self._set_status(f"Levels source: {label}. Rebuilding strike levels...", "#58a6ff")
            self._on_map_strike_levels_click()

    def _on_map_strike_levels_click(self):
        sym = self.symbol_var.get()
        exp = self.expiry_var.get()
        self._set_status(f"Mapping strike Fibonacci pivots for {sym} ({exp})...", "#58a6ff")
        def _run_map():
            mapped = feed.fetch_and_map_all_strikes(sym, exp, force_fetch=True)
            if mapped:
                self.root.after(0, lambda: self._set_status(f"✅ Mapped {len(mapped)} strikes for {sym}", "#3fb950"))
                self.root.after(0, self._refresh_display)
            else:
                self.root.after(0, lambda: self._set_status("⚠️ Strike mapping completed from local cache", "#ffd700"))
        threading.Thread(target=_run_map, daemon=True).start()

    def _show_next_day_plan_window(self):
        sym = self.symbol_var.get()
        exp = self.expiry_var.get()

        cfg = EXCHANGE_CONFIG.get(next((k for k,v in EXCHANGE_CONFIG.items() if sym in v["symbols"]), "NFO"), {})
        step = cfg.get("steps", {}).get(sym, 50)
        mtf_all = feed.mtf_pivots or get_tv_multi_timeframe_pivots(sym)
        focus = feed.daily_focus or select_daily_4_focus_strikes(mtf_all, step)
        f15 = focus.get("15M", {})
        f1h = focus.get("1H", {})

        nd_plan = load_next_day_plan(sym)

        # After the close the next session's levels (built from today's candle) are shown;
        # otherwise the levels of the session in progress.
        cdata = read_json_file(STRIKE_PIVOT_NEXT_CACHE)
        if not (cdata.get("symbol") == sym and cdata.get("date", "") > datetime.now().strftime("%Y-%m-%d")):
            cdata = read_json_file(STRIKE_PIVOT_CACHE)
        strikes_dict = drop_expired(cdata.get("strikes", {}))   # never an expired contract
        if not strikes_dict:
            self._set_status("Generating strike level map...", "#58a6ff")
            strikes_dict = feed.fetch_and_map_all_strikes(sym, exp, force_fetch=False)

        win = tk.Toplevel(self.root)
        win.title(f"Next-Day Trading Plan & Strike Levels ({sym}) — Intraday & Structure Focus (TV Exact)")
        win.geometry("1060x650")
        win.configure(bg="#0d1117")

        top_f = tk.Frame(win, bg="#161b22", highlightthickness=1, highlightbackground="#30363d")
        top_f.pack(fill="x", padx=12, pady=(10, 6))

        dt_str = nd_plan.get("target_trading_date") or nd_plan.get("generated_date") or cdata.get("date", datetime.now().strftime("%Y-%m-%d"))
        plan_st = nd_plan.get("status", "ACTIVE") if nd_plan else "LIVE CALCULATED"
        plan_spot = nd_plan.get("spot", 0.0)
        spot_str = f" | Ref Spot: {plan_spot:.2f}" if plan_spot > 0 else ""
        tk.Label(top_f, text=f"📐 NEXT-DAY FIBONACCI PIVOT MAP  |  Symbol: {sym}  |  Session: {dt_str}  |  Status: {plan_st}{spot_str}",
                 bg="#161b22", fg="#58a6ff", font=("Consolas", 11, "bold")).pack(anchor="w", padx=10, pady=(6, 2))

        # Index Pivots Reference Display
        piv15 = (nd_plan.get("levels_15m") if nd_plan else None) or mtf_all.get("15-Min", {})
        piv1h = (nd_plan.get("levels_1h") if nd_plan else None) or mtf_all.get("1-Hour", {})
        f_pe = nd_plan.get("support", {}).get("focus_pe", []) if nd_plan else []
        f_ce = nd_plan.get("resistance", {}).get("focus_ce", []) if nd_plan else []
        focus_plan_txt = f"  •  Plan Focus: CE {f_ce} | PE {f_pe}" if (f_ce or f_pe) else ""
        idx_txt = (
            f"Index 15M Pivots: P={piv15.get('P', 0):.1f} | R1={piv15.get('R1', 0):.1f} R2={piv15.get('R2', 0):.1f} R3={piv15.get('R3', 0):.1f} | "
            f"S1={piv15.get('S1', 0):.1f} S2={piv15.get('S2', 0):.1f} S3={piv15.get('S3', 0):.1f}\n"
            f"Index 1H Pivots:  P={piv1h.get('P', 0):.1f} | R1={piv1h.get('R1', 0):.1f} R2={piv1h.get('R2', 0):.1f} R3={piv1h.get('R3', 0):.1f} | "
            f"S1={piv1h.get('S1', 0):.1f} S2={piv1h.get('S2', 0):.1f} S3={piv1h.get('S3', 0):.1f}{focus_plan_txt}"
        )
        tk.Label(top_f, text=idx_txt, bg="#161b22", fg="#ffd700", font=("Consolas", 8), justify="left").pack(anchor="w", padx=10, pady=2)

        rule_txt = "Trading Logic:  BUY on S2 Reclaim (T1:S1 → T2:P → T3:R1 → T4:R2 | SL=LL of day)  •  SELL on R2 Rejection (T1:R1 → T2:P → T3:S1 → T4:S2 | SL=HH of day)"
        tk.Label(top_f, text=rule_txt, bg="#161b22", fg="#8b949e", font=("Consolas", 8)).pack(anchor="w", padx=10, pady=(2, 6))

        # ── Interactive Filter Toolbar (In-App modal only — No external page) ──
        ctrl_f = tk.Frame(win, bg="#0d1117")
        ctrl_f.pack(fill="x", padx=12, pady=(0, 6))

        modal_filter_var = tk.StringVar(value="PLAN" if (nd_plan and nd_plan.get("setups")) else "15M")
        include_s3_var   = tk.BooleanVar(value=True)

        tree_f = tk.Frame(win, bg="#161b22")
        tree_f.pack(fill="both", expand=True, padx=12, pady=(0, 10))

        cols = (
            "Focus Group", "Action / Setup", "Type", "Strike", "Expiry", "LTP",
            "Planned Entry", "Planned SL", "LL Price", "HH Price", "T1", "T2 (Pivot P)", "T3", "T4", "R:R",
            "S3", "S2", "S1", "P", "R1", "R2", "R3"
        )
        tw = ttk.Treeview(tree_f, columns=cols, show="headings", height=18)
        col_w = {
            "Focus Group": 110, "Action / Setup": 140, "Type": 45, "Strike": 60, "Expiry": 75, "LTP": 65,
            "Planned Entry": 80, "Planned SL": 70, "LL Price": 65, "HH Price": 65, "T1": 55, "T2 (Pivot P)": 75,
            "T3": 55, "T4": 55, "R:R": 55,
            "S3": 50, "S2": 50, "S1": 50, "P": 50,
            "R1": 50, "R2": 50, "R3": 50
        }
        for c in cols:
            tw.heading(c, text=c)
            tw.column(c, width=col_w.get(c, 60), anchor="center")

        scroll = ttk.Scrollbar(tree_f, orient="vertical", command=tw.yview)
        h_scroll = ttk.Scrollbar(tree_f, orient="horizontal", command=tw.xview)
        tw.configure(yscrollcommand=scroll.set, xscrollcommand=h_scroll.set)
        tw.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        h_scroll.pack(side="bottom", fill="x")

        tw.tag_configure("ce", foreground="#3fb950")
        tw.tag_configure("pe", foreground="#f85149")

        def populate_tree():
            for item in tw.get_children():
                tw.delete(item)

            mode = modal_filter_var.get()
            inc_s3 = include_s3_var.get()

            def get_strike_data(opt_type, strike_num):
                for tok, s_info in strikes_dict.items():
                    if (s_info.get("opt_type") == opt_type and int(s_info.get("strike", 0)) == int(strike_num)
                            and (not exp or s_info.get("expiry") == exp)):
                        return s_info
                return None

            def _get_ltp_str(opt_t, strike_val):
                try:
                    s_int = int(float(strike_val))
                    v = feed.get_strike_ltp(opt_t, s_int, exp) if 'feed' in globals() and hasattr(feed, "get_strike_ltp") else 0.0
                    if v <= 0:
                        s_data = get_strike_data(opt_t, s_int)
                        if s_data:
                            v = float(s_data.get("prev_c", 0) or s_data.get("close", 0) or s_data.get("P", 0) or 0)
                    return f"{v:.2f}" if v > 0 else "-"
                except Exception:
                    return "-"

            rows_to_display = []

            # Next-Day Plan Setups
            if mode == "PLAN" and nd_plan and nd_plan.get("setups"):
                for stp in nd_plan.get("setups", []):
                    ot = stp.get("type", "CE")
                    tag = "ce" if ot == "CE" else "pe"
                    stk = stp.get("strike", 0)
                    fg = f"Plan ({stp.get('timeframe', 'Intraday')})"
                    setup_lbl = stp.get("setup") or f"{stp.get('side')} ({stp.get('calculated_level', '')})"
                    s_exp = str(stp.get("expiry") or exp or "")
                    ep_v = float(stp.get("planned_ep") or stp.get("entry_price") or 0.0)
                    sl_v = float(stp.get("sl") or 0.0)
                    ll_v = sl_v if stp.get("side") == "BUY" else 0.0
                    hh_v = sl_v if stp.get("side") == "SELL" else 0.0
                    ll_str = f"{ll_v:.2f}" if ll_v > 0 else "-"
                    hh_str = f"{hh_v:.2f}" if hh_v > 0 else "-"
                    t1_v = float(stp.get("target_1") or 0.0)
                    t2_v = float(stp.get("target_2") or 0.0)
                    t3_v = float(stp.get("target_3") or 0.0)
                    t4_v = float(stp.get("target_4") or 0.0)
                    rr_v = str(stp.get("rr", "-"))
                    sd = get_strike_data(ot, stk)
                    if sd:
                        s3 = sd.get("S3", 0); s2 = sd.get("S2", 0); s1 = sd.get("S1", 0)
                        p = sd.get("P", 0); r1 = sd.get("R1", 0); r2 = sd.get("R2", 0); r3 = sd.get("R3", 0)
                        tw.insert("", "end", values=(
                            fg, setup_lbl, ot, stk, s_exp, _get_ltp_str(ot, stk),
                            f"{ep_v:.2f}", f"{sl_v:.2f}", ll_str, hh_str, f"{t1_v:.2f}", f"{t2_v:.2f}", f"{t3_v:.2f}", f"{t4_v:.2f}", rr_v,
                            f"{s3:.2f}", f"{s2:.2f}", f"{s1:.2f}", f"{p:.2f}", f"{r1:.2f}", f"{r2:.2f}", f"{r3:.2f}"
                        ), tags=(tag,))
                    else:
                        tw.insert("", "end", values=(
                            fg, setup_lbl, ot, stk, s_exp, _get_ltp_str(ot, stk),
                            f"{ep_v:.2f}", f"{sl_v:.2f}", ll_str, hh_str, f"{t1_v:.2f}", f"{t2_v:.2f}", f"{t3_v:.2f}", f"{t4_v:.2f}", rr_v,
                            "-", "-", "-", "-", "-", "-", "-"
                        ), tags=(tag,))
                return

            # 15M Intraday strikes: 2 CE + 2 PE (or up to 6 with S3/R3)
            if mode in ("15M", "BOTH"):
                if f15.get("CE1"):
                    rows_to_display.append(("15M Intraday", "★ BUY (S2 Reclaim)", "CE", f15.get("CE1")))
                    rows_to_display.append(("15M Intraday", "▼ SELL (R2 Reject)", "CE", f15.get("CE1")))
                if f15.get("CE2"):
                    rows_to_display.append(("15M Intraday", "★ BUY (S2 Reclaim)", "CE", f15.get("CE2")))
                    rows_to_display.append(("15M Intraday", "▼ SELL (R2 Reject)", "CE", f15.get("CE2")))
                if inc_s3 and f15.get("CE3"):
                    rows_to_display.append(("15M Intraday", "★ BUY (S2 Reclaim)", "CE", f15.get("CE3")))
                    rows_to_display.append(("15M Intraday", "▼ SELL (R2 Reject)", "CE", f15.get("CE3")))

                if f15.get("PE1"):
                    rows_to_display.append(("15M Intraday", "★ BUY (S2 Reclaim)", "PE", f15.get("PE1")))
                    rows_to_display.append(("15M Intraday", "▼ SELL (R2 Reject)", "PE", f15.get("PE1")))
                if f15.get("PE2"):
                    rows_to_display.append(("15M Intraday", "★ BUY (S2 Reclaim)", "PE", f15.get("PE2")))
                    rows_to_display.append(("15M Intraday", "▼ SELL (R2 Reject)", "PE", f15.get("PE2")))
                if inc_s3 and f15.get("PE3"):
                    rows_to_display.append(("15M Intraday", "★ BUY (S2 Reclaim)", "PE", f15.get("PE3")))
                    rows_to_display.append(("15M Intraday", "▼ SELL (R2 Reject)", "PE", f15.get("PE3")))

            # 1H Structure strikes: 2 CE + 2 PE (or up to 6 with S3/R3)
            if mode in ("1H", "BOTH"):
                if f1h.get("CE1"):
                    rows_to_display.append(("1H Structure", "★ BUY (S2 Reclaim)", "CE", f1h.get("CE1")))
                    rows_to_display.append(("1H Structure", "▼ SELL (R2 Reject)", "CE", f1h.get("CE1")))
                if f1h.get("CE2"):
                    rows_to_display.append(("1H Structure", "★ BUY (S2 Reclaim)", "CE", f1h.get("CE2")))
                    rows_to_display.append(("1H Structure", "▼ SELL (R2 Reject)", "CE", f1h.get("CE2")))
                if inc_s3 and f1h.get("CE3"):
                    rows_to_display.append(("1H Structure", "★ BUY (S2 Reclaim)", "CE", f1h.get("CE3")))
                    rows_to_display.append(("1H Structure", "▼ SELL (R2 Reject)", "CE", f1h.get("CE3")))

                if f1h.get("PE1"):
                    rows_to_display.append(("1H Structure", "★ BUY (S2 Reclaim)", "PE", f1h.get("PE1")))
                    rows_to_display.append(("1H Structure", "▼ SELL (R2 Reject)", "PE", f1h.get("PE1")))
                if f1h.get("PE2"):
                    rows_to_display.append(("1H Structure", "★ BUY (S2 Reclaim)", "PE", f1h.get("PE2")))
                    rows_to_display.append(("1H Structure", "▼ SELL (R2 Reject)", "PE", f1h.get("PE2")))
                if inc_s3 and f1h.get("PE3"):
                    rows_to_display.append(("1H Structure", "★ BUY (S2 Reclaim)", "PE", f1h.get("PE3")))
                    rows_to_display.append(("1H Structure", "▼ SELL (R2 Reject)", "PE", f1h.get("PE3")))

            if mode == "ALL":
                sorted_items = sorted(strikes_dict.values(), key=lambda x: (x.get("strike", 0), x.get("opt_type", "")))
                for item in sorted_items:
                    ot = item.get("opt_type", "CE")
                    tag = "ce" if ot == "CE" else "pe"
                    stk = item.get("strike", 0)
                    fg = "All Mapped"
                    if stk in set(f15.get("all_4", [])) and stk in set(f1h.get("all_4", [])):
                        fg = "⭐15M & ⏳1H"
                    elif stk in set(f15.get("all_4", [])):
                        fg = "⭐15M Intraday"
                    elif stk in set(f1h.get("all_4", [])):
                        fg = "⏳1H Structure"

                    s3 = item.get("S3", 0)
                    s2 = item.get("S2", 0)
                    s1 = item.get("S1", 0)
                    p  = item.get("P", 0)
                    r1 = item.get("R1", 0)
                    r2 = item.get("R2", 0)
                    r3 = item.get("R3", 0)

                    # BUY from S2 (Buyers Area)
                    entry_b = s2
                    sl_b = s3 if s3 > 0 else round(s2 * 0.90, 2)
                    t1_b, t2_b, t3_b, t4_b = s1, p, r1, r2
                    rr_b = f"{((t2_b - entry_b) / max(entry_b - sl_b, 0.5)):.1f}:1" if entry_b > sl_b else "-"
                    tw.insert("", "end", values=(
                        fg, "★ BUY (S2 Reclaim)", ot, stk, _get_ltp_str(ot, stk),
                        f"{entry_b:.2f}", f"{sl_b:.2f}", f"{t1_b:.2f}", f"{t2_b:.2f}", f"{t3_b:.2f}", f"{t4_b:.2f}", rr_b,
                        f"{s3:.2f}", f"{s2:.2f}", f"{s1:.2f}", f"{p:.2f}", f"{r1:.2f}", f"{r2:.2f}", f"{r3:.2f}"
                    ), tags=(tag,))

                    # SELL from R2 (Sellers Area)
                    entry_s = r2
                    sl_s = r3 if r3 > 0 else round(r2 * 1.10, 2)
                    t1_s, t2_s, t3_s, t4_s = r1, p, s1, s2
                    rr_s = f"{((entry_s - t2_s) / max(sl_s - entry_s, 0.5)):.1f}:1" if sl_s > entry_s else "-"
                    tw.insert("", "end", values=(
                        fg, "▼ SELL (R2 Reject)", ot, stk, _get_ltp_str(ot, stk),
                        f"{entry_s:.2f}", f"{sl_s:.2f}", f"{t1_s:.2f}", f"{t2_s:.2f}", f"{t3_s:.2f}", f"{t4_s:.2f}", rr_s,
                        f"{s3:.2f}", f"{s2:.2f}", f"{s1:.2f}", f"{p:.2f}", f"{r1:.2f}", f"{r2:.2f}", f"{r3:.2f}"
                    ), tags=(tag,))
                return

            # Insert focus rows
            seen = set()
            for grp, role, ot, stk in rows_to_display:
                if (grp, role, ot, stk) in seen: continue
                seen.add((grp, role, ot, stk))
                sd = get_strike_data(ot, stk)
                tag = "ce" if ot == "CE" else "pe"
                if sd:
                    s3 = sd.get("S3", 0)
                    s2 = sd.get("S2", 0)
                    s1 = sd.get("S1", 0)
                    p  = sd.get("P", 0)
                    r1 = sd.get("R1", 0)
                    r2 = sd.get("R2", 0)
                    r3 = sd.get("R3", 0)

                    if "BUY" in role:
                        entry = s2
                        sl = s3 if s3 > 0 else round(s2 * 0.90, 2)
                        t1, t2, t3, t4 = s1, p, r1, r2
                        rr = f"{((t2 - entry) / max(entry - sl, 0.5)):.1f}:1" if entry > sl else "-"
                    else:
                        entry = r2
                        sl = r3 if r3 > 0 else round(r2 * 1.10, 2)
                        t1, t2, t3, t4 = r1, p, s1, s2
                        rr = f"{((entry - t2) / max(sl - entry, 0.5)):.1f}:1" if sl > entry else "-"

                    tw.insert("", "end", values=(
                        grp,
                        role,
                        ot,
                        stk,
                        _get_ltp_str(ot, stk),
                        f"{entry:.2f}",
                        f"{sl:.2f}",
                        f"{t1:.2f}",
                        f"{t2:.2f}",
                        f"{t3:.2f}",
                        f"{t4:.2f}",
                        rr,
                        f"{s3:.2f}",
                        f"{s2:.2f}",
                        f"{s1:.2f}",
                        f"{p:.2f}",
                        f"{r1:.2f}",
                        f"{r2:.2f}",
                        f"{r3:.2f}",
                    ), tags=(tag,))
                else:
                    tw.insert("", "end", values=(
                        grp, role, ot, stk, _get_ltp_str(ot, stk),
                        "-", "-", "-", "-", "-", "-", "-",
                        "-", "-", "-", "-", "-", "-", "-"
                    ), tags=(tag,))

        # Pack radio buttons and checkboxes
        for val, txt in [
            ("PLAN", "📋 Next-Day Plan Setups"),
            ("15M", "⭐ 15M Intraday (2 CE + 2 PE)"),
            ("1H", "⏳ 1H Structure (2 CE + 2 PE)"),
            ("BOTH", "🎯 Both 15M & 1H Focus"),
            ("ALL", "All Mapped Strikes"),
        ]:
            tk.Radiobutton(ctrl_f, text=txt, value=val, variable=modal_filter_var,
                           bg="#0d1117", fg="#f0f6fc", selectcolor="#21262d",
                           activebackground="#0d1117", activeforeground="#58a6ff",
                           font=("Consolas", 8, "bold"), command=populate_tree).pack(side="left", padx=4)

        tk.Checkbutton(ctrl_f, text="Include S3 / R3 (Max 6 strikes)", variable=include_s3_var,
                       bg="#0d1117", fg="#ffd700", selectcolor="#21262d",
                       activebackground="#0d1117", activeforeground="#ffd700",
                       font=("Consolas", 8), command=populate_tree).pack(side="left", padx=10)

        def _refresh_in_modal():
            self._set_status(f"Mapping focus strikes for {sym}...", "#58a6ff")
            def _map_job():
                nonlocal strikes_dict
                strikes_dict = feed.fetch_and_map_all_strikes(sym, exp, force_fetch=True)
                win.after(0, populate_tree)
                self.root.after(0, lambda: self._set_status("✅ Focus strike levels refreshed", "#3fb950"))
            threading.Thread(target=_map_job, daemon=True).start()

        DarkButton(ctrl_f, text="🔄 Refresh Focus Levels", command=_refresh_in_modal,
                   bg="#1f6feb", fg="#ffffff",
                   font=("Consolas", 9, "bold"),
                   padx=12, pady=5,
                   activebackground="#388bfd", activeforeground="#ffffff").pack(side="right", padx=4)

        populate_tree()

    def _on_gap_check_click(self):
        sym = self.symbol_var.get()
        try:
            from eod_planner import detect_gap
            res = detect_gap(sym)
            if res:
                gt = res.get("type", "NORMAL")
                gp = res.get("gap_pct", 0.0)
                msg = f"{sym} Open Gap: {gp:+.2f}% ({gt})\n\n"
                if gt == "GAP_UP":
                    msg += "Market opened higher -> Watch for R2 Rejection (SELL setups) first."
                elif gt == "GAP_DOWN":
                    msg += "Market opened lower -> Watch for S2 Reclaim (BUY setups) first."
                else:
                    msg += "Normal open -> All planned pivot levels are valid as-is."
                messagebox.showinfo(f"{sym} Gap Detection", msg)
        except Exception as e:
            messagebox.showinfo("Gap Check", f"Gap check info: {e}")

    def _load_expiries(self):
        if Session.scrip_df is None: return
        exch = self.exchange_var.get()
        sym  = (self.symbol_var.get() or "").strip().upper()
        if not sym: return
        self.symbol_var.set(sym)
        df   = Session.scrip_df

        # Auto-detect exchange if current exchange doesn't have this symbol
        detected_exch = get_symbol_exchange(sym)
        if detected_exch != exch and exch not in ("BFO", "MCX"):
            self.exchange_var.set(detected_exch)
            exch = detected_exch

        seg_candidates = [exch]
        if exch == "BFO": seg_candidates = ["BFO", "BSE"]

        inst = EXCHANGE_CONFIG.get(exch, {}).get("inst_types", ["OPTIDX", "OPTSTK", "OPTFUT"])
        raw  = df[
            (df["name"] == sym) &
            (df["exch_seg"].isin(seg_candidates)) &
            (df["instrumenttype"].isin(inst))
        ]["expiry"].unique()

        if len(raw) == 0:
            raw = df[
                (df["name"] == sym) &
                (df["strike"].astype(float) > 0)
            ]["expiry"].unique()

        def parse_exp(e):
            try: return datetime.strptime(e, "%d%b%Y")
            except: return datetime.max

        expiries = sorted(raw, key=parse_exp)
        # A cached instrument list still has expiries that have passed (e.g. yesterday's):
        # never offer them as the current expiry.
        _open = [e for e in expiries if not expiry_is_past(e)]
        expiries = _open or expiries

        self.exp_cb["values"] = expiries
        self.next_exp_cb["values"] = expiries
        if expiries:
            self.expiry_var.set(expiries[0])
            # Auto-select next expiry if available
            if len(expiries) > 1:
                self.next_exp_var.set(expiries[1])   # keep the user's Enable tick as it is
            else:
                self.next_exp_var.set("")
        self._apply_expiry_gate()
        self._set_status(f"● {len(expiries)} expiries for {sym}")
        self._refresh_display()

    def _apply_expiry_gate(self):
        """Next Expiry unticked => only current-expiry trades/orders are generated."""
        allowed = allowed_entry_expiries(self.expiry_var.get(), self.next_exp_var.get(),
                                         self.use_next_exp.get())
        feed.forward_tracker.set_allowed_expiries(allowed)
        print(f"[EXPIRY] New entries allowed on: {', '.join(allowed) if allowed else 'all loaded expiries'}")

    def _on_use_next_exp_toggled(self):
        self._apply_expiry_gate()
        self._refresh_display()

    def _on_expiry_selected(self):
        self._apply_expiry_gate()
        self._refresh_display()

    def _on_next_expiry_selected(self):
        # Picking a next expiry only shows it; its orders need the Enable tick.
        self._apply_expiry_gate()
        if hasattr(self, "exp_next_var"):
            self.exp_cur_var.set(False)
            self.exp_next_var.set(True)
        self._sync_expiry_filter_var()
        self._refresh_display()

    def _sync_expiry_filter_var(self):
        """Keep the legacy ALL/CURRENT/NEXT value in step with the expiry tick boxes."""
        if not hasattr(self, "exp_cur_var"):
            return
        cur, nxt = self.exp_cur_var.get(), self.exp_next_var.get()
        self.expiry_filter_var.set("CURRENT" if (cur and not nxt) else ("NEXT" if (nxt and not cur) else "ALL"))

    def _dash_selected_filters(self) -> dict:
        sel = {}
        for (grp, key), v in getattr(self, "dash_filter_vars", {}).items():
            sel.setdefault(grp, set())
            try:
                if v.get():
                    sel[grp].add(key)
            except Exception:
                pass
        return sel

    def _on_dash_filter_changed(self):
        self._sync_expiry_filter_var()
        self._refresh_display()

    def _clear_dash_filters(self):
        for v in getattr(self, "dash_filter_vars", {}).values():
            v.set(False)
        for name in ("exp_cur_var", "exp_next_var", "show_plan_cols_var"):
            if hasattr(self, name):
                getattr(self, name).set(False)
        self._on_dash_filter_changed()

    def _refresh_display(self):
        """
        Request a UI refresh. Exactly ONE self-rescheduling refresh chain ever runs.
        (Before: every status update started a NEW 300ms chain, so after an hour
        thousands of chains flooded Tk and the dashboard froze / stopped opening.)
        """
        if getattr(self, "_refresh_chain_running", False):
            return
        self._refresh_chain_running = True
        self._refresh_tick()

    def _refresh_tick(self):
        try:
            self._refresh_display_body()
        except Exception as _re:
            # A display error must never kill the refresh loop
            now = time.time()
            if now - getattr(self, "_last_refresh_err", 0) > 30:
                self._last_refresh_err = now
                import traceback
                print(f"[UI] refresh error (dashboard keeps running): {_re}")
                traceback.print_exc()
        finally:
            self._tk_after(300, self._refresh_tick)

    def _refresh_display_body(self):
        sym = self.symbol_var.get()
        with feed.lock:
            snap    = dict(feed.live_data)
            meta    = dict(feed.token_to_meta)
            spot    = feed.spot_price.get(sym, 0)
            feed.spot_pivots.get(sym)
            zone    = feed.spot_zone.get(sym, "Monitoring")
            watch   = list(feed.s1_s2_watchlist)
            list(feed.reversal_alerts)
            mtf     = dict(feed.mtf_pivots)
            focus   = dict(feed.daily_focus)
            mkt_dir = dict(feed.market_direction.get(sym, {}))
            h1b     = dict(feed.h1_bias.get(sym, {}))

        # Update Spot + Market Direction info
        if spot > 0:
            dir_label = mkt_dir.get("direction", "...")
            dir_color = mkt_dir.get("color", "#ffd700")
            self.spot_info.set(f"{sym} @ {spot:.2f}  |  {dir_label}  |  Zone: {zone}")
            self.spot_lbl.config(fg=dir_color)
        else:
            self.spot_info.set(f"{sym} Spot: -- | Direction: Initializing...")

        # 15M Intraday and 1H Structure displays
        cfg = EXCHANGE_CONFIG.get(next((k for k,v in EXCHANGE_CONFIG.items() if sym in v["symbols"]), "NFO"), {})
        step = cfg.get("steps", {}).get(sym, 50)
        mtf = mtf or feed.mtf_pivots or get_tv_multi_timeframe_pivots(sym)
        focus_calc = focus or feed.daily_focus or select_daily_4_focus_strikes(mtf, step)
        f15 = feed.focus_15m or focus_calc.get("15M", {})
        f1h = feed.focus_1h  or focus_calc.get("1H", {})
        p15 = mtf.get("15-Min", {})
        p1h = mtf.get("1-Hour", {})

        if p15:
            self.sec_15m_info.set(
                f"⏱️ 15M INTRADAY: P:{p15.get('P','-')} | S1:{p15.get('S1','-')} S2:{p15.get('S2','-')} S3:{p15.get('S3','-')} | R1:{p15.get('R1','-')} R2:{p15.get('R2','-')} R3:{p15.get('R3','-')}  ||  "
                f"15M Strikes ➜ CE@{f15.get('CE1','-')}/{f15.get('CE2','-')}  P@{'/'.join(str(x) for x in f15.get('p_strikes', [])) or f15.get('P_STRIKE','-')} (CE+PE)  PE@{f15.get('PE1','-')}/{f15.get('PE2','-')}"
            )
        else:
            self.sec_15m_info.set("⏱️ 15M Intraday: Loading levels...")

        if p1h:
            bias_txt = f" (Bias: {h1b.get('bias','-')})" if h1b else ""
            self.sec_1h_info.set(
                f"⏳ 1H STRUCTURE: P:{p1h.get('P','-')} | S1:{p1h.get('S1','-')} S2:{p1h.get('S2','-')} S3:{p1h.get('S3','-')} | R1:{p1h.get('R1','-')} R2:{p1h.get('R2','-')} R3:{p1h.get('R3','-')}  ||  "
                f"1H Strikes ➜ CE@{f1h.get('CE1','-')}/{f1h.get('CE2','-')}  P@{'/'.join(str(x) for x in f1h.get('p_strikes', [])) or f1h.get('P_STRIKE','-')} (CE+PE)  PE@{f1h.get('PE1','-')}/{f1h.get('PE2','-')}{bias_txt}"
            )
        else:
            self.sec_1h_info.set("⏳ 1H Structure: Loading levels...")

        # Multi-Timeframe Pivot zones with levels (all timeframes)
        if mtf:
            tf_tags = {
                "Weekly": "[WEEKLY] ",
                "Daily":  "[DAILY]  ",
                "1-Hour": "[1-HOUR] ",
                "15-Min": "[15-MIN] ",
            }
            mtf_lines = []
            for tf in ["Weekly", "Daily", "1-Hour", "15-Min"]:
                tp = mtf.get(tf)
                tag = tf_tags.get(tf, f"[{tf:<7}] ")
                if tp:
                    zd = get_pivot_zone_detail(spot, tp) if spot > 0 else {"zone": "--"}
                    zone_str = f"ZONE: {zd['zone']:<11}"

                    def _fmt(val):
                        try:
                            return f"{float(val):>8.2f}"
                        except Exception:
                            return f"{str(val):>8}"

                    p_val  = _fmt(tp.get('P', 0))
                    s1_val = _fmt(tp.get('S1', 0))
                    s2_val = _fmt(tp.get('S2', 0))
                    s3_val = _fmt(tp.get('S3', 0))
                    r1_val = _fmt(tp.get('R1', 0))
                    r2_val = _fmt(tp.get('R2', 0))
                    r3_val = _fmt(tp.get('R3', 0))

                    line = (
                        f"{tag} {zone_str} │ "
                        f"P: {p_val} │ "
                        f"S1: {s1_val}  S2: {s2_val}  S3: {s3_val} │ "
                        f"R1: {r1_val}  R2: {r2_val}  R3: {r3_val}"
                    )
                    if hasattr(self, "mtf_vars") and tf in self.mtf_vars:
                        self.mtf_vars[tf].set(line)
                    mtf_lines.append(line)
                else:
                    if hasattr(self, "mtf_vars") and tf in self.mtf_vars:
                        self.mtf_vars[tf].set(f"{tag} ZONE: --        │ P:      -- │ S1:      --  S2:      --  S3:      -- │ R1:      --  R2:      --  R3:      --")
            self.mtf_info.set("\n".join(mtf_lines) if mtf_lines else "MTF: fetching...")

        sel_filters = self._dash_selected_filters() if hasattr(self, "dash_filter_vars") else {}

        # 15M Focus: exactly 2 CE + 2 PE
        ce_15m = [s for s in f15.get("ce_strikes", [f15.get("CE1"), f15.get("CE2")]) if s and s > 0][:2]
        pe_15m = [s for s in f15.get("pe_strikes", [f15.get("PE1"), f15.get("PE2")]) if s and s > 0][:2]
        focus_15m_strikes = set(ce_15m + pe_15m + list(f15.get("p_strikes") or ([f15["P_STRIKE"]] if f15.get("P_STRIKE") else [])))

        # 1H Focus: exactly 2 CE + 2 PE
        ce_1h = [s for s in f1h.get("ce_strikes", [f1h.get("CE1"), f1h.get("CE2")]) if s and s > 0][:2]
        pe_1h = [s for s in f1h.get("pe_strikes", [f1h.get("PE1"), f1h.get("PE2")]) if s and s > 0][:2]
        focus_1h_strikes = set(ce_1h + pe_1h + list(f1h.get("p_strikes") or ([f1h["P_STRIKE"]] if f1h.get("P_STRIKE") else [])))

        focus_15m_strikes | focus_1h_strikes
        p_15m = set(f15.get("p_strikes") or ([f15["P_STRIKE"]] if f15.get("P_STRIKE") else []))
        p_1h  = set(f1h.get("p_strikes") or ([f1h["P_STRIKE"]] if f1h.get("P_STRIKE") else []))
        # Only the strike nearest each P is coloured / marked 🔷 (its neighbours trade but look normal)
        p_exact = {x for x in (f15.get("P_STRIKE"), f1h.get("P_STRIKE")) if x}

        # ── Ensure all focus strikes (both CE and PE for 15M and 1H) are always present in watch ──
        existing_keys = {(w.get("type"), w.get("strike"), w.get("expiry", "-")) for w in watch}
        cache_file = os.path.join(DATA_DIR, "strike_pivot_cache.json")
        try:
            mtime = os.path.getmtime(cache_file) if os.path.exists(cache_file) else 0
        except OSError:
            mtime = 0
        if not hasattr(self, "_cached_strikes") or getattr(self, "_cached_strikes_mtime", -1) != mtime:
            self._cached_strikes_mtime = mtime
            if os.path.exists(cache_file):
                try:
                    with open(cache_file, "r") as cf:
                        _cj = json.load(cf)
                        self._cached_strikes = _cj.get("strikes", {})
                        self._cached_nearest_exp = _cj.get("expiry", "")
                except Exception:
                    self._cached_strikes = getattr(self, "_cached_strikes", {})
            else:
                self._cached_strikes = {}
            self._cache_by_key = {}
            self._cache_by_type_strike = {}
            for _tok, _si in self._cached_strikes.items():
                _exp = _si.get("expiry", "-")
                try:
                    _stk_i = int(float(_si.get("strike", 0)))
                except (ValueError, TypeError):
                    _stk_i = _si.get("strike")
                self._cache_by_key[(_si.get("opt_type"), _stk_i, _exp)] = _si
                self._cache_by_key[(_si.get("opt_type"), _si.get("strike"), _exp)] = _si
                if _exp == getattr(self, "_cached_nearest_exp", _exp):   # short key = nearest expiry only
                    self._cache_by_type_strike[(_si.get("opt_type"), _stk_i)] = _si
                    self._cache_by_type_strike[(_si.get("opt_type"), _si.get("strike"))] = _si

        getattr(self, "_cached_strikes", {})
        _cache_by_key  = getattr(self, "_cache_by_key", {})
        _cache_by_ts   = getattr(self, "_cache_by_type_strike", {})

        def _live_ltp(ot, stk, exp=None):
            try:
                stk_int = int(float(stk))
            except (ValueError, TypeError):
                stk_int = stk
            v = feed.get_strike_ltp(ot, stk_int, exp)
            if v > 0:
                return v
            if exp:
                ci = _cache_by_key.get((ot, stk_int, exp)) or _cache_by_key.get((ot, stk, exp))
                if ci:
                    val = float(ci.get("prev_c", 0) or ci.get("close", 0) or 0)
                    if val > 0:
                        return val
            ci_ts = _cache_by_ts.get((ot, stk_int)) or _cache_by_ts.get((ot, stk)) or {}
            val = float(ci_ts.get("prev_c", 0) or ci_ts.get("close", 0) or 0)
            if val > 0:
                return val
            return 0.0

        # ── Reversal pairing per timeframe ──
        #   CE on support (CE LTP <= its P) -> BUY CE @S2  + SELL PE @R2
        #   CE at resistance (CE LTP > P)   -> SELL CE @R2 + BUY PE @S2
        def _ce_sup(ce_list):
            if not ce_list:
                return True
            with feed.lock:
                _sts = {s: feed.strategy_states.get(("CE", s)) for s in ce_list}
            for s in ce_list:
                st = _sts.get(s)
                stv = (getattr(st, "state", "") or "") if st else ""
                if stv == "CONFIRMED_BUY" or stv.startswith("RECLAIM_S"):
                    return True
                if stv == "CONFIRMED_SELL" or stv.startswith("RECLAIM_R"):
                    return False
            sup = res = 0
            for s in ce_list:
                piv = feed.strike_pivots.get(("CE", s)) or _cache_by_ts.get(("CE", s)) or {}
                p = float(piv.get("P", 0) or 0)
                l = _live_ltp("CE", s)
                if p <= 0 or l <= 0:
                    continue
                if l <= p: sup += 1
                else:      res += 1
            return sup >= res

        ce_sup_15m = _ce_sup(ce_15m)
        _ce_sup(ce_1h) if ce_1h else ce_sup_15m


        nearby_set = getattr(feed, "nearby_pivot_strikes", set())
        needed_focus = []
        for s in ce_15m: needed_focus.append(("CE", s, True, s in ce_1h, False))
        for s in pe_15m: needed_focus.append(("PE", s, True, s in pe_1h, False))
        for s in ce_1h:
            if s not in ce_15m: needed_focus.append(("CE", s, False, True, False))
        for s in pe_1h:
            if s not in pe_15m: needed_focus.append(("PE", s, False, True, False))
        for s in sorted(nearby_set):
            if s not in ce_15m and s not in ce_1h:
                needed_focus.append(("CE", s, False, False, True))
            if s not in pe_15m and s not in pe_1h:
                needed_focus.append(("PE", s, False, False, True))
        # P-level strikes are traded on both CE and PE
        _have = {(ot, stk) for ot, stk, _, _, _ in needed_focus}
        for s in sorted(p_15m | p_1h):
            for _ot in ("CE", "PE"):
                if (_ot, s) not in _have:
                    needed_focus.append((_ot, s, s in p_15m, s in p_1h, False))

        # ── Ensure only strategy-required focus strikes are present in watch ──
        needed_focus_set = {(ot, stk) for ot, stk, _, _, _ in needed_focus}
        # a strike with an open trade always stays on the watchlist, also when it is not one of
        # today's zone strikes (AJ, 28 Dec: a CAUGHT UP Crude CE was saved but not shown)
        try:
            for _t in feed.forward_tracker.get_active_trades():
                needed_focus_set.add((_t.get("Type"), int(_safe_float(_t.get("Strike", 0)))))
        except Exception:
            pass
        watch = [w for w in watch if (w.get("type"), int(_safe_float(w.get("strike", 0)))) in needed_focus_set]
        existing_keys = {(w.get("type"), w.get("strike"), w.get("expiry", "-")) for w in watch}

        curr_exp = (self.expiry_var.get() or "").strip()
        next_exp = (self.next_exp_var.get() or "").strip()
        exp_filt = self.expiry_filter_var.get() if hasattr(self, "expiry_filter_var") else "ALL"

        if exp_filt == "NEXT" and next_exp:
            target_expiries = [next_exp]
        elif exp_filt == "CURRENT" and curr_exp:
            target_expiries = [curr_exp]
        else:
            # By default only current-expiry orders; the next expiry's with Enable ticked
            target_expiries = [e for e in [curr_exp, next_exp if self.use_next_exp.get() else ""] if e]
            if not target_expiries:
                target_expiries = [curr_exp or "-"]

        for tgt_exp in target_expiries:
            for ot, stk, is_15m, is_1h, is_nearby in needed_focus:
                strike_tag = "[⭐15M & ⏳1H]" if (is_15m and is_1h) else ("[⭐15M Focus]" if is_15m else ("[⏳1H Focus]" if is_1h else ("[📌Nearby Pivot]" if is_nearby else "")))
                if (ot, stk, tgt_exp) not in existing_keys:
                    # Levels of this exact contract only (never another expiry's, never estimated)
                    try:
                        stk_int = int(float(stk))
                    except (ValueError, TypeError):
                        stk_int = stk
                    s_info = (feed.strike_pivots.get((ot, stk_int, tgt_exp))
                              or feed.strike_pivots.get((ot, stk, tgt_exp))
                              or _cache_by_key.get((ot, stk_int, tgt_exp))
                              or _cache_by_key.get((ot, stk, tgt_exp))
                              or feed.strike_pivots.get((ot, stk_int))
                              or _cache_by_ts.get((ot, stk_int)))
                    if s_info:
                        exp_val = tgt_exp
                        ltp_val = _live_ltp(ot, stk_int, exp_val)
                        if ltp_val <= 0:
                            ltp_val = float(s_info.get("prev_c", 0.0) or s_info.get("close", 0.0) or 0.0)
                        s3_val = s_info.get("S3", 0.0)
                        s2_val = s_info.get("S2", 0.0)
                        s1_val = s_info.get("S1", 0.0)
                        p_val  = s_info.get("P", 0.0)
                        r1_val = s_info.get("R1", 0.0)
                        r2_val = s_info.get("R2", 0.0)
                        r3_val = s_info.get("R3", 0.0)

                        entry_lvl_b = "S2" if s2_val > 1.0 else "S1"
                        entry_val_b = s2_val if s2_val > 1.0 else s1_val
                        tgts_b = [s1_val, p_val, r1_val, r2_val, r3_val] if entry_lvl_b == "S2" else [p_val, r1_val, r2_val, r3_val, r3_val * 1.05]
                        sig_b = f"★ Plan BUY @ {entry_lvl_b}:{entry_val_b:.1f} | LL SL (Waiting)"
                        zone_str_b = f"{strike_tag} Buy Zone".strip()

                        entry_lvl_s = ("R1" if (entry_level("SELL") in ("R1", "R1R2") and r1_val > 1.0)
                                       else "R2" if r2_val > 1.0 else "R1")      # the SELL entry level setting
                        entry_val_s = r2_val if r2_val > 1.0 else r1_val
                        tgts_s = [r1_val, p_val, s1_val, s2_val, s3_val] if entry_lvl_s == "R2" else [p_val, s1_val, s2_val, s3_val, s3_val * 0.95]
                        sig_s = f"▼ Plan SELL @ {entry_lvl_s}:{entry_val_s:.1f} | HH SL (Waiting)"
                        zone_str_s = f"{strike_tag} Sell Area".strip()

                        watch.append({
                            "side": "BUY", "type": ot, "strike": stk, "ltp": ltp_val,
                            "high": s_info.get("prev_h", ltp_val), "low": s_info.get("prev_l", ltp_val),
                            "oi": s_info.get("oi", 0), "vol": s_info.get("vol", 0), "zone": zone_str_b, "expiry": exp_val,
                            "is_15m": is_15m, "is_1h": is_1h, "is_nearby": is_nearby,
                            "s3": s3_val, "s2": s2_val, "s1": s1_val, "p": p_val, "r1": r1_val, "r2": r2_val, "r3": r3_val,
                            "category": "CE_SUP" if ot == "CE" else "PE_SUP",
                            "status": sig_b, "m5_state": "⏳ Waiting", "trade_status": "Pending",
                            "ll": s_info.get("prev_l", 0.0), "hh": s_info.get("prev_h", 0.0), "sl": 0.0,
                            "entry_price": entry_val_b, "targets": tgts_b, "target": tgts_b[0] if tgts_b else 0.0,
                            "t1": tgts_b[0] if len(tgts_b) > 0 else 0.0, "t2": tgts_b[1] if len(tgts_b) > 1 else 0.0,
                            "t3": tgts_b[2] if len(tgts_b) > 2 else 0.0, "t4": tgts_b[3] if len(tgts_b) > 3 else 0.0,
                            "t5": tgts_b[4] if len(tgts_b) > 4 else 0.0,
                            "plan_s2": s2_val, "plan_s1": s1_val, "plan_p": p_val, "plan_r1": r1_val, "plan_r2": r2_val,
                            "plan_buy_zone": f"BUY {entry_lvl_b}={entry_val_b:.1f} | T1:{tgts_b[0]:.1f} P:{p_val:.1f}",
                            "plan_sell_zone": f"SELL R2={r2_val:.1f} | T1:{r1_val:.1f} P:{p_val:.1f}",
                        })
                        watch.append({
                            "side": "SELL", "type": ot, "strike": stk, "ltp": ltp_val,
                            "high": s_info.get("prev_h", ltp_val), "low": s_info.get("prev_l", ltp_val),
                            "oi": s_info.get("oi", 0), "vol": s_info.get("vol", 0), "zone": zone_str_s, "expiry": exp_val,
                            "is_15m": is_15m, "is_1h": is_1h, "is_nearby": is_nearby,
                            "s3": s3_val, "s2": s2_val, "s1": s1_val, "p": p_val, "r1": r1_val, "r2": r2_val, "r3": r3_val,
                            "category": "PE_RES" if ot == "PE" else "CE_RES",
                            "status": sig_s, "m5_state": "⏳ Waiting", "trade_status": "Pending",
                            "ll": s_info.get("prev_l", 0.0), "hh": s_info.get("prev_h", 0.0), "sl": 0.0,
                            "entry_price": entry_val_s, "targets": tgts_s, "target": tgts_s[0] if tgts_s else 0.0,
                            "t1": tgts_s[0] if len(tgts_s) > 0 else 0.0, "t2": tgts_s[1] if len(tgts_s) > 1 else 0.0,
                            "t3": tgts_s[2] if len(tgts_s) > 2 else 0.0, "t4": tgts_s[3] if len(tgts_s) > 3 else 0.0,
                            "t5": tgts_s[4] if len(tgts_s) > 4 else 0.0,
                            "plan_s2": s2_val, "plan_s1": s1_val, "plan_p": p_val, "plan_r1": r1_val, "plan_r2": r2_val,
                            "plan_buy_zone": f"BUY {entry_lvl_b}={entry_val_b:.1f} | T1:{tgts_b[0]:.1f} P:{p_val:.1f}",
                            "plan_sell_zone": f"SELL {entry_lvl_s}={entry_val_s:.1f} | T1:{tgts_s[0]:.1f}",
                        })
                        existing_keys.add((ot, stk, tgt_exp))
        # ── Multi-select filters (side / type / timeframe / level / state) + expiry ──
        seen = set()
        display_watch = []
        _row_flags = {}
        _exp_cur = getattr(self, "exp_cur_var", None)
        _exp_nxt = getattr(self, "exp_next_var", None)
        _want_cur = bool(_exp_cur.get()) if _exp_cur else False
        _want_nxt = bool(_exp_nxt.get()) if _exp_nxt else False
        _allowed_exp = None
        if _want_cur != _want_nxt:          # exactly one ticked
            _e = curr_exp if _want_cur else next_exp
            _allowed_exp = {_e} if _e else None
        _sell_on = sell_enabled()
        for w in watch:
            if w.get("side") == "SELL" and not _sell_on:
                continue                      # SELL strikes stay hidden until SELL is switched on
            key = (w.get("type", "CE"), w.get("strike", 0), w.get("expiry", "-"), w.get("side", "BUY"))
            if key in seen:
                continue
            if _allowed_exp is not None and (w.get("expiry", "") or "").strip() not in _allowed_exp:
                continue
            fl = dash_row_flags(w, ce_15m, pe_15m, ce_1h, pe_1h, p_15m, p_1h, p_exact)
            if not (fl["on_plan"] or w.get("strike") in nearby_set):
                continue
            if not dash_row_passes(fl, sel_filters):
                continue
            seen.add(key)
            _row_flags[key] = fl
            display_watch.append(w)
        if hasattr(self, "dash_filter_info"):
            _n_tick = sum(len(v) for v in sel_filters.values()) + int(_want_cur) + int(_want_nxt)
            self.dash_filter_info.set(f"{len(display_watch)} rows" + (f" · {_n_tick} filter(s) on" if _n_tick else " · no filters"))

        # Sort matching reference screenshot: PE descending first, CE ascending next; BUY before SELL
        def _watch_sort_key(w):
            ot = w.get("type", "CE")
            stk = w.get("strike", 0)
            side = w.get("side", "BUY")
            type_order = 0 if ot == "PE" else 1
            strike_order = -stk if ot == "PE" else stk
            side_order = 0 if side == "BUY" else 1
            return (type_order, strike_order, side_order)

        display_watch = sorted(display_watch, key=_watch_sort_key)

        existing_items = self.tree.get_children()
        row_idx = 0

        # Broker order state per contract and side (latest order of the day wins)
        _order_map = {}
        try:
            _eng = live_order_manager.engine
            for _p in sorted(list(_eng.positions.values()), key=lambda q: q.get("placed_at", 0)):
                _i = _p["inst"]
                _lbl = _eng.order_status_for(_p["trade_id"])
                _order_map[(_i.get("opt_type"), str(_i.get("strike")), str(_i.get("expiry", "") or ""), _p["side"])] = _lbl
        except Exception:
            pass
        for w in display_watch[:100]:
            ll_v   = w.get("ll", 0) or w.get("low", 0)
            hh_v   = w.get("hh", 0) or w.get("high", 0)
            opt_t  = w.get("type", "CE")
            sig_t  = w.get("status", "")
            m5_t   = w.get("m5_state", "")
            w.get("zone", "")
            sl_v   = w.get("sl", 0)

            is_buy = (w.get("side", "BUY") == "BUY")
            side_badge = "🟢 BUY" if is_buy else "🔴 SELL"

            ll_str = f"{ll_v:.2f}" if ll_v > 0 else "-"
            hh_str = f"{hh_v:.2f}" if hh_v > 0 else "-"

            trade_st = w.get("trade_status", "Waiting")
            ep_v   = w.get("entry_price", 0)

            if is_buy:
                s2_raw = w.get("s2", 0)
                s1_raw = w.get("s1", 0)
                # "S1 then S2": the plan shows S1 while S1 is the first try (AJ, 28 Dec)
                is_s1_buy = (s2_raw <= 0.05 or "S1" in m5_t or "S1" in sig_t or w.get("trigger") == "S1")
                planned_ep = round(s1_raw if is_s1_buy else s2_raw, 2)
                lvl_label = "S1" if is_s1_buy else "S2"
                s2_note = (" [S2<=0]" if s2_raw <= 0.05 else " [S1 first]") if is_s1_buy else ""
                sl_str = display_sl(trade_st, m5_t, sl_v, True, planned_ep, ll=ll_v, entry_sl=w.get("entry_sl", 0))
            else:
                planned_ep = round(w.get("r2", 0) if w.get("r2", 0) > 1.0 else w.get("r1", 0), 2)
                lvl_label = "R2"
                s2_note = ""
                is_s1_buy = False
                sl_str = display_sl(trade_st, m5_t, sl_v, False, planned_ep, hh=hh_v, entry_sl=w.get("entry_sl", 0))

            # T1 / T2 / T3 / T4 from targets list or planned levels
            tgts = w.get("targets", [])
            if len(tgts) > 0 and tgts[0] > 0:
                t1_v = tgts[0]
                t2_v = tgts[1] if len(tgts) > 1 else 0
                t3_v = tgts[2] if len(tgts) > 2 else 0
                t4_v = tgts[3] if len(tgts) > 3 else 0
                t5_v = tgts[4] if len(tgts) > 4 else 0
            elif is_buy and is_s1_buy:
                # same ladder as the strategy: S1 entry -> P, R1, R2, R3, R3 x 1.05
                t1_v = w.get("p", 0)
                t2_v = w.get("r1", 0)
                t3_v = w.get("r2", 0)
                t4_v = w.get("r3", 0) or round(t3_v * 1.25, 2)
                t5_v = round(w.get("r3", 0) * 1.05, 2) if w.get("r3", 0) else 0
            elif is_buy:
                # S2 entry -> S1, P, R1, R2, R3
                t1_v = w.get("s1", 0)
                t2_v = w.get("p", 0)
                t3_v = w.get("r1", 0)
                t4_v = w.get("r2", 0) or round(t3_v * 1.25, 2)
                t5_v = w.get("r3", 0)
            else:
                # R2 entry -> R1, P, S1, S2, S3
                t1_v = w.get("r1", 0)
                t2_v = w.get("p", 0)
                t3_v = w.get("s1", 0)
                t4_v = w.get("s2", 0) or round(t3_v * 0.80, 2)
                t5_v = w.get("s3", 0)

            t1_str = f"{t1_v:.2f}" if t1_v and t1_v > 0 else "-"
            t2_str = f"{t2_v:.2f}" if t2_v and t2_v > 0 else "-"
            t3_str = f"{t3_v:.2f}" if t3_v and t3_v > 0 else "-"
            t4_str = f"{t4_v:.2f}" if t4_v and t4_v > 0 else "-"
            t5_str = f"{t5_v:.2f}" if t5_v and t5_v > 0 else "-"

            _fl = _row_flags.get((opt_t, w.get("strike", 0), w.get("expiry", "-"), w.get("side", "BUY"))) \
                  or dash_row_flags(w, ce_15m, pe_15m, ce_1h, pe_1h, p_15m, p_1h, p_exact)
            is_15m = _fl["is_15m"]
            is_1h  = _fl["is_1h"]
            is_p_row = _fl["is_p"]
            strike_tag = "[⭐15M & ⏳1H]" if (is_15m and is_1h) else ("[⭐15M Focus]" if is_15m else ("[⏳1H Focus]" if is_1h else ""))
            if is_p_row:
                strike_tag = f"[🔷P] {strike_tag}".strip()

            # Fast-decision signals & statuses for rapid execution
            if trade_st == "Active":
                disp_signal = f"🟢 LIVE LONG @ {ep_v:.2f} | SL: {sl_str} | T1: {t1_str}" if is_buy else f"🔴 LIVE SHORT @ {ep_v:.2f} | SL: {sl_str} | T1: {t1_str}"
            elif lot_mode_today() and "Closed" not in trade_st and any(f"Target {n}" in trade_st for n in range(1, 6)):
                # 5-lot exit: one lot booked at each of T1-T4, the last lot runs on (SL T1 from T4)
                _n = next(n for n in range(5, 0, -1) if f"Target {n}" in trade_st)
                _left = LOT_EXIT_LOTS - min(_n, 4)
                disp_signal = (f"🎯 T{_n} HIT | {min(_n, 4)} of {LOT_EXIT_LOTS} lots booked, {_left} running | SL: {sl_str}"
                               + (f" -> T{_n + 1}" if _n < 5 else " | past T5"))
            elif "Target 1" in trade_st:
                disp_signal = f"🎯 T1 HIT (+50% Booked) | SL: {sl_str} -> T2: {t2_str}"
            elif "Target 2" in trade_st:
                disp_signal = f"🎯 T2 HIT (+80% Booked) | SL: {sl_str} -> T3: {t3_str}"
            elif "Target 3" in trade_st:
                disp_signal = "🏆 T3 HIT — All Targets Hit"
            elif "Trailing" in trade_st:
                # a trailed SL closes the trade in profit (AJ, 28 Dec: it read as a loss)
                sl_v_f = _safe_float(sl_v)
                _tp = (sl_v_f - ep_v) if is_buy else (ep_v - sl_v_f)
                disp_signal = (f"🏁 TRAILING SL HIT ({sl_str}) — profit locked {_tp:+.2f}" if ep_v and sl_v_f
                               else f"🏁 TRAILING SL HIT ({sl_str}) — profit locked")
            elif "SL" in trade_st:
                disp_signal = f"🛑 SL HIT ({sl_str}) — Trade Closed"
            elif sig_t and any(k in m5_t for k in ("SWEEP", "RECLAIM", "REJECT", "RETEST", "FAVOR", "CONFIRMED")):
                disp_signal = sig_t
            elif is_buy:
                disp_signal = f"★ Plan BUY @ {lvl_label}:{planned_ep:.1f} | LL SL (Watch {lvl_label} Sweep{s2_note})"
            else:
                disp_signal = f"▼ Plan SELL @ R2:{planned_ep:.1f} | HH SL (Watch R2 Sweep)"

            if is_buy:
                disp_zone = f"{strike_tag} Buy Zone Above {lvl_label} ({planned_ep:.1f}){s2_note}".strip()
            else:
                disp_zone = f"{strike_tag} Sell Area Below R2 ({planned_ep:.1f})".strip()

            # Clean readable 5M State & Trade Status icons
            m5_icons = {
                "WAITING":               "⏳ Waiting",
                "SWEEP_S1":              "🌊 Swept S1",
                "SWEEP_S2":              "🌊 Swept S2",
                "SWEEP_R2":              "🌊 Swept R2",
                "RECLAIM_S1":            "⚡ Close > S1",
                "RECLAIM_S2":            "⚡ Close > S2",
                "RECLAIM_R2":            "⚡ Close < R2",
                "RETEST_S1":             "🔄 Retest S1",
                "RETEST_S2":             "🔄 Retest S2",
                "RETEST_R2":             "🔄 Retest R2",
                "TRADING_IN_FAVOR_BUY":  "🚀 Push Up",
                "TRADING_IN_FAVOR_SELL": "🔻 Push Down",
                "CONFIRMED_BUY":         "✅ Confirmed Buy",
                "CONFIRMED_SELL":        "✅ Confirmed Sell",
            }
            disp_m5 = m5_icons.get(m5_t, m5_t)

            trade_st_map = {
                "Waiting":      "⚪ Pending",
                "Active":       "🟢 LIVE TRADE",
                "Target 1 Hit": "🎯 T1 Hit",
                "Target 2 Hit": "🎯 T2 Hit",
                "Target 3 Hit": "🎯 T3 Hit" if lot_mode_today() else "🏆 T3 Hit",
                "Target 4 Hit": "🎯 T4 Hit",
                "Target 5 Hit": "🎯 T5 Hit (last lot running)" if lot_mode_today() else "🏆 T5 Hit",
                "SL Hit":       "🛑 SL Hit",
                "Trailing SL Hit": "🏁 Trailing SL Hit (profit)",
            }
            disp_trade_st = trade_st_map.get(trade_st, trade_st)

            # Format OI and Volume
            oi_v  = w.get("oi",  0)
            vol_v = w.get("vol", 0)
            oi_disp  = f"{oi_v/100000:.1f}L"  if oi_v  >= 100000 else (f"{oi_v/1000:.1f}K"  if oi_v  >= 1000 else str(oi_v))
            vol_disp = f"{vol_v/100000:.1f}L" if vol_v >= 100000 else (f"{vol_v/1000:.1f}K" if vol_v >= 1000 else str(vol_v))

            # Row tag for high-contrast color coding
            if trade_st == "Active":
                row_tag = "active_buy" if is_buy else "active_sell"
            elif "Target" in trade_st or "Trailing" in trade_st:
                row_tag = "target"        # a trailed SL exit is a win, not a loss row
            elif "SL" in trade_st:
                row_tag = "sl"
            elif any(k in m5_t for k in ("CONFIRMED", "RECLAIM", "REJECT", "TRADING_IN_FAVOR", "SWEEP")):
                row_tag = ("p_ready_buy" if is_buy else "p_ready_sell") if is_p_row else ("ready_buy" if is_buy else "ready_sell")
            else:
                row_tag = ("p_buy_row" if is_buy else "p_sell_row") if is_p_row else ("buy_row" if is_buy else "sell_row")

            entry_disp = f"{ep_v:.2f}" if ep_v and ep_v > 0 else (f"{planned_ep:.2f}" if planned_ep > 0 else "-")

            # Build plan columns
            plan_s2_raw = float(w.get("plan_s2", 0) or 0.0)
            plan_s2_v = max(plan_s2_raw, 0.05) if plan_s2_raw != 0 else 0.0
            plan_p_v  = float(w.get("plan_p",  0) or 0.0)
            plan_r2_v = float(w.get("plan_r2", 0) or 0.0)
            ltp_v     = float(w.get("ltp", 0.0) or 0.0)
            plan_s2_str = f"{plan_s2_v:.2f}" if plan_s2_v > 0.05 else ("0.05 (<=0)" if plan_s2_v > 0 else "-")
            plan_p_str  = f"{plan_p_v:.2f}"  if plan_p_v  != 0 else "-"
            plan_r2_str = f"{plan_r2_v:.2f}" if plan_r2_v != 0 else "-"
            plan_signal_str = (w.get("plan_buy_zone", "") if is_buy else w.get("plan_sell_zone", "")) or "-"
            if is_buy and is_s1_buy:
                plan_buy_ref = float(w.get("plan_s1", 0) or 0.0)
                if plan_buy_ref > 0 and ltp_v > 0:
                    vs_plan = "BUY (<S1)" if ltp_v <= plan_buy_ref else f"Near S1 (+{ltp_v - plan_buy_ref:.1f})"
                else:
                    vs_plan = "-"
            elif plan_s2_v != 0 and plan_r2_v != 0 and ltp_v > 0:
                if ltp_v <= plan_s2_v:
                    vs_plan = "BUY (<S2)"
                elif ltp_v >= plan_r2_v:
                    vs_plan = "SELL (>R2)"
                else:
                    gap_to_s2 = round(ltp_v - plan_s2_v, 1)
                    gap_to_r2 = round(plan_r2_v - ltp_v, 1)
                    vs_plan = f"Mid (+{gap_to_s2}/-{gap_to_r2})"
            else:
                vs_plan = "-"

            row_vals = (
                w.get("expiry", "-"),
                w["type"],
                f"🔷{w['strike']}" if is_p_row else w["strike"],
                side_badge,
                f"{w['ltp']:.2f}",
                oi_disp,
                vol_disp,
                disp_zone,
                f"{w.get('s3', 0.0):.2f}",
                f"{w.get('s2', 0.0):.2f}",
                f"{w.get('s1', 0.0):.2f}",
                f"{w.get('p', 0.0):.2f}",
                f"{w.get('r1', 0.0):.2f}",
                f"{w.get('r2', 0.0):.2f}",
                f"{w.get('r3', 0.0):.2f}",
                disp_m5,
                ll_str,
                hh_str,
                disp_signal,
                sl_str,
                entry_disp,
                t1_str,
                t2_str,
                t3_str,
                t4_str,
                t5_str,
                disp_trade_st,
                _order_map.get((w["type"], str(w["strike"]), str(w.get("expiry", "") or ""), w.get("side", ""))) or "",
                # Today's Levels plan columns (always present for Treeview consistency)
                plan_s2_str,
                plan_p_str,
                plan_r2_str,
                plan_signal_str,
                vs_plan,
            )

            if row_idx < len(existing_items):
                item_id = existing_items[row_idx]
                self.tree.item(item_id, values=row_vals, tags=(row_tag,))
            else:
                self.tree.insert("", "end", values=row_vals, tags=(row_tag,))
            row_idx += 1

        # Prune any excess rows from previous frame
        if row_idx < len(existing_items):
            for extra_id in existing_items[row_idx:]:
                self.tree.delete(extra_id)

        # Show/hide Today's Levels plan columns based on active filter
        _plan_cols   = ("Plan S2", "Plan P", "Plan R2", "Plan Signal", "vs Plan")
        _plan_widths = {"Plan S2": 65, "Plan P": 65, "Plan R2": 65, "Plan Signal": 160, "vs Plan": 90}
        _show_plan = bool(self.show_plan_cols_var.get()) if hasattr(self, "show_plan_cols_var") else False
        if _show_plan:
            for c in _plan_cols:
                self.tree.column(c, width=_plan_widths[c], minwidth=50)
                self.tree.heading(c, text=c)
        else:
            for c in _plan_cols:
                self.tree.column(c, width=0, minwidth=0)
                self.tree.heading(c, text="")

        # Max OI — keyed by (strike, expiry) to avoid dual-expiry overwrite
        if snap and meta:
            # Build {expiry: {strike: {CE, PE}}}
            oi_per_exp = {}
            for token, m in meta.items():
                if token not in snap: continue
                oi_v = snap[token]["oi"]
                s    = m["strike"]
                exp  = m.get("expiry", "-")
                ot   = m["opt_type"]
                oi_per_exp.setdefault(exp, {})
                oi_per_exp[exp].setdefault(s, {"CE": 0, "PE": 0})
                oi_per_exp[exp][s][ot] = oi_v

            parts = []
            for exp_k in sorted(oi_per_exp):
                exp_data = oi_per_exp[exp_k]
                mc_s = max(exp_data, key=lambda s: exp_data[s].get("CE", 0), default=None)
                mp_s = max(exp_data, key=lambda s: exp_data[s].get("PE", 0), default=None)
                mc_v = exp_data[mc_s]["CE"] if mc_s else 0
                mp_v = exp_data[mp_s]["PE"] if mp_s else 0
                mc_f = f"{mc_v/100000:.1f}L" if mc_v >= 100000 else f"{mc_v/1000:.0f}K"
                mp_f = f"{mp_v/100000:.1f}L" if mp_v >= 100000 else f"{mp_v/1000:.0f}K"
                parts.append(f"{exp_k} ➜ CE MaxOI@{mc_s}({mc_f}) | PE MaxOI@{mp_s}({mp_f})")
            self.max_oi_info.set("  ||  ".join(parts) if parts else "")



        # ── 3:00 PM Square-off & 3:45 PM Next-Day Level Calculation ──
        _now_eod = datetime.now()
        _is_weekday = _now_eod.weekday() < 5
        _eod_date = _now_eod.strftime("%Y-%m-%d")

        # 1. 3:00 PM: Square off all open intraday trades at CMP if SL/Targets not hit
        if _is_weekday and any(_now_eod.time() >= trade_square_off_time(t)
                               for t in feed.forward_tracker.get_active_trades()):
            self._ui_eod_sq_done = _eod_date
            try:
                _sq = feed.forward_tracker.eod_square_off("EOD 3PM Square-off @ CMP")
                if _sq:
                    self._set_status(f"⏰ 3:00 PM Square-off: {len(_sq)} trade(s) closed at CMP", "#ffd700")
                    feed.sync_forward_test_to_sheet()
                    feed.sync_multi_symbol_sheet()
                    print(f"\n[EOD UI] ⏰ {_now_eod:%H:%M:%S} → Squared off {len(_sq)} open trade(s) at CMP")
            except Exception as _sq_err:
                print(f"[EOD UI 3PM] Square-off error: {_sq_err}")

        # 2. 3:45 PM: Calculate next-day levels + run eod_planner.py
        _after_close_ui = tcal.is_next_day_build_time(_now_eod, self.symbol_var.get().strip().upper() or "NIFTY")
        if _after_close_ui and getattr(self, '_ui_eod_planner_done', None) != _eod_date:
            self._ui_eod_planner_done = _eod_date

            def _calc_next_day_bg():
                try:
                    curr_sym = self.symbol_var.get().strip().upper() or "NIFTY"
                    feed.build_next_day_levels(curr_sym)
                    feed.sync_multi_symbol_sheet()
                    print("[EOD UI] ✅ Next-day levels calculated & synced to Multi-Symbol Tracker sheet.")
                except Exception as _nd_err:
                    print(f"[EOD UI] Next-day calculation error: {_nd_err}")

            threading.Thread(target=_calc_next_day_bg, daemon=True).start()

        # (rescheduling is done by _refresh_tick — single chain)

    def _set_status(self,msg,color="#3fb950"):
        self.status_var.set(msg)
        self.status_lbl.config(fg=color)

    # ═══════════════════════════════════════════════════════
    # LIVE ORDERS — slim bar + Settings window
    # ═══════════════════════════════════════════════════════
    def _build_order_bar(self, bar):
        eng = live_order_manager.engine
        lbl = dict(bg="#0d1117", font=(GUI_FONT, 9, "bold"))
        self.ob_dot = tk.Label(bar, text="●", fg="#f85149", **lbl)
        self.ob_dot.pack(side="left", padx=(8, 2))
        self.ob_broker = tk.Label(bar, text=BROKER_LABELS.get(eng.settings["broker"], "-"), fg="#c9d1d9", **lbl)
        self.ob_broker.pack(side="left", padx=(0, 10))
        self.ob_auto = DarkButton(bar, text="AUTO-TRADE: OFF", command=self._toggle_auto_trade,
                                  bg="#21262d", fg="#8b949e", activebackground="#30363d",
                                  font=(GUI_FONT, 9, "bold"), padx=10, pady=3)
        self.ob_auto.pack(side="left", padx=4)
        self.ob_stats = tk.Label(bar, text="", fg="#8b949e", bg="#0d1117", font=(GUI_FONT, 9), anchor="w")
        self.ob_stats.pack(side="left", padx=10, fill="x", expand=True)
        DarkButton(bar, text="■ STOP", command=self._kill_switch, bg="#8b1a1a", fg="#ffffff",
                   activebackground="#da3633", font=(GUI_FONT, 9, "bold"), padx=10, pady=3).pack(side="right", padx=(4, 8))
        DarkButton(bar, text="⚙ Settings", command=self._open_order_settings, bg="#21262d", fg="#79c0ff",
                   activebackground="#30363d", font=(GUI_FONT, 9, "bold"), padx=10, pady=3).pack(side="right", padx=4)
        self.order_status_var = tk.StringVar(value="")      # kept for older callers
        self._order_bar_tick()
        threading.Thread(target=self._auto_connect_broker, daemon=True).start()

    def _auto_connect_broker(self):
        ok, msg = live_order_manager.engine.connect()
        print(f"[ORDERS] {'✅' if ok else '⚠️'} {msg}")

    def _order_bar_tick(self):
        try:
            s = live_order_manager.engine.summary()
            self.ob_dot.config(fg="#3fb950" if s["connected"] else "#f85149")
            self.ob_broker.config(text=s["broker"])
            if s["auto"]:
                self.ob_auto.config(text="AUTO-TRADE: ON", bg="#da3633", fg="#ffffff")
            else:
                self.ob_auto.config(text="AUTO-TRADE: OFF", bg="#21262d", fg="#8b949e")
            pnl = s["pnl_rs"]
            txt = f"Trades {s['trades']}  │  Open {s['open']}  │  P&L ₹{pnl:,.0f}"
            if not s["connected"]:
                txt += f"  │  {s['status'][:70]}"
            elif s["note"]:
                txt += f"  │  {s['note']}"
            self.ob_stats.config(text=txt, fg="#3fb950" if pnl > 0 else ("#f85149" if pnl < 0 else "#8b949e"))
        except Exception:
            pass
        self.root.after(1000, self._order_bar_tick)

    def _toggle_auto_trade(self):
        eng = live_order_manager.engine
        if eng.auto_trade:
            eng.set_auto(False)
            return
        if not eng.connected:
            messagebox.showwarning("Broker not connected",
                                   f"{eng.status_msg}\n\nOpen ⚙ Settings → Broker to connect.")
            return
        s = eng.settings
        lots = s["lots"]
        tfs = " and ".join(t for t, on in (("15M", s["trade_15m"]), ("1H", s["trade_1h"])) if on) or "no"
        ok = messagebox.askyesno(
            "Turn on LIVE auto-trading?",
            f"Real orders will be sent to {BROKER_LABELS.get(eng.broker_name, eng.broker_name)} "
            f"for every {tfs} entry.\n\n"
            f"Lots per trade: {lots}   Max trades/day: {s['max_trades'] or 'no limit'}   Max loss/day: {('₹' + format(s['max_loss_rs'], ',')) if s['max_loss_rs'] else 'no loss limit'}\n"
            f"SELL setups: {'traded' if s['take_sell_setups'] else 'skipped'}   "
            f"Stop-loss at broker: {'yes' if s['sl_at_broker'] else 'no'}\n\nTurn on auto-trading?",
            icon="warning")
        if ok:
            eng.set_auto(True, confirmed=True)

    def _kill_switch(self):
        eng = live_order_manager.engine
        n = sum(1 for p in list(eng.positions.values()) if p["state"] in ("OPENING", "OPEN"))
        if not messagebox.askyesno("STOP all trading?",
                                   f"Auto-trading goes OFF, pending orders are cancelled and "
                                   f"{n} open position(s) are exited at market.\n\nContinue?", icon="warning"):
            return
        eng.kill()

    def _open_order_settings(self):
        if getattr(self, "_ord_win", None) is not None and self._ord_win.winfo_exists():
            self._ord_win.lift()
            return
        eng = live_order_manager.engine
        w = tk.Toplevel(self.root)
        self._ord_win = w
        w.title("Order Settings")
        w.configure(bg="#0d1117")
        w.geometry("820x620")
        nb = ttk.Notebook(w)
        nb.pack(fill="both", expand=True, padx=8, pady=8)
        L = dict(bg="#0d1117", fg="#c9d1d9", font=(GUI_FONT, 9))
        E = dict(bg="#21262d", fg="#f0f6fc", insertbackground="#f0f6fc", relief="flat", font=(GUI_FONT, 9))
        C = dict(bg="#0d1117", fg="#c9d1d9", selectcolor="#161b22", activebackground="#0d1117",
                 activeforeground="#58a6ff", font=(GUI_FONT, 9))

        # ── Broker tab ──
        tb = tk.Frame(nb, bg="#0d1117"); nb.add(tb, text=" Broker ")
        brk_var = tk.StringVar(value=eng.broker_name or eng.settings["broker"])
        row = tk.Frame(tb, bg="#0d1117"); row.pack(fill="x", padx=10, pady=(12, 6))
        tk.Label(row, text="Broker:", **L).pack(side="left")
        keys_frame = tk.Frame(tb, bg="#0d1117"); keys_frame.pack(fill="x", padx=10, pady=4)
        entries = {}
        hints = {
            "XTS_ROOT_URL": "blank = Jainam (https://jtrade.jainam.in:5000)",
            "XTS_CLIENT_ID": "only for dealer accounts; blank otherwise",
            "DHAN_ACCESS_TOKEN": "optional: made automatically from PIN + TOTP",
            "DHAN_TOTP_SECRET": "Google Authenticator secret (base32)",
            "ANGEL_CLIENT_ID": "uses the same login as the price feed",
        }

        def draw_keys(*_):
            for c in keys_frame.winfo_children():
                c.destroy()
            entries.clear()
            cls = ADAPTERS[brk_var.get()]
            for i, k in enumerate(cls.env_keys):
                tk.Label(keys_frame, text=k, anchor="w", width=20, **L).grid(row=2 * i, column=0, sticky="w", pady=(6, 0))
                secret = k in cls.secret_keys
                e = tk.Entry(keys_frame, width=38, show="•" if secret else "", **E)
                e.grid(row=2 * i, column=1, sticky="we", pady=(6, 0))
                cur = os.getenv(k, "")
                if cur and not secret:
                    e.insert(0, cur)
                entries[k] = (e, secret, bool(cur))
                hint = ("saved; type to replace" if (secret and cur) else "") or hints.get(k, "")
                if hint:
                    tk.Label(keys_frame, text=hint, anchor="w", bg="#0d1117", fg="#6e7681",
                             font=(GUI_FONT, 8)).grid(row=2 * i + 1, column=1, sticky="w")

        for code in ADAPTERS:      # Dhan only
            tk.Radiobutton(row, text=BROKER_LABELS[code], value=code, variable=brk_var,
                           command=draw_keys, **C).pack(side="left", padx=6)
        draw_keys()
        msg_var = tk.StringVar(value=eng.status_msg)
        tk.Label(tb, textvariable=msg_var, justify="left", anchor="w", wraplength=520,
                 bg="#0d1117", fg="#ffd700", font=(GUI_FONT, 9)).pack(fill="x", padx=10, pady=8)

        def save_keys():
            upd = {}
            for k, (e, secret, had) in entries.items():
                v = e.get().strip()
                if v or not secret:
                    upd[k] = v
            _write_env(upd)
            return upd

        def run_bg(fn, done):
            def job():
                res = fn()
                self.root.after(0, lambda: done(*res))
            threading.Thread(target=job, daemon=True).start()

        def test():
            save_keys(); msg_var.set("Testing connection…")
            sample = self._sample_order_instrument()
            run_bg(lambda: eng.test_connection(brk_var.get(), sample),
                   lambda ok, m: msg_var.set(("✅ " if ok else "❌ ") + m))

        def use():
            if eng.auto_trade:
                messagebox.showinfo("Auto-trading is ON", "Turn auto-trading off before changing broker.", parent=w)
                return
            save_keys(); msg_var.set("Connecting…")
            def on_connected(ok, m):
                msg_var.set(("✅ " if ok else "❌ ") + m)
                if eng.broker_name and brk_var.get() != eng.broker_name:
                    brk_var.set(eng.broker_name)
                    draw_keys()
            run_bg(lambda: eng.connect(brk_var.get()), on_connected)

        btns = tk.Frame(tb, bg="#0d1117"); btns.pack(fill="x", padx=10, pady=4)
        DarkButton(btns, text="Test connection", command=test, bg="#1f6feb", padx=12, pady=4).pack(side="left")
        DarkButton(btns, text="Use this broker", command=use, bg="#196c2e", padx=12, pady=4).pack(side="left", padx=8)
        tk.Label(tb, text="Keys are saved only in the .env file next to the app.", anchor="w",
                 bg="#0d1117", fg="#6e7681", font=(GUI_FONT, 8)).pack(fill="x", padx=10, pady=(10, 0))

        # ── Orders tab ──
        to = tk.Frame(nb, bg="#0d1117"); nb.add(to, text=" Orders ")
        s = eng.settings
        v = {
            "lots": tk.IntVar(value=s["lots"]), "lots_15m": tk.IntVar(value=s["lots_15m"]),
            "lots_1h": tk.IntVar(value=s["lots_1h"]), "entry_type": tk.StringVar(value=s["entry_type"]),
            "limit_buffer_pct": tk.DoubleVar(value=s["limit_buffer_pct"]),
            "chase_after_s": tk.IntVar(value=s["chase_after_s"]), "product": tk.StringVar(value=s["product"]),
            "sl_at_broker": tk.BooleanVar(value=s["sl_at_broker"]),
            "sl_limit_gap_pct": tk.DoubleVar(value=s["sl_limit_gap_pct"]),
            "take_sell_setups": tk.BooleanVar(value=s["take_sell_setups"]),
            "trade_15m": tk.BooleanVar(value=s["trade_15m"]), "trade_1h": tk.BooleanVar(value=s["trade_1h"]),
            "max_trades": tk.IntVar(value=s["max_trades"]), "max_loss_rs": tk.IntVar(value=s["max_loss_rs"]),
        }
        g = tk.Frame(to, bg="#0d1117"); g.pack(fill="x", padx=12, pady=10)
        rows = [
            ("Lots per trade", "spin", "lots", (1, s["max_lots"])),
            ("Lots for 15M (0 = same)", "spin", "lots_15m", (0, s["max_lots"])),
            ("Lots for 1H (0 = same)", "spin", "lots_1h", (0, s["max_lots"])),
            ("Entry order", "radio", "entry_type", (("LIMIT", "Limit, then market"), ("MARKET", "Market"))),
            ("Limit buffer %", "entry", "limit_buffer_pct", None),
            ("Price step every (s)", "spin", "chase_after_s", (1, 60)),
            ("Product", "radio", "product", (("INTRADAY", "Intraday"), ("CARRY", "Carry"))),
            ("Stop-loss order at broker", "check", "sl_at_broker", None),
            ("SL limit gap %", "entry", "sl_limit_gap_pct", None),
            ("Trade timeframes", "tf", None, None),
            ("Take SELL setups (short)", "check", "take_sell_setups", None),
            ("Max trades per day (0 = no limit)", "spin", "max_trades", (0, 50)),
            ("Max loss per day (₹, 0 = no limit)", "entry", "max_loss_rs", None),
        ]
        for i, (text, kind, key, opt) in enumerate(rows):
            tk.Label(g, text=text, anchor="w", width=26, **L).grid(row=i, column=0, sticky="w", pady=3)
            cell = tk.Frame(g, bg="#0d1117"); cell.grid(row=i, column=1, sticky="w")
            if kind == "spin":
                tk.Spinbox(cell, from_=opt[0], to=opt[1], textvariable=v[key], width=6,
                           buttonbackground="#30363d", **E).pack(side="left")
            elif kind == "entry":
                tk.Entry(cell, textvariable=v[key], width=8, **E).pack(side="left")
            elif kind == "radio":
                for val, t in opt:
                    tk.Radiobutton(cell, text=t, value=val, variable=v[key], **C).pack(side="left", padx=(0, 8))
            elif kind == "check":
                tk.Checkbutton(cell, variable=v[key], **C).pack(side="left")
            elif kind == "tf":
                tk.Checkbutton(cell, text="15M", variable=v["trade_15m"], **C).pack(side="left")
                tk.Checkbutton(cell, text="1H", variable=v["trade_1h"], **C).pack(side="left", padx=8)
        save_msg = tk.StringVar(value="")

        def save_orders():
            try:
                eng.save_settings({k: var.get() for k, var in v.items()})
                save_msg.set("✅ Saved. Applies to the next entry.")
            except Exception as e:
                save_msg.set(f"❌ {e}")
        sb = tk.Frame(to, bg="#0d1117"); sb.pack(fill="x", padx=12)
        DarkButton(sb, text="Save", command=save_orders, bg="#196c2e", padx=16, pady=4).pack(side="left")
        tk.Label(sb, textvariable=save_msg, bg="#0d1117", fg="#3fb950", font=(GUI_FONT, 9)).pack(side="left", padx=10)

        # ── Strikes tab: which of the strategy's strikes get real orders (15M and 1H kept apart) ──
        tk_ = tk.Frame(nb, bg="#0d1117"); nb.add(tk_, text=" Strikes ")
        lv_on = tf_levels(x for x in str(s.get("levels", "")).split(","))
        ty_on = {x.strip().upper() for x in str(s.get("opt_types", "")).split(",") if x.strip()}
        lv_vars = {(tf, lv): tk.BooleanVar(value=f"{tf}:{lv}" in lv_on) for tf in TIMEFRAMES for lv in ALL_LEVELS}
        ty_vars = {t: tk.BooleanVar(value=t in ty_on) for t in ("CE", "PE")}
        stf_var = tk.StringVar(value=str(s.get("strike_tf", "ANY")).upper())
        sym_var = tk.StringVar(value=s.get("symbols", ""))
        stk_var = tk.StringVar(value=s.get("strikes", ""))
        gs = tk.Frame(tk_, bg="#0d1117"); gs.pack(fill="x", padx=12, pady=8)

        def srow(i, text):
            tk.Label(gs, text=text, anchor="w", width=22, **L).grid(row=i, column=0, sticky="nw", pady=3)
            c = tk.Frame(gs, bg="#0d1117"); c.grid(row=i, column=1, sticky="w", pady=3)
            return c
        for i, tf in enumerate(TIMEFRAMES):
            c = srow(i, f"{tf} pivot levels")
            for lv in ALL_LEVELS:
                tk.Checkbutton(c, text=LEVEL_LABELS[lv], variable=lv_vars[(tf, lv)], command=lambda: preview(), **C).pack(side="left", padx=(0, 6))
        c = srow(2, "Option type")
        for t in ("CE", "PE"):
            tk.Checkbutton(c, text=t, variable=ty_vars[t], command=lambda: preview(), **C).pack(side="left", padx=(0, 6))
        c = srow(3, "Timeframe match")
        for val, t in (("ANY", "Any 15M or 1H strike"), ("BOTH", "Only strikes on both 15M and 1H")):
            tk.Radiobutton(c, text=t, value=val, variable=stf_var, command=lambda: preview(), **C).pack(side="left", padx=(0, 8))
        c = srow(4, "Symbols")
        tk.Entry(c, textvariable=sym_var, width=30, **E).pack(side="left")
        tk.Label(c, text="e.g. NIFTY,SENSEX  (blank = all)", bg="#0d1117", fg="#6e7681", font=(GUI_FONT, 8)).pack(side="left", padx=6)
        c = srow(5, "Only these strikes")
        tk.Entry(c, textvariable=stk_var, width=30, **E).pack(side="left")
        tk.Label(c, text="e.g. 22600,22650  (blank = all)", bg="#0d1117", fg="#6e7681", font=(GUI_FONT, 8)).pack(side="left", padx=6)
        tk.Label(tk_, text="Today's strategy strikes by timeframe (✅ gets real orders, ✖ forward test only):", anchor="w",
                 bg="#0d1117", fg="#8b949e", font=(GUI_FONT, 9)).pack(fill="x", padx=12, pady=(4, 2))
        prev = tk.Text(tk_, height=12, bg="#161b22", fg="#c9d1d9", relief="flat", font=("Menlo", 9))
        prev.pack(fill="both", expand=True, padx=12, pady=(0, 6))

        def strike_sel():
            return {"levels": ",".join(f"{tf}:{lv}" for tf in TIMEFRAMES for lv in ALL_LEVELS if lv_vars[(tf, lv)].get()),
                    "opt_types": ",".join(t for t in ("CE", "PE") if ty_vars[t].get()),
                    "strike_tf": stf_var.get(), "symbols": sym_var.get().strip(), "strikes": stk_var.get().strip()}

        def preview(*_):
            sel = strike_sel()
            df = getattr(self, "daily_focus", None) or {}
            focus = {"15M": self.focus_15m or df.get("15M", {}) or {}, "1H": self.focus_1h or df.get("1H", {}) or {}}
            sym = (self.symbol_var.get() if hasattr(self, "symbol_var") else "") or ""
            both = set(focus["15M"].get("all_4", [])) & set(focus["1H"].get("all_4", []))
            lines = []
            for tf in TIMEFRAMES:
                f = focus[tf]
                lines.append(f"── {tf} strikes ──")
                for stk in sorted(set(f.get("all_4", []))):
                    lvs = strike_levels(stk, f)
                    types = tuple(t for t, k in (f.get("buy_pairs") or []) if int(k) == stk) or ("CE", "PE")
                    trade_tf = "15M / 1H" if stk in both else ("15M Intraday" if tf == "15M" else "1H Structure")
                    for t in types:
                        why = strike_selection_reason(sel, {"Timeframe": trade_tf, "Type": t, "Symbol": sym, "Strike": stk},
                                                      {"levels": [f"{tf}:{x}" for x in lvs], "opt_type": t, "symbol": sym, "strike": stk})
                        lv_txt = "/".join(LEVEL_LABELS[x] for x in ALL_LEVELS if x in lvs) or "-"
                        lines.append(f"{'✅' if not why else '✖'} {sym} {stk:>7} {t}  {lv_txt:<14} {why}")
                if len(lines) and lines[-1].startswith("──"):
                    lines.append("   (none yet)")
            prev.config(state="normal"); prev.delete("1.0", "end")
            has = any(not x.startswith(("──", "   (")) for x in lines)
            prev.insert("end", "\n".join(lines) if has else "Start the feed to see today's strikes.")
            prev.config(state="disabled")
        for var in (sym_var, stk_var):
            var.trace_add("write", preview)
        preview()
        strike_msg = tk.StringVar(value="")

        def save_strikes():
            try:
                eng.save_settings(strike_sel())
                strike_msg.set("✅ Saved. Applies to the next entry.")
            except Exception as e:
                strike_msg.set(f"❌ {e}")
        sb2 = tk.Frame(tk_, bg="#0d1117"); sb2.pack(fill="x", padx=12, pady=(0, 8))
        DarkButton(sb2, text="Save", command=save_strikes, bg="#196c2e", padx=16, pady=4).pack(side="left")
        tk.Label(sb2, text="A strike on both timeframes gets its order if either timeframe's levels allow it.",
                 bg="#0d1117", fg="#6e7681", font=(GUI_FONT, 8)).pack(side="left", padx=10)
        tk.Label(sb2, textvariable=strike_msg, bg="#0d1117", fg="#3fb950", font=(GUI_FONT, 9)).pack(side="left", padx=4)

        # ── Today's orders tab ──
        tt = tk.Frame(nb, bg="#0d1117"); nb.add(tt, text=" Today's orders ")
        cols = ("time", "contract", "action", "qty", "price", "status", "remark")
        tv = ttk.Treeview(tt, columns=cols, show="headings", height=16)
        for c, wdt in zip(cols, (72, 200, 56, 50, 70, 104, 200)):
            tv.heading(c, text=c.title()); tv.column(c, width=wdt, anchor="w")
        tv.pack(fill="both", expand=True, padx=6, pady=6)

        def fill():
            if not w.winfo_exists():
                return
            tv.delete(*tv.get_children())
            for o in reversed(eng.recent[-20:]):
                tv.insert("", "end", values=tuple(o.get(c, "") for c in cols))
            w.after(2000, fill)
        fill()

    def _sample_order_instrument(self):
        """One contract the app is watching, used by Test connection to check the instrument lookup."""
        try:
            for tok, m in list(getattr(feed, "token_to_meta", {}).items())[:200]:
                if m.get("strike") and m.get("opt_type") in ("CE", "PE"):
                    inst = LiveOrderManager.instrument_for({"Token": tok, "Symbol": m.get("symbol", ""),
                                                            "Strike": m["strike"], "Type": m["opt_type"]})
                    if inst.get("tsym"):
                        return inst
        except Exception:
            pass
        return None

    def start_feed(self):
        if expiry_is_past(self.expiry_var.get()):
            # the chosen expiry has passed (e.g. the app kept running from expiry day): move to the
            # nearest expiry still open, by itself (AJ, 29 Dec: "if expiry goes, next expiry data")
            print(f"[EXPIRY] {self.expiry_var.get()} has expired: moving to the next expiry")
            self._load_expiries()
        exch   = self.exchange_var.get()
        symbol = self.symbol_var.get()
        expiry = self.expiry_var.get()
        n      = self.strikes_var.get()

        if not expiry:
            messagebox.showerror("Error", "Please select an expiry"); return
        try:   # remembered so an auto-restart resumes the same symbol
            with open(os.path.join(DATA_DIR, "last_session.json"), "w") as _lf:
                json.dump({"exchange": exch, "symbol": symbol}, _lf)
        except Exception:
            pass

        # Build list of expiries to subscribe
        expiries_to_load = [expiry]
        next_exp = (self.next_exp_var.get() or "").strip()
        if next_exp and next_exp != expiry and (self.use_next_exp.get() or self.expiry_filter_var.get() == "NEXT"):
            expiries_to_load.append(next_exp)
        self._apply_expiry_gate()

        self._set_status("Connecting to live prices...")
        for b in getattr(self, "_start_buttons", [self.start_btn]):
            b.config(state="disabled", bg="#21262d", fg="#8b949e")
        feed.running = True
        feed.status_cb = lambda m, col=None: self.root.after(0, lambda: self._set_status(m, col or "#3fb950"))
        self.root.after(300, self._refresh_display)

        def _run():
            try:
                print(f"[START] Preparing tokens for {exch}/{symbol}/{expiries_to_load}...")
                self.root.after(0, lambda: self._set_status("Loading strikes and their levels..."))
                _t_prep = time.time()
                filter_df, atm, step = feed.prepare(exch, symbol, expiries_to_load, n)
                print(f"[START] Strikes and levels ready in {time.time() - _t_prep:.0f}s")
                self.root.after(0, lambda: self._set_status("Connecting to live prices..."))
                strikes = sorted(set(filter_df["strike"].astype(float).div(100).astype(int)))
                print(f"[START] Got {len(strikes)} strikes, ATM~{atm}")

                _el = get_entry_levels()
                print(f"[START] Entry levels: CE BUY {_el['CE']} | PE BUY {_el['PE']} | SELL {_el['SELL']} "
                      f"(change them on the glass dashboard)")
                # Live prices first (AJ, 28 Dec): the Google Sheet connects in the background,
                # so a slow or unreachable Google never holds up the prices or the entries.
                print("[START] Starting the live prices; the Google Sheet connects in the background...")
                def _sheet_bg(sym=symbol, stks=strikes):
                    t0 = time.time()
                    while feed.running:
                        try:
                            feed.setup_sheet(sym, stks)
                            print(f"[SHEET] Google Sheet ready ({time.time() - t0:.0f}s)")
                            return
                        except Exception as _sheet_err:
                            print(f"[SHEET] Google Sheet unavailable ({str(_sheet_err)[:120]}); "
                                  "the live feed runs without it, retrying in 60s")
                        for _ in range(60):
                            if not feed.running:
                                return
                            time.sleep(1)
                threading.Thread(target=_sheet_bg, name="sheet-setup", daemon=True).start()

                feed.start_ws()
                print("[START] WebSocket connecting...")
                time.sleep(1)

                exp_label = " + ".join(expiries_to_load)
                print(f"[START] LIVE — {symbol} | {exp_label} | {len(strikes)} strikes")
                self.root.after(0, lambda: self._set_status(
                    f"● LIVE | {symbol} | {exp_label} | ATM~{atm} | +/-{n} strikes"))
                def _enable_stop():
                    for b in getattr(self, "_stop_buttons", [self.stop_btn]):
                        b.config(state="normal", bg="#da3633", fg="#ffffff", activebackground="#f85149")
                self.root.after(0, _enable_stop)
                self.root.after(200, self._refresh_display)
                feed.update_sheet_loop(
                    symbol, strikes,
                    status_cb=lambda m: (
                        self.root.after(0, lambda: self._set_status(m)),
                        self.root.after(0, self._refresh_display)
                    )
                )
            except Exception as e:
                feed.running = False
                import traceback
                print(f"[START ERROR] {e}")
                traceback.print_exc()
                _err = str(e)   # `e` is unbound once the except block ends; capture it for the callbacks
                self.root.after(0, lambda: messagebox.showerror("Error", _err))
                def _enable_start_err():
                    for b in getattr(self, "_start_buttons", [self.start_btn]):
                        b.config(state="normal", bg="#238636", fg="#ffffff", activebackground="#2ea043")
                self.root.after(0, _enable_start_err)
                self.root.after(0, lambda: self._set_status(f"Error: {_err}", "#f85149"))

        threading.Thread(target=_run, daemon=True).start()

    def stop_feed(self):
        feed.running=False
        feed.stop_ws()
        for b in getattr(self, "_start_buttons", [self.start_btn]):
            b.config(state="normal", bg="#238636", fg="#ffffff", activebackground="#2ea043")
        for b in getattr(self, "_stop_buttons", [self.stop_btn]):
            b.config(state="disabled", bg="#21262d", fg="#8b949e")
        self._set_status("Stopped — data remains in Google Sheet","#8b949e")

# ═══════════════════════════════════════════════════════════
# MAIN
# ═══════════════════════════════════════════════════════════
if __name__=="__main__":
    print("Logging in to Angel One...")
    Session.login()
    print("Loading instrument list (cached once per day)...")
    Session.load_scrip()

    df=Session.scrip_df
    print(f"   Unique exch_seg values: {df['exch_seg'].unique().tolist()}")

    print("Ready — Fibonacci Pivot Option Chain & Reversal Scanner enabled\n")
    root=tk.Tk()
    app=ControlPanel(root)
    if os.getenv("LOC_AUTOSTART") == "1":
        # Relaunched by the launcher after a crash/freeze: start the feed again by itself
        _t0 = time.time()
        try:
            with open(os.path.join(DATA_DIR, "last_session.json")) as _lf:
                _last = json.load(_lf)
            app.exchange_var.set(_last.get("exchange", "NFO"))
            app.symbol_var.set(_last.get("symbol", "NIFTY"))
            app.expiry_var.set("")
            app._load_expiries()
        except Exception:
            pass
        def _auto_start():
            if app.expiry_var.get() or time.time() - _t0 > 90:
                print("[AUTO] Restarting live feed after relaunch...")
                app.start_feed()
            else:
                root.after(2000, _auto_start)
        root.after(5000, _auto_start)
    root.mainloop()

