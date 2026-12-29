"""Day's points and the all-symbol points report (trade_report.py), on temporary trade files.
Run: python3 tests/test_trade_report.py"""
import csv, json, os, sys, tempfile
from datetime import datetime
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import trade_report as tr

H = ['Trade_ID', 'Date', 'Entry_Time', 'Timeframe', 'Symbol', 'Type', 'Strike', 'Action', 'Entry_Price', 'SL',
     'Target_1', 'Target_2', 'Target_3', 'Target_4', 'Target_5', 'Trade_High', 'Trade_Low', 'Max_Pts',
     'Exit_Price', 'Exit_Time', 'Exit_Reason', 'PnL_Pts', 'Status']
NOW = datetime(2026, 12, 28, 14, 0, 0)
TODAY, YDAY = "2026-12-28", "2026-12-24"


def row(tid, day, t, sym, typ, stk, entry, exit_px, reason, pnl, status="CLOSED", tf="15M Intraday"):
    return [tid, day, t, tf, sym, typ, stk, "BUY", entry, entry - 10, 0, 0, 0, 0, 0, entry, entry, 0,
            exit_px, "", reason, pnl, status]


def write(d, rows, snap=None):
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, tr.TRADES_NAME), "w", newline="") as f:
        w = csv.writer(f); w.writerow(H); w.writerows(rows)
    if snap is not None:
        with open(os.path.join(d, tr.OPEN_NAME), "w") as f:
            json.dump(snap, f)


base = tempfile.mkdtemp()
nid = lambda s: f"NIFTY_CE_{s}_30DEC2026_20261228_{s}"
write(base, [
    row(nid(1), TODAY, "09:20:00", "NIFTY", "CE", 26000, 100, 110, "Target 2 Hit", 10),
    row(nid(2), TODAY, "09:40:00", "NIFTY", "PE", 25900, 80, 75, "SL Hit", -5),
    row(nid(2), TODAY, "09:40:00", "NIFTY", "PE", 25900, 80, 77, "SL Hit", -3),       # rewritten row: the last one wins
    row(nid(3), TODAY, "10:00:00", "NIFTY", "CE", 26100, 50, "", "App restarted - not tracked", 0, "ABANDONED"),
    row(nid(4), TODAY, "11:00:00", "NIFTY", "CE", 26050, 60, "", "ACTIVE", 0, "ACTIVE"),
    row(nid(5), YDAY, "10:00:00", "NIFTY", "CE", 26000, 90, 120, "Target 5 Hit", 30, tf="1H Structure"),
    row(nid(6), YDAY, "12:00:00", "NIFTY", "CE", 26000, 90, 70, "SL Hit", -20),
], {"date": TODAY, "active": [{"Trade_ID": nid(4), "Date": TODAY, "Entry_Time": "11:00:00", "Symbol": "NIFTY", "Type": "CE",
                                "Strike": 26050, "Action": "BUY", "Entry_Price": 60, "Current_Price": 58, "PnL_Pts": -2,
                                "Status": "ACTIVE"}], "closed_today": []})
cid = lambda s: f"CRUDEOIL_CE_{s}_15JAN2027_20261228_{s}"
crude = os.path.join(base, "instances", "CRUDEOIL")
write(crude, [
    row(cid(7900), TODAY, "15:05:00", "CRUDEOIL", "CE", 7900, 200, 260, "Target 5 Hit", 60),
    row(cid(7950), TODAY, "15:30:00", "CRUDEOIL", "CE", 7950, 180, "", "ACTIVE", 0, "ACTIVE"),
], {"date": TODAY, "active": [{"Trade_ID": cid(7950), "Date": TODAY, "Entry_Time": "15:30:00", "Symbol": "CRUDEOIL", "Type": "CE",
                                "Strike": 7950, "Action": "BUY", "Entry_Price": 180, "Current_Price": 184.5, "PnL_Pts": 4.5,
                                "Status": "ACTIVE", "Order_ID": "CAUGHT UP: entry 15:30 before START"}],
    "closed_today": [{"Trade_ID": cid(7900), "Order_ID": "CAUGHT UP by hand: entry 15:05"}]})
