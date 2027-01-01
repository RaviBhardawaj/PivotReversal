#!/usr/bin/env python3
"""Close the TEST trades of one day that were left open after their market's close (AJ, 1 Jan 2027:
"close all open trades of today as per the data of 3 PM, and Crude at 5 today").

Run it with the app stopped (the Mac update does that for you):
    python3 close_day_trades.py --date 2027-01-01 --at MCX=17:00
Every symbol's folder (the app folder, instances/*, paper_lab/*, futures_lab/*) is done.

  * A TEST trade still open on that day is closed at the last price the app saw, as a square-off at
    the given time (default: that exchange's square-off, NSE / BSE 15:00, Crude 23:00), with its
    5-lot points. A row the app had already lost track of (ABANDONED) is finished from that day's
    Dhan 1-minute candles when they can be fetched.
  * A LIVE trade (a real broker order) is never marked closed here: it is listed, marked
    "check broker", and left for you to check at the broker.
Running it again does nothing more: closed trades stay as they are."""
import argparse
import importlib.util
import json
import os
import sys
import types
from datetime import datetime
from datetime import time as dt_time

HERE = os.path.dirname(os.path.abspath(__file__))


def load_app():
    """The app module, without its window (as the tests load it)."""
    if "tkinter" not in sys.modules:
        tk = types.ModuleType("tkinter")

        class _W:
            def __init__(s, *a, **k): pass
            def __getattr__(s, n): return lambda *a, **k: None
        for n in ["Tk", "Label", "Frame", "Button", "StringVar", "BooleanVar", "IntVar", "Radiobutton", "Checkbutton",
                  "Toplevel", "Entry", "Canvas", "Scrollbar", "Text", "Menu", "OptionMenu", "Spinbox", "PhotoImage", "Listbox"]:
            setattr(tk, n, _W)
        ttk = types.ModuleType("tkinter.ttk")
        for n in ["Combobox", "Treeview", "Style", "Scrollbar", "Notebook", "Progressbar"]:
            setattr(ttk, n, _W)
        mb = types.ModuleType("tkinter.messagebox")
        tk.ttk, tk.messagebox = ttk, mb
        sys.modules.update({"tkinter": tk, "tkinter.ttk": ttk, "tkinter.messagebox": mb})
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    spec = importlib.util.spec_from_file_location("pivot_app", os.path.join(HERE, "Options-angel_live-ok.py"))
    app = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(app)
    return app


def parse_at(items):
    out = {}
    for it in items or []:
        ex, _, hm = str(it).partition("=")
        h, m = hm.split(":")
        out[ex.strip().upper()] = dt_time(int(h), int(m))
    return out


