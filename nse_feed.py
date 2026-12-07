"""
NSE option chain as the live price source (no broker login, no data plan).

nseindia.com answers its JSON APIs only to a browser-like client that has first opened the
home page (Akamai sets the cookies there). This module:
  * keeps one warmed-up session (curl_cffi with a Chrome fingerprint when installed, else
    requests with browser headers), and warms it again on 401/403/non-JSON answers;
  * reads the option chain from whichever NSE endpoint answers (NSE has changed them several
    times): option-chain-v3, GetQuoteApi getSymbolDerivativesData, then the old
    option-chain-indices / option-chain-equities;
  * turns every leg into an Angel-shaped tick (prices in paise) so the app's existing tick
    handler, strategy and order code take NSE prices without any change;
  * reads the index spot from /api/allIndices, and daily candles of one contract from
    /api/historicalOR/fo/derivatives (used as a backup source for strike levels).

Install for the best results:  pip3 install curl_cffi   (plain requests is often refused by NSE)
"""
import json
import threading
import time
from datetime import date, datetime, timedelta

try:                                     # Chrome TLS fingerprint: what NSE's bot filter expects
    from curl_cffi import requests as _creq
    HAVE_CURL_CFFI = True
except Exception:                        # pragma: no cover - depends on the Mac's packages
    _creq = None
    HAVE_CURL_CFFI = False
import requests as _requests

BASE = "https://www.nseindia.com"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
PAGE_HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}
API_HEADERS = {
    "User-Agent": UA,
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": BASE + "/option-chain",
    "X-Requested-With": "XMLHttpRequest",
}

INDEX_SYMBOLS = {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50"}
# Name of each index in /api/allIndices
INDEX_NAMES = {"NIFTY": "NIFTY 50", "BANKNIFTY": "NIFTY BANK", "FINNIFTY": "NIFTY FINANCIAL SERVICES",
               "MIDCPNIFTY": "NIFTY MIDCAP SELECT", "NIFTYNXT50": "NIFTY NEXT 50"}

REWARM_SECS = 240          # cookies are refreshed every 4 minutes even when calls still work


class NSEError(RuntimeError):
    pass


# ── small parsers ───────────────────────────────────────────────────────────
def _num(v, default=0.0) -> float:
    try:
        if v is None or v == "" or v == "-":
            return default
        return float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return default


def parse_expiry(s) -> date:
    """'09-Dec-2026', '09-12-2026', '09DEC2026', '2026-12-09' or a date -> date (None if unknown)."""
    if isinstance(s, datetime):
        return s.date()
    if isinstance(s, date):
        return s
    s = str(s or "").strip()
    for fmt in ("%d-%b-%Y", "%d-%m-%Y", "%d%b%Y", "%Y-%m-%d", "%d %b %Y", "%d-%B-%Y", "%d-%b-%y"):
        try:
            return datetime.strptime(s.title() if "b" in fmt.lower() else s, fmt).date()
        except ValueError:
            continue
    return None


def nse_expiry_str(d: date) -> str:
    """The expiry format NSE's option chain URLs take: 09-Dec-2026."""
    return d.strftime("%d-%b-%Y")


def parse_nse_timestamp(s) -> float:
    """'05-Dec-2026 15:30:00' (chain) or '05-Dec-2026 15:30' -> epoch seconds (0 if unknown)."""
    s = str(s or "").strip()
    for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M", "%d-%m-%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt).timestamp()
        except ValueError:
            continue
    return 0.0


def _opt_type(v) -> str:
    v = str(v or "").strip().upper()
    if v in ("CE", "CALL", "C"):
        return "CE"
    if v in ("PE", "PUT", "P"):
        return "PE"
    return ""


def _strike_key(v) -> int:
    """Strikes are keyed like the app keys them: the integer part (26000.00 -> 26000)."""
    return int(_num(v))


