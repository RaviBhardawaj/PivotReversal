"""Levels on each contract's own price tick (AJ, 28 Dec: "in fut or other symbol use tick price").
The pivots are worked out exactly (as TradingView draws them) and the levels the app shows, checks,
records and orders are those pivots on the contract's tick, taken from the instrument list.
Run: python3 tests/test_tick_levels.py"""
import os, sys, tempfile, importlib.util, types
from datetime import time as dtime, datetime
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
import pandas as pd

def on_tick(v, t):
    return abs(v / t - round(v / t)) < 1e-6

# Angel instrument list: tick_size in paise
app.Session.scrip_df = pd.DataFrame([
    {"token": "111", "symbol": "NIFTY29DEC2625000CE", "exch_seg": "NFO", "lotsize": "75", "tick_size": "5.000000"},
    {"token": "222", "symbol": "CRUDEOIL19JAN276000CE", "exch_seg": "MCX", "lotsize": "100", "tick_size": "10.000000"},
    {"token": "333", "symbol": "IDEA29DEC26FUT", "exch_seg": "NFO", "lotsize": "1", "tick_size": "1.000000"},
    {"token": "444", "symbol": "NIFTY29DEC26FUT", "exch_seg": "NFO", "lotsize": "75", "tick_size": "10.000000"},
])

# 1. each contract's tick from the list; unknown tokens fall back to 0.05 / Crude 0.10
assert app.contract_tick("111") == 0.05 and app.contract_tick("222") == 0.10
assert app.contract_tick("333") == 0.01 and app.contract_tick("444") == 0.10
assert app.contract_tick("999", "NIFTY", "NFO") == 0.05 and app.contract_tick("", "CRUDEOIL", "MCX") == 0.10
print("1 tick per contract from the instrument list (0.05, 0.10, 0.01): OK")

# 2. levels on the tick, the exact ones kept under 'raw'; rounding twice changes nothing
piv = app.calc_fib_pivots(25400.0, 25100.0, 25368.0)
lv = app.tick_levels(piv, 0.10)
assert lv["raw"] == {k: piv[k] for k in app.PIVOT_KEYS} and lv["tick"] == 0.10
for k in app.PIVOT_KEYS:
    assert on_tick(lv[k], 0.10) and abs(lv[k] - piv[k]) <= 0.05 + 1e-9, (k, lv[k], piv[k])
assert app.tick_levels(lv, 0.10) == lv
print("2 levels rounded to the nearest tick (at most half a tick away), exact levels kept: OK", {k: lv[k] for k in ("S1", "P", "R1")})

# 3. the strike levels the scanner keeps (screen + entry / SL / target checks) are on the tick
f = app.FeedEngine()
f.exchange = "MCX"
s_info = {"token": "222", "symbol": "CRUDEOIL19JAN276000CE", "opt_type": "CE", "strike": 6000, "expiry": "19JAN2027",
          **app.calc_fib_pivots(123.47, 98.11, 110.03)}
f._store_strike_pivot(s_info, "19JAN2027")
for key in ("222", ("CE", 6000, "19JAN2027"), ("CE", 6000)):
    sp = f.strike_pivots[key]
    assert all(on_tick(sp[k], 0.10) for k in app.PIVOT_KEYS), sp
    assert sp["raw"]["S1"] == s_info["S1"]
print("3 scanner levels for each strike on its tick: OK")

# 4. the trade record (and so the order) uses the contract's tick, by token
app.is_live_market_open = lambda *a, **k: True
app.eod_square_off_time = lambda *a, **k: dtime(23, 59, 59)
W = tempfile.mkdtemp(); app.BASE_DIR = W
ft = app.ForwardTestTracker(os.path.join(W, "forward_test_trades.csv"))
ft.expiry_allowed = lambda *a, **k: True
for tok, sym, t in (("444", "NIFTY", 0.10), ("333", "IDEA", 0.01), ("111", "NIFTY", 0.05)):
    tr = ft.log_entry(sym, "CE", 25000 + int(tok), "BUY", 101.2345, 88.8888, 110.017, 121.333, 132.678, 143.91, 155.555,
                      token=tok, exchange="NFO", expiry="29DEC2026", place_order=False)
    tr = tr[0] if isinstance(tr, tuple) else tr
    if not isinstance(tr, dict):
        tr = ft.active_trades.get((sym, "CE", 25000 + int(tok), "29DEC2026"))
    assert isinstance(tr, dict), tok
    for k in ("Entry_Price", "SL", "Target_1", "Target_2", "Target_5"):
        assert on_tick(float(tr[k]), t), (tok, k, tr[k], t)
    inst = app.LiveOrderManager.instrument_for({"Token": tok, "Symbol": sym, "Exchange": "NFO"}) if hasattr(app, "LiveOrderManager") else {"tick": t}
    assert abs(float(inst.get("tick") or 0) - t) < 1e-9, (tok, inst)
