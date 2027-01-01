"""MCX half-days and holidays (AJ, 1 Jan 2027: 7 Crude TEST trades still open at 17:34 on a day the
MCX evening session was closed, trading ended at 17:00). The Crude square-off follows the day's
real close: 1 Jan 2027 ends at 17:00 (square-off 16:30, 5-lot trades 16:55); morning-closed days
open at 17:00; full holidays are not trading days; LIVE is never called closed after the close.
Run: python3 tests/test_mcx_half_days.py"""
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


import trading_calendar as tcal
from datetime import date, time as dtime
D = date.fromisoformat
check(tcal.session_times("CRUDEOIL", D("2027-01-01")) == (dtime(9, 0), dtime(17, 0)), "1 Jan 2027: MCX 09:00-17:00 (evening closed)")
check(tcal.session_times("CRUDEOIL", D("2027-01-04")) == (dtime(9, 0), dtime(23, 55)), "4 Jan 2027: the normal winter close 23:55")
check(tcal.session_times("CRUDEOIL", D("2027-03-10"))[0] == dtime(17, 0), "10 Mar 2027: morning closed, opens 17:00")
check(tcal.session_times("NIFTY", D("2027-01-01")) == (dtime(9, 15), dtime(15, 30)), "NSE on 1 Jan unchanged")
check(not tcal.is_trading_day(D("2027-01-26"), "CRUDEOIL") and not tcal.is_trading_day(D("2027-03-26"), "CRUDEOIL"),
      "26 Jan and 26 Mar 2027: MCX holidays")
check(tcal.next_trading_day(D("2027-01-25"), "CRUDEOIL") == D("2027-01-27"), "after 25 Jan the next MCX session is 27 Jan")

FakeDT.v = datetime(2027, 1, 1, 12, 0)
crude = dict(Action="BUY", Type="PE", Strike=7450, Symbol="CRUDEOIL", Exchange="MCX", Date="2027-01-01", Order_ID="")
check(app.trade_square_off_time(crude).strftime("%H:%M") == "16:55", f"1 Jan: Crude 5-lot TEST trade closes 16:55 ({app.trade_square_off_time(crude)})")
check(app.trade_square_off_time(dict(crude, Order_ID="DHAN1")).strftime("%H:%M") == "16:30", "1 Jan: Crude LIVE trade squares off 16:30")
check(app.eod_square_off_time("MCX").strftime("%H:%M") == "16:30", "1 Jan: no new Crude entries from 16:30")
os.environ.pop("FORCE_MARKET_OPEN", None)
check(not app.is_live_market_open(datetime(2027, 1, 1, 17, 30), "MCX") and app.is_live_market_open(datetime(2027, 1, 1, 16, 0), "MCX"),
      "1 Jan: MCX open at 16:00, closed at 17:30")
os.environ["FORCE_MARKET_OPEN"] = "1"
FakeDT.v = datetime(2027, 1, 4, 12, 0)
check(app.trade_square_off_time(dict(crude, Date="2027-01-04")).strftime("%H:%M") == "23:50", "4 Jan: back to 23:50")

# the tracker on 1 Jan: TEST closes at 16:55 at the last price; LIVE at 16:30 with a broker exit
sent = []
class FakeLOM:
    def exit_order(self, trade, reason, ltp): sent.append((trade.get("Symbol"), reason))
    def __getattr__(self, n): return lambda *a, **k: None
app.live_order_manager = FakeLOM()
for live in (False, True):
    FakeDT.v = datetime(2027, 1, 1, 10, 0)
    tr = app.ForwardTestTracker(os.path.join(W, f"mcx_{live}.csv")); tr.paper_only = not live
    t = tr.log_entry("CRUDEOIL", "PE", 7450, "BUY", 206.1, 182.5, 231.8, 250, 270, 290, 310, token="5",
                     exchange="MCX", expiry="15JAN2027", place_order=False)
    if live:
        t["Order_ID"] = "DHAN-CRUDE"
    tr.update_tick("PE", 7450, 210.8, expiry="15JAN2027", symbol="CRUDEOIL")
    sent.clear()
    FakeDT.v = datetime(2027, 1, 1, 16, 29)
    check(tr.eod_square_off() == [], f"{'LIVE' if live else 'TEST'} 16:29: still open")
    FakeDT.v = datetime(2027, 1, 1, 16, 30 if live else 55)
    c = tr.eod_square_off()
    check(len(c) == 1 and float(c[0]["Exit_Price"]) == 210.8, f"{'LIVE' if live else 'TEST'} {'16:30' if live else '16:55'}: squared off at 210.8")
    check((len(sent) == 1) if live else (sent == []), f"{'LIVE: one broker exit' if live else 'TEST: no broker order'} ({sent})")
    # after the 17:00 close a LIVE trade would not be called closed
    if live:
        FakeDT.v = datetime(2027, 1, 1, 10, 0)
        tr2 = app.ForwardTestTracker(os.path.join(W, "mcx_late.csv")); tr2.paper_only = False
        t2 = tr2.log_entry("CRUDEOIL", "CE", 7700, "SELL", 270.9, 282.2, 250, 230, 210, 190, 170, token="6",
                           exchange="MCX", expiry="15JAN2027", place_order=False)
        t2["Order_ID"] = "DHAN-C2"; sent.clear()
        FakeDT.v = datetime(2027, 1, 1, 17, 34)
        check(tr2.eod_square_off() == [] and sent == [] and tr2.get_active_trades()[0].get("Needs_Attention"),
              "LIVE still open at 17:34: not called closed, marked check broker, no order to a closed market")

print(f"\n{'ALL OK' if not fails else str(len(fails)) + ' FAILED'}")
sys.exit(1 if fails else 0)
