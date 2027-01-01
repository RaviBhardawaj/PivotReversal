"""close_day_trades.py (AJ, 1 Jan 2027): today's TEST trades left open after the close are closed at
the last price seen, as a square-off at the given time (Crude at 17:00 on 1 Jan, NSE 15:00), with
5-lot points; a LIVE trade is listed and kept open ("check broker"); a second run changes nothing.
Run: python3 tests/test_close_day_trades.py"""
import csv, json, os, shutil, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
W = tempfile.mkdtemp()
for f in ("close_day_trades.py", "Options-angel_live-ok.py", "trade_report.py", "trading_calendar.py"):
    shutil.copy(os.path.join(HERE, f), W)
for d in ("brokers",):
    shutil.copytree(os.path.join(HERE, d), os.path.join(W, d), ignore=shutil.ignore_patterns("__pycache__"))
for f in os.listdir(HERE):
    if f.endswith(".py") and not os.path.exists(os.path.join(W, f)) and f not in ("run_tests.py",):
        shutil.copy(os.path.join(HERE, f), W)

fields = ['Trade_ID', 'Date', 'Entry_Time', 'Timeframe', 'Symbol', 'Type', 'Strike', 'Action', 'Entry_Price', 'SL',
          'Target_1', 'Target_2', 'Target_3', 'Target_4', 'Target_5', 'Trade_High', 'Trade_Low', 'Max_Pts',
          'Exit_Price', 'Exit_Time', 'Exit_Reason', 'PnL_Pts', 'Status']
def trade(tid, sym, typ, strike, act, entry, cur, ex, oid=""):
    return {'Trade_ID': tid, 'Date': '2027-01-01', 'Entry_Time': '10:00:00', 'Timeframe': '15M Intraday', 'Symbol': sym,
            'Type': typ, 'Strike': strike, 'Action': act, 'Entry_Price': entry, 'SL': entry - 20 if act == 'BUY' else entry + 20,
            'Initial_SL': entry - 20 if act == 'BUY' else entry + 20,
            'Target_1': entry + 30 if act == 'BUY' else entry - 30, 'Target_2': entry + 60 if act == 'BUY' else entry - 60,
            'Target_3': entry + 90 if act == 'BUY' else entry - 90, 'Target_4': entry + 120 if act == 'BUY' else entry - 120,
            'Target_5': entry + 150 if act == 'BUY' else entry - 150, 'Trade_High': max(entry, cur), 'Trade_Low': min(entry, cur),
            'Max_Pts': 0, 'Exit_Price': '', 'Exit_Time': '', 'Exit_Reason': 'ACTIVE', 'PnL_Pts': 0, 'Status': 'ACTIVE',
            'Current_Price': cur, 'Exchange': ex, 'Expiry': '15JAN2027', 'Order_ID': oid, 'Target_Hit': 0}
def folder(d, trades):
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "forward_test_trades.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore"); w.writeheader(); [w.writerow(t) for t in trades]
    json.dump({"date": "2027-01-01", "active": trades, "closed_keys": [], "sl_counts": [], "closed_today": []},
              open(os.path.join(d, "forward_test_trades_open.json"), "w"))
folder(os.path.join(W, "instances", "CRUDEOIL"), [trade("C1", "CRUDEOIL", "PE", 7450, "BUY", 206.1, 210.8, "MCX"),
                                                  trade("C2", "CRUDEOIL", "CE", 7700, "SELL", 270.9, 253.0, "MCX"),
                                                  trade("C3", "CRUDEOIL", "CE", 7800, "SELL", 227.9, 215.5, "MCX", oid="DHAN-9")])
folder(os.path.join(W, "instances", "BANKNIFTY"), [trade("B1", "BANKNIFTY", "CE", 63000, "SELL", 1070.0, 972.0, "NFO")])

env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
def run():
    r = subprocess.run([sys.executable, os.path.join(W, "close_day_trades.py"), "--date", "2027-01-01", "--at", "MCX=17:00",
                        "--no-candles", "--force"], cwd=W, env=env, capture_output=True, text=True, timeout=120)
    return r.returncode, r.stdout + r.stderr
