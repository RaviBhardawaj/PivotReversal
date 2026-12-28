"""platform_symbols.py: the symbols of the one platform (AJ, 28 Dec).

NIFTY runs in the main dashboard (port 8780). Every other symbol runs as its own engine next to
it, exactly as Crude Oil does: the same strategy code, its own folder (instances/<SYMBOL>) with
its trades, orders, levels and settings, its own sheet tabs, and the one shared Dhan feed and
login. The header switch lists them all, plus ALL for every symbol's live trades together.

The list is platform_symbols.json next to the app:
    {"symbols": [{"symbol": "CRUDEOIL", "port": 8781, "enabled": true}, ...]}
A symbol added from the dashboard starts in TEST (orders simulated on live prices, nothing sent
to Dhan). LIVE is switched on per symbol, on that symbol's own page.

Pure helpers only (no engine import), so the dashboard, glass_server.py and the tests share them.
"""
import json
import os
import re

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FILE = os.getenv("PIVOT_PLATFORM_FILE") or os.path.join(BASE_DIR, "platform_symbols.json")

MAIN_SYMBOL = "NIFTY"
MAIN_PORT = 8780
FIRST_PORT = 8781
MAX_ENGINES = 4          # engines switched on next to NIFTY: each is a full engine (about 150-300 MB, its own
                         # Angel login and price subscriptions), so 5 in all on a MacBook Air. Hundreds of
                         # symbols need the shared many-symbol engine (next release).

# Symbols on the old setup: Crude keeps its folder, sheet tabs and port exactly as before
LEGACY = {"CRUDEOIL": {"port": 8781, "data_dir": os.path.join("instances", "CRUDEOIL"), "sheet": "CRUDE"}}

DEFAULT = [
    {"symbol": "CRUDEOIL", "port": 8781, "enabled": True},
    {"symbol": "SENSEX", "port": 8782, "enabled": False},      # listed, switched on in the Symbols card
    {"symbol": "BANKNIFTY", "port": 8783, "enabled": False},
    {"symbol": "NATURALGAS", "port": 8784, "enabled": False},
]

LABELS = {"CRUDEOIL": "CRUDE OIL", "NATURALGAS": "NATURAL GAS"}
MCX = {"CRUDEOIL", "CRUDEOILM", "NATURALGAS", "NATGASMINI", "GOLD", "GOLDM", "GOLDPETAL", "SILVER", "SILVERM",
       "SILVERMIC", "COPPER", "ZINC", "LEAD", "ALUMINIUM", "NICKEL"}
BSE = {"SENSEX", "BANKEX", "SENSEX50"}

_NAME = re.compile(r"^[A-Z0-9&\-]{2,20}$")


def label(symbol: str) -> str:
    s = str(symbol or "").upper()
    return LABELS.get(s, s)


def exchange(symbol: str) -> str:
    """The app's exchange code of a symbol: NFO (NSE F&O), BFO (BSE F&O) or MCX."""
    s = str(symbol or "").upper()
    if s in MCX:
        return "MCX"
    if s in BSE:
        return "BFO"
    return "NFO"


def clean_symbol(symbol) -> str:
    s = str(symbol or "").strip().upper().replace(" ", "")
    s = {"CRUDE": "CRUDEOIL", "CRUDEOILS": "CRUDEOIL", "NATGAS": "NATURALGAS"}.get(s, s)
    return s if _NAME.match(s) else ""


def _clean(rows) -> list:
    out, seen, ports = [], {MAIN_SYMBOL}, {MAIN_PORT}
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        s = clean_symbol(r.get("symbol"))
        if not s or s in seen:
            continue
        try:
            port = int(r.get("port") or 0)
        except (TypeError, ValueError):
            port = 0
        if port in ports or not (1024 < port < 65535):
            port = 0
        seen.add(s)
        out.append({"symbol": s, "port": port, "enabled": bool(r.get("enabled", True))})
        if port:
            ports.add(port)
    for r in out:                          # free ports for the ones without a valid one
        if not r["port"]:
            want = LEGACY.get(r["symbol"], {}).get("port")
            p = want if want and want not in ports else FIRST_PORT
            while p in ports:
                p += 1
            r["port"] = p
            ports.add(p)
    return out


