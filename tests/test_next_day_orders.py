"""Next-day levels exactly TradingView's and next-day orders after the close (21 Dec):
 - trading calendar: weekends and exchange holidays skipped, close / roll / build times per symbol
 - the Next-Day Plan is the plan of the session shown now, never the oldest plan in the file
 - after the close the next session's orders are built from the next-session strike levels
 - levels rebuilt from 1-minute candles are replaced by the official daily candle once it is out,
   and the orders are rebuilt with them
Run: python3 tests/test_next_day_orders.py"""
import sys, os, json, tempfile, importlib.util
# tkinter is stubbed so the app module loads without a display
import types
# stub tkinter
tk=types.ModuleType("tkinter"); 
class _W: 
    def __init__(s,*a,**k): pass
    def __getattr__(s,n): return lambda *a,**k: None
for n in ["Tk","Label","Frame","Button","StringVar","BooleanVar","IntVar","Radiobutton","Checkbutton","Toplevel","Entry","Canvas","Scrollbar","Text","Menu","OptionMenu","Spinbox","PhotoImage","Listbox"]:
    setattr(tk,n,_W)
ttk=types.ModuleType("tkinter.ttk"); ttk.Combobox=_W; ttk.Treeview=_W; ttk.Style=_W; ttk.Scrollbar=_W; ttk.Notebook=_W; ttk.Progressbar=_W
mb=types.ModuleType("tkinter.messagebox")
tk.ttk=ttk; tk.messagebox=mb
sys.modules.update({"tkinter":tk,"tkinter.ttk":ttk,"tkinter.messagebox":mb})
import pandas as pd
from datetime import datetime
W=tempfile.mkdtemp()
_src=os.path.join(os.path.dirname(os.path.abspath(__file__)),"..","Options-angel_live-ok.py")
_spec=importlib.util.spec_from_file_location("app",_src); app=importlib.util.module_from_spec(_spec); _spec.loader.exec_module(app)
app.BASE_DIR=W; app.DATA_DIR=W
app.STRIKE_PIVOT_CACHE=os.path.join(W,"strike_pivot_cache.json")
app.STRIKE_PIVOT_NEXT_CACHE=os.path.join(W,"strike_pivot_cache_next.json")
app._DATA_SETTINGS_FILE=os.path.join(W,"data_settings.json")
app.time.sleep=lambda s: None
class FakeDT(datetime):
    v=datetime(2026,10,8,8,30)
    @classmethod
    def now(cls,tz=None): return cls.v
app.datetime=FakeDT

rows=[]; tok=5000; meta={}
for exp in ("13OCT2026","20OCT2026"):
    for k in range(22000,23550,50):
        for ot in ("CE","PE"):
            tok+=1; rows.append({"token":str(tok),"symbol":f"NIFTY{exp[:5]}26{k}{ot}","name":"NIFTY","expiry":exp,"strike":str(k*100),"lotsize":"75","instrumenttype":"OPTIDX","exch_seg":"NFO"})
            meta[str(tok)]=(exp,k,ot)
app.Session.scrip_df=pd.DataFrame(rows)
app.Session.auth_token=app.Session.feed_token="x"
mtf={"15-Min":app.calc_fib_pivots(22821.8,22597.1,22755.75),"1-Hour":app.calc_fib_pivots(23009.3,22417.65,22976.1),"Daily":{"C":22750}}
app.get_tv_multi_timeframe_pivots=lambda sym,force_refresh=False: mtf

DAYS=["2026-10-01","2026-10-05","2026-10-06","2026-10-07","2026-10-08","2026-10-09","2026-10-12"]
def candle(t,d,bump=0):
    exp,k,ot=meta[t]; base=(abs(22750-k)/7+40)*(1.3 if exp=="20OCT2026" else 1)+DAYS.index(d)*3.17+bump
    return [d+"T00:00:00+05:30", round(base,2), round(base*1.21,2), round(base*0.83,2), round(base*1.04,2), 1000]
state={"calls":0,"auth_fail_once":True,"empty":set(),"logins":0,"bump":0}
class Obj:
    def getCandleData(self,p):
        state["calls"]+=1
        if state["auth_fail_once"]:
            state["auth_fail_once"]=False
            return {"status":False,"message":"Invalid API Key","errorcode":"AG8004","data":""}
        t=p["symboltoken"]
        if t in state["empty"]: return {"status":True,"message":"SUCCESS","data":[]}
        today=FakeDT.v.strftime("%Y-%m-%d")
        return {"status":True,"data":[candle(t,d,state["bump"] if d==today else 0) for d in DAYS if d<=today]}
def login():
    state["logins"]+=1; app.Session.obj=Obj()
app.Session.login=classmethod(lambda cls: login())
app.Session.obj=Obj()

