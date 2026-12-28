"""Crude keeps the LL as SL until the LL, Target 5 or the square-off (AJ, 28 Dec: "open till target 5
hit"). Today's trades closed by a trailed SL are walked again from the candles: open again, or closed
at whichever came first; a restart keeps the result; a trade with a broker order is left alone.
Run: python3 tests/test_redo_exits.py"""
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
app.LOT_EXIT_LOTS = 1   # these cases cover the single-lot exit (old trades, broker orders); the 5-lot exit: test_lot_exit.py

W = tempfile.mkdtemp()
app.DATA_DIR = W
app.ENTRY_LEVELS_FILE = os.path.join(W, "entry_levels.json")
app.set_entry_levels({"CE": "S1", "PE": "S1", "SELL": "OFF"}, save=False)
NOW = datetime(2026, 12, 21, 16, 0)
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
f.exchange = "MCX"
f.token_to_meta = {}
EXP = "15JAN2027"
tr = f.forward_tracker

def bar(h, m, o, hi, lo, c):
    return (datetime(2026, 12, 21, h, m), o, hi, lo, c)

def add(stk, entry, sl, tg, et, exit_px, exit_t, oid=None):
    t = tr.log_entry("CRUDEOIL", "CE", stk, "BUY", entry, sl, *tg, timeframe="15M Intraday", token="",
                     exchange="MCX", expiry=EXP, place_order=False)
    assert t, "log_entry refused"
    t["Entry_Time"] = et
    if oid:
        t["Order_ID"] = oid
    t.update({"SL": entry, "Target_Hit": 1, "Trade_High": tg[0] + 1, "Exit_Price": exit_px, "Exit_Time": exit_t,
              "Exit_Reason": "Trailing SL Hit", "PnL_Pts": round(exit_px - entry, 2), "Live_PnL": 0, "Status": "CLOSED"})
    tr.close_replayed(t)
    return t

