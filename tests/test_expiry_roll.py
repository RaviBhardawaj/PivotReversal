"""Expiry day and the day after, every symbol (AJ, 29 Dec: "if expiry goes then next expiry data we required
to trade"). A symbol trades its current expiry up to and including expiry day; after the close the
next-day plan uses the next contract; the next morning the live scanner moves to the next expiry by
itself, also when the app kept running from expiry day (it is stopped, moved and started again).
Made-up instrument list: NIFTY weekly 29DEC2026 / 05JAN2027, BANKNIFTY monthly 29DEC2026 / 26JAN2027,
SENSEX 31DEC2026 / 07JAN2027, CRUDEOIL 15JAN2027 / 16FEB2027. Run: python3 tests/test_expiry_roll.py"""
import sys, os, types, importlib.util
from datetime import datetime, date
import pandas as pd
tk = types.ModuleType("tkinter")


class _W:
    def __init__(s, *a, **k): pass
    def __getattr__(s, n): return lambda *a, **k: None


for n in ["Tk", "Label", "Frame", "Button", "StringVar", "BooleanVar", "IntVar", "Radiobutton", "Checkbutton", "Toplevel",
          "Entry", "Canvas", "Scrollbar", "Text", "Menu", "OptionMenu", "Spinbox", "PhotoImage", "Listbox"]:
    setattr(tk, n, _W)
ttk = types.ModuleType("tkinter.ttk"); ttk.Combobox = _W; ttk.Treeview = _W; ttk.Style = _W; ttk.Scrollbar = _W; ttk.Notebook = _W; ttk.Progressbar = _W
mb = types.ModuleType("tkinter.messagebox"); tk.ttk = ttk; tk.messagebox = mb
sys.modules.update({"tkinter": tk, "tkinter.ttk": ttk, "tkinter.messagebox": mb})
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
_spec = importlib.util.spec_from_file_location("app", os.path.join(HERE, "..", "Options-angel_live-ok.py"))
app = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(app)
import glass_dashboard as gd  # noqa: E402

fails = []


def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok:
        fails.append(msg)


EXP = {"NIFTY": ("NFO", "OPTIDX", ["29DEC2026", "05JAN2027", "12JAN2027"]),
       "BANKNIFTY": ("NFO", "OPTIDX", ["29DEC2026", "26JAN2027"]),
       "SENSEX": ("BFO", "OPTIDX", ["31DEC2026", "07JAN2027"]),
       "CRUDEOIL": ("MCX", "OPTFUT", ["15JAN2027", "16FEB2027"])}
rows = []
for sym, (ex, it, exps) in EXP.items():
    for e in exps:
        for ot in ("CE", "PE"):
            rows.append({"name": sym, "exch_seg": ex, "instrumenttype": it, "expiry": e, "strike": "2500000",
                         "token": f"{sym}{e}{ot}", "symbol": f"{sym}{e}25000{ot}"})
app.Session.scrip_df = pd.DataFrame(rows)
real_dt = app.datetime


def at(y, m, d, hh=10, mm=0):
    class FakeDT(real_dt):
        @classmethod
        def now(cls, tz=None):
            return real_dt(y, m, d, hh, mm)
    app.datetime = FakeDT
    return FakeDT.now()


feed = app.FeedEngine.__new__(app.FeedEngine)
want_next = {"NIFTY": "05JAN2027", "BANKNIFTY": "26JAN2027", "SENSEX": "31DEC2026", "CRUDEOIL": "15JAN2027"}
for sym in EXP:
    # 1. expiry day itself (29 Dec, in the session): the current expiry is still traded
    now = at(2026, 12, 29, 11, 0)
    cur = app.FeedEngine.upcoming_expiries(feed, sym, 1)[0]
    check(cur == EXP[sym][2][0], f"{sym}: expiry day 29 Dec 11:00 trades {cur}")
    check(not app.expiry_is_past(cur), f"{sym}: {cur} is not past on its own expiry day")
    # 2. after the close that evening: the next-day plan's contract (built for the next trading day)
    now = at(2026, 12, 29, 16, 0)
    nd = app.tcal.next_trading_day(now.date(), sym)
    nxt = app.FeedEngine.upcoming_expiries(feed, sym, 1, from_day=nd)[0]
    check(nxt == want_next[sym], f"{sym}: 29 Dec after the close, the plan for {nd} uses {nxt}")
    # 3. the next morning: the scanner's expiry list starts at the next contract
    at(2026, 12, 30, 8, 50)

    class V:
        def __init__(s, v=""): s.v = v
        def get(s): return s.v
        def set(s, v): s.v = v
    cp = types.SimpleNamespace(exchange_var=V(EXP[sym][0]), symbol_var=V(sym), expiry_var=V(EXP[sym][2][0]), next_exp_var=V(""),
                               exp_cb={}, next_exp_cb={}, _apply_expiry_gate=lambda: None, _set_status=lambda *a: None,
                               _refresh_display=lambda: None)
    app.ControlPanel._load_expiries(cp)
    check(cp.expiry_var.get() == want_next[sym] or (sym in ("SENSEX", "CRUDEOIL") and cp.expiry_var.get() == EXP[sym][2][0]),
          f"{sym}: 30 Dec morning, the scanner's current expiry is {cp.expiry_var.get()}")

# 4. the app kept running from expiry day: on 30 Dec the dashboard moves the scanner to the next expiry
at(2026, 12, 30, 8, 50)
calls = []


class V2:
    def __init__(s, v=""): s.v = v
    def get(s): return s.v
    def set(s, v): s.v = v


a = types.SimpleNamespace(expiry_var=V2("29DEC2026"), stop_feed=lambda: calls.append("stop"),
                          _load_expiries=lambda: (calls.append("load"), a.expiry_var.set("26JAN2027")))
dash = gd.GlassDashboard.__new__(gd.GlassDashboard)
dash.app = a
dash.m = types.SimpleNamespace(expiry_is_past=app.expiry_is_past, feed=types.SimpleNamespace(running=True))
dash.on_tk = lambda fn, timeout=8.0: fn()
dash._start_here = lambda: calls.append("start") or {"ok": True}
gd.time.sleep = lambda s: None
r = dash.roll_expiry()
check(r["rolled"] and r["to"] == "26JAN2027" and calls == ["stop", "load", "start"],
      f"running since expiry day: stopped, moved to 26JAN2027, started again ({calls})")
calls.clear()
r = dash.roll_expiry()
check(not r["rolled"] and not calls, "already on an open expiry: nothing happens")
at(2026, 12, 29, 14, 0)
a.expiry_var.set("29DEC2026")
r = dash.roll_expiry()
check(not r["rolled"] and not calls, "on expiry day itself: stays on 29DEC2026")
# a stopped scanner is moved but not started
at(2026, 12, 30, 8, 50)
dash.m.feed.running = False
r = dash.roll_expiry()
check(r["rolled"] and calls == ["load"], "scanner stopped: the expiry moves, nothing is started")
src = open(os.path.join(HERE, "..", "glass_server.py")).read()
check("dash.roll_expiry()" in src, "the start by itself checks the expiry every 15 s")
app.datetime = real_dt

print("\nALL PASSED" if not fails else f"\n{len(fails)} FAILED")
sys.exit(1 if fails else 0)
