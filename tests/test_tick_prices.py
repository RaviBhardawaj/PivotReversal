"""Every order price is on the exchange tick: 0.05 for NIFTY / index options, 0.10 for Crude Oil.
Covers the strategy's entry, SL and targets, the next-day plan and the order engine's prices.
Run: python3 tests/test_tick_prices.py"""
import os, sys, tempfile, importlib.util, types
from datetime import time as dtime
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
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
_src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "Options-angel_live-ok.py")
_spec = importlib.util.spec_from_file_location("app", _src); app = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(app)
import next_day_orders as ndo
from brokers import engine as E

n = 0
def check(cond, msg):
    global n
    if not cond:
        raise AssertionError(msg)
    n += 1

def on_tick(v, tk):
    return abs(v / tk - round(v / tk)) < 1e-6

# helper
check(app.tick_px(123.4567, "NIFTY", "NFO") == 123.45, "NIFTY 123.4567 -> 123.45")
check(app.tick_px(123.48, "NIFTY") == 123.5, "NIFTY 123.48 -> 123.50")
check(app.tick_px(123.4567, "CRUDEOIL", "MCX") == 123.5, "Crude 123.4567 -> 123.50")
check(app.tick_px(123.43, "CRUDEOIL") == 123.4, "Crude 123.43 -> 123.40")
check(app.tick_px(0, "NIFTY") == 0.0 and app.tick_px(None) == 0.0, "0 stays 0")

# forward-test entry: entry, SL and T1–T5 recorded on the tick
app.is_live_market_open = lambda *a, **k: True
app.eod_square_off_time = lambda *a, **k: dtime(23, 59, 59)
W = tempfile.mkdtemp()
app.BASE_DIR = W
ft = app.ForwardTestTracker(os.path.join(W, "forward_test_trades.csv"))
ft.expiry_allowed = lambda *a, **k: True
for sym, exch, tk in (("NIFTY", "NFO", 0.05), ("CRUDEOIL", "MCX", 0.10)):
    tr = ft.log_entry(sym, "CE", 25000, "BUY", 101.2345, 88.8888, 110.017, 121.333, 132.678, 143.91, 155.555,
                      exchange=exch, expiry="30DEC2026", place_order=False)
    if isinstance(tr, tuple):
        tr = tr[0]
    if not isinstance(tr, dict):
        tr = ft.active_trades.get((sym, "CE", 25000, "30DEC2026"))
    check(isinstance(tr, dict), f"{sym} trade recorded")
    for k in ("Entry_Price", "SL", "Initial_SL", "Target_1", "Target_2", "Target_3", "Target_4", "Target_5"):
        check(on_tick(float(tr[k]), tk), f"{sym} {k} {tr[k]} on tick {tk}")
    ft.set_initial_sl(tr, 90.1234)
    check(on_tick(tr["SL"], tk) and on_tick(tr["Initial_SL"], tk), f"{sym} new entry SL on tick {tr['SL']}")

# next-day plan
lv = {"opt_type": "CE", "strike": 25000, "expiry": "30DEC2026", "P": 100.123, "R1": 110.987, "R2": 117.777,
      "R3": 128.333, "S1": 90.031, "S2": 83.456, "S3": 72.219, "token": "1"}
for sym, tk in (("NIFTY", 0.05), ("CRUDEOIL", 0.10)):
    setups, _ = ndo.build_setups(sym, "2026-12-28", "30DEC2026", {"15M": {"buy_pairs": [("CE", 25000)]}},
                                 {"1": lv}, {"CE": "S2", "PE": "S1", "SELL": "OFF"})
    check(setups, f"{sym} next-day setups built")
    for su in setups:
        for k in ("entry_price", "planned_ep", "sl", "target_1", "target_2", "target_3", "target_4", "target_5"):
            check(on_tick(float(su[k]), tk), f"{sym} plan {k} {su[k]} on tick {tk}")

# order engine: SL limit price and an SL trigger on the contract's tick (Crude 0.10)
eng = E.OrderEngine.__new__(E.OrderEngine)
eng.settings = {"sl_limit_gap_pct": 1.7}
pos = {"side": "BUY", "inst": {"tick": 0.1}}
px = eng._sl_order_px(pos, 87.3)
check(on_tick(px, 0.1), f"Crude SL limit price {px} on 0.10")
pos = {"side": "BUY", "inst": {}}
px = eng._sl_order_px(pos, 87.35)
check(on_tick(px, 0.05), f"NIFTY SL limit price {px} on 0.05")

print(f"PASS {n} checks")
