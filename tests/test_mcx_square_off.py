"""Square-off goes by each trade's own exchange: NIFTY 15:00, Crude (MCX) 23:00 (since 1 Jan 2027).
Run: python3 tests/test_mcx_square_off.py"""
import sys, os, types, importlib.util, tempfile, csv, json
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
app.LOT_EXIT_LOTS = 1   # these cases cover the single-lot exit (old trades, broker orders); the 5-lot exit: test_lot_exit.py
class FakeDT(datetime):
    v=datetime(2026,10,9,11,25,0)
    @classmethod
    def now(cls,tz=None): return cls.v
app.datetime=FakeDT
app.TRAIL_SL=True   # these cases cover the trailing-SL path (off in the app since 13 Oct)
os.environ.pop("FORCE_MARKET_OPEN",None)
app.set_active_exchange("NFO")    # the NIFTY instance, where the user switched to Crude

D=tempfile.mkdtemp(); F=os.path.join(D,"forward_test_trades.csv")
def tracker():
    t=app.ForwardTestTracker(F); t.paper_only=True; return t
def rows(): return {r["Trade_ID"]:r for r in csv.DictReader(open(F))}
FakeDT.v=datetime(2026,12,21,11,0)   # a normal December day (US winter: MCX closes 23:55)
assert app.trade_square_off_time({"Exchange":"MCX"}).strftime("%H:%M")=="23:00"
assert app.trade_square_off_time({"Symbol":"CRUDEOIL"}).strftime("%H:%M")=="23:00"
assert app.trade_square_off_time({"Exchange":"NFO","Symbol":"NIFTY"}).strftime("%H:%M")=="15:00"
print("A square-off time per trade: Crude 23:00, NIFTY 15:00 (Dec, US winter): OK")

FakeDT.v=datetime(2026,12,21,11,0)
a=tracker()
n=a.log_entry("NIFTY","CE",26000,"BUY",100.0,80.0,120.0,140.0,timeframe="15M Intraday",expiry="23DEC2026")
FakeDT.v=datetime(2026,12,21,14,0)
c=a.log_entry("CRUDEOIL","CE",7600,"BUY",241.54,200.0,280.0,320.0,timeframe="15M Intraday",exchange="MCX",expiry="15JAN2027")
assert n and c
a._save_snapshot() if hasattr(a,"_save_snapshot") else None
FakeDT.v=datetime(2026,12,21,15,0,5)
sq=a.eod_square_off("EOD 3PM Square-off @ CMP")
assert [t["Trade_ID"] for t in sq]==[n["Trade_ID"]], sq
assert [t["Trade_ID"] for t in a.get_active_trades()]==[c["Trade_ID"]]
print("B 15:00 square-off closes NIFTY only, Crude stays live: OK")

# restart at 21:30 (app was off): Crude is restored, not closed at 3 PM
FakeDT.v=datetime(2026,12,21,21,30)
b=tracker()
assert [t["Trade_ID"] for t in b.get_active_trades()]==[c["Trade_ID"]], b.get_active_trades()
assert rows()[c["Trade_ID"]]["Status"]=="ACTIVE"
print("C restart at 21:30: Crude trade restored and watched: OK")

FakeDT.v=datetime(2026,12,21,23,0,2)
sq=b.eod_square_off("EOD 3PM Square-off @ CMP")
assert [t["Trade_ID"] for t in sq]==[c["Trade_ID"]] and "23:00" in sq[0]["Exit_Reason"], sq
print("D 23:00: Crude squared off (reason says 23:00): OK")

# a Crude row wrongly closed at 15:00 by the old build is undone on start
F2=os.path.join(D,"old.csv")
FakeDT.v=datetime(2026,12,21,14,0)
o=app.ForwardTestTracker(F2); o.paper_only=True
x=o.log_entry("CRUDEOIL","CE",7750,"BUY",188.74,150.0,220.0,260.0,timeframe="15M Intraday",exchange="MCX",expiry="15JAN2027")
x.update({"Exit_Price":190.0,"Exit_Time":"15:00:00","Status":"CLOSED","PnL_Pts":1.26,
          "Exit_Reason":"EOD 3PM Square-off @ last LTP (app off at 3 PM)"})
o._update_trade_in_file(x)
os.remove(o.state_file)   # the old build closed it and dropped the open-trades file
FakeDT.v=datetime(2026,12,21,21,40)
p=app.ForwardTestTracker(F2)
assert x["Trade_ID"] not in {r["Trade_ID"] for r in csv.DictReader(open(F2))}
assert not p.has_trade_today("CRUDEOIL","CE",7750,"15JAN2027","BUY","2026-12-21")
print("E old 3 PM close of a Crude trade undone, catch-up can add it again: OK")
print("ALL OK")
