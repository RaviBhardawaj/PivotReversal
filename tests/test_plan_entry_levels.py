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
# 4. a stock (RELIANCE, strikes 20 apart) after the close: the instrument list is not loaded, so the
#    strike step must come from the plan (its strikes), never NIFTY's 50 — BUY orders stay, SELL is added
app.Session.scrip_df = None
app.set_entry_levels({"SELL": "OFF"})
mtf_s = {"15-Min": app.calc_fib_pivots(1262, 1218, 1251), "1-Hour": app.calc_fib_pivots(1275, 1205, 1251)}
real_step = app.get_symbol_step
app.get_symbol_step = lambda sym, ex="NFO": 20
focus_s = app.select_daily_4_focus_strikes(mtf_s, 20)
app.get_symbol_step = real_step
assert app.get_symbol_step("RELIANCE", "NFO") == 50          # what the app would guess without the list
pairs_s = sorted({tuple(p) for tf in ("15M", "1H") for p in (focus_s.get(tf) or {}).get("buy_pairs", [])})
strikes_s = {}
for i, stk in enumerate(range(1160, 1360, 20)):
    for ot in ("CE", "PE"):
        t = str(5000 + 2 * i + (ot == "PE"))
        strikes_s[t] = {"token": t, "symbol": f"RELIANCE{exp}{stk}{ot}", "opt_type": ot, "strike": stk, "expiry": exp,
                        **app.calc_fib_pivots(40 + i, 20, 30)}
json.dump({"symbol": "RELIANCE", "basis_key": f"{target}:next", "strikes": strikes_s}, open(app.STRIKE_PIVOT_NEXT_CACHE, "w"))
assert app._strike_step_of(strikes_s) == 20
for with_focus in (False, True):
    plan_s = ndo.build_plan("RELIANCE", target, exp, mtf_s, focus_s, strikes_s, app.get_entry_levels())
    if not with_focus:
        plan_s.pop("focus_pairs")                                # a plan saved before this change
    json.dump({f"RELIANCE_{target}": plan_s}, open(os.path.join(W, "next_day_plans.json"), "w"))
    buys = sorted((x["type"], x["strike"]) for x in plan_s["setups"] if x["side"] == "BUY")
    assert buys and not plan_s["missing_levels"], plan_s["missing_levels"]
    app.set_entry_levels({"SELL": "R2"})
    p = app.load_next_day_plan("RELIANCE")
    assert sorted((x["type"], x["strike"]) for x in p["setups"] if x["side"] == "BUY") == buys, p["setups"]
    sells = sorted((x["type"], x["strike"]) for x in p["setups"] if x["side"] == "SELL")
    assert sells == sorted(set(buys)) and not p["missing_levels"], (sells, p["missing_levels"])
    app.set_entry_levels({"SELL": "OFF"})
    print(f"4 RELIANCE ({'saved strikes' if with_focus else 'old plan, step from its strikes'}): "
          f"{len(buys)} BUY kept, {len(sells)} SELL added: OK")
# 5. the plan already on the Mac (AJ, 28 Dec 18:25): saved by the 28 Dec version on NIFTY's 50 step,
#    with SELL already on, so its strikes had no levels (no BUY, no SELL) and the entry levels match
#    now. Loading it rebuilds it on the stock's own strikes and saves it once.
app.set_entry_levels({"SELL": "R2"})
broken = ndo.build_plan("RELIANCE", target, exp, mtf_s, app.select_daily_4_focus_strikes(mtf_s, 50), strikes_s,
                        app.get_entry_levels())
broken.pop("focus_pairs")
assert broken["missing_levels"], broken["setups"]
n_broken = len(broken["setups"])
json.dump({f"RELIANCE_{target}": broken}, open(os.path.join(W, "next_day_plans.json"), "w"))
p = app.load_next_day_plan("RELIANCE")
sides_s = sorted({(x["side"], x["level"]) for x in p["setups"]})
assert sides_s == [("BUY", "S1"), ("SELL", "R2")] and not p["missing_levels"], (sides_s, p["missing_levels"])
assert len(p["setups"]) > n_broken and sorted((x["type"], x["strike"]) for x in p["setups"] if x["side"] == "SELL") == sorted(set(buys))
stored = json.load(open(os.path.join(W, "next_day_plans.json")))[f"RELIANCE_{target}"]
assert stored["setups"] == p["setups"] and stored["focus_pairs"], stored.keys()
mt = os.path.getmtime(os.path.join(W, "next_day_plans.json"))
p2 = app.load_next_day_plan("RELIANCE")
assert p2["setups"] == p["setups"] and os.path.getmtime(os.path.join(W, "next_day_plans.json")) == mt   # not rewritten again
print(f"5 broken saved stock plan ({n_broken} orders, strikes missing, same entry levels): rebuilt to {len(p['setups'])} orders "
      f"{sides_s}, saved once: OK")

# 6. a stock whose strikes are 2.5 apart (BSE-style small steps): the right step is found
strikes_b = {}
for i in range(12):
    stk = 2700 + 10 * i
    for ot in ("CE", "PE"):
        t = str(7000 + 2 * i + (ot == "PE"))
        strikes_b[t] = {"token": t, "symbol": f"BSE{exp}{stk}{ot}", "opt_type": ot, "strike": stk, "expiry": exp,
                        **app.calc_fib_pivots(90 + i, 50, 70)}
mtf_b = {"15-Min": app.calc_fib_pivots(2790, 2730, 2760), "1-Hour": app.calc_fib_pivots(2800, 2720, 2760)}
assert app._plan_step("BSE", mtf_b, strikes_b) == 10, app._plan_step("BSE", mtf_b, strikes_b)
print("6 BSE: strike step 10 found from its saved strikes: OK")
# 7. after midnight, before the open (29 Dec 00:05): the plan for today's session is built from the
#    session's own levels (the last completed day's candle) when there are no next-session levels
class FakeDT(datetime):
    v = datetime(2026, 12, 29, 0, 5)
    @classmethod
    def now(cls, tz=None): return cls.v
real_dt = app.datetime
app.datetime = FakeDT
os.remove(app.STRIKE_PIVOT_NEXT_CACHE)
json.dump({"symbol": "NIFTY", "basis_key": "2026-12-29:session", "strikes": strikes}, open(app.STRIKE_PIVOT_CACHE, "w"))
app.set_entry_levels({"CE": "S1", "PE": "S1", "SELL": "R1R2"})
f = app.FeedEngine()
f.upcoming_expiries = lambda *a, **k: [exp]
f.fetch_and_map_all_strikes = lambda *a, **k: (_ for _ in ()).throw(AssertionError("levels already there: no fetch"))
plan7 = f.build_next_day_orders("NIFTY", exp, mtf)
assert plan7 and plan7["target_trading_date"] == "2026-12-29", plan7
assert {x["side"] for x in plan7["setups"]} == {"BUY", "SELL"} and not plan7["missing_levels"], plan7["missing_levels"]
f.mtf_pivots = mtf
plan7b = f.build_pre_open_plan("NIFTY", FakeDT.v)
assert plan7b["setups"] == plan7["setups"]
app.datetime = real_dt
print(f"7 00:05 before the open: today's plan from the session levels, {len(plan7['setups'])} orders (BUY and SELL): OK")
print("PLAN ENTRY LEVEL TESTS PASSED")
