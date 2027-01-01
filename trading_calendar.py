"""
trading_calendar.py — market sessions, closes and the next trading day, per symbol.

One place for "when does this market close" and "which day is the next session", so the
next-day levels and next-day orders work the same way for every exchange (NSE / BSE index
options and MCX Crude Oil options).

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
    # MCX (Crude Oil options): 09:00-23:30 IST while the US is on summer time, 23:55 in the US
    # winter (MCX_WINTER_CLOSE, see session_times)
    "MCX": (dt_time(9, 0), dt_time(23, 30)),
}
MCX_WINTER_CLOSE = dt_time(23, 55)
DEFAULT_EXCHANGE = "NSE"
# The exchange of this app instance: used when no symbol is given (set by the app when the feed
# starts; a Crude Oil instance sets "MCX")
ACTIVE_EXCHANGE = None
# symbols that do not trade on the default exchange
SYMBOL_EXCHANGE = {"SENSEX": "BSE", "BANKEX": "BSE",
                   "CRUDEOIL": "MCX", "CRUDEOILM": "MCX", "NATURALGAS": "MCX", "NATGASMINI": "MCX",
                   "GOLD": "MCX", "GOLDM": "MCX", "SILVER": "MCX", "SILVERM": "MCX"}
# app exchange codes (segments) -> calendar exchange
SEGMENT_EXCHANGE = {"NFO": "NSE", "NSE": "NSE", "BFO": "BSE", "BSE": "BSE", "MCX": "MCX"}
# Levels switch to the next session this long after the close (the closing tick has to land first)
ROLL_AFTER_CLOSE = timedelta(minutes=5)
# The next session's levels and orders are built this long after the close
BUILD_AFTER_CLOSE = timedelta(minutes=15)
# MCX closes 5 minutes before midnight: its roll / build come sooner so they stay on the same day
AFTER_CLOSE_BY_EXCHANGE = {"MCX": (timedelta(minutes=2), timedelta(minutes=3))}

# Exchange holidays that fall on a weekday (the weekend is skipped anyway)
HOLIDAYS = {
    "NSE": {"2026-12-25"},
    "BSE": {"2026-12-25"},
    # MCX 2027, both sessions closed (MCX circular, as listed by Angel One for 2027). Diwali
    # 29 Oct: Muhurat trading timings come later; put them in market_holidays.json "sessions".
    "MCX": {"2026-12-25", "2027-01-26", "2027-03-26", "2027-10-29"},
}

# Days with only one of MCX's two sessions (morning 09:00-17:00, evening 17:00-close):
# date -> (open, close); None keeps the normal time. Evening closed: the day ends at 17:00, so
# the square-off (30 min before) is 16:30 and 5-lot trades close at 16:55. Morning closed: the
# day starts at 17:00. market_holidays.json can add more: {"sessions": {"MCX": {"2027-10-29":
# ["18:00", "19:15"]}}}.
MCX_MORNING_CLOSE = dt_time(17, 0)
SPECIAL_SESSIONS = {
    "MCX": {
        "2027-01-01": (None, MCX_MORNING_CLOSE),            # New Year: evening session closed
        "2027-03-10": (MCX_MORNING_CLOSE, None),            # Id-Ul-Fitr: morning closed
        "2027-03-22": (MCX_MORNING_CLOSE, None),            # Holi: morning closed
        "2027-04-14": (MCX_MORNING_CLOSE, None),            # Ambedkar Jayanti: morning closed
        "2027-04-15": (MCX_MORNING_CLOSE, None),            # Ram Navami: morning closed
        "2027-04-19": (MCX_MORNING_CLOSE, None),            # Mahavir Jayanti: morning closed
        "2027-05-17": (MCX_MORNING_CLOSE, None),            # Bakri Id: morning closed
        "2027-06-16": (MCX_MORNING_CLOSE, None),            # Muharram: morning closed
    },
}

_file_cache = {"mtime": None, "data": {}}


def set_active_exchange(exchange):
    """The exchange of this app instance (app segment such as NFO / MCX, or NSE / BSE / MCX)."""
    global ACTIVE_EXCHANGE
    ACTIVE_EXCHANGE = SEGMENT_EXCHANGE.get(str(exchange or "").upper()) if exchange else None


def exchange_of(symbol) -> str:
    """Calendar exchange of a symbol. A segment code (NFO / BFO / MCX) is accepted too; no symbol
    means the exchange of this app instance (NSE unless it was set)."""
    sym = str(symbol or "").upper()
    if not sym:
        return ACTIVE_EXCHANGE or DEFAULT_EXCHANGE
    if sym in SEGMENT_EXCHANGE:
        return SEGMENT_EXCHANGE[sym]
    return SYMBOL_EXCHANGE.get(sym, DEFAULT_EXCHANGE)


def us_summer_time(d: date) -> bool:
    """True when the US is on daylight time on d (2nd Sunday of March to 1st Sunday of November)."""
    def nth_sunday(y, m, n):
        x = date(y, m, 1)
        x += timedelta(days=(6 - x.weekday()) % 7)
        return x + timedelta(days=7 * (n - 1))
    return nth_sunday(d.year, 3, 2) <= d < nth_sunday(d.year, 11, 1)


def session_times(symbol=None, day: date = None):
    """(open, close) of the symbol's session on day (default today; only MCX's close depends on it)."""
    ex = exchange_of(symbol)
    day = day or date.today()
    o, c = SESSIONS.get(ex, SESSIONS[DEFAULT_EXCHANGE])
    if ex == "MCX" and not us_summer_time(day):
        c = MCX_WINTER_CLOSE
    so, sc = special_session(ex, day)
    return so or o, sc or c


def _hm(v):
    if isinstance(v, dt_time) or v is None:
        return v
    try:
        h, m = str(v).strip().split(":")[:2]
        return dt_time(int(h), int(m))
    except Exception:
        return None


def special_session(exchange, day: date):
    """(open, close) that differ from the normal session on day (None = the normal time):
    SPECIAL_SESSIONS plus market_holidays.json "sessions"."""
    key = day.isoformat()
    sp = SPECIAL_SESSIONS.get(exchange, {}).get(key)
    f = _file_sessions().get(exchange, {}).get(key)
    if f:
        sp = f
    if not sp:
        return None, None
    return _hm(sp[0]), _hm(sp[1])


def market_close_time(symbol=None, day: date = None) -> dt_time:
    return session_times(symbol, day)[1]


def market_open_time(symbol=None, day: date = None) -> dt_time:
    return session_times(symbol, day)[0]


def _after_close(symbol, which: int, day: date = None) -> dt_time:
    """close + the roll (which=0) / build (which=1) delay, kept on the same day (max 23:59)."""
    deltas = AFTER_CLOSE_BY_EXCHANGE.get(exchange_of(symbol), (ROLL_AFTER_CLOSE, BUILD_AFTER_CLOSE))
    c = datetime.combine(date(2000, 1, 1), market_close_time(symbol, day))
    t = c + deltas[which]
    if t.date() != c.date():
        return dt_time(23, 59)
    return t.time()


def levels_roll_time(symbol=None, day: date = None) -> dt_time:
    """From this time on a trading day the app shows the next session's levels."""
    return _after_close(symbol, 0, day)


