"""Trades after the market closes (AJ, 29 Dec: "in Act on, closed trades of NSE: send them to Closed
because the market is closed"). A strike still shown open after the tracker squared its trade off
moves to Closed; a TEST trade the 3 PM square-off missed closes at its last price, also after an
evening restart (5-lot points); a LIVE trade is never called closed without the broker: it stays
open, marked "check broker". Each market by its own close (MCX later).
Run: python3 tests/test_closed_after_market.py"""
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

sent = []
class FakeLOM:
    def exit_order(self, trade, reason, ltp): sent.append((trade.get("Symbol"), trade.get("Action"), reason, ltp))
    def __getattr__(self, n): return lambda *a, **k: None
app.live_order_manager = FakeLOM()
at = lambda h, m: datetime(2026, 12, 29, h, m)

def tracker(name, live):
    FakeDT.v = at(11, 0)
    tr = app.ForwardTestTracker(os.path.join(W, name + ".csv"))
    tr.paper_only = not live
    tr.log_entry("NIFTY", "CE", 26000, "BUY", 100.0, 80.0, 120, 140, 160, 180, 200, token="1",
                 exchange="NFO", expiry="30DEC2026", place_order=False)
    tr.log_entry("BANKNIFTY", "PE", 59000, "SELL", 200.0, 230.0, 180, 160, 140, 120, 100, token="2",
                 exchange="NFO", expiry="30DEC2026", place_order=False)
    tr.log_entry("CRUDEOIL", "CE", 7500, "BUY", 150.0, 130.0, 170, 190, 210, 230, 250, token="3",
                 exchange="MCX", expiry="15JAN2027", place_order=False)
    if live:
        for t in tr.get_active_trades():
            t["Order_ID"] = "DHAN-" + t["Symbol"]
    tr.update_tick("CE", 26000, 125, expiry="30DEC2026", symbol="NIFTY")     # T1, last price 125
    tr.update_tick("PE", 59000, 190, expiry="30DEC2026", symbol="BANKNIFTY")
    tr.update_tick("CE", 7500, 160, expiry="15JAN2027", symbol="CRUDEOIL")
    return tr

# 1. the screen row follows the tracker: a strike still "Target 1 Hit" after the square-off is shown closed
tr = tracker("rows", live=False)
st = app.StrategyStrikeState("CE", 26000, expiry="30DEC2026", mode="BUY"); st.trade_status = "Target 1 Hit"; st.state = "CONFIRMED_BUY"
st_s = app.StrategyStrikeState("PE", 59000, expiry="30DEC2026", mode="SELL"); st_s.trade_status = "Active"
st_m = app.StrategyStrikeState("CE", 7500, expiry="15JAN2027", mode="BUY"); st_m.trade_status = "Active"
check(app.sync_state_closed(st, tr, "NIFTY") is None, "11:00: the open trade keeps its row open")
FakeDT.v = at(15, 0)
tr.eod_square_off()
c = app.sync_state_closed(st, tr, "NIFTY")
check(c and st.trade_status.endswith("Closed") and st.state == "WAITING" and st.trade_status not in app.OPEN_TRADE_STATUSES,
      f"after the 15:00 square-off the NIFTY BUY row is closed ({st.trade_status})")
check(app.sync_state_closed(st_s, tr, "BANKNIFTY") and st_s.trade_status.endswith("Closed"), f"the BANKNIFTY SELL row too ({st_s.trade_status})")
check(app.sync_state_closed(st_m, tr, "CRUDEOIL") is None and st_m.trade_status == "Active", "Crude (MCX) stays open: its market is still on")
check(app.sync_state_closed(st, tr, "NIFTY") is None, "a row already closed is left as it is")

