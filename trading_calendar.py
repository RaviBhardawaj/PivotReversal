"""
trading_calendar.py — market sessions, closes and the next trading day, per symbol.

One place for "when does this market close" and "which day is the next session", so the
next-day levels and next-day orders work the same way for every exchange (NSE / BSE index
options now; other exchanges such as MCX add their session here).

Holidays: the weekend is never a session. Exchange holidays come from HOLIDAYS below plus an
optional market_holidays.json next to the app:
    {"NSE": ["2027-01-26", ...], "BSE": [...], "MCX": [...]}
A holiday that is not listed is still handled: the level builders skip back over a weekday
with no trades, so only the session *label* of the plan can be a day early.

Every function takes the date / time it works on; nothing here reads the clock, so the app
(and its tests) decide what "now" is.
"""
import json
import os
from datetime import date, datetime, timedelta
from datetime import time as dt_time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
HOLIDAYS_FILE = os.path.join(BASE_DIR, "market_holidays.json")

# exchange -> (open, close)
SESSIONS = {
    "NSE": (dt_time(9, 15), dt_time(15, 30)),
    "BSE": (dt_time(9, 15), dt_time(15, 30)),
}
DEFAULT_EXCHANGE = "NSE"
# symbols that do not trade on the default exchange
SYMBOL_EXCHANGE = {"SENSEX": "BSE", "BANKEX": "BSE"}
# Levels switch to the next session this long after the close (the closing tick has to land first)
ROLL_AFTER_CLOSE = timedelta(minutes=5)
# The next session's levels and orders are built this long after the close
BUILD_AFTER_CLOSE = timedelta(minutes=15)

# Exchange holidays that fall on a weekday (the weekend is skipped anyway)
HOLIDAYS = {
    "NSE": {"2026-12-25"},
    "BSE": {"2026-12-25"},
}

_file_cache = {"mtime": None, "data": {}}


def exchange_of(symbol) -> str:
    return SYMBOL_EXCHANGE.get(str(symbol or "").upper(), DEFAULT_EXCHANGE)


def session_times(symbol=None):
    """(open, close) of the symbol's session."""
    return SESSIONS.get(exchange_of(symbol), SESSIONS[DEFAULT_EXCHANGE])


def market_close_time(symbol=None) -> dt_time:
    return session_times(symbol)[1]


def market_open_time(symbol=None) -> dt_time:
    return session_times(symbol)[0]


def levels_roll_time(symbol=None) -> dt_time:
    """From this time on a trading day the app shows the next session's levels."""
    c = market_close_time(symbol)
    return (datetime.combine(date(2000, 1, 1), c) + ROLL_AFTER_CLOSE).time()


def next_day_build_time(symbol=None) -> dt_time:
    """When the next session's levels and orders are built on a trading day (15:45 for NSE)."""
    c = market_close_time(symbol)
    return (datetime.combine(date(2000, 1, 1), c) + BUILD_AFTER_CLOSE).time()


def is_next_day_build_time(now: datetime, symbol=None) -> bool:
    """True from next_day_build_time on a trading day, and all day at the weekend / on a holiday
    (so an app started then still gets the next session's levels and orders)."""
    return (not is_trading_day(now.date(), symbol)) or now.time() >= next_day_build_time(symbol)


def _file_holidays() -> dict:
    try:
        mt = os.path.getmtime(HOLIDAYS_FILE)
    except OSError:
        return {}
    if mt != _file_cache["mtime"]:
        try:
            with open(HOLIDAYS_FILE) as fh:
                raw = json.load(fh)
            _file_cache["data"] = {str(k).upper(): {str(x)[:10] for x in v}
                                   for k, v in (raw or {}).items() if isinstance(v, list)}
        except Exception as e:
            print(f"[CALENDAR] could not read {HOLIDAYS_FILE}: {e}")
            _file_cache["data"] = {}
        _file_cache["mtime"] = mt
    return _file_cache["data"]


def holidays(symbol=None) -> set:
    ex = exchange_of(symbol)
    return set(HOLIDAYS.get(ex, set())) | _file_holidays().get(ex, set())


def is_trading_day(d: date, symbol=None) -> bool:
    return d.weekday() < 5 and d.isoformat() not in holidays(symbol)


def next_trading_day(d: date, symbol=None) -> date:
    """The first trading day after d."""
    d += timedelta(days=1)
    for _ in range(30):
        if is_trading_day(d, symbol):
            return d
        d += timedelta(days=1)
    return d


def prev_trading_day(d: date, symbol=None) -> date:
    """The last trading day before d."""
    d -= timedelta(days=1)
    for _ in range(30):
        if is_trading_day(d, symbol):
            return d
        d -= timedelta(days=1)
    return d


def last_trading_day(d: date, symbol=None) -> date:
    """d itself when it is a trading day, else the trading day before it."""
    return d if is_trading_day(d, symbol) else prev_trading_day(d, symbol)


def is_after_close(now: datetime, symbol=None) -> bool:
    """True once the day's session is complete: after the close on a trading day, and all day
    at the weekend or on a holiday."""
    return (not is_trading_day(now.date(), symbol)) or now.time() >= market_close_time(symbol)


def session_date(now: datetime, symbol=None) -> date:
    """The session the strike levels are for: today until the roll time on a trading day,
    otherwise the next trading day."""
    d = now.date()
    if is_trading_day(d, symbol) and now.time() < levels_roll_time(symbol):
        return d
    return next_trading_day(d, symbol)


def next_session_date(now: datetime, symbol=None) -> date:
    """The session the next-day plan is for: tomorrow's (next trading day's) session once
    today's has closed, today's session before its close."""
    d = now.date()
    if is_trading_day(d, symbol) and now.time() < market_close_time(symbol):
        return d
    return next_trading_day(d, symbol)