# 7550: up from 239.73 through T1 / T2, a dip to 283.7 (the old trailing exit), never at the LL 237.30 or T5
b7550 = [bar(9, m, 240, 241, 238, 240) for m in range(0, 4)] + \
        [bar(9 + (m // 60), m % 60, 240 + m * 0.2, 241 + m * 0.2, 239 + m * 0.2, 240.5 + m * 0.2) for m in range(4, 240)] + \
        [bar(13, m, 285, 286, 283.0, 284) for m in range(0, 30)] + [bar(13, m, 287, 289, 286, 288) for m in range(30, 59)]
TG1 = [261.70, 286.0, 300.0, 330.0, 360.0]
add(7550, 239.73, 237.30, TG1, "09:03:00", 283.7, "13:00:00",
    oid="CAUGHT UP: entry 09:03 before START (rule replay of 1-min candles, no broker order)")
# 7600: goes on to T5 after its trailing exit
b7600 = [bar(9, m, 215, 216, 213, 215) for m in range(0, 4)] + \
        [bar(9 + (m // 60), m % 60, 215 + m * 0.6, 216 + m * 0.6, 214.5 + m * 0.6, 215.5 + m * 0.6) for m in range(4, 300)]
TG2 = [240.0, 260.0, 280.0, 320.0, 350.0]
add(7600, 214.26, 212.0, TG2, "09:02:00", 256.3, "10:30:00")
# 7800: falls through its LL after the trailing exit
b7800 = [bar(9, m, 144, 145, 142, 144) for m in range(0, 5)] + [bar(10, m, 160, 170, 158, 165) for m in range(0, 30)] + \
        [bar(11, m, 150 - m, 151 - m, 149 - m, 150 - m) for m in range(0, 20)]
TG3 = [160.0, 175.0, 190.0, 210.0, 230.0]
add(7800, 143.01, 141.5, TG3, "09:04:00", 175.8, "10:20:00")
# 7650: a real broker order: left as it is
add(7650, 200.0, 190.0, TG2, "09:05:00", 230.0, "10:00:00", oid="DHAN123")
bars = {7550: b7550, 7600: b7600, 7800: b7800, 7650: b7600}
fb = lambda s, e, k, o, d, tok, ex: bars[int(k)]

res = {int(r["contract"].split()[2]): r for r in f.redo_exits_ll("CRUDEOIL", now=NOW, fetch_bars=fb)}
for k, r in sorted(res.items()):
    print("    ", k, r["result"], r["why"])
check(res[7550]["result"] == "open", f"7550: never at the LL or T5 -> open again ({res[7550]['why']})")
act = {int(float(t["Strike"])): t for t in tr.get_active_trades()}
check(7550 in act and abs(float(act[7550]["SL"]) - 237.30) < 0.01, f"7550 live with the LL SL 237.30 ({act.get(7550, {}).get('SL')})")
check(7550 in act and int(act[7550].get("Target_Hit", 0)) >= 2, f"7550: targets reached are kept ({act.get(7550, {}).get('Target_Hit')})")
check(res[7600]["result"] == "closed" and "Target 5" in res[7600]["why"], f"7600: closed at Target 5 ({res[7600]['why']})")
check(res[7800]["result"] == "closed" and "SL Hit" in res[7800]["why"] and "141.5" in res[7800]["why"],
      f"7800: closed at its LL 141.5 when it fell through ({res[7800]['why']})")
check(res[7650]["result"] == "skip", f"7650 with a broker order: left alone ({res[7650]['why']})")
closed = {int(float(c["Strike"])): c for c in tr._today_closed()}
check(7600 in closed and "Target 5" in str(closed[7600].get("Exit_Reason")), "7600 still shows in today's closed trades (T5)")
check(7550 not in closed, "7550 is not in the closed trades any more")
rep = open(os.path.join(app.DATA_DIR, "replaced_exits.csv")).read()
check("Trailing SL Hit" in rep and "283.7" in rep, "the replaced trailing exits are kept in replaced_exits.csv")

# restart: a new tracker from the same file
tr2 = app.ForwardTestTracker(os.path.join(W, "ft.csv"))
act2 = {int(float(t["Strike"])): t for t in tr2.get_active_trades()}
check(7550 in act2 and abs(float(act2[7550]["SL"]) - 237.30) < 0.01, f"after a restart 7550 is still live with SL 237.30 ({act2.get(7550, {}).get('SL')})")
check(7600 not in act2 and 7800 not in act2, "after a restart 7600 / 7800 stay closed")
# the live rule from here: a dip to 270 (above the LL) does not close it, the LL does
t = act2[7550]
c1, why1, _ = app.fwd_exit_check(t, 270.0)
c2, why2, _ = app.fwd_exit_check(t, 237.0)
check(not c1 and c2 and why2 == "SL Hit", f"live: 270 keeps it open, 237 closes it at the LL ({why1!r} / {why2!r})")
# run again: nothing changes twice
f.forward_tracker = tr2
again = f.redo_exits_ll("CRUDEOIL", now=NOW, fetch_bars=fb)
check(all(r["result"] in ("same", "open", "skip") for r in again), f"a second run changes nothing closed ({[r['result'] for r in again]})")

# a real broker position open at install: its trailed SL is kept (never loosened to the LL), no more trailing
import json
W2 = tempfile.mkdtemp()
ft2 = os.path.join(W2, "ft.csv")
tr3 = app.ForwardTestTracker(ft2)
tl = tr3.log_entry("CRUDEOIL", "CE", 7700, "BUY", 100.0, 80.0, 120, 140, 160, 180, 200, timeframe="15M Intraday",
                   token="", exchange="MCX", expiry=EXP, place_order=False)
tp = tr3.log_entry("CRUDEOIL", "CE", 7750, "BUY", 100.0, 80.0, 120, 140, 160, 180, 200, timeframe="15M Intraday",
                   token="", exchange="MCX", expiry=EXP, place_order=False)
tl.update({"Order_ID": "DHAN998877", "SL": 120.0, "Target_Hit": 2})
tp.update({"Order_ID": "NO ORDER (auto-trading off)", "SL": 120.0, "Target_Hit": 2})
tr3._save_snapshot()
tr4 = app.ForwardTestTracker(ft2)
a4 = {int(float(t["Strike"])): t for t in tr4.get_active_trades()}
check(float(a4[7700]["SL"]) == 120.0, f"real position after the install: trailed SL 120 kept, not back to the LL ({a4[7700]['SL']})")
check(float(a4[7750]["SL"]) == 80.0, f"paper trade after the install: SL back to the LL 80 ({a4[7750]['SL']})")
app.fwd_exit_check(a4[7700], 165.0)
check(float(a4[7700]["SL"]) == 120.0, f"real position: T3 hit does not trail it further ({a4[7700]['SL']})")
print("PASS" if not fails else f"FAIL {fails}")
sys.exit(1 if fails else 0)
