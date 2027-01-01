#!/usr/bin/env python3
"""
Forward-test points report for every symbol the app trades (local only, standard library only).

Each engine keeps its trades in its own data folder: NIFTY in the app folder, Crude Oil in
instances/CRUDEOIL/, and any later symbol in instances/<SYMBOL>/. This module reads all of them:

  forward_test_trades.csv        the record: one row per trade, rewritten in place when it closes
                                 (a redone exit replaces the row; replaced_exits.csv is only a
                                 log of the old values and is never counted)
  forward_test_trades_open.json  the open trades with their live points (saved every few seconds)
                                 and today's closes with their Order_ID (CAUGHT UP marks)

Rows are de-duplicated by Trade_ID (the last row wins), and only CLOSED and still-open trades
count: ABANDONED / REMOVED rows never do. Points are option points (BUY = exit - entry).
"""

import csv
import glob
import json
import os
import re
from datetime import datetime, timedelta

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TRADES_NAME = "forward_test_trades.csv"
OPEN_NAME = "forward_test_trades_open.json"
MCX = {"CRUDEOIL", "CRUDEOILM", "NATURALGAS", "NATGASMINI", "GOLD", "GOLDM", "SILVER", "SILVERM", "COPPER", "ZINC"}
_CACHE = {}
# From this day a paper trade is 5 lots: one lot closes at each of T1..T4, the last lot at T5 / its SL
# (T1 after T4) / square-off. PnL_Pts stays points per lot (the 5 lots' total / 5), so day totals keep
# the same scale as older one-lot rows. Same rule as lot_state in Options-angel_live-ok.py.
LOT_EXIT_FROM = "2026-12-29"
LOTS = 5


def real_order(r):
    """True when the trade had a real broker order (LIVE); paper / caught-up / no-order rows are TEST."""
    oid = str(r.get("Order_ID") or "").lower()
    return bool(oid) and not (oid.startswith(("no order", "backfilled", "removed", "caught up")) or "no broker order" in oid)


def lot_info(r, live):
    """(lots, lots_open, booked lot-points) of a trade row; (1, 0/1, 0) for a one-lot trade."""
    day = str(r.get("Date") or "")
    real = real_order(r)
    if day < LOT_EXIT_FROM or real:
        return 1, (1 if live else 0), 0.0
    if r.get("Lots") not in (None, "") and r.get("Lots_Open") not in (None, ""):
        return int(_f(r.get("Lots"), LOTS)), int(_f(r.get("Lots_Open"))), round(_f(r.get("Booked_Pts")), 2)
    e = _f(r.get("Entry_Price"))
    buy = str(r.get("Action", "")).upper() != "SELL"
    ext = _f(r.get("Trade_High") if buy else r.get("Trade_Low"), e)
    booked, hits = 0.0, 0
    for i in range(1, LOTS):
        t = _f(r.get(f"Target_{i}"))
        if t > 0 and ((ext >= t) if buy else (0 < ext <= t)):
            hits += 1
            booked += (t - e) if buy else (e - t)
        else:
            break
    return LOTS, ((LOTS - hits) if live else 0), round(booked, 2)


def targets_hit(r):
    """How many targets (0-5) a trade row has reached: its Target_Hit, or worked out from its
    high (BUY) / low (SELL), the same as lot_targets_hit in Options-angel_live-ok.py."""
    hit = int(_f(r.get("Target_Hit")))
    buy = str(r.get("Action", "")).upper() != "SELL"
    ext = _f(r.get("Trade_High") if buy else r.get("Trade_Low"))
    if ext > 0:
        for i in range(5, 0, -1):
            t = _f(r.get(f"Target_{i}"))
            if t > 0 and ((ext >= t) if buy else (ext <= t)):
                hit = max(hit, i)
                break
    return max(0, min(hit, 5))


def open_pts(move, lots, lots_open, booked):
    """Points of an open trade now: per lot for a 5-lot trade, (booked lot-points + open lots x the
    move) / lots, so it reads the same as when it closes (lot_pnl in Options-angel_live-ok.py);
    the plain move for a one-lot or LIVE trade."""
    if lots > 1:
        return round((booked + lots_open * move) / lots, 2)
    return round(move, 2)


