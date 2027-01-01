"""5-lot exit (AJ, 28 Dec), one rule for every symbol: 5 lots; one lot closes at each of T1-T4 with
the SL of the open lots at the LL / HH; from T4 the last lot's SL is T1 and it runs on past T5; open
lots close 5 minutes before the market close. Paper trades from LOT_EXIT_FROM on; a trade with a
broker order and older trades keep the old exit. Points per lot = all lots' points / 5.
Run: python3 tests/test_lot_exit.py"""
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
app.LOT_EXIT_LOTS, app.LOT_EXIT_FROM = 5, "2026-12-29"   # the shipped rule, whatever the environment says

W = tempfile.mkdtemp()

W = tempfile.mkdtemp()
app.DATA_DIR = W
NOW = datetime(2026, 12, 29, 11, 0)
class FakeDT(datetime):
    @classmethod
    def now(cls, tz=None): return NOW
app.datetime = FakeDT
os.environ["FORCE_MARKET_OPEN"] = "1"

fails = []
def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok:
        fails.append(msg)

def mk(action="BUY", date="2026-12-29", oid="", exchange="NFO", symbol="NIFTY"):
    if action == "BUY":
        tg = dict(Entry_Price=100.0, SL=80.0, Initial_SL=80.0, Target_1=120, Target_2=140, Target_3=160, Target_4=180, Target_5=200)
    else:
        tg = dict(Entry_Price=100.0, SL=120.0, Initial_SL=120.0, Target_1=90, Target_2=80, Target_3=70, Target_4=60, Target_5=50)
    return dict(Action=action, Type="CE", Strike=26000, Symbol=symbol, Exchange=exchange, Date=date, Order_ID=oid,
                Target_Hit=0, Trade_High=100.0, Trade_Low=100.0, **tg)

def walk(t, prices):
    out = None
    for px in prices:
        if t["Action"] == "BUY":
            t["Trade_High"] = max(t["Trade_High"], px)
        else:
            t["Trade_Low"] = min(t["Trade_Low"], px)
        out = app.fwd_exit_check(t, px)
        if out[0]:
            return out
    return out

check(app.LOT_EXIT_LOTS == 5, f"5 lots ({app.LOT_EXIT_LOTS})")
# 1. BUY: T1, then a gap through T2-T4, past T5, back to T1
t = mk()
check(app.lot_mode(t), "a paper trade from 29 Dec uses the 5-lot exit")
c, why, pnl = walk(t, [110, 121])
check(not c and t["Target_Hit"] == 1 and app.lot_state(t) == (20.0, 4), f"T1: 1 lot booked +20, 4 open ({app.lot_state(t)})")
check(t["SL"] == 80.0, f"T1: SL of the open lots stays the LL 80 ({t['SL']})")
c, why, pnl = walk(t, [185])
check(not c and t["Target_Hit"] == 4 and app.lot_state(t) == (200.0, 1), f"gap to 185: T2, T3, T4 booked, 1 lot open ({app.lot_state(t)})")
check(t["SL"] == 120, f"after T4 the last lot's SL is T1 120 ({t['SL']})")
c, why, pnl = walk(t, [205, 230])
check(not c and t["Target_Hit"] == 5, "past T5: the last lot runs on")
c, why, pnl = walk(t, [150, 119.5])
check(c and why == "Trailing SL Hit" and abs(pnl - (20 + 40 + 60 + 80 + 19.5) / 5) < 0.01,
      f"back at T1: last lot closes, {why}, {pnl} pts per lot")
check(abs(app.lot_pnl(t, 119.5)[1] - 219.5) < 0.01, f"total of the 5 lots +219.5 ({app.lot_pnl(t, 119.5)[1]})")
# 2. SL before T1: all 5 lots at the LL
t = mk()
c, why, pnl = walk(t, [95, 79.0])
check(c and why == "SL Hit" and abs(pnl + 21.0) < 0.01 and abs(t["Total_Pts"] + 105) < 0.01,
      f"LL before T1: all 5 lots out, -21 per lot, -105 total ({pnl}, {t.get('Total_Pts')})")
