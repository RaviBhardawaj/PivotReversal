"""Trailing SL (AJ, 21 Dec), BUY and SELL: entered with the LL / HH; after T1 the SL is cost (entry),
after T2 it is T1, after T3 it is T2 (after T4, T3).
Run: python3 tests/test_trailing_sl.py"""
import sys, os, types, importlib.util
from datetime import datetime, timedelta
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
app.LOT_EXIT_LOTS = 1   # these cases cover the single-lot exit (old trades, broker orders); the 5-lot exit: test_lot_exit.py
assert app.TRAIL_SL is True and app.TRAIL_SL_EXCHANGES == set()
# NIFTY (22 Dec): no trailing, the SL stays the LL through the targets
tn=dict(Action="BUY", Type="PE", Strike=26000, Symbol="NIFTY", Exchange="NFO", Entry_Price=47.0, SL=20.0, Initial_SL=20.0,
        Target_1=60, Target_2=80, Target_3=100, Target_4=120, Target_5=140, Target_Hit=0)
for px in (61, 81, 101, 47, 30):
    closed, why, pnl = app.fwd_exit_check(tn, px)
    assert not closed and tn["SL"] == 20.0, (px, tn["SL"], why)
assert app.fwd_exit_check(tn, 19.9)[1] == "SL Hit"
print("0 NIFTY: no trailing, SL stays the LL 20 through T3 and the pull-back; exit only at the LL: OK")
app.TRAIL_SL_EXCHANGES = {"NFO", "MCX"}   # the ladder below is the Crude (MCX) rule

def tr(action, entry, sl, ts):
    return dict(Action=action, Type="PE", Strike=22400, Entry_Price=entry, SL=sl, Initial_SL=sl,
                **{f"Target_{i+1}": t for i, t in enumerate(ts)}, Target_Hit=0)

# 1. BUY ladder
t=tr("BUY",47.0,20.0,[60,80,100,120,140])
for px,want in ((50,20.0),(61,47.0),(81,60),(101,80),(121,100)):
    closed,why,pnl=app.fwd_exit_check(t,px)
    assert not closed and t["SL"]==want, (px,t["SL"],why)
closed,why,pnl=app.fwd_exit_check(t,99.5)
assert closed and why=="Trailing SL Hit", why
print("1 BUY: T1 -> SL cost 47, T2 -> T1 60, T3 -> T2 80, T4 -> T3 100; exits at the trailed SL: OK")

# 2. BUY after T1 only: back to cost closes at breakeven
t=tr("BUY",47.0,20.0,[60,80,100,120,140])
app.fwd_exit_check(t,61)
closed,why,pnl=app.fwd_exit_check(t,47.0)
assert closed and why=="Trailing SL Hit" and pnl==0.0, (why,pnl)
print("2 BUY: after T1, back to entry closes at cost: OK")

# 3. SELL ladder
t=tr("SELL",516.25,538.0,[464.56,363.25,261.94,199.36,98.05])
for px,want in ((520,538.0),(460,516.25),(360,464.56),(260,363.25)):
    closed,why,pnl=app.fwd_exit_check(t,px)
    assert not closed and t["SL"]==want, (px,t["SL"],why)
closed,why,pnl=app.fwd_exit_check(t,364)
assert closed and why=="Trailing SL Hit", why
print("3 SELL: T1 -> cost, T2 -> T1, T3 -> T2; exits at the trailed SL: OK")

# 4. T5 still closes the trade
t=tr("BUY",47.0,20.0,[60,80,100,120,140])
closed,why,pnl=app.fwd_exit_check(t,141)
assert closed and why=="Target 5 Hit"
print("4 T5 still exits: OK")

# 5. the live state machine trails the same way
st=app.StrategyStrikeState("PE",22400,expiry="13OCT2026",mode="BUY")
st.state="CONFIRMED_BUY"; st.trade_status="Active"; st.entry_price=47.0; st.sl=st.entry_sl=20.0
st.targets=[60,80,100,120,140]; st.signal="★ BUY PE"
st.locked_pivots=None
piv={"S3":5,"S2":20.5,"S1":40,"P":60,"R1":80,"R2":100,"R3":120}
now=datetime(2026,10,13,10,0)
class FakeDT(datetime):
    @classmethod
    def now(cls,tz=None): return now
app.datetime=FakeDT
for i,(px,want) in enumerate(((61,47.0),(81,60),(101,80))):
    st.update_tick(px,piv,now+timedelta(minutes=i))
    assert st.sl==want, (px,st.sl,st.trade_status)
print("5 strategy state: SL cost after T1, T1 after T2, T2 after T3: OK")
print("TRAILING SL TESTS PASSED")