def _f(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def exchange_of(symbol):
    s = str(symbol or "").upper()
    if s.endswith(" FUT"):
        s = s[:-4]
    return "MCX" if s in MCX else "BSE" if s in ("SENSEX", "BANKEX") else "NSE"


def futures_dir(base_dir=BASE_DIR):
    """The futures watchlist's folder (futures_watch.LAB_DIR): futures_lab/ in the app folder."""
    return os.getenv("PIVOT_FUTURES_DIR") or os.path.join(base_dir, "futures_lab")


def data_dirs(base_dir=BASE_DIR):
    """The app folder (the main engine, NIFTY), every instances/<SYMBOL>/, paper_lab/<SYMBOL>/ and
    futures_lab/<SYMBOL>/ (the futures watchlist, AJ 28 Dec) folder with trades."""
    out = [base_dir]
    for d in sorted(glob.glob(os.path.join(base_dir, "instances", "*")) + glob.glob(os.path.join(base_dir, "paper_lab", "*"))
                    + glob.glob(os.path.join(futures_dir(base_dir), "*"))):
        if not os.path.isdir(d):
            continue
        if os.path.isfile(os.path.join(d, TRADES_NAME)) or os.path.isfile(os.path.join(d, OPEN_NAME)):
            out.append(d)
    return out


def _read_csv(path):
    """Rows of a trade file, cached by (mtime, size) so the 1-second page refresh stays cheap."""
    try:
        st = os.stat(path)
    except OSError:
        return []
    key = (st.st_mtime_ns, st.st_size)
    hit = _CACHE.get(path)
    if hit and hit[0] == key:
        return hit[1]
    try:
        with open(path, newline="", encoding="utf-8", errors="replace") as f:
            rows = list(csv.DictReader(f))
    except Exception:
        rows = []
    _CACHE[path] = (key, rows)
    return rows


def _read_open(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def trade_expiry(trade_id):
    m = re.search(r"_(\d{2}[A-Z]{3}\d{4})_", str(trade_id or ""))
    return m.group(1) if m else ""


def exit_kind(reason, status):
    r = str(reason or "")
    if status != "CLOSED":
        return "Open"
    m = re.search(r"Target\s*(\d)", r, re.I)
    if m:
        return f"Target {m.group(1)}"
    if re.search(r"trailing", r, re.I):
        return "Trailing SL"
    if re.search(r"\bSL\b", r):
        return "SL"
    if re.search(r"EOD|square", r, re.I):
        return "Square-off"
    if re.search(r"manual", r, re.I):
        return "Manual"
    return "Other"


def _norm(r, status, folder_symbol, caught, source="APP"):
    sym = str(r.get("Symbol") or folder_symbol or "").strip().upper()
    fut = str(r.get("Type") or "").upper() == "FUT"
    if fut and not sym.endswith(" FUT"):
        sym += " FUT"                           # a future's trades stay apart from its options'
    entry = _f(r.get("Entry_Price"))
    live = status == "ACTIVE"
    px = _f(r.get("Current_Price")) if live else _f(r.get("Exit_Price"))
    pts = _f(r.get("PnL_Pts", r.get("Live_PnL")))
    lots, lots_open, booked = lot_info(r, live)
    if live and px > 0 and entry > 0:
        pts = open_pts(px - entry if str(r.get("Action", "")).upper() == "BUY" else entry - px, lots, lots_open, booked)
    tid = str(r.get("Trade_ID") or "")
    return {
        "lots": lots, "lots_open": lots_open, "booked_lot_pts": booked, "hits": targets_hit(r),
        "id": tid, "date": str(r.get("Date") or ""), "symbol": sym, "exchange": exchange_of(sym),
        "type": str(r.get("Type") or ""), "strike": "" if fut else str(r.get("Strike") or ""),
        "inst": "FUT" if fut else "OPT",
        "expiry": str(r.get("Expiry") or "") or trade_expiry(tid),
        "side": str(r.get("Action") or "").upper(), "tf": "FUT" if fut else "1H" if "1H" in str(r.get("Timeframe") or "") else "15M",
        "entry_time": str(r.get("Entry_Time") or ""), "entry": round(entry, 2),
        "sl": round(_f(r.get("Initial_SL") or r.get("SL")), 2),
        "exit": round(px, 2), "exit_time": "" if live else str(r.get("Exit_Time") or ""),
        "reason": "OPEN" if live else str(r.get("Exit_Reason") or ""),
        "kind": exit_kind(r.get("Exit_Reason"), "CLOSED" if not live else "ACTIVE"),
        "max_pts": round(_f(r.get("Max_Pts")), 2), "pts": round(pts, 2),
        "targets": [round(_f(r.get(f"Target_{i}")), 2) for i in range(1, 6)],
        "status": "OPEN" if live else "CLOSED", "caught_up": bool(caught), "source": source,
        # LIVE trade still open after its market closed: check the broker (never shown as closed)
        "attention": str(r.get("Needs_Attention") or "") if live else "",
        # LIVE: a real broker order; TEST: paper, caught up, no order, or a TEST-mode order id (TEST1 …)
        "mode": "LIVE" if real_order(r) and not str(r.get("Order_ID") or "").upper().startswith("TEST") else "TEST",
    }


def load_trades(base_dir=BASE_DIR, own_dir=None, own_active=None, today=None):
    """Every counted trade of every symbol, newest first. own_active: the calling engine's open
    trades straight from memory (fresher than its saved snapshot) for its data folder own_dir."""
    today = today or datetime.now().strftime("%Y-%m-%d")
    out = []
    for d in data_dirs(base_dir):
        folder_symbol = "" if d == base_dir else os.path.basename(d).upper()
        parent = os.path.basename(os.path.dirname(d))
        fut_dir = os.path.abspath(os.path.dirname(d)) == os.path.abspath(futures_dir(base_dir))
        source = "LAB" if parent == "paper_lab" else "FUT" if fut_dir else "APP"
        rows = {}
        for r in _read_csv(os.path.join(d, TRADES_NAME)):
            tid = r.get("Trade_ID")
            if tid:
                rows[tid] = r                    # the last row of a Trade_ID wins
        snap = _read_open(os.path.join(d, OPEN_NAME))
        snap_today = snap.get("date") == today
        active = snap.get("active", []) if snap_today else []
        if own_dir and os.path.abspath(own_dir) == os.path.abspath(d) and own_active is not None:
            active = list(own_active)
        caught = set()
        for t in list(active) + (snap.get("closed_today", []) if snap_today else []):
            if str(t.get("Order_ID") or "").lower().startswith("caught up"):
                caught.add(t.get("Trade_ID"))
        open_ids = set()
        for t in active:
            if str(t.get("Status", "ACTIVE")) != "ACTIVE" or not t.get("Trade_ID"):
                continue
            open_ids.add(t["Trade_ID"])
            out.append(_norm(t, "ACTIVE", folder_symbol, t["Trade_ID"] in caught, source))
        for tid, r in rows.items():
            st = str(r.get("Status") or "").strip().upper()
            if tid in open_ids or st != "CLOSED":
                continue                         # ABANDONED / REMOVED / an ACTIVE row nobody watches
            out.append(_norm(r, "CLOSED", folder_symbol, tid in caught, source))
    out.sort(key=lambda t: (t["date"], t["entry_time"], t["id"]), reverse=True)
    return out


def summarize(trades):
    closed = [t for t in trades if t["status"] == "CLOSED"]
    opened = [t for t in trades if t["status"] == "OPEN"]
    wins = [t["pts"] for t in closed if t["pts"] > 0]
    losses = [t["pts"] for t in closed if t["pts"] < 0]
    net = round(sum(t["pts"] for t in closed), 2)
    run = round(sum(t["pts"] for t in opened), 2)
    plus, minus = round(sum(wins), 2), round(sum(losses), 2)
    return {
        "trades": len(trades), "closed": len(closed), "open": len(opened),
        "wins": len(wins), "losses": len(losses), "flat": len(closed) - len(wins) - len(losses),
        "closed_pts": net, "running_pts": run, "total_pts": round(net + run, 2),
        "plus_pts": plus, "minus_pts": minus,
        "win_rate": round(100.0 * len(wins) / len(closed), 1) if closed else 0.0,
        "avg_win": round(plus / len(wins), 2) if wins else 0.0,
        "avg_loss": round(minus / len(losses), 2) if losses else 0.0,
        "profit_factor": round(plus / -minus, 2) if minus else None,   # None: no losing trade
        "best": round(max((t["pts"] for t in closed), default=0.0), 2),
        "worst": round(min((t["pts"] for t in closed), default=0.0), 2),
        "avg_pts": round(net / len(closed), 2) if closed else 0.0,
    }


def day_points(data_dir, active=None, today=None):
    """Today's points for one engine (its own folder): closed + running, read from the trade file,
    so it survives restarts and never counts a redone exit twice."""
    s = summarize(day_trades(data_dir, active, today))
    return {k: s[k] for k in ("closed", "open", "wins", "losses", "closed_pts", "running_pts", "total_pts")}


def day_trades(data_dir, active=None, today=None):
    """Today's trades of one engine (open ones first, then closed), as _norm rows."""
    today = today or datetime.now().strftime("%Y-%m-%d")
    base = os.path.abspath(data_dir)
    out = []
    rows = {}
    for r in _read_csv(os.path.join(base, TRADES_NAME)):
        if r.get("Trade_ID") and r.get("Date") == today:
            rows[r["Trade_ID"]] = r
    if active is None:                       # not handed in: the engine's saved open trades
        snap = _read_open(os.path.join(base, OPEN_NAME))
        active = snap.get("active", []) if snap.get("date") == today else []
    open_ids = set()
    for t in active:
        if str(t.get("Status", "ACTIVE")) == "ACTIVE" and t.get("Trade_ID"):
            open_ids.add(t["Trade_ID"])
            out.append(_norm(t, "ACTIVE", "", False))
    for tid, r in rows.items():
        if tid not in open_ids and str(r.get("Status") or "").strip().upper() == "CLOSED":
            out.append(_norm(r, "CLOSED", "", False))
    return out


def last_day(data_dir, today=None):
    """(date, trades) of the last trading day before today that has trades in this engine's file,
    closed ones as _norm rows (for the ALL view after midnight / before the open); ("", []) if none."""
    today = today or datetime.now().strftime("%Y-%m-%d")
    days = {r.get("Date") for r in _read_csv(os.path.join(os.path.abspath(data_dir), TRADES_NAME))
            if r.get("Trade_ID") and str(r.get("Date") or "") < today and str(r.get("Status") or "").strip().upper() == "CLOSED"}
    days.discard(None)
    if not days:
        return "", []
    d = max(days)
    return d, day_trades(data_dir, [], d)


def _group(trades, key):
    g = {}
    for t in trades:
        g.setdefault(key(t), []).append(t)
    return g


def _many(v):
    """A filter value as a set: "NIFTY,SENSEX", ["NIFTY"] or "" (= no filter)."""
    if isinstance(v, (list, tuple, set)):
        items = v
    else:
        items = str(v or "").split(",")
    return {str(x).strip().upper() for x in items if str(x).strip()}


# filters that take several values; each is matched against the trade field of the same name
MULTI = ("symbol", "side", "tf", "type", "kind", "status", "mode", "inst")


def build(base_dir=BASE_DIR, days=1, symbol="", side="", tf="", own_dir=None, own_active=None, now=None, limit=600,
          date_from="", date_to="", **more):
    """The report: KPIs, per symbol, per day, by exit, by side and timeframe, equity curve, trades.
    days: 1 = today, N = the last N calendar days, 0 = everything; date_from / date_to (YYYY-MM-DD)
    replace days when given. Every filter in MULTI takes one value or several (comma list)."""
    now = now or datetime.now()
    today = now.strftime("%Y-%m-%d")
    every = load_trades(base_dir, own_dir, own_active, today)
    symbols = sorted({t["symbol"] for t in every if t["symbol"]})
    since = (now - timedelta(days=max(int(days), 1) - 1)).strftime("%Y-%m-%d") if int(days or 0) > 0 else ""
    until = ""
    if date_from or date_to:
        since, until = str(date_from or "")[:10], str(date_to or "")[:10]
    want = {k: _many(v) for k, v in dict(more, symbol=symbol, side=side, tf=tf).items() if k in MULTI}
    want = {k: v for k, v in want.items() if v}
    ts = [t for t in every if (not since or t["date"] >= since) and (not until or t["date"] <= until)
          and all(str(t.get(k, "")).upper() in v for k, v in want.items())]

    by_symbol = []
    for sym, g in sorted(_group(ts, lambda t: t["symbol"]).items()):
        s = summarize(g)
        s.update(symbol=sym, exchange=exchange_of(sym),
                 today_pts=summarize([t for t in g if t["date"] == today])["total_pts"])
        by_symbol.append(s)

    by_day, cum = [], 0.0
    for day, g in sorted(_group(ts, lambda t: t["date"]).items()):
        s = summarize(g)
        cum = round(cum + s["total_pts"], 2)
        s.update(date=day, cum_pts=cum,
                 symbols={sym: summarize(x)["total_pts"] for sym, x in _group(g, lambda t: t["symbol"]).items()})
        by_day.append(s)
    by_day.reverse()

    order = ["Target 5", "Target 4", "Target 3", "Target 2", "Target 1", "Trailing SL", "SL", "Square-off", "Manual", "Other", "Open"]
    by_exit = []
    for k, g in _group(ts, lambda t: t["kind"]).items():
        by_exit.append({"kind": k, "n": len(g), "pts": round(sum(t["pts"] for t in g), 2)})
    by_exit.sort(key=lambda r: order.index(r["kind"]) if r["kind"] in order else 99)

    by_setup = []
    for (sd, tfx), g in sorted(_group(ts, lambda t: (t["side"], t["tf"])).items()):
        s = summarize(g)
        s.update(side=sd, tf=tfx)
        by_setup.append(s)

    # equity: closed trades in exit order, then the open trades' running points as the last step
    closed = sorted([t for t in ts if t["status"] == "CLOSED"], key=lambda t: (t["date"], t["exit_time"] or t["entry_time"]))
    eq, c, peak, dd = [], 0.0, 0.0, 0.0
    for t in closed:
        c = round(c + t["pts"], 2)
        peak = max(peak, c)
        dd = min(dd, round(c - peak, 2))
        eq.append({"at": f"{t['date']} {t['exit_time']}", "pts": c, "label": (f"{t['symbol']} {t['expiry']}" if t.get("inst") == "FUT" else f"{t['symbol']} {t['strike']} {t['type']}")
                   + f" {t['pts']:+.2f}"})
    k = summarize(ts)
    k["max_drawdown"] = dd
    k["days"] = len(by_day)
    k["green_days"] = sum(1 for d in by_day if d["total_pts"] > 0)
    return {"ok": True, "generated": now.strftime("%Y-%m-%d %H:%M:%S"), "today": today, "days": int(days or 0),
            "filters": {k: sorted(v) for k, v in want.items()}, "date_from": since, "date_to": until,
            "options": {k: sorted({str(t.get(k, "")) for t in every if t.get(k, "") != ""}) for k in MULTI},
            "symbols": symbols, "kpis": k, "by_symbol": by_symbol, "by_day": by_day, "by_exit": by_exit,
            "by_setup": by_setup, "equity": eq, "open_pts": k["running_pts"],
            "trades": ts[:limit], "more": max(0, len(ts) - limit)}


if __name__ == "__main__":
    import sys
    rep = build(days=int(sys.argv[1]) if len(sys.argv) > 1 else 1)
    k = rep["kpis"]
    print(f"{len(rep['trades'])} trades · closed {k['closed_pts']:+.2f} · running {k['running_pts']:+.2f} · total {k['total_pts']:+.2f}")
    for s in rep["by_symbol"]:
        print(f"  {s['symbol']:<10} {s['trades']:>4} trades  win {s['win_rate']:>5}%  total {s['total_pts']:+.2f}")