# 3. after T2 the LL closes the 3 open lots
t = mk()
c, why, pnl = walk(t, [141, 79.0])
check(c and why == "SL Hit" and abs(pnl - (20 + 40 - 21 * 3) / 5) < 0.01, f"T2 then the LL: 2 lots won, 3 lost ({pnl})")
# 4. SELL mirror
t = mk("SELL")
c, why, pnl = walk(t, [89, 59, 45])
check(not c and t["Target_Hit"] == 5 and t["SL"] == 90, f"SELL: T1-T4 booked, past T5, SL at T1 90 ({t['SL']})")
c, why, pnl = walk(t, [90.5])
check(c and why == "Trailing SL Hit" and abs(pnl - (10 + 20 + 30 + 40 + 9.5) / 5) < 0.01, f"SELL last lot out at T1 ({pnl})")
t = mk("SELL")
c, why, pnl = walk(t, [121])
check(c and why == "SL Hit" and abs(pnl + 21) < 0.01, f"SELL HH hit: -21 per lot ({pnl})")
# 5. old trades and broker orders keep the old exit
t = mk(date="2026-12-28")
check(not app.lot_mode(t), "a trade from 28 Dec keeps the old exit")
c, why, pnl = walk(t, [121, 201])
check(c and why == "Target 5 Hit", f"old exit: closes at T5 ({why})")
t = mk(oid="DHAN123")
check(not app.lot_mode(t), "a trade with a broker order keeps the old exit (LIVE unchanged)")
check(app.lot_mode(mk(oid="NO ORDER (auto-trading off)")), "auto-trading off: no broker order, 5-lot exit")
# 6. square-off: NSE index options at 3:00 PM (AJ, 29 Dec), the rest 5 minutes before the close
check(app.trade_square_off_time(mk()).strftime("%H:%M") == "15:00", f"NIFTY 5-lot option square-off 15:00 ({app.trade_square_off_time(mk())})")
_fut = dict(mk(), Type="FUT", Strike=0)
check(app.trade_square_off_time(_fut).strftime("%H:%M") == "15:00", f"NIFTY 5-lot future: 15:00 (one time for all, 1 Jan) ({app.trade_square_off_time(_fut)})")
check(app.trade_square_off_time(mk(date="2026-12-28")).strftime("%H:%M") == "15:00", "old NIFTY trade: 15:00")
mcx = app.trade_square_off_time(mk(exchange="MCX", symbol="CRUDEOIL")).strftime("%H:%M")
check(mcx == "23:00", f"Crude 5-lot square-off 23:00 as LIVE ({mcx})")

# 7. the tracker: live ticks, lot fields, the file row, a restart
app.set_active_exchange("NFO")
ft = os.path.join(W, "ft.csv")
tr = app.ForwardTestTracker(ft)
tr.paper_only = True
tt = tr.log_entry("NIFTY", "CE", 26000, "BUY", 100.0, 80.0, 120, 140, 160, 180, 200, timeframe="15M Intraday",
                  token="1", exchange="NFO", expiry="30DEC2026", place_order=False)
check(tt and tt["Date"] == "2026-12-29", "entry logged")
for px in (110, 125, 145):
    tr.update_tick("CE", 26000, px, expiry="30DEC2026", symbol="NIFTY")
a = tr.get_active_trades()[0]
check(a["Lots_Open"] == 3 and abs(a["Booked_Pts"] - 60) < 0.01 and abs(a["PnL_Pts"] - (60 + 45 * 3) / 5) < 0.01,
      f"live: 2 lots booked +60, 3 open, running {a['PnL_Pts']} per lot")
tr.update_tick("CE", 26000, 185, expiry="30DEC2026", symbol="NIFTY")
a = tr.get_active_trades()[0]
check(a["Lots_Open"] == 1 and a["SL"] == 120 and a["Status"] == "ACTIVE", f"T4: 1 lot open with SL 120, still ACTIVE ({a['SL']})")
tr2 = app.ForwardTestTracker(ft)               # restart
a2 = tr2.get_active_trades()
check(a2 and a2[0]["SL"] == 120 and int(a2[0]["Target_Hit"]) == 4, f"after a restart: T4 hit, SL 120 kept ({a2 and a2[0]['SL']})")
tr2.paper_only = True
res = tr2.update_tick("CE", 26000, 210, expiry="30DEC2026", symbol="NIFTY")
check(res is None, "past T5 after the restart: still open")
res = tr2.update_tick("CE", 26000, 119.0, expiry="30DEC2026", symbol="NIFTY")
check(res and res["Exit_Reason"] == "Trailing SL Hit" and abs(res["PnL_Pts"] - (200 + 19) / 5) < 0.01,
      f"last lot out at T1: {res and res['PnL_Pts']} per lot")
