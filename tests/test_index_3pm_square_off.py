"""NSE index options square off at 3:00 PM (AJ, 29 Dec): NIFTY / BANKNIFTY / FINNIFTY / MIDCPNIFTY
CE and PE, BUY and SELL, in TEST (paper, 5-lot exit) and in LIVE (a real broker order). No new entries
from 3:00 PM. SENSEX / BANKEX, stock options, futures and MCX keep their own times.
Run: python3 tests/test_index_3pm_square_off.py"""
import sys, os, types, importlib.util, tempfile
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
os.environ.pop("INDEX_3PM_SYMBOLS", None)
_src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "Options-angel_live-ok.py")
_spec = importlib.util.spec_from_file_location("app", _src); app = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(app)
app.LOT_EXIT_LOTS, app.LOT_EXIT_FROM = 5, "2026-12-29"
app.DATA_DIR = W = tempfile.mkdtemp()
os.environ["FORCE_MARKET_OPEN"] = "1"
app.set_active_exchange("NFO")

class FakeDT(datetime):
    v = datetime(2026, 12, 29, 11, 0)
    @classmethod
    def now(cls, tz=None): return cls.v
app.datetime = FakeDT

fails = []
def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok:
        fails.append(msg)

def sq(**kw):
    t = dict(Action="BUY", Type="CE", Strike=26000, Symbol="NIFTY", Exchange="NFO", Date="2026-12-29", Order_ID="")
    t.update(kw)
    return app.trade_square_off_time(t).strftime("%H:%M")

# 1. the time per trade
for sym in ("NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY"):
    for typ in ("CE", "PE"):
        for act in ("BUY", "SELL"):
            for oid, mode in (("", "TEST"), ("DHAN123", "LIVE")):
                got = sq(Symbol=sym, Type=typ, Action=act, Order_ID=oid)
                check(got == "15:00", f"{mode} {sym} {typ} {act}: 15:00 ({got})")
check(sq(Exchange="") == "15:00", "NIFTY with no exchange on the row: 15:00")
check(sq(Type="FUT", Strike=0) == "15:25", "NIFTY future (5-lot paper): 15:25, unchanged")
check(sq(Symbol="RELIANCE") == "15:25", "stock option (5-lot paper): 15:25, unchanged")
check(sq(Symbol="SENSEX", Exchange="BFO") == "15:25", "SENSEX (BSE, 5-lot paper): unchanged")
check(sq(Symbol="CRUDEOIL", Exchange="MCX") in ("23:25", "23:50"), "Crude (MCX): unchanged")
check(sq(Date="2026-12-28") == "15:00", "an older NIFTY trade: 15:00")

# 2. the symbol list can be changed
app.INDEX_3PM_SYMBOLS = {"NIFTY", "SENSEX"}
check(sq(Symbol="SENSEX", Exchange="BFO") == "15:00", "SENSEX added to the list: 15:00")
check(sq(Symbol="BANKNIFTY") == "15:25", "BANKNIFTY taken off the list: back to 15:25")
app.INDEX_3PM_SYMBOLS = {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY"}

# 3. TEST and LIVE trades: open, then squared off at 15:00 (not before), exit order only in LIVE
sent = []
class FakeLOM:
    def exit_order(self, trade, reason, ltp): sent.append((trade.get("Symbol"), trade.get("Action"), reason, ltp))
    def __getattr__(self, n): return lambda *a, **k: None
app.live_order_manager = FakeLOM()

def run(mode):
    sent.clear()
    FakeDT.v = datetime(2026, 12, 29, 11, 0)
    tr = app.ForwardTestTracker(os.path.join(W, f"ft_{mode}.csv"))
    tr.paper_only = (mode == "TEST")
    b = tr.log_entry("NIFTY", "CE", 26000, "BUY", 100.0, 80.0, 120, 140, 160, 180, 200, token="1",
                     exchange="NFO", expiry="30DEC2026", place_order=False)
    s = tr.log_entry("BANKNIFTY", "PE", 59000, "SELL", 200.0, 230.0, 180, 160, 140, 120, 100, token="2",
                     exchange="NFO", expiry="30DEC2026", place_order=False)
    check(b is not None and s is not None, f"{mode}: BUY and SELL entries logged at 11:00")
    if mode == "LIVE":
        for t in tr.get_active_trades():
            t["Order_ID"] = "DHAN-" + t["Symbol"]       # as if the broker had filled them
    tr.update_tick("CE", 26000, 125, expiry="30DEC2026", symbol="NIFTY")
    tr.update_tick("PE", 59000, 190, expiry="30DEC2026", symbol="BANKNIFTY")
    FakeDT.v = datetime(2026, 12, 29, 14, 59, 59)
    check(tr.eod_square_off() == [] and len(tr.get_active_trades()) == 2, f"{mode}: still open at 14:59:59")
    FakeDT.v = datetime(2026, 12, 29, 15, 0, 0)
    closed = tr.eod_square_off()
    check(len(closed) == 2 and not tr.get_active_trades(), f"{mode}: both squared off at 15:00 ({len(closed)})")
    check(all("15:00" in c["Exit_Reason"] for c in closed), f"{mode}: reason says 15:00 ({[c['Exit_Reason'] for c in closed]})")
    if mode == "LIVE":
        check(sorted(x[:2] for x in sent) == [("BANKNIFTY", "SELL"), ("NIFTY", "BUY")],
              f"LIVE: a broker exit order for the BUY and the SELL ({sent})")
    else:
        check(sent == [], f"TEST: no broker order ({sent})")
    # 4. no new entries from 15:00
    n = tr.log_entry("NIFTY", "CE", 26100, "BUY", 90.0, 70.0, 110, 130, 150, 170, 190, token="3",
                     exchange="NFO", expiry="30DEC2026", place_order=False)
    check(n is None, f"{mode}: no new entry at 15:00")

run("TEST")
run("LIVE")

# 5. the engine's safety net (real broker positions) also closes NFO at 15:00
import brokers.engine as eng
check(eng.default_square_off({"exchange": "NFO"}).strftime("%H:%M") == "15:00", "engine safety net: NFO 15:00")
check(app.eod_square_off_time("NFO").strftime("%H:%M") == "15:00", "engine entry cutoff / square-off: NFO 15:00")

print(f"\n{'ALL OK' if not fails else str(len(fails)) + ' FAILED'}")
sys.exit(1 if fails else 0)
