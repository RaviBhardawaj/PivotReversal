"""Installing this release while Crude paper trades are open (AJ, 28 Dec: "now").
Today's trades are written by the version on main (f97c5db, the one running now); this version
then starts on the same files, like a restart after the update. The open CE and PE (one CAUGHT UP)
must come back with the same entry, LL SL, targets already hit; nothing doubled or re-booked;
today's trades keep the single-lot exit (the 5-lot exit starts with trades from 29 Dec); the same
signal again is not logged twice. Also: the trades file of the new version opens in the old one
(the way back). Run: python3 tests/test_update_with_open_trades.py [path to the old engine]"""
import csv, importlib.util, os, subprocess, sys, tempfile, types, json
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
OLD = sys.argv[1] if len(sys.argv) > 1 else ""
D = tempfile.mkdtemp(); F = os.path.join(D, "forward_test_trades.csv")

STEP = r'''
import sys, os, types, importlib.util, json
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
src, F, phase, hh, mm = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), int(sys.argv[5])
sys.path.insert(0, os.path.dirname(os.path.abspath(src)))    # that version's own brokers/ and helpers
sp=importlib.util.spec_from_file_location("app",src); app=importlib.util.module_from_spec(sp); sp.loader.exec_module(app)
class FakeDT(datetime):
    @classmethod
    def now(cls,tz=None): return datetime(2026,12,28,hh,mm,0)
app.datetime=FakeDT
app.set_active_exchange("MCX") if hasattr(app,"set_active_exchange") else None
t=app.ForwardTestTracker(F); t.paper_only=True
out={}
if phase=="old_entries":
    a=t.log_entry("CRUDEOIL","CE",5800,"BUY",120.0,104.0,132,146,160,175,190,timeframe="15M Intraday",token="11",exchange="MCX",expiry="16JAN2027",place_order=False)
    b=t.log_entry("CRUDEOIL","PE",5750,"BUY",98.0,86.0,108,119,130,141,152,timeframe="1H Structure",token="12",exchange="MCX",expiry="16JAN2027",place_order=False)
    if b is not None:
        b["Order_ID"]="CAUGHT UP: entry 14:05 before START (rule replay of 1-min candles, no broker order)"
        t._save() if hasattr(t,"_save") else None
    for px in (125,133,128):       # CE: T1 hit
        t.update_tick("CE",5800,px,expiry="16JAN2027",symbol="CRUDEOIL")
    t.update_tick("PE",5750,101,expiry="16JAN2027",symbol="CRUDEOIL")
    out["logged"]=[bool(a),bool(b)]
elif phase=="new_restart":
    act=t.get_active_trades()
    out["active"]=[{k:str(x.get(k)) for k in ("Type","Strike","Entry_Price","SL","Target_Hit","Trade_High","Status","Order_ID","Date")} for x in act]
    out["lots"]=[str(x.get("Lots","")) for x in act]
    again=t.log_entry("CRUDEOIL","CE",5800,"BUY",121.0,104.0,132,146,160,175,190,timeframe="15M Intraday",token="11",exchange="MCX",expiry="16JAN2027",place_order=False)
    out["again"]=again is not None
    r=t.update_tick("CE",5800,147,expiry="16JAN2027",symbol="CRUDEOIL")   # T2
    a=[x for x in t.get_active_trades() if x["Type"]=="CE"]
    out["ce_after_t2"]={"open":bool(a),"res":(r or {}).get("Exit_Reason",""),"sl":str(a[0]["SL"]) if a else "","hit":str(a[0]["Target_Hit"]) if a else ""}
    r=t.update_tick("PE",5750,85.5,expiry="16JAN2027",symbol="CRUDEOIL")  # PE under its LL SL
    out["pe_sl"]={"reason":(r or {}).get("Exit_Reason",""),"pnl":(r or {}).get("PnL_Pts","")}
elif phase=="old_reads":
    out["active"]=[(x["Type"],str(x["Strike"]),str(x["SL"])) for x in t.get_active_trades()]
print("RESULT"+json.dumps(out))
'''
step = os.path.join(D, "step.py"); open(step, "w").write(STEP)
def run(src, phase, hh, mm):
    p = subprocess.run([sys.executable, step, src, F, phase, str(hh), str(mm)], capture_output=True, text=True, cwd=os.path.dirname(src),
                       env=dict(os.environ, FORCE_MARKET_OPEN="1"))
    line = [l for l in p.stdout.splitlines() if l.startswith("RESULT")]
    if not line:
        print(p.stdout[-2000:], p.stderr[-3000:]); raise SystemExit(f"{phase} failed")
    return json.loads(line[-1][6:])

