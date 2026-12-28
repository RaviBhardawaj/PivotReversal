"""NIFTY gets the same SL rules as Crude (AJ, 21 Dec): BUY SL = the LL (never S3), SELL SL = the HH;
trailing after T1 -> cost, T2 -> T1, T3 -> T2; NIFTY squares off at 15:00.
Run: python3 tests/test_nifty_sl_rules.py"""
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
app.LOT_EXIT_LOTS = 1   # these cases cover the single-lot exit (old trades, broker orders); the 5-lot exit: test_lot_exit.py

W = tempfile.mkdtemp()
app.ENTRY_LEVELS_FILE = os.path.join(W, "entry_levels.json")
app.set_entry_levels({"CE": "S1", "PE": "S1", "SELL": "R1"}, save=False)
NOW = datetime(2026, 12, 21, 13, 0)
class FakeDT(datetime):
    @classmethod
    def now(cls, tz=None): return NOW
app.datetime = FakeDT
app.set_active_exchange("NFO")
os.environ["FORCE_MARKET_OPEN"] = "1"
fails = []
def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok: fails.append(msg)
EXP = "23DEC2026"
piv = app.calc_fib_pivots(300.0, 180.0, 240.0)
S1, S2, S3, P = piv["S1"], piv["S2"], piv["S3"], piv["P"]

# 1. live setup on a NIFTY strike: SL is the sweep LL, not S3 / S2
st = app.StrategyStrikeState("PE", 26000, expiry=EXP, mode="BUY")
t0 = datetime(2026, 12, 21, 10, 0)
ticks = [(230, 0), (200, 1), (S1 - 6, 5), (S1 - 2, 5), (S1 + 1, 6), (S1 + 1.5, 6), (S1 + 2, 7)]
for px, m in ticks:
    st.update_tick(px, piv, t0.replace(minute=m), opt_low=min(p for p, _ in ticks[:ticks.index((px, m)) + 1]))
    if st.state == "CONFIRMED_BUY":
        break
check(st.state == "CONFIRMED_BUY" and st.entry_sl == round(S1 - 6, 2) and st.entry_sl not in (round(S3, 2), round(S2, 2)),
      f"NIFTY PE BUY at S1: SL = sweep LL {S1 - 6:.2f} ({st.state}, SL {st.entry_sl})")

# 1b. whole LL: a deep dip in the morning, then a later shallow touch + reclaim -> SL = the morning low
st2 = app.StrategyStrikeState("CE", 26050, expiry=EXP, mode="BUY")
day_low = 0
seq = [(230, 9, 30), (150, 9, 40), (200, 9, 50), (225, 10, 0), (S1 - 1, 10, 5), (S1 + 1, 10, 6), (S1 + 1.5, 10, 6), (S1 + 2, 10, 7)]
for px, h, m in seq:
    day_low = px if not day_low else min(day_low, px)
    st2.update_tick(px, piv, datetime(2026, 12, 21, h, m), opt_low=day_low)
    if st2.state == "CONFIRMED_BUY":
        break
check(st2.state == "CONFIRMED_BUY" and st2.entry_sl == 150.0,
      f"whole LL: SL is the day's low 150 before the reclaim, not the last touch {S1 - 1:.2f} ({st2.state}, SL {st2.entry_sl})")

# 1c. 22 Dec open: a dip below S1 and back inside 09:15:xx is NOT a setup (opening minute)
st3 = app.StrategyStrikeState("CE", 26100, expiry=EXP, mode="BUY")
lo3 = 0
for sec, px in enumerate((S1 + 3, S1 - 4, S1 + 1, S1 + 1.5, S1 + 2)):
    lo3 = px if not lo3 else min(lo3, px)
    st3.update_tick(px, piv, datetime(2026, 12, 22, 9, 15, sec), opt_low=lo3)
check(st3.state != "CONFIRMED_BUY" and st3.trade_status == "Waiting",
      f"no BUY in the opening minute 09:15 ({st3.state}, {st3.trade_status})")

# 2. NIFTY trade in the tracker: trailing T1 -> cost, T2 -> T1, T3 -> T2
ft = app.ForwardTestTracker(os.path.join(W, "ft.csv")); ft.paper_only = True
t = ft.log_entry("NIFTY", "PE", 26000, "BUY", 100.0, 80.0, 120.0, 140.0, 160.0, 180.0, 200.0,
                 exchange="NFO", expiry=EXP)
for px in (121, 141, 161, 100, 81):
    r = ft.update_tick("PE", 26000, px, expiry=EXP, symbol="NIFTY")
    check(not r and t["SL"] == 80.0, f"NIFTY BUY LTP {px}: no trailing, SL stays the LL 80 ({t['SL']})")
