"""The trading rules the app launches with (22 Dec 2026), checked in one place:
- BUY SL = the LL of today's traded prices, never S3; 10% under the entry when there is no LL.
- No trade trails (28 Dec), paper or with a broker order: the SL stays the LL / HH.
- NIFTY squares off at 15:00; Crude 30 minutes before its close.
Detailed cases are in test_nifty_sl_rules.py, test_trailing_sl.py and test_catch_up.py.
Run: python3 tests/test_launch_rules.py"""
import importlib.util
import os
import sys
import types


class _W:
    def __init__(s, *a, **k): pass
    def __getattr__(s, n): return lambda *a, **k: None


tk = types.ModuleType("tkinter")
for n in ["Tk", "Label", "Frame", "Button", "StringVar", "BooleanVar", "IntVar", "Radiobutton", "Checkbutton",
          "Toplevel", "Entry", "Canvas", "Scrollbar", "Text", "Menu", "OptionMenu", "Spinbox", "PhotoImage", "Listbox"]:
    setattr(tk, n, _W)
ttk = types.ModuleType("tkinter.ttk")
for n in ["Combobox", "Treeview", "Style", "Scrollbar", "Notebook", "Progressbar"]:
    setattr(ttk, n, _W)
mb = types.ModuleType("tkinter.messagebox")
tk.ttk, tk.messagebox = ttk, mb
sys.modules.update({"tkinter": tk, "tkinter.ttk": ttk, "tkinter.messagebox": mb})
_src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "Options-angel_live-ok.py")
_spec = importlib.util.spec_from_file_location("app", _src)
app = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(app)
app.LOT_EXIT_LOTS = 1   # these cases cover the single-lot exit (old trades, broker orders); the 5-lot exit: test_lot_exit.py

fails = []


def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok:
        fails.append(msg)


piv = app.calc_fib_pivots(300.0, 180.0, 240.0)
S3 = round(piv["S3"], 2)

# SL = LL of the traded prices, never S3
bars = [(None, 240, 241, 150.0, 200), (None, 200, 230, 190, 225)]
sl = app.above_entry_sl(bars, 1, entry=210.0, s3=S3)
check(sl == 150.0 and sl != S3, f"SL is the LL 150 of the traded prices, not S3 {S3} (got {sl})")

# no LL under the entry: 10% below the entry
never_below = [(None, 300, 302, 299, 301)] * 5
check(app.above_entry_sl(never_below, 4, entry=200.0, s3=S3) == 180.0,
      "no LL under the entry: SL 10% under it (200 -> 180)")

# no trailing since 28 Dec, paper trades and real broker orders alike
check(app.TRAIL_SL_EXCHANGES == set(), f"no exchange trails paper trades ({app.TRAIL_SL_EXCHANGES})")


def trade(exchange, symbol):
    return dict(Action="BUY", Type="CE", Strike=6000, Symbol=symbol, Exchange=exchange, Entry_Price=100.0,
                SL=80.0, Initial_SL=80.0, Target_1=120, Target_2=140, Target_3=160, Target_4=180,
                Target_5=200, Target_Hit=0)


n = trade("NFO", "NIFTY")
for px in (121, 141, 161):
    app.fwd_exit_check(n, px)
check(n["SL"] == 80.0, f"NIFTY after T3: SL stays the LL 80 (got {n['SL']})")

c = trade("MCX", "CRUDEOIL")
seen = []
for px in (121, 141, 161):
    app.fwd_exit_check(c, px)
    seen.append(c["SL"])
check(seen == [80.0, 80.0, 80.0], f"Crude paper trade: SL stays the LL 80 through T3 (got {seen})")
cl = trade("MCX", "CRUDEOIL"); cl["Order_ID"] = "1234567"
seen = []
for px in (121, 141, 161):
    app.fwd_exit_check(cl, px)
    seen.append(cl["SL"])
check(seen == [80.0, 80.0, 80.0], f"Crude with a broker order: same rule, SL stays the LL 80 (got {seen})")
closed, why, _ = app.fwd_exit_check(c, 139.5)
check(not closed, f"Crude paper trade: a dip to 139.5 after T3 does not close it ({why})")
closed, why, _ = app.fwd_exit_check(cl, 139.5)
check(not closed, f"Crude with a broker order: a dip to 139.5 after T3 does not close it ({why})")

# square-off times
check(app.trade_square_off_time({"Exchange": "NFO", "Symbol": "NIFTY", "Date": "2026-12-21"}).strftime("%H:%M") == "15:00",
      "NIFTY squares off at 15:00")
mcx = app.trade_square_off_time({"Exchange": "MCX", "Symbol": "CRUDEOIL", "Date": "2026-12-21"}).strftime("%H:%M")
check(mcx in ("23:00", "23:25"), f"Crude squares off 30 min before its close ({mcx})")

print(f"\n{len(fails)} failure(s)" if fails else "\nall passed")
sys.exit(1 if fails else 0)
