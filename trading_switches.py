"""Options trading / Futures trading on-off switches (AJ, 29 Dec).

One file next to the app (trading_switches.json), so every running engine (each symbol's option
scanner and the futures watchlist) reads it within a second, and it stays after a restart.

    Off -> that side takes no new entries, and opens no live-price connection of its own once it has
           no open trade. Trades already open keep being tracked (prices, targets, SL) until they
           close; then its connection closes too.
    On  -> as before.

No file means both on (nothing changes for an install that never touched the switches).
Pure helpers only (no engine import): the engines, the dashboard and the tests share them."""
import json
import os
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
KINDS = ("options", "futures")
LABELS = {"options": "Options trading", "futures": "Futures trading"}
_cache = {"t": 0.0, "mtime": None, "data": {}, "path": None}


def path() -> str:
    return os.getenv("PIVOT_SWITCH_FILE") or os.path.join(BASE_DIR, "trading_switches.json")


def state() -> dict:
    """{"options": bool, "futures": bool, "changed": {...}} (re-read at most once a second)."""
    now, c, p = time.time(), _cache, path()
    if c["path"] == p and now - c["t"] < 1.0:
        return _full(c["data"])
    c["t"], c["path"] = now, p
    try:
        mt = os.path.getmtime(p)
    except OSError:
        c["mtime"], c["data"] = None, {}
        return _full(c["data"])
    if mt != c["mtime"]:
        try:
            with open(p) as f:
                d = json.load(f)
            c["data"] = d if isinstance(d, dict) else {}
            c["mtime"] = mt
        except Exception:
            pass                      # half-written: keep the last state, read again next second
    return _full(c["data"])


def _full(d) -> dict:
    out = {k: d.get(k) is not False for k in KINDS}
    out["changed"] = dict(d.get("changed") or {})
    return out


def is_on(kind: str) -> bool:
    return bool(state().get(kind, True))


def options_on() -> bool:
    return is_on("options")


def futures_on() -> bool:
    return is_on("futures")


def set_switch(kind: str, on: bool, now=None) -> dict:
    if kind not in KINDS:
        raise ValueError(f"unknown switch {kind!r} (options or futures)")
    p = path()
    try:
        with open(p) as f:
            d = json.load(f)
        d = d if isinstance(d, dict) else {}
    except Exception:
        d = {}
    d[kind] = bool(on)
    d.setdefault("changed", {})[kind] = (now or time.strftime("%Y-%m-%d %H:%M:%S"))
    if not isinstance(d["changed"][kind], str):
        d["changed"][kind] = d["changed"][kind].strftime("%Y-%m-%d %H:%M:%S")
    tmp = p + ".tmp"
    with open(tmp, "w") as f:
        json.dump(d, f, indent=1)
    os.replace(tmp, p)
    _cache["t"] = 0.0             # this process sees it at once
    return state()