# replaced_exits.csv is a log of old exits: never counted
with open(os.path.join(crude, "replaced_exits.csv"), "w") as f:
    f.write("When,Trade,Old exit,Old price,Old time,Old PnL,New\n2026-12-28 16:00:00,7900 CE,Trailing SL Hit,230,15:40,30,closed\n")

# A. day total for one engine: closed (file, last row per id) + running (snapshot), ABANDONED ignored
d = tr.day_points(base, today=TODAY)
assert d == {"closed": 2, "open": 1, "wins": 1, "losses": 1, "closed_pts": 7.0, "running_pts": -2.0, "total_pts": 5.0}, d
live = [{"Trade_ID": nid(4), "Date": TODAY, "Action": "BUY", "Entry_Price": 60, "Current_Price": 63, "Status": "ACTIVE"}]
assert tr.day_points(base, live, today=TODAY)["total_pts"] == 10.0        # the engine's own open trades win
assert tr.day_points(crude, today=TODAY)["total_pts"] == 64.5
print("A day total = closed + running, from the file (survives restarts): OK")

# B. report over every symbol, today
r = tr.build(base, days=1, now=NOW)
k = r["kpis"]
assert r["symbols"] == ["CRUDEOIL", "NIFTY"], r["symbols"]
assert (k["closed"], k["open"], k["closed_pts"], k["running_pts"], k["total_pts"]) == (3, 2, 67.0, 2.5, 69.5), k
bs = {s["symbol"]: s for s in r["by_symbol"]}
assert bs["CRUDEOIL"]["total_pts"] == 64.5 and bs["CRUDEOIL"]["exchange"] == "MCX" and bs["NIFTY"]["total_pts"] == 5.0
assert all(t["caught_up"] for t in r["trades"] if t["symbol"] == "CRUDEOIL")
assert not any(t["caught_up"] for t in r["trades"] if t["symbol"] == "NIFTY")
assert {x["kind"]: x["n"] for x in r["by_exit"]} == {"Target 5": 1, "Target 2": 1, "SL": 1, "Open": 2}
print("B all symbols today, CAUGHT UP marks, exits, replaced exits not counted: OK")

# C. longer period, filters, per day, equity and drawdown
r = tr.build(base, days=7, now=NOW)
assert [d["date"] for d in r["by_day"]] == [TODAY, YDAY]
assert r["by_day"][0]["cum_pts"] == 79.5 and r["by_day"][1]["total_pts"] == 10.0
assert r["kpis"]["max_drawdown"] == -20.0 and r["kpis"]["green_days"] == 2
assert r["equity"][-1]["pts"] == 77.0
r = tr.build(base, days=0, symbol="nifty", tf="1H", now=NOW)
assert len(r["trades"]) == 1 and r["trades"][0]["pts"] == 30.0
assert tr.build(base, days=1, side="SELL", now=NOW)["kpis"]["trades"] == 0
print("C periods, symbol / side / setup filters, daily cumulative and drawdown: OK")