fails = []
def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok: fails.append(msg)
r0 = subprocess.run([sys.executable, os.path.join(W, "close_day_trades.py"), "--date", "2099-01-01", "--no-candles"],
                    cwd=W, env=env, capture_output=True, text=True, timeout=120)
rc, out = run()
print(out[-1500:])
check(r0.returncode == 1 and "nothing was changed" in r0.stdout, "a day that has not ended is refused")
check(rc == 0, "the script ran")
rows = {r["Trade_ID"]: r for d in ("CRUDEOIL", "BANKNIFTY")
        for r in csv.DictReader(open(os.path.join(W, "instances", d, "forward_test_trades.csv")))}
c1, c2, b1 = rows["C1"], rows["C2"], rows["B1"]
check(c1["Status"] == "CLOSED" and float(c1["Exit_Price"]) == 210.8 and c1["Exit_Time"] == "17:00:00" and "Square-off" in c1["Exit_Reason"],
      f"Crude BUY closed at its last price 210.8 at 17:00 ({c1['Exit_Time']}, {c1['Exit_Reason']})")
check(abs(float(c1["PnL_Pts"]) - 4.7) < 0.01, f"+4.70 per lot ({c1['PnL_Pts']})")
check(c2["Status"] == "CLOSED" and abs(float(c2["PnL_Pts"]) - 17.9) < 0.01, f"Crude SELL +17.90 ({c2['PnL_Pts']})")
check(b1["Status"] == "CLOSED" and b1["Exit_Time"] == "15:00:00" and float(b1["Exit_Price"]) == 972.0,
      f"BANKNIFTY closed as the 15:00 square-off ({b1['Exit_Time']})")
check(rows["C3"]["Status"] == "ACTIVE" and "check it at the broker" in out and "DHAN-9" in out, "LIVE Crude: kept open, listed to check")
snap = json.load(open(os.path.join(W, "instances", "CRUDEOIL", "forward_test_trades_open.json")))
check([t["Trade_ID"] for t in snap["active"]] == ["C3"], f"the snapshot keeps only the LIVE trade ({[t['Trade_ID'] for t in snap['active']]})")
rc2, out2 = run()
rows2 = {r["Trade_ID"]: r for r in csv.DictReader(open(os.path.join(W, "instances", "CRUDEOIL", "forward_test_trades.csv")))}
check(rc2 == 0 and rows2["C1"] == c1 and "closed: 0" in out2, "a second run changes nothing")
# the candle price: the close of the last 1-minute candle before the square-off time
sys.path.insert(0, W)
import importlib, types as _ty
cdt = importlib.import_module("close_day_trades")
from datetime import datetime as _dt, time as _tm
bars = [(_dt(2027, 1, 1, 16, 58), 1, 1, 1, 209.5), (_dt(2027, 1, 1, 16, 59), 1, 1, 1, 210.25), (_dt(2027, 1, 1, 17, 0), 1, 1, 1, 999)]
fake = _ty.SimpleNamespace(dhan_minute_bars=lambda *a: bars, trade_expiry=lambda tid: "15JAN2027")
px, why = cdt.price_at(fake, {"Symbol": "CRUDEOIL", "Strike": 7450, "Type": "PE", "Expiry": "15JAN2027"}, "2027-01-01", _tm(17, 0))
check(px == 210.25 and why == "16:59 candle close", f"Crude at 17:00: the 16:59 candle's close 210.25 ({px}, {why})")
def _boom(*a): raise RuntimeError("DH-901 token expired")
px, why = cdt.price_at(_ty.SimpleNamespace(dhan_minute_bars=_boom, trade_expiry=lambda t: ""), {"Symbol": "NIFTY", "Strike": 1, "Type": "CE"}, "2027-01-01", _tm(15, 0))
check(px is None and why == "last price seen", "no candles (Dhan refuses): the last price seen")
print(f"\n{'ALL OK' if not fails else str(len(fails)) + ' FAILED'}")
sys.exit(1 if fails else 0)