def normalize_leg(d: dict) -> dict:
    """One CE or PE leg from any NSE shape -> plain numbers."""
    ltp = _num(d.get("lastPrice"))
    change = _num(d.get("change"))
    prev = _num(d.get("prevClose")) or _num(d.get("previousClose")) or _num(d.get("closePrice"))
    if prev <= 0 and ltp > 0 and (change or d.get("change") is not None):
        prev = round(ltp - change, 2)
    bid = _num(d.get("buyPrice1")) or _num(d.get("bidprice")) or _num(d.get("bidPrice"))
    ask = _num(d.get("sellPrice1")) or _num(d.get("askPrice")) or _num(d.get("askprice"))
    bid_q = _num(d.get("buyQuantity1")) or _num(d.get("bidQty"))
    ask_q = _num(d.get("sellQuantity1")) or _num(d.get("askQty"))
    vol = _num(d.get("totalTradedVolume")) or _num(d.get("numberOfContractsTraded")) or _num(d.get("volume"))
    return {
        "ltp": ltp, "prev_close": prev, "change": change,
        "oi": _num(d.get("openInterest")), "oi_change": _num(d.get("changeinOpenInterest")),
        "vol": vol, "iv": _num(d.get("impliedVolatility")),
        "bid": bid, "ask": ask, "bid_qty": bid_q, "ask_qty": ask_q,
        "open": _num(d.get("openPrice")), "high": _num(d.get("highPrice")), "low": _num(d.get("lowPrice")),
        "underlying": _num(d.get("underlyingValue")),
    }


def parse_chain(payload: dict, default_expiry: date = None) -> dict:
    """Any NSE option chain payload -> {"legs": {(CE/PE, strike, expiry_date): leg}, "underlying",
    "timestamp" (epoch), "expiries": [date, ...]}.

    Shapes handled:
      * records.data = [{strikePrice, expiryDate(s), CE: {...}, PE: {...}}]   (v3 and the old API)
      * data = [{strikePrice, expiryDate, optionType: Call/Put/CE/PE, lastPrice, ...}]  (GetQuoteApi)
      * data = [{strikePrice, expiryDate, CE: {...}, PE: {...}}]                (filtered blocks)
    """
    if not isinstance(payload, dict):
        raise NSEError("NSE option chain: answer is not JSON")
    rec = payload.get("records") if isinstance(payload.get("records"), dict) else {}
    rows = rec.get("data")
    if not isinstance(rows, list):
        rows = payload.get("data")
    if not isinstance(rows, list):
        filt = payload.get("filtered") if isinstance(payload.get("filtered"), dict) else {}
        rows = filt.get("data")
    if not isinstance(rows, list):
        raise NSEError("NSE option chain: no data in the answer (NSE may have changed the format)")

    legs = {}
    underlying = _num(rec.get("underlyingValue")) or _num(payload.get("underlyingValue"))
    ts = parse_nse_timestamp(rec.get("timestamp") or payload.get("timestamp"))
    for row in rows:
        if not isinstance(row, dict):
            continue
        sides = []
        if "CE" in row or "PE" in row:
            for side in ("CE", "PE"):
                if isinstance(row.get(side), dict):
                    sides.append((side, row[side]))
        else:
            ot = _opt_type(row.get("optionType"))
            if ot:
                sides.append((ot, row))
        for side, leg in sides:
            strike = leg.get("strikePrice", row.get("strikePrice"))
            exp = parse_expiry(leg.get("expiryDate") or row.get("expiryDate") or row.get("expiryDates")) \
                or default_expiry
            if strike is None or exp is None:
                continue
            n = normalize_leg(leg)
            if not underlying and n["underlying"]:
                underlying = n["underlying"]
            legs[(side, _strike_key(strike), exp)] = n
    expiries = sorted({e for e in (parse_expiry(x) for x in (rec.get("expiryDates") or payload.get("expiryDates") or [])) if e}
                      | {k[2] for k in legs})
    return {"legs": legs, "underlying": underlying, "timestamp": ts, "expiries": expiries}


