"""Late START catch-up (AJ, 21 Dec): a setup that fired before the app was started is replayed
from the day's 1-minute candles and added to the live trades at its entry price (no broker
order); one that already hit its SL is booked as closed; a strike above its entry level that never
set up is added from the entry level (SL at the day's LL, never S3); one below its entry level gets nothing.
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

# 7600 CE: touches S1 at 10:05, back above -> fast reclaim BUY at S1, then runs up (still open)
up = [bar(9, 0, 230, 232, 220, 222), bar(10, 0, 222, 223, 200, 201), bar(10, 5, 201, 202, S1 - 3, S1 - 1),
      bar(10, 6, S1 - 1, S1 + 1.5, S1 - 1.5, S1 + 1), bar(10, 7, S1 + 1, S1 + 4, S1, S1 + 3)] + \
     [bar(11, i, S1 + 10 + i, S1 + 12 + i, S1 + 9 + i, S1 + 11 + i) for i in range(30)]
# 7750 CE: same entry, then falls through the LL (SL hit, already closed)
down = up[:5] + [bar(10, 30, S1 + 2, S1 + 2, S1 - 20, S1 - 18)] + [bar(11, i, S1 - 18, S1 - 17, S1 - 19, S1 - 18) for i in range(5)]
# 7450 PE: stays far above S1 all day, never sets up -> added from S1 (above entry), SL S3
flat = [bar(10, i, 260, 262, 258, 261) for i in range(30)]
# 7350 PE: dipped below S3 in the morning (LL), no sweep-reclaim setup, now above entry -> SL at that LL
LLV = round(piv["S3"] - 15, 2)
dip = [bar(9, 0, 240, 241, LLV, 300), bar(9, 1, 300, 302, 299, 301)] + [bar(10, i, 300, 302, 299, 301) for i in range(30)]
# 7400 PE: below S1, traded down AT S2 at 10:30 and is still above it -> added from S2
low = [bar(10, i, 185, 187, 184, 186) for i in range(30)] + [bar(10, 30, 170, 172, 165, 170)]
# 7250 PE: dipped to 180, ran above S1 at 10:05, now back below S1 (still above its LL): its trade is kept
faded = [bar(10, 0, 185, 186, 180, 185), bar(10, 5, 190, 200, 189, 199)] + [bar(10, 10 + i, 186, 187, 185, 186) for i in range(10)]
# 7300 PE: below S2 -> nothing
lower = [bar(10, i, 150, 152, 149, 151) for i in range(30)]
BARS = {7600: up, 7750: down, 7450: flat, 7400: low, 7350: dip, 7300: lower, 7250: faded}

# an earlier build booked 7350 PE above-entry with SL S3 and an SL hit: it is redone with the LL
old = f.forward_tracker.log_entry("CRUDEOIL", "PE", 7350, "BUY", round(S1, 2), piv["S3"], P, piv["R1"],
                                  token="5", exchange="MCX", expiry=EXP, place_order=False)
f.forward_tracker.manual_close("PE", 7350, piv["S3"] - 1, reason="SL Hit", expiry=EXP, symbol="CRUDEOIL")
# and an older above-entry 7450 PE still OPEN with SL S3: redone with the LL rule
old2 = f.forward_tracker.log_entry("CRUDEOIL", "PE", 7450, "BUY", round(S1, 2), piv["S3"], P, piv["R1"],
                                   token="3", exchange="MCX", expiry=EXP, place_order=False)
done = f.catch_up_missed_entries("CRUDEOIL", now=NOW, fetch_bars=lambda s, e, k, o, d, tok, ex: BARS[k])

by = {int(t["Strike"]): t for t in done}
# Crude needs a minute that really traded at the entry price, as NIFTY (AJ, 22 Dec)
check(7350 not in by, "7350 PE never traded at S1 after the first minute: no new trade")
check(old["Trade_ID"] in open(os.path.join(W, "ft.csv")).read(), "7350 PE: its old row is left as it is")
T = lambda v: round(round(v / 0.1) * 0.1, 2)      # Crude prices are on the 0.10 tick
e = by.pop(7400, {})
check(e.get("Entry_Price") == T(piv["S2"]) and e.get("Target_1") == T(S1) and e.get("Status") != "CLOSED"
      and e.get("Entry_Time", "").startswith("10:30") and e.get("Initial_SL") == 165,
      f"7400 PE below S1 but above S2: added from S2 {e.get('Entry_Price')}, T1 S1 {e.get('Target_1')}")
live = {t.get("Trade_ID"): t for t in f.forward_tracker.get_active_trades()}
a = live.get(old2["Trade_ID"], {})
check(a.get("Status") == "ACTIVE" and a.get("Initial_SL") == T(T(S1) * 0.9),
      f"open 7450 PE with SL S3 KEPT open, only its SL fixed (never below entry: 10% under entry) ({a.get('Initial_SL')}, {a.get('SL')})")
check(not any(_safe(t.get("Initial_SL")) == piv["S3"] for t in live.values()), "no live trade has SL S3")
g = by.pop(7250, {})
check(not g, f"7250 PE now runs above S2 but never traded at S2: no trade at a price it never had ({g.get('Entry_Price')})")
check(set(by) == {7600, 7750}, f"two setups added; 7450 open trade kept, not re-added ({sorted(by)})")
t = by.get(7600, {})
check(t.get("Status") not in ("CLOSED",) and round(S1, 2) - 0.05 <= t.get("Entry_Price", 0) <= S1 * 1.01 + 0.05,   # the traded price at the fire (29 Dec)
      f"7600 CE live from its entry price near S1 {S1} ({t.get('Entry_Price')}, {t.get('Status')})")
check(t.get("Entry_Time", "").startswith("10:0"), f"entry time is when the rule fired ({t.get('Entry_Time')})")
check(str(t.get("Order_ID", "")).startswith("CAUGHT UP"), "marked as caught up")
check(("CRUDEOIL", "CE", 7600, EXP) in f.forward_tracker.active_trades, "7600 CE is in the live trades")
c = by.get(7750, {})
check(c.get("Status") == "CLOSED" and "SL" in str(c.get("Exit_Reason")), f"7750 CE booked as SL hit ({c.get('Exit_Reason')})")
check(("CRUDEOIL", "CE", 7750, EXP) not in f.forward_tracker.active_trades, "7750 CE not left open")
check(not orders, "no broker order for caught-up trades")
# HH shown for a trade is the high AFTER entry, not the strike's day high before it
tr = f.forward_tracker.active_trades[("CRUDEOIL", "CE", 7600, EXP)]
st_hh = app.StrategyStrikeState("CE", 7600, expiry=EXP, mode="BUY"); st_hh.day_high = 999.0
hh = app.post_entry_extreme(f.forward_tracker, st_hh, "BUY", "CRUDEOIL", "CE", 7600, EXP)
check(hh == round(tr["Trade_High"], 2) and hh < 300, f"HH after entry {hh} (trade high), not the day high 999")
check(app.post_entry_extreme(f.forward_tracker, st_hh, "BUY", "CRUDEOIL", "PE", 7300, EXP) == 0.0,
      "no trade: HH stays the day high (0 from the helper)")
# an open BUY with a first SL tighter than the whole LL (day low before entry) is widened at START
tr7600 = f.forward_tracker.active_trades[("CRUDEOIL", "CE", 7600, EXP)]
want_ll = min(b[3] for b in up[:4])
tr7600["Initial_SL"] = tr7600["SL"] = round(want_ll + 2, 2); tr7600["Target_Hit"] = 0
f.catch_up_missed_entries("CRUDEOIL", now=NOW, fetch_bars=lambda s, e, k, o, d, tok, ex: BARS[k])
check(tr7600["Initial_SL"] == T(want_ll) and tr7600["SL"] == T(want_ll),
      f"open 7600 CE: first SL widened to the whole LL {want_ll:.2f} ({tr7600['Initial_SL']})")
again = f.catch_up_missed_entries("CRUDEOIL", now=NOW, fetch_bars=lambda s, e, k, o, d, tok, ex: BARS[k])
check(again == [], "a second run adds nothing")

print(f"\n{len(fails)} failure(s)" if fails else "\nall passed")
sys.exit(1 if fails else 0)
