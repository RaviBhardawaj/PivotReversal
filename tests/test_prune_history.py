"""prune_history.py on copies of realistic files: backup first (checked), preview, DELETE only,
open trades and undated rows kept, a failed backup deletes nothing.
Run: python3 tests/test_prune_history.py"""
import builtins, csv, glob, io, os, shutil, sys, tempfile, contextlib
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import prune_history as ph

FT = ['Trade_ID', 'Date', 'Entry_Time', 'Timeframe', 'Symbol', 'Type', 'Strike', 'Action', 'Entry_Price', 'SL',
      'Target_1', 'Target_2', 'Target_3', 'Target_4', 'Target_5', 'Trade_High', 'Trade_Low', 'Max_Pts',
      'Exit_Price', 'Exit_Time', 'Exit_Reason', 'PnL_Pts', 'Status']


def ft(tid, day, status="CLOSED", pnl=5):
    return [tid, day, "10:00:00", "15M Intraday", "NIFTY", "CE", 26000, "BUY", 100, 90, 0, 0, 0, 0, 0, 100, 100, 0,
            105, "10:30:00", "Target 1 Hit", pnl, status]


def make(base):
    """An app folder: October NIFTY history (ABANDONED / CLOSED), one old row still ACTIVE, one with
    no date, December trades, order and alert logs, and Crude in instances/CRUDEOIL."""
    rows = [ft(f"N_OCT_{i}", f"2026-10-{5 + i % 3:02d}", "ABANDONED" if i % 4 == 0 else "CLOSED") for i in range(400)]
    rows += [ft("N_NOV_1", "2026-11-28"), ft("N_OLD_OPEN", "2026-10-07", "ACTIVE"), ft("N_NODATE", "")]
    rows += [ft(f"N_OCT_STALE_{i}", "2026-10-06", "ACTIVE") for i in range(5)]     # unfinished, nobody watches them
    with open(os.path.join(base, "forward_test_trades_open.json"), "w") as f:
        f.write('{"date": "2026-12-28", "active": [{"Trade_ID": "N_OLD_OPEN", "Status": "ACTIVE"}]}')
    rows += [ft(f"N_DEC_{i}", f"2026-12-{1 + i % 28:02d}") for i in range(60)]
    with open(os.path.join(base, "forward_test_trades.csv"), "w", newline="") as f:
        w = csv.writer(f); w.writerow(FT); w.writerows(rows)
    with open(os.path.join(base, "live_orders_log.csv"), "w", newline="") as f:
        w = csv.writer(f); w.writerow(['Timestamp', 'Mode', 'Symbol', 'Type', 'Strike', 'Token', 'Action', 'Qty', 'Price', 'Order_ID', 'Status', 'Remark'])
        w.writerows([[f"2026-10-03 10:{i % 60:02d}:00", "PAPER", "NIFTY", "CE", 26000, 1, "BUY", 75, 100, "", "OK", ""] for i in range(3000)])
        w.writerows([[f"2026-12-28 10:{i:02d}:00", "TEST", "NIFTY", "CE", 26000, 1, "BUY", 75, 100, "", "OK", ""] for i in range(20)])
    with open(os.path.join(base, "alerts_history.csv"), "w", newline="") as f:
        w = csv.writer(f); w.writerow(['Timestamp', 'Date', 'Symbol', 'Type', 'Strike', 'Signal', 'Price', 'Zone', 'SL', 'Target'])
        w.writerows([["2026-10-02 19:19:43", "2026-10-02", "NIFTY", "CE", 22550, "BUY CE", 85, "S1", 15, 140]] * 500)
        w.writerows([["2026-12-02 10:00:00", "2026-12-02", "NIFTY", "CE", 26000, "BUY CE", 85, "S1", 15, 140]] * 7)
    c = os.path.join(base, "instances", "CRUDEOIL"); os.makedirs(c)
    with open(os.path.join(c, "forward_test_trades.csv"), "w", newline="") as f:
        w = csv.writer(f); w.writerow(FT); w.writerows([ft("C_NOV", "2026-11-30"), ft("C_DEC", "2026-12-28"), ft("C_OPEN", "2026-12-28", "ACTIVE")])
    with open(os.path.join(c, "forward_test_trades_open.json"), "w") as f:
        f.write('{"date": "2026-12-28", "active": []}')


def rows_of(p):
    return ph.read(p)[1]