def tv(h,l,c):   # TradingView Pivot Points Standard, Fibonacci
    p=(h+l+c)/3; r=h-l
    return {"P":p,"R1":p+.382*r,"R2":p+.618*r,"R3":p+r,"S1":p-.382*r,"S2":p-.618*r,"S3":p-r}
def check(sp,t,day):
    c=candle(t,day); want=tv(c[2],c[3],c[4])
    for k,v in want.items():
        assert abs(sp[k]-max(round(v,2),0.05 if k[0]=="S" else 0))<0.006,(t,k,sp[k],v)
    assert sp["candle_date"]==day

state["auth_fail_once"]=False
app.dhan_daily_candles=lambda exch,tok,inst="OPTIDX",now=None: [tuple([r[0][:10]]+r[1:5]) for r in [candle(tok,d) for d in DAYS if d<FakeDT.v.strftime("%Y-%m-%d")]]
def intr(exch,tok,day,inst="OPTIDX"):
    c=candle(tok,day.isoformat()); return (day.isoformat(),c[1],c[2],c[3],c[4])
app.dhan_intraday_day=intr
launched=[]
import subprocess
subprocess.Popen=lambda *a,**k: launched.append(a[0])
FakeDT.v=datetime(2026,10,12,15,45)
f=app.FeedEngine(); f.spot_price["NIFTY"]=22750; f._start_pivot_watchdog=lambda: None


import trading_calendar as tcal, next_day_orders as ndo
from datetime import date
# 1) calendar
assert tcal.next_trading_day(date(2026,12,18))==date(2026,12,21)             # Fri -> Mon
assert tcal.next_trading_day(date(2026,12,24))==date(2026,12,28)             # Christmas Fri skipped
assert tcal.next_trading_day(date(2026,12,24),"SENSEX")==date(2026,12,28)
assert tcal.prev_trading_day(date(2026,12,28))==date(2026,12,24)
assert tcal.is_after_close(datetime(2026,12,21,15,29))==False and tcal.is_after_close(datetime(2026,12,21,15,30))
assert tcal.is_after_close(datetime(2026,12,25,10,0))                       # holiday: no session today
assert tcal.session_date(datetime(2026,12,21,15,34))==date(2026,12,21)
assert tcal.session_date(datetime(2026,12,21,15,35))==date(2026,12,22)
assert tcal.session_date(datetime(2026,12,24,16,0))==date(2026,12,28)
assert tcal.next_day_build_time().strftime("%H:%M")=="15:45"
assert not tcal.is_next_day_build_time(datetime(2026,12,21,15,44)) and tcal.is_next_day_build_time(datetime(2026,12,21,15,45))
assert tcal.is_next_day_build_time(datetime(2026,12,26,11,0))               # Saturday: any time
FakeDT.v=datetime(2026,12,24,16,0); assert app.pivot_session_date().isoformat()=="2026-12-28"
print("1 trading calendar (weekend, 25 Dec holiday, 15:30 close, 15:35 roll, 15:45 build): OK")

# 2) holidays from market_holidays.json
tcal.HOLIDAYS_FILE=os.path.join(W,"market_holidays.json")
json.dump({"NSE":["2027-01-26"]},open(tcal.HOLIDAYS_FILE,"w"))
assert tcal.next_trading_day(date(2027,1,25))==date(2027,1,27)
os.remove(tcal.HOLIDAYS_FILE); tcal._file_cache["mtime"]=None
print("2 extra holidays from market_holidays.json: OK")

# 3) order rules from one strike's levels
lv={"opt_type":"CE","strike":22700,"expiry":"13OCT2026","token":"1","S3":10,"S2":20,"S1":30,"P":50,"R1":70,"R2":80,"R3":90}
focus={"15M":{"buy_pairs":[("CE",22700)]},"1H":{"buy_pairs":[("CE",22700),("PE",22800)]}}
st,miss=ndo.build_setups("NIFTY","2026-10-13","13OCT2026",focus,{"1":lv},{"CE":"S1","PE":"S1","SELL":"OFF"})
assert miss==["22800 PE"] and len(st)==1, (miss,st)
s=st[0]; assert (s["side"],s["level"],s["entry_price"],s["sl"],s["target_1"],s["target_5"],s["timeframe"])==("BUY","S1",30,20,50,94.5,"15M & 1H"), s
st,_=ndo.build_setups("NIFTY","2026-10-13","13OCT2026",focus,{"1":lv},{"CE":"S1S2","PE":"S1","SELL":"R2"})
assert [(x["side"],x["level"],x["entry_price"],x["sl"],x["target_1"]) for x in st]==[("BUY","S1",30,20,50),("BUY","S2",20,10,30),("SELL","R2",80,90,70)], st
st,_=ndo.build_setups("NIFTY","2026-10-13","13OCT2026",focus,{"1":lv},{"CE":"OFF","PE":"S1","SELL":"OFF"})
assert st==[]
print("3 order rules: S1 / S1->S2 / SELL R2 / OFF, planned SL and targets, missing levels listed: OK")