# 2. TEST, the app missed 15:00 (e.g. busy, asleep): at 16:24 NSE closes at the last price, MCX stays
tr = tracker("test_late", live=False)
FakeDT.v = at(16, 24); sent.clear()
closed = tr.eod_square_off()
by = {c["Symbol"]: c for c in closed}
check(set(by) == {"NIFTY", "BANKNIFTY"}, f"TEST 16:24: both NSE trades closed ({sorted(by)})")
check(by.get("NIFTY", {}).get("Exit_Price") == 125 and by.get("BANKNIFTY", {}).get("Exit_Price") == 190, "at the last traded price")
check(all("Square-off" in c["Exit_Reason"] for c in closed), "marked as a square-off")
check(abs(by["NIFTY"]["PnL_Pts"] - (20 + 25 * 4) / 5) < 0.01, f"5-lot points booked ({by['NIFTY']['PnL_Pts']})")
check([t["Symbol"] for t in tr.get_active_trades()] == ["CRUDEOIL"] and sent == [], "Crude open; no broker order in TEST")

# 3. LIVE after the close: never called closed, marked "check broker", no order to a closed market
tr = tracker("live_late", live=True)
FakeDT.v = at(16, 24); sent.clear()
check(tr.eod_square_off() == [] and sent == [], f"LIVE 16:24: nothing closed, no exit order ({sent})")
nse = [t for t in tr.get_active_trades() if t["Symbol"] != "CRUDEOIL"]
check(len(nse) == 2 and all("check it at the broker" in t.get("Needs_Attention", "") for t in nse), "both NSE LIVE trades: check broker")
check(not [t for t in tr.get_active_trades() if t["Symbol"] == "CRUDEOIL" and t.get("Needs_Attention")], "Crude LIVE: not flagged")
import trade_report
rows = trade_report.day_trades(W, [dict(t) for t in tr.get_active_trades()], today="2026-12-29")
check(sum(1 for r in rows if r.get("attention")) == 2, "the dashboard rows carry the check-broker note")
st = app.StrategyStrikeState("CE", 26000, expiry="30DEC2026", mode="BUY"); st.trade_status = "Active"
check(app.sync_state_closed(st, tr, "NIFTY") is None and st.trade_status == "Active", "its row stays under open trades")
# while NSE is still open (15:00-15:30) a LIVE trade is squared off with a broker exit, as before
tr = tracker("live_1500", live=True)
FakeDT.v = at(15, 0); sent.clear()
check(len(tr.eod_square_off()) == 2 and len(sent) == 2, f"LIVE 15:00: closed with 2 broker exits ({len(sent)})")

# 4. restart in the evening (19:00): TEST closes at the last price with 5-lot points, LIVE stays flagged
for live in (False, True):
    name = "restart_live" if live else "restart_test"
    tr = tracker(name, live=live)
    FakeDT.v = at(19, 0)
    tr2 = app.ForwardTestTracker(os.path.join(W, name + ".csv"))
    tr2.paper_only = not live
    act = {t["Symbol"]: t for t in tr2.get_active_trades()}
    if live:
        check(set(act) == {"NIFTY", "BANKNIFTY", "CRUDEOIL"}, f"LIVE restart: all 3 still open ({sorted(act)})")
        check(act["NIFTY"].get("Needs_Attention") and act["BANKNIFTY"].get("Needs_Attention") and not act["CRUDEOIL"].get("Needs_Attention"),
              "LIVE restart: NSE marked check broker, Crude not")
    else:
        check(set(act) == {"CRUDEOIL"}, f"TEST restart: only Crude open ({sorted(act)})")
        done = {c["Symbol"]: c for c in tr2._closed_today}
        n = done.get("NIFTY", {})
        check(float(n.get("Exit_Price") or 0) == 125 and abs(float(n.get("PnL_Pts", 0)) - 24.0) < 0.01 and "Square-off" in n.get("Exit_Reason", ""),
              f"TEST restart: NIFTY closed at 125, +24 per lot, as a square-off ({n.get('PnL_Pts')}, {n.get('Exit_Reason')})")
        st = app.StrategyStrikeState("CE", 26000, expiry="30DEC2026", mode="BUY"); st.trade_status = "Active"
        check(app.sync_state_closed(st, tr2, "NIFTY") is not None, "TEST restart: its row shows closed")