def price_at(app, t, day, cut, no_candles=False):
    """(price, where it came from) of the trade's contract at the square-off time cut: the close of
    the last 1-minute candle before it. (None, "last price seen") when the candles can't be had."""
    if no_candles:
        return None, "last price seen"
    exp = t.get("Expiry") or app.trade_expiry(t.get("Trade_ID"))
    try:
        bars = app.dhan_minute_bars(t.get("Symbol", ""), exp, int(float(t.get("Strike") or 0)), t.get("Type", ""), day) or []
    except Exception as e:
        print(f"  {t.get('Symbol')} {t.get('Strike')} {t.get('Type')}: no 1-minute candles ({str(e)[:120]}): the last price seen is used")
        return None, "last price seen"
    before = [b for b in bars if b[0].replace(tzinfo=None).time() < cut]
    if not before:
        return None, "last price seen"
    b = before[-1]
    return round(float(b[4]), 2), f"{b[0].strftime('%H:%M')} candle close"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--date", default=datetime.now().strftime("%Y-%m-%d"), help="the trading day (YYYY-MM-DD)")
    ap.add_argument("--at", action="append", default=[], help="square-off time per exchange, e.g. MCX=17:00 NSE=15:00")
    ap.add_argument("--force", action="store_true", help="run even if a market of that day is still open")
    ap.add_argument("--no-candles", action="store_true", help="do not fetch Dhan candles for lost (ABANDONED) rows")
    a = ap.parse_args(argv)
    day = datetime.strptime(a.date, "%Y-%m-%d").date()
    cuts = parse_at(a.at)

    app = load_app()
    import trade_report
    import trading_calendar as tcal
    real_now = datetime.now()
    if not a.force and day > real_now.date() or not a.force and (day == real_now.date() and
                                 real_now.time() < max(tcal.market_close_time(ex, day) for ex in ("NSE", "BSE", "MCX"))):
        print(f"{a.date}: a market is still open (or the day has not come): nothing was changed.")
        return 1

    # the day as seen just before midnight: every market of that day has closed
    class DayEnd(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.combine(day, dt_time(23, 59, 30))
    app.datetime = DayEnd
    own = app.trade_square_off_time

    def square_off(t):
        ex = tcal.exchange_of(str(t.get("Exchange") or "") or t.get("Symbol", ""))
        return cuts.get(ex) or own(t)
    app.trade_square_off_time = square_off

    closed_all, live_all, lost = [], [], []
    for d in trade_report.data_dirs(HERE):
        f = os.path.join(d, trade_report.TRADES_NAME)
        snap = os.path.join(d, trade_report.OPEN_NAME)
        if not os.path.isfile(f) and not os.path.isfile(snap):
            continue
        try:
            with open(snap) as fh:
                sd = json.load(fh)
        except Exception:
            sd = {}
        if sd.get("date") and sd.get("date") != a.date:
            continue                              # that folder's open trades are from another day
        before = {t.get("Trade_ID") for t in sd.get("active", []) if t.get("Status") == "ACTIVE"}
        if not before and not os.path.isfile(f):
            continue
        # the price at the square-off minute from that day's 1-minute candles (Dhan); the last price
        # the app saw when they cannot be fetched
        src = {}
        for t in sd.get("active", []):
            if t.get("Status") != "ACTIVE" or app.ForwardTestTracker._has_live_order(t):
                continue
            px, why = price_at(app, t, a.date, square_off(t), a.no_candles)
            if px:
                t["Current_Price"] = px
            src[t.get("Trade_ID")] = why
        if src:
            with open(snap, "w") as fh:
                json.dump(sd, fh)
        tr = app.ForwardTestTracker(f)
        tr.paper_only = True                      # never a broker order from here
        tr._save_snapshot()                       # the LIVE ones stay open; the closed ones leave the snapshot
        now_open = {t.get("Trade_ID"): t for t in tr.get_active_trades()}
        name = os.path.relpath(d, HERE) if d != HERE else "app folder"
        for c in tr._closed_today:
            if c.get("Trade_ID") in before:
                sq = str(c.get("Exit_Time") or "")[:5]
                c["Exit_Reason"] = f"EOD {sq} Square-off @ {src.get(c.get('Trade_ID'), 'last price seen')} (closed after the market)"
                tr._update_trade_in_file(c)
                closed_all.append((name, c))
        for t in now_open.values():
            live_all.append((name, t))
        if not a.no_candles:
            try:
                for c in tr.backfill_abandoned(app.dhan_minute_bars, now=DayEnd.now()) or []:
                    closed_all.append((name, c))
            except Exception as e:
                lost.append((name, str(e)))

    print(f"Trades of {a.date} closed: {len(closed_all)}")
    for name, c in closed_all:
        print(f"  {c.get('Symbol')} {c.get('Strike')} {c.get('Type')} {c.get('Action')}: exit {c.get('Exit_Price')} at "
              f"{c.get('Exit_Time')} | {float(c.get('PnL_Pts') or 0):+.2f} pts | {c.get('Exit_Reason')}  [{name}]")
    if live_all:
        print(f"Still open (LIVE, a real broker order - check it at the broker): {len(live_all)}")
        for name, t in live_all:
            print(f"  {t.get('Symbol')} {t.get('Strike')} {t.get('Type')} {t.get('Action')} | order {t.get('Order_ID')}  [{name}]")
    for name, e in lost:
        print(f"  Could not fetch candles for lost rows in {name}: {e}")
    if not closed_all and not live_all:
        print("Nothing was open.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
