"""SELL "R1 → R2" (AJ, 28 Dec): the mirror of BUY "S1 → S2". R1 is the first sell try with the R2
structure; once price reaches R2 the R1 setup is dropped and R2 is the level for the rest of the day.
Also: the choice is accepted everywhere a SELL level is chosen (dashboard, next-day orders, Upcoming,
futures watchlist). Run: python3 tests/test_sell_r1r2.py"""
import sys, os, types, importlib.util
from datetime import datetime
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
tk=types.ModuleType("tkinter")
class _W:
    def __init__(s,*a,**k): pass
    def __getattr__(s,n): return lambda *a,**k: None
for n in ["Tk","Label","Frame","Button","StringVar","BooleanVar","IntVar","Radiobutton","Checkbutton","Toplevel","Entry","Canvas","Scrollbar","Text","Menu","OptionMenu","Spinbox","PhotoImage","Listbox"]:
    setattr(tk,n,_W)
ttk=types.ModuleType("tkinter.ttk"); ttk.Combobox=_W; ttk.Treeview=_W; ttk.Style=_W; ttk.Scrollbar=_W; ttk.Notebook=_W; ttk.Progressbar=_W
mb=types.ModuleType("tkinter.messagebox"); tk.ttk=ttk; tk.messagebox=mb
sys.modules.update({"tkinter":tk,"tkinter.ttk":ttk,"tkinter.messagebox":mb})
_src=os.path.join(os.path.dirname(os.path.abspath(__file__)),"..","Options-angel_live-ok.py")
_spec=importlib.util.spec_from_file_location("app",_src); app=importlib.util.module_from_spec(_spec); _spec.loader.exec_module(app)
app.ENTRY_LEVELS_FILE = "/nonexistent/entry_levels.json"
class FakeDT(datetime):
    v=datetime(2026,10,9,9,30)
    @classmethod
    def now(cls,tz=None): return cls.v
app.datetime=FakeDT
os.environ.pop("FORCE_MARKET_OPEN",None)
at=lambda h,m,s=0: datetime(2026,10,9,h,m,s)

def run(piv, path, ot="CE"):
    st=app.StrategyStrikeState(ot,23600,expiry="17NOV2026",mode="SELL"); hi=0; lo=1e9
    for ts,p in path:
        hi=max(hi,p); lo=min(lo,p); FakeDT.v=ts
        st.update_tick(p,piv,ts,opt_high=hi,opt_low=lo)
    return st

# 0. the choice exists and is saved as R1R2 ("R1 → R2" from the dashboard too)
assert "R1R2" in app.ENTRY_LEVEL_CHOICES["SELL"], app.ENTRY_LEVEL_CHOICES
assert app._clean_entry_levels({"SELL": "R1 → R2"})["SELL"] == "R1R2"
assert app.ENTRY_LEVELS_DEFAULT["SELL"] == "OFF"       # what SELL is set to by default is unchanged
app.set_entry_levels({"CE": "S1", "PE": "S1", "SELL": "R1R2"}, save=False)
assert app.entry_level("SELL") == "R1R2" and app.sell_enabled()
print("0 SELL choices R2 / R1 / R1 → R2 / Off; default still Off: OK")

PIV=app.calc_fib_pivots(226.05,122.45,132.6)
S2,S1,P,R1,R2,R3,S3=(PIV[k] for k in ("S2","S1","P","R1","R2","R3","S3"))
assert R1*1.03 < R2*0.99

OPEN=[(at(9,16),R1*0.93),(at(9,20),R1*0.95),(at(9,25),R1*0.97)]
SWEEP=[(at(9,30,10),R1*1.015),(at(9,31),R1*1.03),(at(9,33),R1*0.996),(at(9,34),R1*0.988)]   # HH = R1*1.03
RETEST=[(at(9,35),R1*0.994),(at(9,36),R1*0.992)]
BREAK=[(at(9,37),R1*0.985)]