# 5. a SELL the strategy confirmed but never recorded (e.g. after the 15:00 entry cutoff): not an
#    open trade; from the square-off time its row goes back to watching (AJ, 1 Jan: 63000 CE SELL)
tr = tracker("phantom", live=False)
FakeDT.v = at(15, 10)
ph = app.StrategyStrikeState("CE", 63000, expiry="27JAN2027", mode="SELL")
ph.trade_status, ph.state, ph.entry_price, ph.targets = "Target 1 Hit", "CONFIRMED_SELL", 1070.0, [1000, 873.5, 800, 700, 600]
check(tr.log_entry("BANKNIFTY", "CE", 63000, "SELL", 1070.0, 1095.0, 1000, 873.5, 800, 700, 600, token="9",
                   exchange="NFO", expiry="27JAN2027", place_order=False) is None, "15:10: the tracker refuses the SELL (entry cutoff)")
ph.entry_time, ph.entry_sl, ph.post_entry_ll = "14:40:00", 1095.0, 990.0
c = app.sync_state_closed(ph, tr, "BANKNIFTY", ltp=972.0, exchange="NFO")
check(c and c["Status"] == "CLOSED" and float(c["Exit_Price"]) == 972.0 and "Square-off" in c["Exit_Reason"],
      f"TEST: the unrecorded SELL is squared off at its last price 972 ({c and c['Exit_Reason']})")
check(c and c["Entry_Time"] == "14:40:00" and c["Action"] == "SELL" and abs(c["PnL_Pts"] - (70 + 98 * 4) / 5) < 0.01,
      f"booked as shown: SELL from 14:40 @ 1070, T1 lot +70, 4 lots +98 ({c and c['PnL_Pts']} per lot)")
check(ph.trade_status.endswith("Closed") and not tr.has_open_on("BANKNIFTY", "CE", 63000, "27JAN2027", "SELL"),
      f"its row moves to Closed ({ph.trade_status})")
import csv as _csv
rows_f = [r for r in _csv.DictReader(open(os.path.join(W, "phantom.csv"))) if r["Strike"] == "63000"]
check(len(rows_f) == 1 and rows_f[0]["Status"] == "CLOSED", "one CLOSED row in the trade file")
# LIVE: no order was ever sent, so nothing is booked; the row just goes back to watching
trl = tracker("phantom_live", live=True)
FakeDT.v = at(15, 10); sent.clear()
phl = app.StrategyStrikeState("CE", 63000, expiry="27JAN2027", mode="SELL")
phl.trade_status, phl.state, phl.entry_price, phl.targets = "Target 1 Hit", "CONFIRMED_SELL", 1070.0, [1000, 873.5, 800, 700, 600]
check(app.sync_state_closed(phl, trl, "BANKNIFTY", ltp=972.0, exchange="NFO") is None and phl.trade_status == "Waiting"
      and sent == [] and not trl.has_open_on("BANKNIFTY", "CE", 63000, "27JAN2027", "SELL"),
      f"LIVE: nothing booked, no order, row back to watching ({phl.trade_status})")
ph2 = app.StrategyStrikeState("CE", 7800, expiry="15JAN2027", mode="SELL"); ph2.trade_status = "Active"
app.sync_state_closed(ph2, tr, "CRUDEOIL")
check(ph2.trade_status == "Active", "an unrecorded Crude row waits for Crude's own square-off")
live_ph = app.StrategyStrikeState("CE", 26000, expiry="30DEC2026", mode="BUY"); live_ph.trade_status = "Active"
check(app.sync_state_closed(live_ph, tr, "NIFTY") is None and live_ph.trade_status == "Active", "a trade the tracker still has open is left open")
st = app.StrategyStrikeState("CE", 63000, expiry="27JAN2027", mode="SELL"); st.trade_status = "Active"; st.state = "CONFIRMED_SELL"
st.unconfirm_sell("RECLAIM_R1", quiet=True)
check(st.trade_status == "Waiting" and st.state == "RECLAIM_R1" and st.entry_price == 0, "unconfirm_sell: back to its setup, no trade")

print(f"\n{'ALL OK' if not fails else str(len(fails)) + ' FAILED'}")
sys.exit(1 if fails else 0)