fails = []
def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok: fails.append(msg)


def have_old(root):
    """The version from before the release is in this copy (GitHub's test run clones only the newest)."""
    ok = lambda: subprocess.run(["git", "-C", root, "cat-file", "-e", "f97c5db^{commit}"], capture_output=True).returncode == 0
    if not ok():
        subprocess.run(["git", "-C", root, "fetch", "-q", "--unshallow"], capture_output=True)
    return ok()
if not have_old(ROOT):
    print("skip: this copy of the repository has no f97c5db (needs the full history)"); sys.exit(0)
if not OLD:
    old_dir = os.path.join(D, "old"); os.makedirs(old_dir)       # today's version, whole tree
    arc = subprocess.run(["git", "archive", "f97c5db"], cwd=ROOT, capture_output=True, check=True).stdout
    subprocess.run(["tar", "-x", "-C", old_dir], input=arc, check=True)
    OLD = os.path.join(old_dir, "Options-angel_live-ok.py")
NEW = os.path.join(ROOT, "Options-angel_live-ok.py")

o = run(OLD, "old_entries", 14, 20)
check(o["logged"] == [True, True], "today's version logs a Crude CE and a caught-up PE")
before = list(csv.DictReader(open(F)))
n = run(NEW, "new_restart", 14, 40)
act = {a["Type"]: a for a in n["active"]}
check(set(act) == {"CE", "PE"} and len(n["active"]) == 2, f"after the update both trades are open, once each: {[a['Type'] for a in n['active']]}")
ce, pe = act.get("CE", {}), act.get("PE", {})
check(float(ce.get("Entry_Price", 0)) == 120 and float(ce.get("SL", 0)) == 104 and int(float(ce.get("Target_Hit", 0))) == 1,
      f"CE: same entry 120, LL SL 104, T1 already hit ({ce})")
check(float(pe.get("Entry_Price", 0)) == 98 and float(pe.get("SL", 0)) == 86, f"PE: same entry 98, LL SL 86 ({pe.get("Entry_Price")}, {pe.get('SL')})")
check("CAUGHT UP" in pe.get("Order_ID", ""), "the PE still says CAUGHT UP (no broker order)")
check(not n["again"], "the same CE signal after the restart is not logged a second time")
check(n["ce_after_t2"]["open"] and n["ce_after_t2"]["hit"] in ("2", "2.0"), f"CE goes on to T2 normally, not re-booked: {n['ce_after_t2']}")
check(n["pe_sl"]["reason"].startswith("SL") or "SL" in n["pe_sl"]["reason"], f"PE closes at its LL SL: {n['pe_sl']}")
check(all(l in ("", "1", "None") for l in n["lots"]), f"today's trades keep the single-lot exit (5 lots from 29 Dec): {n['lots']}")
rows = list(csv.DictReader(open(F)))
ids = [r["Trade_ID"] for r in rows]
check(len(ids) == len(set(ids)) == len(before), f"no duplicate rows in the trades file ({len(ids)})")
b = run(OLD, "old_reads", 14, 45)
check(("CE", "5800") in [(t, s) for t, s, _ in b["active"]], f"the way back: today's version opens the new file and keeps the open CE ({b['active']})")

print("\n" + ("ALL PASSED" if not fails else f"{len(fails)} FAILED"))
sys.exit(1 if fails else 0)