def leg_to_tick(token: str, leg: dict, trade_ts: float = 0.0) -> dict:
    """An NSE leg as the Angel SmartWebSocketV2 tick dict the app already understands (paise).
    The trade time is only set for a contract that traded in that session (volume > 0), so a
    contract with no trades yet is not taken as a fresh trade (see traded_today_tick)."""
    p = lambda x: int(round(_num(x) * 100))
    t = {
        "token": str(token),
        "last_traded_price": p(leg.get("ltp")),
        "closed_price": p(leg.get("prev_close")),
        "open_interest": _num(leg.get("oi")),
        "volume_trade_for_the_day": _num(leg.get("vol")),
        "high_price_of_the_day": p(leg.get("high")),
        "low_price_of_the_day": p(leg.get("low")),
        "open_price_of_the_day": p(leg.get("open")),
        "last_traded_timestamp": int(trade_ts) if (trade_ts and _num(leg.get("vol")) > 0) else 0,
        "source": "NSE",
    }
    if _num(leg.get("bid")) > 0:
        t["best_5_buy_data"] = [{"price": p(leg["bid"]), "quantity": _num(leg.get("bid_qty"))}]
    if _num(leg.get("ask")) > 0:
        t["best_5_sell_data"] = [{"price": p(leg["ask"]), "quantity": _num(leg.get("ask_qty"))}]
    return t


def parse_all_indices(payload: dict) -> dict:
    """/api/allIndices -> {"NIFTY 50": {"ltp", "open", "high", "low", "prev_close"}, ...}"""
    out = {}
    for r in (payload or {}).get("data") or []:
        name = str(r.get("index") or r.get("indexSymbol") or "").strip().upper()
        if not name:
            continue
        out[name] = {"ltp": _num(r.get("last")), "open": _num(r.get("open")), "high": _num(r.get("high")),
                     "low": _num(r.get("low")), "prev_close": _num(r.get("previousClose"))}
    return out


def parse_fo_history(payload: dict) -> list:
    """/api/historicalOR/fo/derivatives -> [(YYYY-MM-DD, open, high, low, close), ...] oldest first.
    Days the contract did not trade (no high/low) are left out."""
    rows = []
    for r in (payload or {}).get("data") or []:
        d = parse_expiry(r.get("FH_TIMESTAMP") or r.get("TIMESTAMP") or r.get("date"))
        if not d:
            continue
        o = _num(r.get("FH_OPENING_PRICE"))
        h = _num(r.get("FH_TRADE_HIGH_PRICE"))
        l = _num(r.get("FH_TRADE_LOW_PRICE"))
        c = _num(r.get("FH_CLOSING_PRICE")) or _num(r.get("FH_LAST_TRADED_PRICE"))
        if h > 0 and l > 0 and c > 0:
            rows.append((d.isoformat(), o, h, l, c))
    rows.sort()
    out = []
    for r in rows:                     # one row per day
        if out and out[-1][0] == r[0]:
            out[-1] = r
        else:
            out.append(r)
    return out