class WS:
    def __init__(self, title, vals): self.title, self.vals = title, vals
    def get_all_values(self): return [list(r) for r in self.vals]
    def delete_rows(self, a, b=None): del self.vals[a - 1:(b or a)]


def sheet(extra_dec=False):
    buy = [["🟢 BUY TRADES — ALL DAYS"], ["Date", "Entry_Time", "Timeframe", "Symbol", "Type", "Strike", "Entry"]]
    buy += [["2026-10-05", "10:00:00", "15M", "NIFTY", "CE", "26000", "100"]] * 30
    buy += [["2026-12-02", "10:00:00", "15M Intraday", "NIFTY", "CE", "26000", "100"]]          # in the file (N_DEC_1)
    if extra_dec:
        buy += [["2026-12-10", "11:11:00", "15M Intraday", "NIFTY", "PE", "25000", "90"]]       # only in the Sheet
    buy += [["my own note", "", "keep me"]]
    return [WS("BUY Trades", buy),
            WS("Daily PnL", [["📅 title"], ["Date", "BUY Trades"], ["2026-12-02", "1"], ["2026-10-05", "9"], ["2026-10-06", "9"], ["ALL DAYS", "19"]]),
            WS("Orders Log", [["Timestamp", "Mode"]] + [["2026-10-03 10:00:00", "PAPER"]] * 5 + [["2026-12-28 10:00:00", "TEST"]]),
            WS("NIFTY Scanner", [["2026-10-01", "not a trade tab"]]),
            WS("My notes", [["2026-10-01", "hand-made tab"]])]


SHEET = {}


def run(base, argv, answer, sheet_ok, extra_dec=False):
    ph.HERE = base
    app_py = os.path.join(base, "Options-angel_live-ok.py")
    if os.path.exists(app_py):
        os.remove(app_py)
    if sheet_ok:
        SHEET["tabs"] = sheet(extra_dec)
        with open(app_py, "w") as f:
            f.write("import tests_sheet\nSPREADSHEET_ID='x'\n"
                    "def get_gspread_client():\n    class C:\n        def open_by_key(s,k):\n"
                    "            class SS:\n                def worksheets(s): return tests_sheet.TABS\n            return SS()\n    return C()\n")
        mod = type(sys)("tests_sheet"); mod.TABS = SHEET["tabs"]; sys.modules["tests_sheet"] = mod
    old = builtins.input
    builtins.input = lambda *_: answer
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            code = ph.main(argv)
    finally:
        builtins.input = old
    return code, out.getvalue(), SHEET.get("tabs") if sheet_ok else None


base = tempfile.mkdtemp()
make(base)
before = {p: rows_of(p) for p in glob.glob(os.path.join(base, "**", "*.csv"), recursive=True)}

# A. preview counts per file
items = {os.path.relpath(p, base): (len(k), len(d), len(b)) for p, h, k, d, b in ph.plan(base)}
assert items["forward_test_trades.csv"] == (62, 406, 1), items          # 60 Dec + old ACTIVE + undated kept
assert items["live_orders_log.csv"] == (20, 3000, 0)
assert items["alerts_history.csv"] == (7, 500, 0)
assert items[os.path.join("instances", "CRUDEOIL", "forward_test_trades.csv")] == (2, 1, 0)
print("A preview: delete / keep / no-date per file, open trades kept: OK")

# B. sheet backup fails -> nothing deleted
code, out, calls = run(base, [], "DELETE", sheet_ok=False)
assert code == 2 and "Nothing deleted" in out, out
assert {p: rows_of(p) for p in before} == before
print("B failed sheet backup: nothing deleted: OK")

# C. file backup fails -> nothing deleted
real_copy = shutil.copy2
shutil.copy2 = lambda *a, **k: (_ for _ in ()).throw(OSError("disk full"))
code, out, calls = run(base, [], "DELETE", sheet_ok=True)
shutil.copy2 = real_copy
assert code == 2 and "Backup failed" in out and {p: rows_of(p) for p in before} == before, out
print("C failed file backup: nothing deleted: OK")

# D. anything but DELETE stops
code, out, tabs = run(base, [], "yes", sheet_ok=True)
assert code == 0 and "Nothing deleted" in out and {p: rows_of(p) for p in before} == before
assert len(tabs[0].vals) == 34
print("D answer other than DELETE: nothing deleted: OK")

