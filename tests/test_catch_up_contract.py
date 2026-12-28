"""Late START catch-up (AJ, 21 Dec): a setup that fired before the app was started is replayed
from the day's 1-minute candles and added to the live trades at its entry price (no broker
order); one that already hit its SL is booked as closed; a strike above its entry level that never
set up is added from the entry level (SL at the day's LL, never S3); one below its entry level gets nothing.
Run: python3 tests/test_catch_up_contract.py"""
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
                   "4": {"symbol": "CRUDEOIL", "strike": 7400, "opt_type": "PE", "expiry": EXP, "token": "4"},
                   "5": {"symbol": "CRUDEOIL", "strike": 7350, "opt_type": "PE", "expiry": EXP, "token": "5"},
                   "6": {"symbol": "CRUDEOIL", "strike": 7300, "opt_type": "PE", "expiry": EXP, "token": "6"},
                   "7": {"symbol": "CRUDEOIL", "strike": 7250, "opt_type": "PE", "expiry": EXP, "token": "7"}}
for t, m in f.token_to_meta.items():
    f.strike_pivots[t] = dict(piv, token=t, opt_type=m["opt_type"], strike=m["strike"], expiry=EXP)
foc = {"all_4": [7600, 7450, 7400, 7350, 7300, 7250], "buy_pairs": [("CE", 7600), ("PE", 7450), ("PE", 7400), ("PE", 7350), ("PE", 7300), ("PE", 7250)]}
foc1h = {"all_4": [7750], "buy_pairs": [("CE", 7750)]}
f.focus_15m, f.focus_1h = foc, foc1h
f.daily_focus = {"15M": foc, "1H": foc1h, "focus_pairs": [("CE", 7600), ("CE", 7750), ("PE", 7450), ("PE", 7400), ("PE", 7350), ("PE", 7300), ("PE", 7250)]}

def _safe(x):
    try: return float(x)
    except Exception: return 0.0

def bar(h, m, o, hi, lo, c):
    return (datetime(2026, 12, 21, h, m), o, hi, lo, c)


up = [bar(9, 0, 230, 232, 220, 222), bar(10, 0, 222, 223, 200, 201), bar(10, 5, 201, 202, S1 - 3, S1 - 1),
      bar(10, 6, S1 - 1, S1 + 1.5, S1 - 1.5, S1 + 1), bar(10, 7, S1 + 1, S1 + 4, S1, S1 + 3)] + \
     [bar(11, i, S1 + 10 + i, S1 + 12 + i, S1 + 9 + i, S1 + 11 + i) for i in range(30)]
flat = [bar(10, i, 260, 262, 258, 261) for i in range(30)]
fb = lambda s, e, k, o, d, tok, ex: up if k == 7550 else flat
# not on the watchlist, no levels in the app: levels given by hand (P + S1)
r = f.catch_up_contract("CRUDEOIL", "CE", 7550, EXP, levels={"P": P, "S1": S1}, now=NOW, fetch_bars=fb)
check(r["result"] == "added" and abs(r["trade"]["Entry_Price"] - round(S1, 2)) < 0.6, f"7550 CE caught up by hand: {r}")
check(str(f.forward_tracker.active_trades and [t for t in f.forward_tracker.get_active_trades() if int(float(t["Strike"])) == 7550][0].get("Order_ID")).startswith("CAUGHT UP"), "marked CAUGHT UP")
check(not orders, "no broker order")
r2 = f.catch_up_contract("CRUDEOIL", "CE", 7550, EXP, levels={"P": P, "S1": S1}, now=NOW, fetch_bars=fb)
check(r2["result"] == "skip", f"asked again: not added twice ({r2})")
r3 = f.catch_up_contract("CRUDEOIL", "CE", 7900, EXP, levels={"P": P, "S1": S1}, now=NOW, fetch_bars=fb)
check(r3["result"] == "none" and "no setup fired" in r3["why"], f"never at S1: no trade, reason given ({r3['why'][:80]})")
r4 = f.catch_up_contract("CRUDEOIL", "CE", 7950, EXP, now=NOW, fetch_bars=fb)
check(r4["result"] == "skip" and "no levels" in r4["why"], "no levels and none given: skipped with the reason")
print("PASS" if not fails else f"FAIL {fails}")
sys.exit(1 if fails else 0)