# ── HTTP client ─────────────────────────────────────────────────────────────
class NSEClient:
    """One warmed-up nseindia.com session, safe to share between threads."""

    def __init__(self, session_factory=None, timeout: float = 10.0, log=print):
        self._factory = session_factory or self._default_session
        self.timeout = timeout
        self.log = log
        self._s = None
        self._warmed_at = 0.0
        self._lock = threading.RLock()
        self.chain_mode = None          # which endpoint answered last ("v3" | "quote" | "legacy")
        self.last_error = ""

    @staticmethod
    def _default_session():
        if HAVE_CURL_CFFI:
            return _creq.Session(impersonate="chrome")
        s = _requests.Session()
        return s

    def _session(self):
        if self._s is None:
            self._s = self._factory()
        return self._s

    def warm(self, force: bool = False):
        with self._lock:
            if not force and self._s is not None and time.time() - self._warmed_at < REWARM_SECS:
                return
            if force:
                try:
                    self._s.close()
                except Exception:
                    pass
                self._s = None
            s = self._session()
            for url in (BASE + "/", BASE + "/option-chain"):
                try:
                    s.get(url, headers=PAGE_HEADERS, timeout=self.timeout)
                except Exception as e:
                    self.last_error = f"NSE home page: {e}"
            self._warmed_at = time.time()

    def get_json(self, path: str, params: dict = None):
        """GET an NSE API path; warms the cookies again once on a refusal. Raises NSEError."""
        url = path if path.startswith("http") else BASE + path
        last = ""
        for attempt in range(2):
            self.warm(force=attempt > 0)
            with self._lock:
                s = self._session()
            try:
                r = s.get(url, params=params, headers=API_HEADERS, timeout=self.timeout)
            except Exception as e:
                last = f"{type(e).__name__}: {e}"
                continue
            code = getattr(r, "status_code", 0)
            if code == 200:
                try:
                    data = r.json()
                except Exception:
                    last = "NSE sent a web page instead of data (cookies refused)"
                    continue
                if data in ({}, [], None):
                    last = "NSE sent an empty answer"
                    continue
                return data
            last = f"HTTP {code}"
            if code not in (401, 403, 429, 503):
                break
        self.last_error = f"{path.split('?')[0]}: {last}"
        raise NSEError(self.last_error)

    # ── option chain ────────────────────────────────────────────────────────
    def expiries(self, symbol: str) -> list:
        sym = symbol.upper()
        for path, params in (("/api/option-chain-contract-info", {"symbol": sym}),
                             ("/api/NextApi/apiClient/GetQuoteApi",
                              {"functionName": "getOptionChainDropdown", "symbol": sym})):
            try:
                d = self.get_json(path, params)
            except NSEError:
                continue
            ex = sorted({e for e in (parse_expiry(x) for x in (d.get("expiryDates") or [])) if e})
            if ex:
                return ex
        raise NSEError(f"NSE: no expiry list for {sym} ({self.last_error})")

    def option_chain(self, symbol: str, expiry) -> dict:
        """Parsed option chain of one expiry (see parse_chain). Tries the endpoint that worked
        last time first, then the others."""
        sym = symbol.upper()
        exp = parse_expiry(expiry)
        kind = "Indices" if sym in INDEX_SYMBOLS else "Equity"
        calls = {
            "v3": lambda: self.get_json("/api/option-chain-v3",
                                        {"type": kind, "symbol": sym, "expiry": nse_expiry_str(exp)}),
            "quote": lambda: self.get_json("/api/NextApi/apiClient/GetQuoteApi",
                                           {"functionName": "getSymbolDerivativesData", "symbol": sym}),
            "legacy": lambda: self.get_json("/api/option-chain-indices" if kind == "Indices"
                                            else "/api/option-chain-equities", {"symbol": sym}),
        }
        order = ["v3", "quote", "legacy"]
        if self.chain_mode in order:
            order.remove(self.chain_mode)
            order.insert(0, self.chain_mode)
        errs = []
        for mode in order:
            try:
                ch = parse_chain(calls[mode](), default_expiry=exp if mode == "v3" else None)
            except NSEError as e:
                errs.append(f"{mode}: {e}")
                continue
            legs = {k: v for k, v in ch["legs"].items() if k[2] == exp}
            if not legs:
                errs.append(f"{mode}: no strikes for expiry {exp}")
                continue
            ch["legs"] = legs
            ch["mode"] = mode
            self.chain_mode = mode
            return ch
        self.last_error = "; ".join(errs)
        raise NSEError(f"NSE option chain {sym} {exp}: {self.last_error}")

    def day_ohlc(self, symbol: str, max_age: float = 30.0) -> dict:
        """{(CE/PE, strike, expiry): {"open", "high", "low", "prev_close"}} of every contract of a
        symbol, from GetQuoteApi getSymbolDerivativesData (the v3 option chain has no day
        open/high/low per strike). Kept for max_age seconds; {} when NSE does not give it."""
        sym = symbol.upper()
        cache = self.__dict__.setdefault("_ohlc_cache", {})
        hit = cache.get(sym)
        if hit and time.time() - hit[0] < max_age:
            return hit[1]
        out = {}
        try:
            ch = parse_chain(self.get_json("/api/NextApi/apiClient/GetQuoteApi",
                                           {"functionName": "getSymbolDerivativesData", "symbol": sym}))
            for k, leg in ch["legs"].items():
                if leg["high"] > 0 and leg["low"] > 0:
                    out[k] = {"open": leg["open"], "high": leg["high"], "low": leg["low"],
                              "prev_close": leg["prev_close"]}
        except Exception as e:
            self.last_error = f"day OHLC: {e}"
        cache[sym] = (time.time(), out)
        return out

    def day_candles(self, symbol: str, max_age: float = 60.0) -> tuple:
        """(day, {(CE/PE, strike, expiry): (open, high, low, close)}) of every traded contract of a
        symbol for the day NSE's quote is of, from GetQuoteApi getSymbolDerivativesData (close =
        last traded price). day is None when NSE gives no timestamp. Raises NSEError when NSE
        does not answer. Used to build strike levels right after the close, before the official
        daily candle is published and without any broker login."""
        sym = symbol.upper()
        cache = self.__dict__.setdefault("_candle_cache", {})
        hit = cache.get(sym)
        if hit and time.time() - hit[0] < max_age:
            return hit[1]
        ch = parse_chain(self.get_json("/api/NextApi/apiClient/GetQuoteApi",
                                       {"functionName": "getSymbolDerivativesData", "symbol": sym}))
        out = {}
        for k, leg in ch["legs"].items():
            if leg["open"] > 0 and leg["high"] > 0 and leg["low"] > 0 and leg["ltp"] > 0:
                out[k] = (leg["open"], leg["high"], leg["low"], leg["ltp"])
        if not out:
            raise NSEError(f"NSE quote for {sym} has no day open/high/low")
        day = datetime.fromtimestamp(ch["timestamp"]).date() if ch["timestamp"] else None
        cache[sym] = (time.time(), (day, out))
        return day, out

    def indices(self) -> dict:
        return parse_all_indices(self.get_json("/api/allIndices"))

    def daily_candles(self, symbol: str, expiry, strike, opt_type: str, days: int = 20,
                      now: datetime = None) -> list:
        """Daily candles of one option contract from NSE's F&O history (oldest first)."""
        now = now or datetime.now()
        sym = symbol.upper()
        params = {
            "from": (now - timedelta(days=days)).strftime("%d-%m-%Y"),
            "to": now.strftime("%d-%m-%Y"),
            "optionType": _opt_type(opt_type),
            "strikePrice": "%.2f" % _num(strike),
            "expiryDate": nse_expiry_str(parse_expiry(expiry)),
            "instrumentType": "OPTIDX" if sym in INDEX_SYMBOLS else "OPTSTK",
            "symbol": sym,
        }
        rows = parse_fo_history(self.get_json("/api/historicalOR/fo/derivatives", params))
        if not rows:
            raise NSEError(f"NSE has no daily candles for {sym} {params['expiryDate']} {strike} {opt_type}")
        return rows


