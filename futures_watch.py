"""futures_watch.py: the futures watchlist (AJ, 28 Dec). Pure helpers, no engine import.

The futures you add on the dashboard (index, stock or MCX futures) are traded in TEST with the same
pivot reversal strategy as the options, on each future's own price: its daily Fibonacci pivots
(P, S1-S3, R1-R3 from the previous session's candle), BUY after a sweep and reclaim of the BUY
level (SL = LL), SELL after a sweep and rejection of the SELL level (SL = HH), targets up / down the
pivot ladder, the 5-lot exit and its square-off 5 minutes before the close. Nothing is sent to Dhan.

All futures run in ONE light process (futures_lab.py) on the shared Dhan feed: one price per
future, no option chain, no order engine. Its files are under futures_lab/:

    futures_lab/watchlist.json                {"symbols": [{"symbol": "NIFTY", "enabled": true}, ...],
                                               "buy": "S1", "sell": "R1", "bands": "RANGE"}
    futures_lab/<SYMBOL>/forward_test_trades.csv  the record of that future's test trades
    futures_lab/<SYMBOL>/forward_test_trades_open.json  its open trades (restart-safe)

The dashboard writes the watchlist; the futures process reads it every few seconds.
"""
import json
import os
import re
from datetime import date, datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LAB_DIR = os.getenv("PIVOT_FUTURES_DIR") or os.path.join(BASE_DIR, "futures_lab")
DEFAULT_PORT = 8790
MAX_FUTURES = 40                     # one price each on the shared socket: light, but keep the page readable
BUY_CHOICES = ("S1", "S2", "S1S2", "OFF")
SELL_CHOICES = ("R1", "R2", "R1R2", "OFF")
BAND_CHOICES = ("RANGE", "PRICE")
DEFAULTS = {"buy": "S1", "sell": "R1", "bands": "RANGE"}
FUT_TYPES = ("FUTIDX", "FUTSTK", "FUTCOM")
ALIASES = {"CRUDE": "CRUDEOIL", "CRUDEOILS": "CRUDEOIL", "NATGAS": "NATURALGAS", "BANK NIFTY": "BANKNIFTY",
           "NIFTYBANK": "BANKNIFTY", "NIFTY50": "NIFTY", "FINIFTY": "FINNIFTY"}
# The app's exchange-type numbers of the Dhan feed (dhan_data.EXCHANGE_TYPE_TO_SEG)
EXCHANGE_TYPE = {"NFO": 2, "BFO": 7, "MCX": 5}
_NAME = re.compile(r"^[A-Z0-9&\-]{2,20}$")


def watch_file(lab_dir: str = None) -> str:
    return os.path.join(lab_dir or LAB_DIR, "watchlist.json")


def clean_symbol(symbol) -> str:
    s = str(symbol or "").strip().upper()
    s = ALIASES.get(s, s).replace(" ", "")
    s = ALIASES.get(s, s)
    for suf in ("FUT", "-FUT", "_FUT"):
        if s.endswith(suf) and len(s) > len(suf) + 1:
            s = s[: -len(suf)].rstrip("-_")
    return s if _NAME.match(s) else ""


def _clean(d) -> dict:
    d = d if isinstance(d, dict) else {"symbols": d if isinstance(d, list) else []}
    rows, seen = [], set()
    for r in d.get("symbols") or []:
        if isinstance(r, str):
            r = {"symbol": r}
        if not isinstance(r, dict):
            continue
        s = clean_symbol(r.get("symbol"))
        if not s or s in seen:
            continue
        seen.add(s)
        rows.append({"symbol": s, "enabled": bool(r.get("enabled", True))})
    buy = str(d.get("buy") or DEFAULTS["buy"]).upper().replace("→", "").replace(" ", "").replace("-", "")
    sell = str(d.get("sell") or DEFAULTS["sell"]).upper().replace(" ", "")
    bands = str(d.get("bands") or DEFAULTS["bands"]).upper()
    return {"symbols": rows, "buy": buy if buy in BUY_CHOICES else DEFAULTS["buy"],
            "sell": sell if sell in SELL_CHOICES else DEFAULTS["sell"],
            "bands": bands if bands in BAND_CHOICES else DEFAULTS["bands"]}


def load(lab_dir: str = None) -> dict:
    try:
        with open(watch_file(lab_dir)) as f:
            return _clean(json.load(f))
    except FileNotFoundError:
        return _clean({})
    except Exception as e:
        print(f"[FUTURES] watchlist.json unreadable ({e}): starting empty")
        return _clean({})


