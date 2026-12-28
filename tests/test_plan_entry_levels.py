"""A stored next-session plan follows the entry levels (AJ, 28 Dec: "strikes for sell is not
mapped"): SELL switched on after the plan was built (with SELL Off) adds its SELL orders on the
same strikes; switching it Off again drops them. Run: python3 tests/test_plan_entry_levels.py"""
import os, sys, json, types, tempfile, importlib.util
from datetime import datetime, timedelta
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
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
import next_day_orders as ndo

W = tempfile.mkdtemp()
app.BASE_DIR = W; app.DATA_DIR = W
app.STRIKE_PIVOT_CACHE = os.path.join(W, "strike_pivot_cache.json")
app.STRIKE_PIVOT_NEXT_CACHE = os.path.join(W, "strike_pivot_cache_next.json")
app.ENTRY_LEVELS_FILE = os.path.join(W, "entry_levels.json")
app.set_entry_levels({"CE": "S1", "PE": "S1", "SELL": "OFF"})

target = (datetime.now().date() + timedelta(days=1)).isoformat()
exp = (datetime.now().date() + timedelta(days=8)).strftime("%d%b%Y").upper()
mtf = {"15-Min": app.calc_fib_pivots(25700, 25400, 25600), "1-Hour": app.calc_fib_pivots(25800, 25300, 25600)}
focus = app.select_daily_4_focus_strikes(mtf, 50)
pairs = sorted({tuple(p) for tf in ("15M", "1H") for p in (focus.get(tf) or {}).get("buy_pairs", [])})
assert pairs, focus
strikes = {}
for i, (ot, stk) in enumerate(pairs):
    strikes[str(1000 + i)] = {"token": str(1000 + i), "symbol": f"NIFTY{exp}{stk}{ot}", "opt_type": ot, "strike": stk,
                              "expiry": exp, **app.calc_fib_pivots(120 + i, 80, 100)}
json.dump({"symbol": "NIFTY", "basis_key": f"{target}:next", "strikes": strikes}, open(app.STRIKE_PIVOT_NEXT_CACHE, "w"))
plan = ndo.build_plan("NIFTY", target, exp, mtf, focus, strikes, app.get_entry_levels())
json.dump({f"NIFTY_{target}": plan}, open(os.path.join(W, "next_day_plans.json"), "w"))
app.pivot_session_date = lambda now=None, sym=None: datetime.fromisoformat(target).date()

sides = lambda p: sorted({s["side"] for s in p.get("setups", [])})
p0 = app.load_next_day_plan("NIFTY")
assert sides(p0) == ["BUY"] and p0["entry_levels"]["SELL"] == "OFF", sides(p0)
print(f"1 plan built with SELL Off: {len(p0['setups'])} BUY orders, no SELL: OK")

for lvl, want in (("R2", ["R2"]), ("R1R2", ["R1", "R2"]), ("R1", ["R1"])):
    app.set_entry_levels({"SELL": lvl})
    p = app.load_next_day_plan("NIFTY")
    sell = [s for s in p["setups"] if s["side"] == "SELL"]
    assert sell and sorted({s["level"] for s in sell}) == want, (lvl, [(s["strike"], s["level"]) for s in sell])
    assert {(s["type"], s["strike"]) for s in sell} == {(s["type"], s["strike"]) for s in p["setups"] if s["side"] == "BUY"}
    stored = json.load(open(os.path.join(W, "next_day_plans.json")))[f"NIFTY_{target}"]
    assert stored["entry_levels"]["SELL"] == lvl and len(stored["setups"]) == len(p["setups"])
    print(f"2 SELL {lvl}: {len(sell)} SELL orders added on the plan's strikes, stored plan updated: OK")

app.set_entry_levels({"SELL": "OFF"})
assert sides(app.load_next_day_plan("NIFTY")) == ["BUY"]
print("3 SELL Off again: SELL orders dropped: OK")
print("PLAN ENTRY LEVEL TESTS PASSED")
