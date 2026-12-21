"""MCX Crude Oil options run the NIFTY strategy on MCX's own clock: session 09:00-23:30
(23:55 in the US winter), square-off 30 minutes before the close, next-session levels and orders
a few minutes after the close, MCX segments for Dhan / XTS, the 0.10 price tick, and order
quantity in lots.
Run: python3 tests/test_crude_mcx.py"""
import os, sys, types, importlib.util
from datetime import datetime, date
from datetime import time as dt_time

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

# tkinter is stubbed so the app module loads without a display
tk = types.ModuleType("tkinter")
class _W:
    def __init__(s, *a, **k): pass
    def __getattr__(s, n): return lambda *a, **k: None
for n in ["Tk", "Label", "Frame", "Button", "StringVar", "BooleanVar", "IntVar", "Radiobutton", "Checkbutton",
          "Toplevel", "Entry", "Canvas", "Scrollbar", "Text", "Menu", "OptionMenu", "Spinbox", "PhotoImage", "Listbox"]:
    setattr(tk, n, _W)
ttk = types.ModuleType("tkinter.ttk"); ttk.Combobox = _W; ttk.Treeview = _W; ttk.Style = _W; ttk.Scrollbar = _W
ttk.Notebook = _W; ttk.Progressbar = _W
mb = types.ModuleType("tkinter.messagebox")
tk.ttk = ttk; tk.messagebox = mb
sys.modules.update({"tkinter": tk, "tkinter.ttk": ttk, "tkinter.messagebox": mb})

_spec = importlib.util.spec_from_file_location("app", os.path.join(ROOT, "Options-angel_live-ok.py"))
app = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(app)
import trading_calendar as tcal
from brokers import engine as eng
from brokers.base import tick_round, inst_tick
from brokers import dhan as dh, xts

fails = []
def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok:
        fails.append(msg)

WINTER = date(2026, 12, 21)      # Monday, US on winter time -> MCX closes 23:55
SUMMER = date(2026, 7, 20)       # Monday, US on summer time -> MCX closes 23:30

# ── calendar ──
check(tcal.exchange_of("CRUDEOIL") == "MCX" and tcal.exchange_of("MCX") == "MCX"
      and tcal.exchange_of("NFO") == "NSE", "CRUDEOIL / MCX map to the MCX calendar")
check(tcal.session_times("CRUDEOIL", WINTER) == (dt_time(9, 0), dt_time(23, 55)), "MCX winter session 09:00-23:55")
check(tcal.session_times("CRUDEOIL", SUMMER) == (dt_time(9, 0), dt_time(23, 30)), "MCX summer session 09:00-23:30")
check(tcal.session_times("NIFTY", WINTER) == (dt_time(9, 15), dt_time(15, 30)), "NIFTY session unchanged")
check(tcal.next_day_build_time("NIFTY") == dt_time(15, 45), "NIFTY next-day build stays 15:45")
check(tcal.levels_roll_time("CRUDEOIL", WINTER) == dt_time(23, 57)
      and tcal.next_day_build_time("CRUDEOIL", WINTER) == dt_time(23, 58),
      "Crude roll / build stay before midnight (23:57 / 23:58)")
check(not tcal.is_next_day_build_time(datetime(2026, 12, 21, 21, 0), "CRUDEOIL"),
      "Crude: no next-day build at 21:00 (still trading)")
check(tcal.is_next_day_build_time(datetime(2026, 12, 21, 23, 58), "CRUDEOIL"),
      "Crude: next-day build at 23:58")
check(not tcal.is_next_day_build_time(datetime(2026, 12, 22, 0, 30), "CRUDEOIL"),
      "Crude: no build after midnight before the session (the levels are already for today)")
check(tcal.session_date(datetime(2026, 12, 21, 21, 0), "CRUDEOIL") == date(2026, 12, 21),
      "Crude session at 21:00 is today (NIFTY has rolled already)")