r = ft.update_tick("PE", 26000, 79.5, expiry=EXP, symbol="NIFTY")
check(r and r.get("Exit_Reason") == "SL Hit", f"NIFTY BUY exits only at the LL ({r and r.get('Exit_Reason')})")

# 3. NIFTY SELL: SL = HH, trails the same way down
s = ft.log_entry("NIFTY", "CE", 26100, "SELL", 200.0, 220.0, 180.0, 160.0, 140.0, 120.0, 100.0,
                 exchange="NFO", expiry=EXP)
for px in (179, 159, 139, 200):
    ft.update_tick("CE", 26100, px, expiry=EXP, symbol="NIFTY")
    check(s["SL"] == 220.0, f"NIFTY SELL LTP {px}: no trailing, SL stays the HH 220 ({s['SL']})")

# 3b. a NIFTY trade an earlier build closed by a trailed SL today reopens at START with the LL
F3 = os.path.join(W, "ft3.csv")
o = app.ForwardTestTracker(F3); o.paper_only = True
x = o.log_entry("NIFTY", "PE", 25500, "BUY", 16.3, 14.65, 26.54, 37.0, 45.0, 55.0, 65.0, exchange="NFO", expiry=EXP)
x.update({"Trade_High": 51.2, "Exit_Price": 26.5, "Exit_Time": "09:15:22", "Status": "CLOSED",
          "Exit_Reason": "Trailing SL Hit", "PnL_Pts": 10.2})
o.active_trades.clear(); o._update_trade_in_file(x); o._save_snapshot()
p3 = app.ForwardTestTracker(F3)
act = p3.get_active_trades()
check(len(act) == 1 and act[0]["SL"] == 14.65 and act[0]["Entry_Price"] == 16.3 and act[0]["Status"] == "ACTIVE",
      f"PE 25500 closed by a trailed SL reopened at 16.3 with SL LL 14.65 ({[(a['Entry_Price'], a['SL']) for a in act]})")

# 4. NIFTY above-entry catch-up: SL = LL, never S3
f = app.FeedEngine(); f.forward_tracker = app.ForwardTestTracker(os.path.join(W, "ft2.csv"))
f.forward_tracker.paper_only = True; f.exchange = "NFO"
f.token_to_meta = {"9": {"symbol": "NIFTY", "strike": 25900, "opt_type": "CE", "expiry": EXP, "token": "9"}}
f.strike_pivots["9"] = dict(piv, token="9", opt_type="CE", strike=25900, expiry=EXP)
foc = {"all_4": [25900], "buy_pairs": [("CE", 25900)]}
f.focus_15m, f.focus_1h = foc, {}
f.daily_focus = {"15M": foc, "1H": {}, "focus_pairs": [("CE", 25900)]}
LL = round(S3 - 10, 2)
# stays above its entry all day (gap above S1): NO trade at a price it never traded (22 Dec)
above = [(datetime(2026, 12, 21, 9, 15), 240, 241, 230, 235)] + \
        [(datetime(2026, 12, 21, 10, i), 300, 302, 299, 301) for i in range(20)]
check(f.catch_up_missed_entries("NIFTY", now=NOW, fetch_bars=lambda *a: above) == [],
      "NIFTY strike that never traded at its entry price: no catch-up trade")
bars = [(datetime(2026, 12, 21, 9, 15), 240, 241, LL, 300)] + \
       [(datetime(2026, 12, 21, 10, i), 300, 302, 299, 301) for i in range(20)] + \
       [(datetime(2026, 12, 21, 11, 0), 200, 201, S1 - 0.5, S1 + 1)]          # trades AT the entry at 11:00
done = f.catch_up_missed_entries("NIFTY", now=NOW, fetch_bars=lambda *a: bars)
c = done[0] if done else {}
check(c.get("Initial_SL") == LL and c.get("Initial_SL") != round(S3, 2) and str(c.get("Entry_Time", "")).startswith("11:00"),
      f"NIFTY above-entry BUY: SL = LL {LL}, not S3 {S3:.2f} ({c.get('Initial_SL')})")

# 5. NIFTY squares off at 15:00 (Crude at 23:25)
check(app.trade_square_off_time({"Exchange": "NFO", "Symbol": "NIFTY"}).strftime("%H:%M") == "15:00", "NIFTY square-off 15:00")

print(f"\n{len(fails)} failure(s)" if fails else "\nall passed")
sys.exit(1 if fails else 0)