import csv
row = [r for r in csv.DictReader(open(ft)) if r["Trade_ID"] == tt["Trade_ID"]][0]
check(row["Status"] == "CLOSED" and abs(float(row["PnL_Pts"]) - 43.8) < 0.01, f"file row: CLOSED, PnL_Pts per lot {row['PnL_Pts']}")
check(not tr2._reopen_trailed_exits(), "a 5-lot trade's T1 exit is never reopened at startup")

# 8. candle replay (catch-up / redo) and the 3 PM square-off
def bar(h, m, o, hi, lo, c):
    return (datetime(2026, 12, 29, h, m), o, hi, lo, c)
t = mk(); t.update({"Entry_Time": "10:00:00"})
bars = [bar(10, 1, 100, 126, 99, 125), bar(11, 0, 125, 150, 124, 148), bar(14, 55, 148, 150, 140, 145), bar(15, 0, 145, 146, 144, 145)]
r = app.replay_trade_bars(t, bars, eod=app.trade_square_off_time(t))
check(r and "3PM" in r["Exit_Reason"] and abs(r["PnL_Pts"] - (20 + 40 + 45 * 3) / 5) < 0.01,
      f"replay: T1, T2, square-off 15:00 at 145 ({r and r['Exit_Reason']}, {r and r['PnL_Pts']})")
t = mk(); t.update({"Entry_Time": "10:00:00"})
r = app.replay_trade_bars(t, [bar(10, 1, 100, 101, 70, 75)], eod=app.trade_square_off_time(t))
check(r and r["Exit_Reason"] == "SL Hit" and abs(r["PnL_Pts"] + 20) < 0.01, f"replay: LL inside a candle fills at 80, -20 per lot ({r and r['PnL_Pts']})")

# 9. manual close / square-off of a 5-lot trade
tr3 = app.ForwardTestTracker(os.path.join(W, "ft3.csv")); tr3.paper_only = True
tr3.log_entry("NIFTY", "PE", 25900, "BUY", 100.0, 80.0, 120, 140, 160, 180, 200, token="2", exchange="NFO",
              expiry="30DEC2026", place_order=False)
tr3.update_tick("PE", 25900, 130, expiry="30DEC2026", symbol="NIFTY")
mc = tr3.manual_close("PE", 25900, 130.0, reason="EOD 3PM Square-off @ CMP", expiry="30DEC2026", symbol="NIFTY")
check(mc and abs(mc["PnL_Pts"] - (20 + 30 * 4) / 5) < 0.01, f"square-off: booked T1 + 4 lots at 130 = {mc and mc['PnL_Pts']} per lot")

# 10. compare_exits.py: the same trade under both exits
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import compare_exits
row = {"Trade_ID": "NIFTY_CE_26000_30DEC2026_x", "Date": "2026-12-29", "Entry_Time": "10:00:00", "Symbol": "NIFTY",
       "Type": "CE", "Strike": "26000", "Action": "BUY", "Entry_Price": "100", "SL": "80", "Target_1": "120",
       "Target_2": "140", "Target_3": "160", "Target_4": "180", "Target_5": "200"}
bars = [bar(10, 1, 100, 125, 99, 124), bar(10, 30, 124, 185, 123, 184), bar(11, 0, 184, 205, 183, 204),
        bar(12, 0, 204, 205, 118, 119), bar(15, 25, 119, 119, 119, 119)]
cur, lot = compare_exits.compare_trade(app, row, bars)
check(cur[0] == "Target 5 Hit" and abs(cur[3] - 100) < 0.01, f"compare: current exit T5 +100 ({cur})")
check(lot[0] == "Trailing SL Hit" and abs(lot[3] - (20 + 40 + 60 + 80 + 20) / 5) < 0.01, f"compare: 5-lot exit {lot}")
check(app.LOT_EXIT_FROM == "2026-12-29", "compare leaves the rule's start date as it was")
print("PASS" if not fails else f"FAIL {fails}")
sys.exit(1 if fails else 0)