def next_day_build_time(symbol=None, day: date = None) -> dt_time:
    """When the next session's levels and orders are built on a trading day (15:45 for NSE,
    3 minutes after the close for MCX)."""
    return _after_close(symbol, 1, day)


def is_next_day_build_time(now: datetime, symbol=None) -> bool:
    """True from next_day_build_time on a trading day, and all day at the weekend / on a holiday
    (so an app started then still gets the next session's levels and orders)."""
    return (not is_trading_day(now.date(), symbol)) or now.time() >= next_day_build_time(symbol, now.date())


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
            ses = (raw or {}).get("sessions") or {}
            _file_cache["sessions"] = {str(ex).upper(): {str(d)[:10]: tuple((list(v) + [None, None])[:2])
                                                         for d, v in (days or {}).items() if isinstance(v, (list, tuple))}
                                       for ex, days in ses.items() if isinstance(days, dict)}
        except Exception as e:
            print(f"[CALENDAR] could not read {HOLIDAYS_FILE}: {e}")
            _file_cache["data"] = {}
            _file_cache["sessions"] = {}
        _file_cache["mtime"] = mt
    return _file_cache["data"]


def _file_sessions() -> dict:
    _file_holidays()
    return _file_cache.get("sessions") or {}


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
    return (not is_trading_day(now.date(), symbol)) or now.time() >= market_close_time(symbol, now.date())


def session_date(now: datetime, symbol=None) -> date:
    """The session the strike levels are for: today until the roll time on a trading day,
    otherwise the next trading day."""
    d = now.date()
    if is_trading_day(d, symbol) and now.time() < levels_roll_time(symbol, now.date()):
        return d
    return next_trading_day(d, symbol)


def next_session_date(now: datetime, symbol=None) -> date:
    """The session the next-day plan is for: tomorrow's (next trading day's) session once
    today's has closed, today's session before its close."""
    d = now.date()
    if is_trading_day(d, symbol) and now.time() < market_close_time(symbol, now.date()):
        return d
    return next_trading_day(d, symbol)