def save(d, lab_dir: str = None) -> dict:
    d = _clean(d)
    path = watch_file(lab_dir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump(d, f, indent=1)
    os.replace(tmp, path)
    return d


def enabled_symbols(d) -> list:
    return [r["symbol"] for r in (d or {}).get("symbols", []) if r.get("enabled")]


def change(body, lab_dir: str = None) -> dict:
    """One change from the dashboard: add / remove / on / off a symbol, or the BUY / SELL level.
    Returns {"ok", "message" | "error", "watchlist"}."""
    body = body or {}
    act = str(body.get("action") or "").lower()
    d = load(lab_dir)
    s = clean_symbol(body.get("symbol"))
    rows = d["symbols"]
    hit = [r for r in rows if r["symbol"] == s]
    if act == "add":
        if not s:
            return {"ok": False, "error": "Type a future: NIFTY, BANKNIFTY, SENSEX, CRUDEOIL, GOLD, a stock such as RELIANCE",
                    "watchlist": d}
        if hit and hit[0]["enabled"]:
            return {"ok": False, "error": f"{s} future is already on the watchlist", "watchlist": d}
        if len(enabled_symbols(d)) >= MAX_FUTURES:
            return {"ok": False, "error": f"{MAX_FUTURES} futures at most; remove one first", "watchlist": d}
        if hit:
            hit[0]["enabled"] = True
        else:
            rows.append({"symbol": s, "enabled": True})
        msg = f"{s} future added in TEST: its levels load in a few seconds"
    elif act in ("remove", "off", "on"):
        if not hit:
            return {"ok": False, "error": f"{s or body.get('symbol')} is not on the futures watchlist", "watchlist": d}
        if act == "remove":
            d["symbols"] = [r for r in rows if r["symbol"] != s]
            msg = f"{s} future removed (its trade history stays in futures_lab/{s})"
        else:
            hit[0]["enabled"] = act == "on"
            msg = f"{s} future {'on' if act == 'on' else 'paused'}"
    elif act == "levels":
        if "buy" in body:
            d["buy"] = body.get("buy")
        if "sell" in body:
            d["sell"] = body.get("sell")
        if "bands" in body:
            d["bands"] = body.get("bands")
        d = _clean(d)
        msg = (f"Futures: BUY at {level_txt(d['buy'])}, SELL at {level_txt(d['sell'])}, "
               f"near-touch bands from the {'daily range' if d['bands'] == 'RANGE' else 'price'} (from the next setup)")
    else:
        return {"ok": False, "error": f"unknown action {act!r}", "watchlist": d}
    d = save(d, lab_dir)
    return {"ok": True, "message": msg, "watchlist": d}


def level_txt(v) -> str:
    v = str(v or "").upper()
    return "Off" if v == "OFF" else v.replace("S1S2", "S1 → S2").replace("R1R2", "R1 → R2")


def _expiry(v):
    try:
        return datetime.strptime(str(v).strip().upper(), "%d%b%Y").date()
    except (TypeError, ValueError):
        return None


def home_exchange(symbol) -> str:
    """The segment a symbol's future is traded on: MCX for commodities, BFO for BSE indices
    (SENSEX, BANKEX ...), NFO for everything else (NSE indices and every stock)."""
    import platform_symbols as ps
    return ps.exchange(clean_symbol(symbol) or symbol)


def pick_contract(rows, today: date = None):
    """The future traded today from instrument-list rows of one symbol (dicts with token, symbol,
    expiry 'DDMMMYYYY', exch_seg, instrumenttype, lotsize, tick_size): the near month, and from its
    expiry day the next month (AJ, 28 Dec: no new trade on a contract in its last session).
    Returns a dict or None."""
    today = today or datetime.now().date()
    rows = list(rows or [])
    # the exchange first, then the expiry (AJ, 29 Dec: on NSE's expiry day RELIANCE / TCS went to
    # the BSE contract, which hardly trades): NSE for stocks and NSE indices, BSE only for BSE
    # indices (SENSEX, BANKEX), MCX for commodities
    names = {str(r.get("name") or "").upper() for r in rows if r.get("name")}
    if len(names) == 1:
        home = home_exchange(next(iter(names)))
        if any(str(r.get("exch_seg") or "") == home for r in rows):
            rows = [r for r in rows if str(r.get("exch_seg") or "") == home]
    futs = []
    for r in rows:
        if str(r.get("instrumenttype") or "") not in FUT_TYPES:
            continue
        if str(r.get("exch_seg") or "") not in EXCHANGE_TYPE:
            continue
        e = _expiry(r.get("expiry"))
        if e and e >= today:
            futs.append((e, r))
    if not futs:
        return None
    futs.sort(key=lambda x: x[0])
    later = [x for x in futs if x[0] > today]
    e, r = (later or futs)[0]
    try:
        lot = int(float(r.get("lotsize") or 1))
    except (TypeError, ValueError):
        lot = 1
    try:
        tick = round(float(r.get("tick_size") or 0) / 100.0, 4)       # Angel's list gives paise
    except (TypeError, ValueError):
        tick = 0.0
    seg = str(r["exch_seg"])
    return {"token": str(r.get("token")), "tsym": str(r.get("symbol") or ""), "expiry": e.strftime("%d%b%Y").upper(),
            "expiry_date": e.isoformat(), "exchange": seg, "exchange_type": EXCHANGE_TYPE[seg],
            "instrument": str(r.get("instrumenttype")), "lot": max(lot, 1), "tick": tick if tick > 0 else 0.05,
            "rolled": bool(later) and futs[0][0] == today}


def plan_orders(piv, buy="S1", sell="R1", tick=0.05) -> list:
    """The planned orders of one future from its levels, with the options' next-day plan rules
    (next_day_orders): BUY S1 / S2 / both, SELL R1 / R2 / both; entry at the level, the planned SL
    at the next level beyond it (live it is the sweep's LL / HH), targets along the pivot ladder,
    all on the future's tick. [{"side", "level", "entry", "sl", "targets": [T1..T5]}]"""
    import next_day_orders as ndo
    if not piv:
        return []
    tk = tick if tick and tick > 0 else 0.05
    out = []
    plans = [("BUY", x) for x in ndo._buy_plans(piv, str(buy or "OFF").upper())]
    plans += [("SELL", x) for x in ndo._sell_plans(piv, str(sell or "OFF").upper())]
    for side, (lvl, entry, sl, tgts) in plans:
        b = side == "BUY"
        e = ndo._tp(entry, tk)
        tg = [ndo._tp(t, tk) for t in tgts if t > 0 and ((t > entry) if b else (t < entry))]
        out.append({"side": side, "level": lvl, "entry": e, "sl": ndo._tp(sl, tk),
                    "targets": (tg + [0.0] * 5)[:5]})
    return out


def level_offset(piv, bands="RANGE") -> float:
    """The strategy's near-touch bands are percentages of the price (sweep within 1% of the level,
    retest within 1.5%, entry within 1%, T5 = R3 + 5%), made for option premiums. On a future 1% of
    the price is most of a day's range (NIFTY: about 260 points), so with bands "RANGE" (default) the
    setups run on the price minus this offset: P - 2 x (yesterday's high - low). The levels keep their
    order and spacing (S3 = 1 range, P = 2 ranges, R3 = 3 ranges), and every percentage band becomes a
    share of yesterday's range instead (1% of S1 is about 1.6% of the range: NIFTY about 6 points).
    Entry, SL and targets are turned back into the future's own prices before they are recorded.
    bands "PRICE": no offset, the option percentages as they are."""
    if str(bands or "").upper() != "RANGE" or not piv:
        return 0.0
    try:
        p, r3 = float(piv["P"]), float(piv["R3"])
    except (KeyError, TypeError, ValueError):
        return 0.0
    rng = r3 - p
    return round(p - 2 * rng, 4) if rng > 0 else 0.0


def zone_of(px, piv) -> str:
    """Where a price sits between the pivot levels: 'below S3', 'S2-S1', 'P-R1', 'above R3' ..."""
    if not piv or not px:
        return ""
    lv = [(k, float(piv.get(k) or 0)) for k in ("S3", "S2", "S1", "P", "R1", "R2", "R3")]
    lv = [x for x in lv if x[1] > 0]
    if not lv:
        return ""
    if px < lv[0][1]:
        return f"below {lv[0][0]}"
    for (a, av), (b, bv) in zip(lv, lv[1:]):
        if av <= px < bv:
            return f"{a}-{b}"
    return f"above {lv[-1][0]}"