check(tcal.session_date(datetime(2026, 12, 21, 21, 0), "NIFTY") == date(2026, 12, 22), "NIFTY rolled at 21:00")
check(tcal.session_date(datetime(2026, 12, 24, 23, 59), "CRUDEOIL") == date(2026, 12, 28),
      "Crude after Thursday 24 Dec close: next session Monday 28 Dec (25 Dec holiday)")

# ── app session clock follows the active exchange ──
app.set_active_exchange("MCX")
st = app.session_times(day=WINTER)
check(st["open"] == dt_time(9, 0) and st["close"] == dt_time(23, 55) and st["square_off"] == dt_time(23, 25),
      f"MCX clock: open 09:00, close 23:55, square-off 23:25 ({st})")
check(app.is_live_market_open(datetime(2026, 12, 21, 21, 0)), "MCX open at 21:00")
check(not app.is_live_market_open(datetime(2026, 12, 21, 8, 55)), "MCX closed before 09:00")
check(tcal.exchange_of(None) == "MCX", "calendar default follows the Crude instance")
app.set_active_exchange("NFO")
check(not app.is_live_market_open(datetime(2026, 12, 21, 21, 0)), "NFO closed at 21:00")
check(app.eod_square_off_time() == dt_time(15, 0), "NFO square-off stays 15:00")
check(tcal.exchange_of(None) == "NSE", "calendar default back to NSE")

# square-off replay uses the instance's square-off time
app.set_active_exchange("MCX")
tr = {"Date": "2026-12-21", "Entry_Time": "21:00:00", "Action": "BUY", "Entry_Price": 100.0, "SL": 80.0,
      "T1": 150.0, "T2": 160.0, "T3": 170.0, "T4": 180.0, "T5": 190.0}
bars = [(datetime(2026, 12, 21, 21, m), 101.0, 102.0, 100.5, 101.5) for m in range(1, 59)] + \
       [(datetime(2026, 12, 21, 23, 25), 103.0, 104.0, 102.0, 103.5)]
r = app.replay_trade_bars(dict(tr), bars)
check(bool(r) and "23:25" in str(r), f"Crude trade replay squares off at 23:25 ({r})")
app.set_active_exchange("NFO")

# ── brokers ──
check(dh._SEG.get("MCX") == "MCX_COMM" and xts._SEG.get("MCX") == "MCXFO", "Dhan / XTS MCX segments")
check(inst_tick({"tick": 0.1}) == 0.1 and inst_tick({}) == 0.05, "price tick from the instrument")
check(tick_round(123.47, 0.1) == 123.5, "Crude price rounds to 0.10")
mcx = {"exchange": "MCX", "lot_size": 100}
nfo = {"exchange": "NFO", "lot_size": 65}
check(eng.order_qty(mcx, 2) == 2 and eng.qty_multiplier(mcx) == 100, "MCX quantity in lots, P&L x100")
check(eng.order_qty(nfo, 2) == 130 and eng.qty_multiplier(nfo) == 1, "NFO quantity in units")
check(eng.filled_in_order_units({"qty": 2, "mult": 100}, 200) == 2, "MCX fill reported in units maps back to lots")
check(eng.filled_in_order_units({"qty": 130, "mult": 1}, 130) == 130, "NFO fill unchanged")
os.environ["MCX_QTY_IN_UNITS"] = "1"
check(eng.order_qty(mcx, 2) == 200 and eng.qty_multiplier(mcx) == 1, "MCX_QTY_IN_UNITS=1 sends units")
del os.environ["MCX_QTY_IN_UNITS"]
e = eng.OrderEngine(app.DATA_DIR, start_threads=False, entry_cutoff=lambda: dt_time(23, 25))
check(e.entry_cutoff() == dt_time(23, 25), "order engine entry cutoff follows the exchange")

print(f"\n{len(fails)} failure(s)" if fails else "\nall passed")
sys.exit(1 if fails else 0)