# D2. the Sheet has a December trade the files lack -> stop, save it, delete nothing
code, out, tabs = run(base, [], "DELETE", sheet_ok=True, extra_dec=True)
assert code == 3 and "Nothing deleted" in out and {p: rows_of(p) for p in before} == before and len(tabs[0].vals) == 35, out
bk = sorted(glob.glob(os.path.join(base, "_backup_prune_*")))[-1]
only = ph.read(os.path.join(bk, "sheet_only_rows.csv"))
assert [only[0]] + only[1] == [["BUY Trades", "2026-12-10", "11:11:00", "15M Intraday", "NIFTY", "PE", "25000", "90"]], only
print("D2 December rows only in the Sheet: stopped, saved, nothing deleted: OK")

# E. DELETE: backup complete and identical, old rows gone, December / open / undated kept, sheet rewritten
code, out, tabs = run(base, [], "DELETE", sheet_ok=True)
assert code == 0, out
t = {w.title: w.vals for w in tabs}
assert len(t["BUY Trades"]) == 4 and t["BUY Trades"][-1] == ["my own note", "", "keep me"] and t["BUY Trades"][2][0] == "2026-12-02"
assert [r[0] for r in t["Daily PnL"]] == ["📅 title", "Date", "2026-12-02", "ALL DAYS"]
assert len(t["Orders Log"]) == 2 and t["NIFTY Scanner"] and t["My notes"] == [["2026-10-01", "hand-made tab"]]
bk = sorted(glob.glob(os.path.join(base, "_backup_prune_*")))[-1]
for p, rows in before.items():
    assert rows_of(os.path.join(bk, "files", os.path.relpath(p, base))) == rows, p
_h, _r = ph.read(os.path.join(bk, "sheet", "BUY Trades.csv"))
assert [_h] + _r == [[c for c in r] for r in sheet()[0].vals]
assert os.path.isfile(os.path.join(bk, "files", "instances", "CRUDEOIL", "forward_test_trades_open.json"))
ids = [r[0] for r in rows_of(os.path.join(base, "forward_test_trades.csv"))]
assert len(ids) == 62 and "N_OLD_OPEN" in ids and "N_NODATE" in ids and not any(i.startswith(("N_OCT", "N_NOV")) for i in ids)
assert len(rows_of(os.path.join(base, "live_orders_log.csv"))) == 20 and len(rows_of(os.path.join(base, "alerts_history.csv"))) == 7
assert [r[0] for r in rows_of(os.path.join(base, "instances", "CRUDEOIL", "forward_test_trades.csv"))] == ["C_DEC", "C_OPEN"]
assert ph.read(os.path.join(base, "forward_test_trades.csv"))[0] == FT
print("E DELETE: checked backup, only pre-December rows removed in files and in place in the Sheet: OK")

# F. second run: nothing to do
code, out, _ = run(base, [], "DELETE", sheet_ok=True)
assert code == 0 and "Nothing older" in out
# G. the app writing the file mid-run: that file is retried, never overwritten with stale rows
base2 = tempfile.mkdtemp(); make(base2)
p = os.path.join(base2, "forward_test_trades.csv")
real_write = ph.write
state = {"n": 0}
def racing_write(path, head, keep, m):
    if path == p and state["n"] == 0:
        state["n"] = 1
        with open(path, "a", newline="") as f:
            csv.writer(f).writerow(ft("N_DEC_NEW", "2026-12-28", "ACTIVE"))   # the app adds a trade
        os.utime(path, (m + 5, m + 5))
    return real_write(path, head, keep, m)
ph.write = racing_write
done = ph.prune(base2)
ph.write = real_write
ids = [r[0] for r in rows_of(p)]
assert "N_DEC_NEW" in ids and len(ids) == 63 and not any("STALE" in i for i in ids) and p in done
print("F/G rerun is a no-op; a file the app writes mid-run is re-read, its new trade kept: OK")
# H. every instances/<SYMBOL> engine's suffixed tabs are covered, other tabs are not
os.makedirs(os.path.join(base2, "instances", "SENSEX"))
ph.HERE = base2
tabs = {"BUY Trades SENSEX": [["2026-10-05", "x"], ["2026-12-05", "y"]], "Orders Log CRUDE": [["2026-11-30 10:00:00"]],
        "BUY Trades OTHER": [["2026-10-05"]], "SENSEX Scanner": [["2026-10-05"]]}
assert ph.sheet_plan(tabs, "2026-12-01", base2) == {"BUY Trades SENSEX": [1], "Orders Log CRUDE": [1]}
print("H suffixed tabs of every instances/<SYMBOL> engine: OK")
print("PRUNE HISTORY TESTS PASSED")