print("4 trade record and order ticket on the contract's tick (0.10 / 0.01 / 0.05): OK")

# 5. Dhan's instrument list: SEM_TICK_SIZE (paise) is read, and a Dhan order uses Dhan's tick
from brokers import dhan as D
from brokers.base import inst_tick, tick_round
def _offline(*a, **k):
    raise OSError("offline test")
D.requests = types.SimpleNamespace(get=_offline, Session=D.requests.Session)     # no download: the small list below is used
assert D.dhan_tick("5.0000") == 0.05 and D.dhan_tick("10.0000") == 0.10 and D.dhan_tick("") == 0.0 and D.dhan_tick("0.05") == 0.05
tmp = tempfile.mkdtemp()
with open(os.path.join(tmp, "dhan_scrip_cache.csv"), "w") as fh:
    fh.write("SEM_EXM_EXCH_ID,SEM_SEGMENT,SEM_SMST_SECURITY_ID,SEM_INSTRUMENT_NAME,SEM_EXPIRY_CODE,SEM_TRADING_SYMBOL,SEM_LOT_UNITS,SEM_CUSTOM_SYMBOL,SEM_EXPIRY_DATE,SEM_STRIKE_PRICE,SEM_OPTION_TYPE,SEM_TICK_SIZE,SEM_EXPIRY_FLAG,SEM_EXCH_INSTRUMENT_TYPE,SEM_SERIES,SM_SYMBOL_NAME\n")
    fh.write("MCX,M,77777,OPTFUT,0,CRUDEOIL-Jan2027-6000-CE,100.0,x,2027-01-19 23:30:00,6000.00000,CE,10.0000,M,OP,NA,\n")
    fh.write("NSE,D,45678,OPTIDX,0,NIFTY-Dec2026-25000-CE,75.0,x,2026-12-29 14:30:00,25000.00000,CE,5.0000,W,OP,NA,\n")
d = D.DhanAdapter({"DHAN_CLIENT_ID": "1", "DHAN_ACCESS_TOKEN": "t"}, log=lambda *a: None, cache_dir=tmp)
r = d.resolve({"symbol": "CRUDEOIL", "expiry": "19JAN2027", "strike": 6000, "opt_type": "CE", "exchange": "MCX", "tsym": "x"})
assert r["inst_id"] == "77777" and r["tick"] == 0.10 and tick_round(101.23, inst_tick(r)) == 101.2, r
r = d.resolve({"symbol": "NIFTY", "expiry": "29DEC2026", "strike": 25000, "opt_type": "CE", "exchange": "NFO", "tsym": "x"})
assert r["tick"] == 0.05, r
print("5 Dhan instrument list tick read (5.0 = 0.05, 10.0 = 0.10), Dhan orders on it: OK")

# 6. futures watchlist: levels on the future's tick; setup prices turned back land on the tick
import futures_lab as FL
row = FL.FutureRow.__new__(FL.FutureRow)
row.m, row.c = app, {"tick": 0.10}
row.set_levels(piv, "RANGE")
assert all(on_tick(row.piv[k], 0.10) for k in app.PIVOT_KEYS), row.piv
assert row.raw == piv and on_tick(row.off, 0.10), row.off
assert on_tick(row.to_price(row.to_setup(row.piv["S1"]) * 1.0123), 0.10)
assert abs(row.to_price(row.tpiv["S1"]) - row.piv["S1"]) < 1e-9
row.set_levels(piv, "PRICE")
assert row.off == 0.0 and row.tpiv["S1"] == row.piv["S1"]
print("6 futures levels on the future's tick (offset a whole number of ticks): OK")
print("TICK LEVEL TESTS PASSED")
