"""Trailing SL on / off switch (AJ, 28 Dec: "set trailing sl on off"), Settings -> Orders.
Off by default; one file for every symbol; on = T1 -> entry, T2 -> T1, T3 -> T2, T4 -> T3 for every
trade (single lot, 5-lot, broker orders); switching on mid-trade catches up; off never loosens.
Run: python3 tests/test_trail_switch.py"""
import sys, os, types, importlib.util, tempfile, json
from datetime import datetime
tk = types.ModuleType("tkinter")
class _W:
    def __init__(s, *a, **k): pass
    def __getattr__(s, n): return lambda *a, **k: None
for n in ["Tk", "Label", "Frame", "Button", "StringVar", "BooleanVar", "IntVar", "Radiobutton", "Checkbutton",
          "Toplevel", "Entry", "Canvas", "Scrollbar", "Text", "Menu", "OptionMenu", "Spinbox", "PhotoImage", "Listbox"]:
    setattr(tk, n, _W)
ttk = types.ModuleType("tkinter.ttk"); ttk.Combobox = _W; ttk.Treeview = _W; ttk.Style = _W; ttk.Scrollbar = _W
ttk.Notebook = _W; ttk.Progressbar = _W
mb = types.ModuleType("tkinter.messagebox"); tk.ttk = ttk; tk.messagebox = mb
sys.modules.update({"tkinter": tk, "tkinter.ttk": ttk, "tkinter.messagebox": mb})
W = tempfile.mkdtemp()
os.environ["PIVOT_TRAIL_FILE"] = os.path.join(W, "trail_sl_switch.json")
_src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "Options-angel_live-ok.py")
_spec = importlib.util.spec_from_file_location("app", _src); app = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(app)
app.LOT_EXIT_LOTS, app.LOT_EXIT_FROM = 5, "2026-12-29"
fails = []
def check(ok, msg):
    print(("OK   " if ok else "FAIL ") + msg)
    if not ok:
        fails.append(msg)

def trade(action="BUY", date="2026-12-29", **kw):
    if action == "BUY":
        t = dict(Entry_Price=100.0, SL=80.0, Initial_SL=80.0, Target_1=120, Target_2=140, Target_3=160, Target_4=180, Target_5=200)
    else:
        t = dict(Entry_Price=100.0, SL=120.0, Initial_SL=120.0, Target_1=90, Target_2=80, Target_3=70, Target_4=60, Target_5=50)
    t.update(Action=action, Type="CE", Strike=26000, Symbol="NIFTY", Exchange="NFO", Date=date, Target_Hit=0,
             Trade_High=100.0, Trade_Low=100.0)
    t.update(kw)
    return t

def walk(t, pxs):
    for px in pxs:
        if t['Action'] == 'BUY':
            t['Trade_High'] = max(t['Trade_High'], px)
        else:
            t['Trade_Low'] = min(t['Trade_Low'], px)
        r = app.fwd_exit_check(t, px)
        if r[0]:
            return r
    return (False, '', 0.0)

# 0. off by default: no file, nothing trails
check(not app.trail_switch_on() and not app.trail_enabled(trade()), "no switch file: trailing is off")
t = trade(date="2026-12-28")                     # single-lot trade (before the 5-lot exit)
walk(t, (121, 141, 161, 181))
check(t["SL"] == 80.0, f"off, single lot: SL stays the LL 80 through T4 ({t['SL']})")

# 1. on: saved to the file, every exchange trails
st = app.set_trail_switch(True, now=datetime(2026, 12, 29, 10, 0))
check(json.load(open(app.TRAIL_SWITCH_FILE))["on"] is True and st["on_days"] == ["2026-12-29"], f"saved on ({st})")
check(app.trail_enabled(trade()) and app.trail_enabled(trade(Exchange="MCX", Symbol="CRUDEOIL")), "on: NIFTY and Crude trail")
t = trade(date="2026-12-28")
seen = []
for px in (121, 141, 161, 181):
    walk(t, (px,)); seen.append(t["SL"])
check(seen == [100.0, 120, 140, 160], f"on, single lot BUY: T1 -> 100, T2 -> 120, T3 -> 140, T4 -> 160 ({seen})")
c, why, pnl = walk(t, (159,))
check(c and why == "Trailing SL Hit", f"exits at the trailed SL ({why})")
t = trade("SELL", date="2026-12-28")
seen = []
for px in (89, 79, 69, 59):
    walk(t, (px,)); seen.append(t["SL"])
check(seen == [100.0, 90, 80, 70], f"on, single lot SELL: ladder down ({seen})")

# 2. on, 5-lot trade: the open lots trail; after T4 the last lot's SL is T3 (tighter than T1)
t = trade()
check(app.lot_mode(t), "5-lot trade")
seen = []
for px in (121, 141, 161, 181):
    walk(t, (px,)); seen.append(t["SL"])
check(seen == [100.0, 120, 140, 160], f"on, 5 lots: T1 -> 100, T2 -> 120, T3 -> 140, T4 -> 160 ({seen})")
c, why, pnl = walk(t, (159,))
check(c and why == "Trailing SL Hit" and abs(pnl - (20 + 40 + 60 + 80 + 59) / 5) < 0.01, f"last lot out at T3 ({why}, {pnl})")
t = trade()
walk(t, (141,))
c, why, pnl = walk(t, (119.9,))
check(c and why == "Trailing SL Hit" and abs(pnl - (20 + 40 + 19.9 * 3) / 5) < 0.01, f"5 lots, T2 then back: 3 open lots out at T1 ({pnl})")

# 3. switched on with a trade already past T2: SL catches up to T1, unless the price is back below it
app.set_trail_switch(False, now=datetime(2026, 12, 29, 10, 5))
a = trade(date="2026-12-28"); walk(a, (141, 135))
b = trade(date="2026-12-28"); walk(b, (141, 110))
check(a["SL"] == 80.0 and a["Target_Hit"] == 2, "off: past T2, SL still the LL")
app.set_trail_switch(True, now=datetime(2026, 12, 29, 10, 10))
walk(a, (135,)); walk(b, (110,))
check(a["SL"] == 120, f"switched on at 135 after T2: SL moves to T1 120 at once ({a['SL']})")
check(b["SL"] == 80.0, f"switched on at 110 (below T1): SL not moved, trails at the next target ({b['SL']})")
walk(b, (161,))
check(b["SL"] == 140, f"... then T3: SL to T2 140 ({b['SL']})")

# 4. switched off: a SL that already trailed stays, nothing trails further
st = app.set_trail_switch(False, now=datetime(2026, 12, 29, 11, 0))
walk(a, (161, 181))
check(a["SL"] == 120, f"off: the trailed SL 120 stays, no more trailing ({a['SL']})")
check(not st["on"] and app.trail_used_on("2026-12-29") and not app.trail_used_on("2026-12-30"),
      "off again: today stays marked as a trailing day (a restart keeps the trailed SLs)")

# 5. the file is read again by another engine (another symbol's process): mtime change
app._trail_cache["t"] = 0
with open(app.TRAIL_SWITCH_FILE, "w") as f:
    json.dump({"on": True}, f)
os.utime(app.TRAIL_SWITCH_FILE, (1, 1))
app._trail_cache["t"] = 0
check(app.trail_switch_on(), "a change written by another symbol's engine is picked up")

print(f"\n{'ALL OK' if not fails else str(len(fails)) + ' FAILED'}")
sys.exit(1 if fails else 0)