_CLIENT = None
_CLIENT_LOCK = threading.Lock()


def client() -> NSEClient:
    """The shared NSE session of the app."""
    global _CLIENT
    with _CLIENT_LOCK:
        if _CLIENT is None:
            _CLIENT = NSEClient()
        return _CLIENT


if __name__ == "__main__":       # quick live check:  python3 nse_feed.py NIFTY
    import sys
    sym = (sys.argv[1] if len(sys.argv) > 1 else "NIFTY").upper()
    c = client()
    print(f"curl_cffi installed: {HAVE_CURL_CFFI}")
    ex = c.expiries(sym)
    print(f"{sym} expiries: {[e.isoformat() for e in ex[:4]]}")
    ch = c.option_chain(sym, ex[0])
    print(f"Endpoint used: {ch['mode']} | spot {ch['underlying']} | "
          f"as of {datetime.fromtimestamp(ch['timestamp']) if ch['timestamp'] else '?'} | {len(ch['legs'])} legs")
    atm = min({k[1] for k in ch["legs"]}, key=lambda s: abs(s - ch["underlying"]))
    for side in ("CE", "PE"):
        leg = ch["legs"].get((side, atm, ex[0]))
        if leg:
            print(f"  {atm} {side}: LTP {leg['ltp']}  bid {leg['bid']}  ask {leg['ask']}  OI {leg['oi']:.0f}  vol {leg['vol']:.0f}")
    if sym in INDEX_SYMBOLS:
        print(f"Index: {c.indices().get(INDEX_NAMES[sym])}")
    oh = c.day_ohlc(sym)
    print(f"Day open/high/low per strike: {len(oh)} contracts")
    for side in ("CE", "PE"):
        print(f"  {atm} {side} day: {oh.get((side, atm, ex[0]))}")
    if "--raw" in sys.argv:      # what NSE sent for the ATM strike, to compare with another source
        raw = c.get_json("/api/option-chain-v3", {"type": "Indices" if sym in INDEX_SYMBOLS else "Equity",
                                                  "symbol": sym, "expiry": nse_expiry_str(ex[0])})
        print(json.dumps([r for r in raw.get("records", {}).get("data", []) if _strike_key(r.get("strikePrice")) == atm], indent=1)[:4000])