def load(path: str = None) -> list:
    """The companion symbols (NIFTY, the main one, is never in the list)."""
    path = path or FILE
    try:
        with open(path) as f:
            d = json.load(f)
        rows = d.get("symbols") if isinstance(d, dict) else d
        if isinstance(rows, list):
            return _clean(rows)
    except FileNotFoundError:
        pass
    except Exception as e:
        print(f"[PLATFORM] {os.path.basename(path)} unreadable ({e}): using the default symbols")
    # First start: the default list, but Crude only if it was not switched off before
    rows = [dict(r) for r in DEFAULT]
    if os.getenv("GLASS_WITH_CRUDE", "1") == "0":
        rows = [r for r in rows if r["symbol"] != "CRUDEOIL"]
    return _clean(rows)


def save(rows, path: str = None) -> list:
    path = path or FILE
    rows = _clean(rows)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump({"symbols": rows}, f, indent=1)
    os.replace(tmp, path)
    return rows


def add(symbol, path: str = None) -> tuple:
    """(ok, message, rows). A new symbol is enabled and starts in TEST."""
    s = clean_symbol(symbol)
    rows = load(path)
    if not s:
        return False, "Type a symbol such as SENSEX, BANKNIFTY, NATURALGAS or a stock name", rows
    if s == MAIN_SYMBOL or any(r["symbol"] == s for r in rows):
        return False, f"{label(s)} is already on the platform", rows
    if len([r for r in rows if r["enabled"]]) >= MAX_ENGINES:
        return False, (f"{MAX_ENGINES} symbols run next to NIFTY at most on one Mac; switch one off first. "
                       "Hundreds of symbols need the many-symbol engine (next step)."), rows
    rows.append({"symbol": s, "port": 0, "enabled": True})
    rows = save(rows, path)
    return True, f"{label(s)} added in TEST: its engine starts in a few seconds", rows


def set_enabled(symbol, on: bool, path: str = None) -> tuple:
    s = clean_symbol(symbol)
    rows = load(path)
    hit = [r for r in rows if r["symbol"] == s]
    if not hit:
        return False, f"{label(s) or symbol} is not on the platform", rows
    if on and not hit[0]["enabled"] and len([r for r in rows if r["enabled"]]) >= MAX_ENGINES:
        return False, f"{MAX_ENGINES} symbols run next to NIFTY at most; switch one off first", rows
    hit[0]["enabled"] = bool(on)
    rows = save(rows, path)
    return True, f"{label(s)} {'on: its engine starts' if on else 'off: its engine stops'} in a few seconds", rows


def remove(symbol, path: str = None) -> tuple:
    """Takes a symbol off the list. Its folder (trades, orders, levels) is kept on disk."""
    s = clean_symbol(symbol)
    rows = load(path)
    left = [r for r in rows if r["symbol"] != s]
    if len(left) == len(rows):
        return False, f"{label(s) or symbol} is not on the platform", rows
    rows = save(left, path)
    return True, f"{label(s)} removed (its trade history stays in instances/{s})", rows


def engine_env(row: dict) -> dict:
    """Environment of one companion engine: symbol, exchange, its own folder and sheet tabs.
    A new symbol (not Crude, which keeps its settings) is forced to TEST at every start until
    LIVE is allowed on its own page (PIVOT_FORCE_TEST is read once at start)."""
    s = row["symbol"]
    legacy = LEGACY.get(s, {})
    env = {"PIVOT_SYMBOL": s, "PIVOT_EXCHANGE": exchange(s),
           "PIVOT_DATA_DIR": legacy.get("data_dir") or os.path.join("instances", s),
           "PIVOT_SHEET_SUFFIX": legacy.get("sheet") or s}
    return env


def peers_for(rows, main_port: int, me: str = MAIN_SYMBOL) -> list:
    """GLASS_PEERS of one engine: every other market on the platform, in list order."""
    out = []
    if me != MAIN_SYMBOL:
        out.append({"label": MAIN_SYMBOL, "url": f"http://127.0.0.1:{main_port}/", "order": 0, "symbol": MAIN_SYMBOL})
    for i, r in enumerate([r for r in rows if r["enabled"]], start=1):
        if r["symbol"] != me:
            out.append({"label": label(r["symbol"]), "url": f"http://127.0.0.1:{r['port']}/", "order": i,
                        "symbol": r["symbol"]})
    return out


def order_of(rows, me: str) -> int:
    if me == MAIN_SYMBOL:
        return 0
    for i, r in enumerate([r for r in rows if r["enabled"]], start=1):
        if r["symbol"] == me:
            return i
    return 99