# 1. R1 first: R2 untouched -> SELL at R1, SL = HH, the R1 target ladder
st=run(PIV,OPEN[:1])
assert st.trigger_level=="R1" and st.state=="WAITING", (st.state,st.trigger_level)
st=run(PIV,OPEN+SWEEP+RETEST+BREAK)
assert st.state=="CONFIRMED_SELL" and st.trade_status=="Active" and st.trigger_level=="R1", (st.state,st.trigger_level,st.signal)
assert st.sl==round(R1*1.03,2) and st.entry_price<R1, (st.entry_price,st.sl)
assert st.targets[:4]==[P,S1,S2,S3], st.targets
print("1 R1 push, R2 untouched: SELL @ %.2f SL(HH) %.2f targets %s: OK"%(st.entry_price,st.sl,st.targets))

# 2. R2 reached before the entry -> R1 setup dropped, R2 takes over (no R1 entry)
st=run(PIV,OPEN+SWEEP+[(at(9,35),R2*0.995)])
assert st.trade_status=="Waiting" and st.trigger_level=="R2" and st.state.startswith("SWEEP_R2"), (st.state,st.trigger_level)
st=run(PIV,OPEN+SWEEP+[(at(9,35),R2*0.995),(at(9,36),R1*0.992),(at(9,37),R1*0.985)])
assert not (st.trade_status=="Active" and st.trigger_level=="R1"), (st.state,st.signal)
print("2 R2 reached mid-setup: R1 dropped, R2 setup takes over: OK")

# 3. R2 already reached earlier today -> a later R1 push is not sold at R1
EARLY=[(at(9,16),R1*0.95),(at(9,18),R2*0.996),(at(9,20),R1*0.94),(at(9,25),R1*0.95)]
st=run(PIV,EARLY+SWEEP+RETEST+BREAK)
assert st.trigger_level!="R1" and not (st.trade_status=="Active" and st.trigger_level=="R1"), (st.state,st.trigger_level,st.signal)
print("3 R2 already reached today: no R1 entry: OK")

# 4. the R1 and R2 settings are unchanged: R2 never sells at R1, R1 sells at R1
app.set_entry_levels({"SELL": "R2"}, save=False)
st=run(PIV,OPEN+SWEEP+RETEST+BREAK)
assert st.trade_status=="Waiting" and st.trigger_level!="R1", (st.state,st.trigger_level)
app.set_entry_levels({"SELL": "R1"}, save=False)
st=run(PIV,OPEN+SWEEP+RETEST+BREAK)
assert st.trade_status=="Active" and st.trigger_level=="R1", (st.state,st.trigger_level,st.signal)
print("4 R2 and R1 settings behave as before: OK")

# 5. next-day orders list both tries; Upcoming drops the R1 re-entry (it comes from R2)
import next_day_orders as ndo, upcoming_trades as ut, futures_watch as fw
lv={"opt_type":"CE","strike":25000,"expiry":"30DEC2026","token":"1",**PIV}
setups,_=ndo.build_setups("NIFTY","2026-12-28","30DEC2026",{"15M":{"buy_pairs":[("CE",25000)]}},{"1":lv},
                          {"CE":"OFF","PE":"OFF","SELL":"R1R2"})
assert [(s["side"],s["level"]) for s in setups]==[("SELL","R1"),("SELL","R2")], [(s["side"],s["level"]) for s in setups]
print("5 next-day orders: SELL R1 first try and R2 second try: OK")
sl_hit={"trade_status":"SL Hit Closed","sl_hit_count":1}
assert not ut._done_today({"side":"SELL","level":"R1","type":"CE"}, sl_hit, {"SELL":"R1R2"})   # R2 untouched: R1 again (29 Dec)
assert ut._done_today({"side":"SELL","level":"R1","type":"CE"}, dict(sl_hit, r2_reached=True), {"SELL":"R1R2"})
assert not ut._done_today({"side":"SELL","level":"R2","type":"CE"}, sl_hit, {"SELL":"R1R2"})
assert not ut._done_today({"side":"SELL","level":"R1","type":"CE"}, sl_hit, {"SELL":"R1"})
print("5b Upcoming: after an R1 SL the re-entry is at R1 while R2 is untouched, from R2 once reached: OK")

# 6. futures watchlist accepts it
assert "R1R2" in fw.SELL_CHOICES and fw.level_txt("R1R2") == "R1 → R2"
W=__import__("tempfile").mkdtemp()
assert fw.change({"action": "levels", "sell": "R1R2"}, W)["watchlist"]["sell"] == "R1R2"
print("6 futures watchlist SELL choice R1 → R2: OK")
print("SELL R1 → R2 TESTS PASSED")