# C2. several values per filter, date range, and the new instrument / mode fields
r = tr.build(base, days=0, symbol="NIFTY,CRUDEOIL", kind="SL,Target 5", now=NOW)
assert sorted(t["kind"] for t in r["trades"]) == ["SL", "SL", "Target 5", "Target 5"], [t["kind"] for t in r["trades"]]
assert r["filters"] == {"symbol": ["CRUDEOIL", "NIFTY"], "kind": ["SL", "TARGET 5"]}
r = tr.build(base, days=0, status=["OPEN"], now=NOW)
assert {t["status"] for t in r["trades"]} == {"OPEN"} and r["kpis"]["open"] == 2
r = tr.build(base, days=0, date_from=YDAY, date_to=YDAY, now=NOW)
assert {t["date"] for t in r["trades"]} == {YDAY} and r["kpis"]["trades"] == 2
assert all(t["inst"] == "OPT" and t["mode"] == "TEST" for t in tr.build(base, days=0, now=NOW)["trades"])
assert tr.build(base, days=0, mode="LIVE", now=NOW)["kpis"]["trades"] == 0
assert "OPT" in tr.build(base, days=0, now=NOW)["options"]["inst"]
assert tr._norm({"Type": "FUT", "Order_ID": "1234567"}, "CLOSED", "NIFTY", False)["inst"] == "FUT"
assert tr._norm({"Type": "CE", "Order_ID": "1234567"}, "CLOSED", "NIFTY", False)["mode"] == "LIVE"
assert tr._norm({"Type": "CE", "Order_ID": "TEST4"}, "CLOSED", "NIFTY", False)["mode"] == "TEST"
print("C2 multi-value filters, date range, instrument and mode: OK")

# D. Paper Lab symbols (paper_lab/<SYMBOL>/) join the report with source LAB
write(os.path.join(base, "paper_lab", "SENSEX"), [row("SENSEX_CE_85000_01JAN2027_20261228_1", TODAY, "10:00:00", "SENSEX", "CE", 85000, 300, 320, "Target 1 Hit", 20)])
r = tr.build(base, days=1, now=NOW)
assert r["symbols"] == ["CRUDEOIL", "NIFTY", "SENSEX"] and r["kpis"]["total_pts"] == 89.5
sx = [t for t in r["trades"] if t["symbol"] == "SENSEX"][0]
assert sx["source"] == "LAB" and sx["exchange"] == "BSE"
print("D Paper Lab symbols: OK")

# E. 5-lot paper trades from 29 Dec: lots booked at T1..T4 read from the row; older rows stay one lot
L = {"Date": "2026-12-29", "Action": "BUY", "Entry_Price": 100, "Target_1": 110, "Target_2": 120, "Target_3": 130,
     "Target_4": 140, "Target_5": 150, "Trade_High": 125, "Trade_Low": 98}
assert tr.lot_info(L, True) == (5, 3, 30.0)                                   # T1 +10, T2 +20 booked, 3 lots open
assert tr.lot_info(dict(L, Trade_High=160), False) == (5, 0, 100.0)            # T1..T4 booked; the last lot's exit is in PnL_Pts
assert tr.lot_info(dict(L, Date="2026-12-28"), True) == (1, 1, 0.0)            # before the switch: one lot
assert tr.lot_info(dict(L, Order_ID="1234567"), True)[0] == 1                  # a real broker order: one lot
assert tr.lot_info(dict(L, Action="SELL", Entry_Price=100, Target_1=90, Target_2=80, Trade_Low=85), True) == (5, 4, 10.0)
assert tr.lot_info(dict(L, Lots=5, Lots_Open=1, Booked_Pts=100), True) == (5, 1, 100.0)   # the engine's own lot fields win
print("E 5-lot trades: lots open and booked points; older and real-order trades one lot: OK")

# F. The last trading day before today (the ALL view after midnight / before the open)
ld = tempfile.mkdtemp()
write(ld, [row("NIFTY_CE_25000_01JAN2027_20261224_1", "2026-12-24", "10:00:00", "NIFTY", "CE", 25000, 100, 120, "Target 1 Hit", 20),
           row("NIFTY_PE_25000_01JAN2027_20261226_1", "2026-12-26", "11:00:00", "NIFTY", "PE", 25000, 90, 80, "SL Hit", -10)])
day, ts = tr.last_day(ld, "2026-12-28")
assert day == "2026-12-26" and len(ts) == 1 and ts[0]["status"] == "CLOSED" and ts[0]["pts"] == -10
assert tr.last_day(ld, "2026-12-26")[0] == "2026-12-24"                       # today's own trades are not the last day
assert tr.last_day(tempfile.mkdtemp(), "2026-12-28") == ("", [])
print("F last trading day: OK")

print("TRADE REPORT TESTS PASSED")
