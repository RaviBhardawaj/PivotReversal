"""Open 5-lot TEST trades show points per lot (AJ, 29 Dec: Crude's points were wrong while a trade with
a booked lot was open): (booked lot-points + open lots x the move) / 5, the same as when the trade
closes (lot_pnl), in the trade record (trade_report: day points, P&L, by setup, curve, report) and on
the screens (lotMove in glass_web/glass.js). One-lot and real LIVE broker trades keep the plain move.
Run: python3 tests/test_open_lot_points.py"""
import sys, os, types, importlib.util, tempfile, json, re, shutil, subprocess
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
app.LOT_EXIT_LOTS, app.LOT_EXIT_FROM = 5, "2026-12-29"   # the shipped rule, whatever the environment says

W = tempfile.mkdtemp()

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import trade_report as tr
app.DATA_DIR = tempfile.mkdtemp()
NOW = datetime(2026, 12, 29, 16, 52)
class FakeDT(datetime):
    @classmethod
    def now(cls, tz=None): return NOW
app.datetime = FakeDT

fails = []
def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok:
        fails.append(msg)

def crude(action, entry, ltp, targets, hits, oid="NO ORDER (TEST)", date="2026-12-29", strike=7550, typ="CE"):
    """An open Crude trade as the engine keeps it: Target_Hit, its high / low, and the lot fields of the tick."""
    buy = action == "BUY"
    t = dict(Trade_ID=f"CRUDEOIL_{typ}_{strike}_{action}", Date=date, Symbol="CRUDEOIL", Exchange="MCX", Type=typ, Strike=strike,
             Action=action, Entry_Price=entry, SL=entry - 30 if buy else entry + 20, Initial_SL=entry - 30 if buy else entry + 20,
             Target_Hit=hits, Current_Price=ltp, Order_ID=oid, Status="ACTIVE",
             Trade_High=max([entry, ltp] + list(targets[:hits])), Trade_Low=min([entry, ltp] + list(targets[:hits])),
             **{f"Target_{i + 1}": v for i, v in enumerate(targets)})
    if app.lot_mode(t):
        app.set_lot_fields(t, ltp)
        t["Live_PnL"] = t["PnL_Pts"] = t["Lot_PnL"]
    return t

def pts_open(t):
    return tr._norm(t, "ACTIVE", "CRUDEOIL", False)["pts"]

# 1. The screenshot's three open Crude trades (T1 / T2 read from the picture, so near, not exact)
sell = crude("SELL", 267.60, 235.10, [256.00, 241.00, 226.20, 211.00, 196.00], 2)     # 2 of 5 booked
want = round((267.60 - 256.00 + 267.60 - 241.00 + 3 * (267.60 - 235.10)) / 5, 2)
check(pts_open(sell) == want == 27.14, f"7550 CE SELL, 2 of 5 booked: {pts_open(sell)} per lot, not +32.50 (want {want})")
pe = crude("BUY", 208.20, 208.00, [220.00, 243.80, 260.00, 275.00, 290.00], 1, strike=7450, typ="PE")   # 1 of 5 booked
check(pts_open(pe) == round((11.80 + 4 * -0.20) / 5, 2) == 2.2, f"7450 PE BUY, 1 of 5 booked: {pts_open(pe)}, not -0.20")
pe2 = crude("BUY", 164.50, 168.30, [176.40, 190.00, 205.00, 220.00, 235.00], 0, strike=7350, typ="PE")
check(pts_open(pe2) == 3.8, f"7350 PE BUY, none booked: the plain move +3.80 ({pts_open(pe2)})")
day = round(-29.30 + pts_open(sell) + pts_open(pe) + pts_open(pe2), 2)
check(day == 3.84, f"Crude day total with the 7 closed trades (-29.30): {day}, not +6.80")

# 2. The record without the engine's lot fields (a saved snapshot): booked lots from the high / low
bare = {k: v for k, v in sell.items() if k not in ("Lots", "Lots_Open", "Booked_Pts", "Total_Pts", "Lot_PnL")}
check(pts_open(bare) == 27.14, f"no lot fields: booked lots worked out from the targets reached ({pts_open(bare)})")

# 3. One-lot trades keep their own points: a real LIVE broker order, and a trade before the 5-lot switch
live = crude("SELL", 267.60, 235.10, [256.00, 241.00, 226.20, 211.00, 196.00], 2, oid="DHAN123456")
check(pts_open(live) == 32.5, f"real LIVE broker trade: the plain move +32.50 ({pts_open(live)})")
old = crude("SELL", 267.60, 235.10, [256.00, 241.00, 226.20, 211.00, 196.00], 2, date="2026-12-28")
check(pts_open(old) == 32.5, f"trade before 29 Dec (one lot): +32.50 ({pts_open(old)})")
check(tr.open_pts(5.0, 1, 1, 0.0) == 5.0, "open_pts of one lot: the move")

# 4. No jump at the close: the open points at a price equal the points the trade closes with there
for prices, label in (([255.0, 240.0, 250.0, 287.6], "SELL: T1, T2, then the SL closes the 3 open lots"),
                      ([255.0, 240.0, 226.0, 210.5, 256.5], "SELL: T1-T4, then the last lot's SL at T1")):
    t = crude("SELL", 267.60, 267.60, [256.00, 241.00, 226.20, 211.00, 196.00], 0)
    prev = None
    for px in prices:
        before = dict(t)
        t["Trade_Low"] = min(t["Trade_Low"], px)
        closed, why, pnl = app.fwd_exit_check(t, px)
        if closed:
            snap = dict(before, Current_Price=px)
            app.set_lot_fields(snap, px)
            check(abs(pts_open(snap) - pnl) < 0.01, f"{label}: open {pts_open(snap)} at {px} == closed {pnl} ({why})")
            break
        app.set_lot_fields(t, px)
        t["Current_Price"] = px
        prev = pts_open(t)
        check(abs(prev - app.lot_pnl(t, px)[0]) < 0.01, f"  open at {px}: {prev} per lot, T{t['Target_Hit']} hit")
    else:
        check(False, f"{label}: never closed")

# 5. The screens: lotMove in glass.js gives the same per-lot points from the trade record
JS = open(os.path.join(ROOT, "glass_web", "glass.js"), encoding="utf-8").read()
fn = re.search(r"^function lotMove\(t, move\) \{.*?^\}", JS, re.S | re.M)
check(bool(fn), "glass.js has lotMove")
if fn and shutil.which("node"):
    rec = lambda t: {k: v for k, v in tr._norm(t, "ACTIVE", "CRUDEOIL", False).items() if k in ("status", "lots", "lots_open", "booked_lot_pts")}
    cases = [[rec(sell), 32.5], [rec(pe), -0.2], [rec(pe2), 3.8], [rec(live), 32.5], [None, 32.5], [dict(rec(sell), status="CLOSED"), 32.5]]
    code = fn.group(0) + f";console.log(JSON.stringify({json.dumps(cases)}.map(([t, m]) => lotMove(t, m))))"
    out = json.loads(subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True).stdout)
    check(out == [27.14, 2.2, 3.8, 32.5, 32.5, 32.5], f"screens: open rows per lot, LIVE / no record / closed unchanged ({out})")
elif fn:
    print("skip node not installed: lotMove not run")

print("FAILED: " + "; ".join(fails) if fails else "ALL OK")
sys.exit(1 if fails else 0)
