"""Late START catch-up (AJ, 21 Dec): a setup that fired before the app was started is replayed
from the day's 1-minute candles and added to the live trades at its entry price (no broker
order); one that already hit its SL is booked as closed; a strike above its entry level that never
set up is added from the entry level (SL S3); one below its entry level gets nothing.
Run: python3 tests/test_catch_up.py"""
import sys, os, types, importlib.util, tempfile
from datetime import datetime
from datetime import time as dt_time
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

W = tempfile.mkdtemp()
app.ENTRY_LEVELS_FILE = os.path.join(W, "entry_levels.json")
app.set_entry_levels({"CE": "S1", "PE": "S1", "SELL": "OFF"}, save=False)
NOW = datetime(2026, 12, 21, 21, 0)
class FakeDT(datetime):
    @classmethod
    def now(cls, tz=None): return NOW
app.datetime = FakeDT
app.set_active_exchange("MCX")
os.environ["FORCE_MARKET_OPEN"] = "1"

fails = []
def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok:
        fails.append(msg)

f = app.FeedEngine()
f.forward_tracker = app.ForwardTestTracker(os.path.join(W, "ft.csv"))
f.forward_tracker.paper_only = False          # catch-up must still never place an order
orders = []
app.live_order_manager.place_order = lambda *a, **k: orders.append(a) or "ORDER"
f.exchange = "MCX"
EXP = "15JAN2027"
piv = app.calc_fib_pivots(300.0, 180.0, 240.0)     # S1 ~ 194, P 240, R1 ~ 286
S1, P = piv["S1"], piv["P"]
f.token_to_meta = {"1": {"symbol": "CRUDEOIL", "strike": 7600, "opt_type": "CE", "expiry": EXP, "token": "1"},
                   "2": {"symbol": "CRUDEOIL", "strike": 7750, "opt_type": "CE", "expiry": EXP, "token": "2"},
                   "3": {"symbol": "CRUDEOIL", "strike": 7450, "opt_type": "PE", "expiry": EXP, "token": "3"},
                   "4": {"symbol": "CRUDEOIL", "strike": 7400, "opt_type": "PE", "expiry": EXP, "token": "4"}}
for t, m in f.token_to_meta.items():
    f.strike_pivots[t] = dict(piv, token=t, opt_type=m["opt_type"], strike=m["strike"], expiry=EXP)
foc = {"all_4": [7600, 7450, 7400], "buy_pairs": [("CE", 7600), ("PE", 7450), ("PE", 7400)]}
foc1h = {"all_4": [7750], "buy_pairs": [("CE", 7750)]}
f.focus_15m, f.focus_1h = foc, foc1h
f.daily_focus = {"15M": foc, "1H": foc1h, "focus_pairs": [("CE", 7600), ("CE", 7750), ("PE", 7450), ("PE", 7400)]}

def bar(h, m, o, hi, lo, c):
    return (datetime(2026, 12, 21, h, m), o, hi, lo, c)

# 7600 CE: touches S1 at 10:05, back above -> fast reclaim BUY at S1, then runs up (still open)
up = [bar(9, 0, 230, 232, 220, 222), bar(10, 0, 222, 223, 200, 201), bar(10, 5, 201, 202, S1 - 3, S1 - 1),
      bar(10, 6, S1 - 1, S1 + 1.5, S1 - 1.5, S1 + 1), bar(10, 7, S1 + 1, S1 + 4, S1, S1 + 3)] + \
     [bar(11, i, S1 + 10 + i, S1 + 12 + i, S1 + 9 + i, S1 + 11 + i) for i in range(30)]
# 7750 CE: same entry, then falls through the LL (SL hit, already closed)
down = up[:5] + [bar(10, 30, S1 + 2, S1 + 2, S1 - 20, S1 - 18)] + [bar(11, i, S1 - 18, S1 - 17, S1 - 19, S1 - 18) for i in range(5)]
# 7450 PE: stays far above S1 all day, never sets up -> added from S1 (above entry)
flat = [bar(10, i, 260, 262, 258, 261) for i in range(30)]
# 7400 PE: stays below S1 (no sweep back up) -> nothing
low = [bar(10, i, 185, 187, 184, 186) for i in range(30)]
BARS = {7600: up, 7750: down, 7450: flat, 7400: low}
done = f.catch_up_missed_entries("CRUDEOIL", now=NOW, fetch_bars=lambda s, e, k, o, d, tok, ex: BARS[k])

by = {int(t["Strike"]): t for t in done}
check(set(by) == {7600, 7750, 7450}, f"two setups + one above-entry strike added ({sorted(by)})")
a = by.get(7450, {})
check(a.get("Entry_Price") == round(S1, 2) and a.get("SL") == piv["S3"] and a.get("Target_1") == piv["P"]
      and str(a.get("Order_ID", "")).startswith("ADDED ABOVE ENTRY") and a.get("Status") != "CLOSED",
      f"7450 PE above entry: from S1 {a.get('Entry_Price')}, SL S3 {a.get('SL')}, T1 P {a.get('Target_1')}")
check(a.get("Entry_Time", "").startswith("10:00"), f"above-entry trade starts at the first minute above entry ({a.get('Entry_Time')})")
t = by.get(7600, {})
check(t.get("Status") not in ("CLOSED",) and abs(t.get("Entry_Price", 0) - round(S1, 2)) < 0.6,
      f"7600 CE live from its entry price near S1 {S1} ({t.get('Entry_Price')}, {t.get('Status')})")
check(t.get("Entry_Time", "").startswith("10:0"), f"entry time is when the rule fired ({t.get('Entry_Time')})")
check(str(t.get("Order_ID", "")).startswith("CAUGHT UP"), "marked as caught up")
check(("CRUDEOIL", "CE", 7600, EXP) in f.forward_tracker.active_trades, "7600 CE is in the live trades")
c = by.get(7750, {})
check(c.get("Status") == "CLOSED" and "SL" in str(c.get("Exit_Reason")), f"7750 CE booked as SL hit ({c.get('Exit_Reason')})")
check(("CRUDEOIL", "CE", 7750, EXP) not in f.forward_tracker.active_trades, "7750 CE not left open")
check(not orders, "no broker order for caught-up trades")
again = f.catch_up_missed_entries("CRUDEOIL", now=NOW, fetch_bars=lambda s, e, k, o, d, tok, ex: BARS[k])
check(again == [], "a second run adds nothing")

print(f"\n{len(fails)} failure(s)" if fails else "\nall passed")
sys.exit(1 if fails else 0)
