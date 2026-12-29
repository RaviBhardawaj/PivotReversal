"""Generate for ALL at every hour (AJ, 29 Dec 00:01: "why not now for tomorrow"). After the close it
builds the next session's plan; after midnight and before the open it builds the plan for today's
session (the levels from the last completed day); at the weekend / on a holiday it builds the next
trading day's; during market hours it reports today's plan in use. NSE and MCX.
Run: python3 tests/test_generate_times.py"""
import os, sys, types
from datetime import datetime
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import trading_calendar as tcal
import glass_dashboard as gd

class FakeDT(datetime):
    v = datetime(2026, 12, 28, 23, 50)
    @classmethod
    def now(cls, tz=None): return cls.v
gd.datetime = FakeDT

calls = []
class Feed:
    lock = types.SimpleNamespace(__enter__=lambda *a: None, __exit__=lambda *a: None)
    def __init__(self): self.next_day_plan = {}; self._next_levels_date = "x"
    def build_next_day_levels(self, sym):
        calls.append(("evening", sym)); self.next_day_plan[sym] = {"setups": [1, 2, 3], "target_trading_date": "next", "missing_levels": []}
    def build_pre_open_plan(self, sym, now):
        calls.append(("pre_open", sym)); return {"setups": [1, 2], "target_trading_date": now.date().isoformat(), "missing_levels": []}
class Lock:
    def __enter__(self): return self
    def __exit__(self, *a): return False
Feed.lock = Lock()
saved = {}
m = types.SimpleNamespace(tcal=tcal, load_next_day_plan=lambda sym, now=None: saved.get(sym, {}))
m.feed = Feed()
dash = gd.GlassDashboard.__new__(gd.GlassDashboard)
dash.m = m

def gen(sym, when):
    FakeDT.v = when
    calls.clear()
    dash.snap = {"controls": {"symbol": sym}}
    return dash.next_day_build(), list(calls)

cases = [
    # (symbol, time, expected path)
    ("NIFTY", datetime(2026, 12, 28, 23, 50), "evening"),      # Mon after the close
    ("NIFTY", datetime(2026, 12, 29, 0, 1), "pre_open"),       # just after midnight (the bug)
    ("BSE", datetime(2026, 12, 29, 8, 59), "pre_open"),        # a stock, before the open
    ("NIFTY", datetime(2027, 1, 2, 11, 0), "evening"),         # Saturday: next trading day
    ("NIFTY", datetime(2026, 12, 25, 10, 0), "evening"),       # exchange holiday (Christmas)
    ("CRUDEOIL", datetime(2026, 12, 28, 23, 50), None),        # MCX still open (closes 23:55)
    ("CRUDEOIL", datetime(2026, 12, 28, 23, 58), "evening"),   # MCX just after its close
    ("CRUDEOIL", datetime(2026, 12, 29, 0, 1), "pre_open"),    # MCX just after midnight
    ("NATURALGAS", datetime(2026, 12, 29, 8, 30), "pre_open"),
]
for sym, when, want in cases:
    r, c = gen(sym, when)
    got = c[0][0] if c else None
    assert got == want, (sym, when, r, c)
    if want:
        assert r["ok"] and r["orders"] > 0, (sym, when, r)
    print(f"{sym:10s} {when:%a %d %b %H:%M}: {want or 'market open'} -> {r.get('message') or r.get('error')}")

# market hours: today's saved plan is reported as in use, not as an error; no build
saved["NIFTY"] = {"setups": [1] * 27, "target_trading_date": "2026-12-29", "missing_levels": []}
r, c = gen("NIFTY", datetime(2026, 12, 29, 11, 0))
assert r["ok"] and r["orders"] == 27 and not c and "today's plan is in use" in r["message"], r
r, c = gen("BANKNIFTY", datetime(2026, 12, 29, 11, 0))
assert r["ok"] and r.get("waiting") and not c and "market open" in r["message"], r     # waiting, not failed (29 Dec)
print("market hours: today's plan reported in use (27 orders); none saved -> a clear note: OK")
print("GENERATE TIME TESTS PASSED")
