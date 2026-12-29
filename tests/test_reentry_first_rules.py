"""Re-entry after an SL follows the first entry's rules (AJ, 29 Dec): the SL hit itself is never the
sweep; the strike starts again from WAITING and needs price at the level, a new LL, a fresh touch
and the reclaim, as the first entry. Run: python3 tests/test_reentry_first_rules.py"""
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
app.ENTRY_LEVELS_FILE = "/nonexistent/entry_levels.json"
class FakeDT(datetime):
    v=datetime(2026,12,29,9,30)
    @classmethod
    def now(cls,tz=None): return cls.v
app.datetime=FakeDT
os.environ.pop("FORCE_MARKET_OPEN",None)
at=lambda h,m,s=0: datetime(2026,12,29,h,m,s)
hi=[0.0]; lo=[1e9]
def feed(st,piv,path):
    for ts,p in path:
        hi[0]=max(hi[0],p); lo[0]=min(lo[0],p); FakeDT.v=ts
        st.update_tick(p,piv,ts,opt_high=hi[0],opt_low=lo[0])
def sl_close(st):            # what the main loop does when the tracker closes the trade on its SL
    st.trade_status="SL Hit Closed"; st.state="WAITING"; st.sl_hit_count+=1

# 25500 CE levels of 29 Dec (P 25.95, S1 12.65, S2 4.40), S2 setting
app.set_entry_levels({"CE": "S2", "PE": "S2", "SELL": "OFF"}, save=False)
PIV={"P":25.95,"S1":12.65,"S2":4.40,"S3":-8.87+0.0,"R1":39.30,"R2":47.55,"R3":60.85}
PIV["S3"]=0.05
st=app.StrategyStrikeState("CE",25500,expiry="29DEC2026",mode="BUY")
feed(st,PIV,[(at(10,20),6.0),(at(10,25),4.30),(at(10,26),4.15),(at(10,27),4.45),(at(10,27,5),4.50)])
assert st.state=="CONFIRMED_BUY" and st.entry_price==4.40 and st.sl==4.15, (st.state,st.entry_price,st.sl,st.signal)
st.trade_status="Active"
print("1 first entry: S2 touched, back above -> BUY 4.40 SL 4.15: OK")

# SL hit at 4.10; the next ticks bounce straight back above S2: the SL hit itself is no sweep
sl_close(st)
feed(st,PIV,[(at(10,40),4.10)])
assert st.state.startswith("SWEEP_S2") and st.trade_status=="Waiting", (st.state,st.trade_status)
assert st.entry_price==0 and not st.targets, "old trade kept"
feed(st,PIV,[(at(10,41),3.80),(at(10,42),4.45),(at(10,42,5),4.50)])
assert st.state=="CONFIRMED_BUY" and st.entry_price==4.40 and st.sl<=3.80, (st.state,st.entry_price,st.sl,st.signal)
print("2 re-entry: new sweep of S2, new LL %.2f, fast reclaim as the first entry: OK"%st.sl)

# 3. after an SL with price well above the level (no tick at S2 since): no re-entry
st=app.StrategyStrikeState("CE",25500,expiry="29DEC2026",mode="BUY")
hi[0]=0; lo[0]=1e9
feed(st,PIV,[(at(11,0),6.0),(at(11,5),4.30),(at(11,6),4.45),(at(11,6,5),4.50)])
assert st.state=="CONFIRMED_BUY", st.state
st.trade_status="Active"; sl_close(st)
feed(st,PIV,[(at(11,10),5.5),(at(11,11),6.0),(at(11,12),6.5)])
assert st.state!="CONFIRMED_BUY" and "Closed" in st.trade_status, (st.state,st.trade_status)
print("3 price away from S2 after the SL: waits for S2, no re-entry: OK")

# 4. S1 -> S2: after an S1 trade's SL the second try is at S2 (23 Nov), with the first entry's rules
app.set_entry_levels({"CE": "S1S2", "PE": "S1S2", "SELL": "OFF"}, save=False)
st=app.StrategyStrikeState("CE",25500,expiry="29DEC2026",mode="BUY")
hi[0]=0; lo[0]=1e9
feed(st,PIV,[(at(9,20),20.0),(at(9,25),12.0),(at(9,26),12.70),(at(9,26,5),12.80)])
assert st.state=="CONFIRMED_BUY" and st.trigger_level=="S1" and st.entry_price==12.65, (st.state,st.trigger_level,st.entry_price)
st.trade_status="Active"; sl_close(st)
feed(st,PIV,[(at(9,40),11.5),(at(9,41),12.80),(at(9,42),12.90)])
assert st.state!="CONFIRMED_BUY", ("no second S1 entry", st.state, st.signal)
feed(st,PIV,[(at(10,20),4.30),(at(10,21),4.45),(at(10,21,5),4.50)])
assert st.state=="CONFIRMED_BUY" and st.trigger_level=="S2" and st.entry_price==4.40, (st.state,st.trigger_level,st.entry_price,st.signal)
print("4 S1 -> S2: re-entry at S2 only, on the first entry's rules: OK")
print("RE-ENTRY TESTS PASSED")
