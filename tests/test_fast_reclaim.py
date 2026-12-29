"""Fast reclaim BUY (AJ, 21 Dec): price touches the BUY level and trades back above it -> buy at once
near the level, no waiting for the 5M candle close. Run: python3 tests/test_fast_reclaim.py"""
import sys, os, types, importlib.util
from datetime import datetime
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
app.ENTRY_LEVELS_FILE = "/nonexistent/entry_levels.json"; app.set_entry_levels({"CE": "S1S2", "PE": "S1S2", "SELL": "R2"}, save=False)   # S2 / S1-first rules; the S1 setting: tests/test_buy_at_s1_only.py
class FakeDT(datetime):
    v=datetime(2026,10,9,9,30)
    @classmethod
    def now(cls,tz=None): return cls.v
app.datetime=FakeDT
os.environ.pop("FORCE_MARKET_OPEN",None)
at=lambda h,m,s=0: datetime(2026,10,9,h,m,s)

def run(piv, path, mode="BUY", ot="PE"):
    st=app.StrategyStrikeState(ot,23600,expiry="17NOV2026",mode=mode); hi=0; lo=1e9
    for ts,p in path:
        hi=max(hi,p); lo=min(lo,p); FakeDT.v=ts
        st.update_tick(p,piv,ts,opt_high=hi,opt_low=lo)
    return st


assert app.FAST_RECLAIM_BUY is True

# 1. 25600 PE, 21 Dec: S1 28.26 (S2 0.05), price sweeps to 25.25 and trades back above S1 ->
#    buy at once near S1, not at a 5M candle high (that trade was bought at 94.80)
PIV=app.calc_fib_pivots(164.0,32.6,38.75)
S1,P,R1=PIV["S1"],PIV["P"],PIV["R1"]
assert (S1,P,R1)==(28.26,78.45,128.64), (S1,P,R1)
path=[(at(9,15,5),31.0),(at(9,17),29.0),(at(9,18),27.0),(at(9,19),25.25),(at(9,20),27.9),(at(9,20,30),28.3)]
st=run(PIV,path)
assert st.state=="TRADING_IN_FAVOR_BUY" and st.conf_high==S1, (st.state,st.conf_high,st.signal)
st=run(PIV,path+[(at(9,20,31),28.5)])
assert st.state=="CONFIRMED_BUY" and st.trade_status=="Active", (st.state,st.signal)
assert st.entry_price==S1 and st.sl==25.25 and st.targets[0]==P, (st.entry_price,st.sl,st.targets)
assert app.buy_entry_ok(28.5, st.entry_price, st.sl, st.targets[0])          # the main loop records it at the LTP
e=app.check_option_entry(28.5,PIV,"PE",ll=st.ll,state=st.state,level=st.trigger_level)
assert e["entry"], e
print("1 25600 PE: touched S1, back above -> BUY @ %.2f (LTP 28.50) SL %.2f T1 %.2f: OK"%(st.entry_price,st.sl,st.targets[0]))

# 2. price already ran away from the level -> no buy; it buys when price comes back near the level
run_away=path[:-1]+[(at(9,20,30),33.0),(at(9,21),40.0)]
st=run(PIV,run_away)
assert st.state!="CONFIRMED_BUY", (st.state,st.signal)
st=run(PIV,run_away+[(at(9,24),28.4)])
assert st.state=="CONFIRMED_BUY" and st.entry_price==S1, (st.state,st.entry_price,st.signal)
print("2 run-away: no chase, buys on the pull-back to S1: OK")

# 3. falling price is not bought: a tick under S1 resets to SWEEP with the new LL
st=run(PIV,path[:-1]+[(at(9,20,30),24.0)])
assert st.state.startswith("SWEEP") and st.ll==24.0, (st.state,st.ll)
print("3 below the level again: sweep, new LL: OK")

# 4. came near the level but never touched it -> no fast buy (confirmation-candle rule applies)
near=[(at(9,15,5),31.0),(at(9,17),28.4),(at(9,18),28.45),(at(9,19),28.6)]
st=run(PIV,near)
assert st.state!="CONFIRMED_BUY" and st.state!="TRADING_IN_FAVOR_BUY", (st.state,st.signal)
print("4 near but untouched: no fast buy: OK")

# 5. switch off -> old rule (waits for the 5M candle close)
app.FAST_RECLAIM_BUY=False
st=run(PIV,path+[(at(9,20,31),28.5)])
app.FAST_RECLAIM_BUY=True
assert st.state!="CONFIRMED_BUY", (st.state,st.signal)
print("5 FAST_RECLAIM_BUY off: waits for the candle: OK")

# 6. 25800 CE, 21 Dec, S2 setting: price breaks S2 53.66 and falls to S3 24.02 -> never a buy at S3;
#    the S2 setup keeps the low as LL and buys once price is back above S2
app.set_entry_levels({"CE": "S2", "PE": "S2", "SELL": "R2"}, save=False)
PIV=app.calc_fib_pivots(134.0,56.4,114.45)
S2c,S3c=PIV["S2"],PIV["S3"]
assert (S2c,S3c)==(53.66,24.02), (S2c,S3c)
down=[(at(9,15,5),70.0),(at(9,20),55.0),(at(9,25),50.0),(at(9,40),30.0),(at(9,50),23.5),(at(9,55),24.5),(at(9,56),25.0),(at(9,57),26.0)]
st=run(PIV,down,ot="CE")
assert st.state!="CONFIRMED_BUY" and st.trigger_level!="S3", (st.state,st.trigger_level,st.signal)
st=run(PIV,down+[(at(10,30),53.8),(at(10,30,5),54.0)],ot="CE")
assert st.state=="CONFIRMED_BUY" and st.trigger_level=="S2" and st.entry_price==S2c and st.sl==23.5, (st.state,st.trigger_level,st.entry_price,st.sl)
print("6 25800 CE: no buy at S3 24.02; buys back above S2 @ %.2f SL %.2f: OK"%(st.entry_price,st.sl))

# 7. 25500 CE, 29 Dec: the strike starts watching (START / a reset) while price is already above S2;
#    the day's earlier low under S2 is not a fresh touch -> no fast buy on the next tick above S2.
#    A real tick at S2 afterwards still gives the fast buy.
st=app.StrategyStrikeState("CE",25800,expiry="17NOV2026",mode="BUY")
for ts,p in [(at(10,31),54.2),(at(10,31,5),54.4),(at(10,31,10),54.6)]:
    FakeDT.v=ts; st.update_tick(p,PIV,ts,opt_high=70.0,opt_low=50.0)
assert st.state!="CONFIRMED_BUY" and st.state!="TRADING_IN_FAVOR_BUY", (st.state,st.signal)
for ts,p in [(at(10,33),53.6),(at(10,33,5),53.8),(at(10,33,10),54.0)]:
    FakeDT.v=ts; st.update_tick(p,PIV,ts,opt_high=70.0,opt_low=50.0)
assert st.state=="CONFIRMED_BUY" and st.entry_price==S2c, (st.state,st.entry_price,st.signal)
print("7 25500 CE case: old low under S2 is no touch; a real tick at S2 then buys: OK")
app.set_entry_levels({"CE": "S1S2", "PE": "S1S2", "SELL": "R2"}, save=False)
print("FAST RECLAIM TESTS PASSED")