# 4) after the close: next-day levels (1-minute rebuild, official candle not out yet) and orders
FakeDT.v=datetime(2026,10,12,15,45)
f=app.FeedEngine(); f.spot_price["NIFTY"]=22750; f._start_pivot_watchdog=lambda: None
app.set_entry_levels({"CE":"S1","PE":"S1","SELL":"OFF"},save=False)
f.build_next_day_levels("NIFTY")
nj=json.load(open(app.STRIKE_PIVOT_NEXT_CACHE))
assert nj["basis_key"]=="2026-10-13:next"
assert all(v["source"]=="Dhan 1-min" for v in nj["strikes"].values())
plans=json.load(open(os.path.join(W,"next_day_plans.json")))
plan=plans["NIFTY_2026-10-13"]
assert plan["target_trading_date"]=="2026-10-13" and plan["setups"] and not plan["missing_levels"], plan.get("missing_levels")
for s in plan["setups"]:
    sp=ndo.find_levels(nj["strikes"],s["type"],s["strike"],s["expiry"])
    T=lambda v: round(round(v/0.05)*0.05,2)       # order prices are on the 0.05 tick
    assert s["side"]=="BUY" and s["level"]=="S1" and s["entry_price"]==T(sp["S1"]) and s["sl"]==T(sp["S2"]) and s["target_1"]==T(sp["P"]), s
    assert s["expiry"]=="13OCT2026"
print("4 after the close: %d next-day order(s) for 13 Oct from the next-session levels: OK"%len(plan["setups"]))

# 5) the official daily candle comes out (it differs from the 1-minute rebuild): levels and orders upgraded
OFF=0.85
app.dhan_daily_candles=lambda exch,tok,inst="OPTIDX",now=None: [tuple([r[0][:10]]+r[1:4]+[round(r[4]+OFF,2)]) for r in [candle(tok,d) for d in DAYS if d<=FakeDT.v.strftime("%Y-%m-%d")]]
FakeDT.v=datetime(2026,10,12,19,30)
assert f.upgrade_next_session_levels(FakeDT.v)
assert not f.upgrade_next_session_levels(FakeDT.v)            # not again within 15 minutes
nj=json.load(open(app.STRIKE_PIVOT_NEXT_CACHE))
assert all(v["source"]=="Dhan" for v in nj["strikes"].values()), {v["source"] for v in nj["strikes"].values()}
for t,v in nj["strikes"].items():
    c=candle(t,"2026-10-12"); want=tv(c[2],c[3],round(c[4]+OFF,2))
    assert abs(v["raw"]["P"]-round(want["P"],2))<0.006 and abs(v["raw"]["S1"]-max(round(want["S1"],2),0.05))<0.006, (t,v,want)
    assert all(abs(v[k]-round(round(v["raw"][k]/0.05)*0.05,2))<1e-9 for k in ("P","S1","S2","R1","R2")), v   # on the tick
plan=json.load(open(os.path.join(W,"next_day_plans.json")))["NIFTY_2026-10-13"]
for s in plan["setups"]:
    sp=ndo.find_levels(nj["strikes"],s["type"],s["strike"],s["expiry"])
    assert s["entry_price"]==round(round(sp["S1"]/0.05)*0.05,2) and s["level_source"]=="Dhan", s
f._last_next_upgrade=0
assert not f.upgrade_next_session_levels(FakeDT.v)            # all official now: nothing to do
print("5 official daily candle replaces the 1-minute rebuild; orders rebuilt with TradingView's levels: OK")

# 6) the Next-Day Plan shown is the session's own plan, never the oldest one in the file
plans=json.load(open(os.path.join(W,"next_day_plans.json")))
old={"symbol":"NIFTY","target_trading_date":"2026-10-05","setups":[{"strike":1}]}
newer={"symbol":"NIFTY","target_trading_date":"2026-10-12","setups":[{"strike":2}]}
json.dump({"NIFTY_2026-10-05":old,"NIFTY_2026-10-12":newer,**plans},open(os.path.join(W,"next_day_plans.json"),"w"))
assert app.load_next_day_plan("NIFTY")["target_trading_date"]=="2026-10-13"        # after the close
FakeDT.v=datetime(2026,10,12,11,0)
assert app.load_next_day_plan("NIFTY")["target_trading_date"]=="2026-10-12"        # during the session
FakeDT.v=datetime(2026,10,20,11,0)
assert app.load_next_day_plan("NIFTY")=={}                                          # only past plans
assert app.load_next_day_plan("BANKNIFTY")=={}
print("6 Next-Day Plan = the session's plan (not the oldest, never a past one): OK")
print("NEXT-DAY ORDER TESTS PASSED")
