"""A closed trade kept in the saved state but redone in the trade file shows the file's row.
Run: python3 tests/test_closed_from_file.py"""
import os, sys, json, csv, tempfile, importlib.util
from datetime import datetime
import types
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

W = tempfile.mkdtemp()
FT = os.path.join(W, "forward_test_trades.csv")
day = datetime.now().strftime("%Y-%m-%d")
t = app.ForwardTestTracker(FT)
head = next(csv.reader(open(FT)))
def row(tid, entry, ext):
    d = {h: "" for h in head}
    d.update(Trade_ID=tid, Date=day, Entry_Time="09:16:00", Symbol="NIFTY", Type="PE", Strike="25500",
             Action="BUY", Entry_Price=entry, SL="20.25", Exit_Price="90.85", Exit_Time=ext,
             Exit_Reason="Target 5 Hit", PnL_Pts="64.31", Status="CLOSED")
    return d
new = row("NIFTY_PE_25500_22DEC2026_BUY_NEW", "26.54", "09:31:00")
with open(FT, "a", newline="") as f:
    csv.DictWriter(f, head).writerow(new)
old = row("NIFTY_PE_25500_22DEC2026_BUY_OLD", "16.3", "09:31:43")
snap = os.path.splitext(FT)[0] + "_open.json"
t._closed_today = [old, dict(new, Entry_Price="99")]
t._save_snapshot()
t2 = app.ForwardTestTracker(FT)
got = t2._today_closed()
ok = len(got) == 1 and got[0]["Entry_Price"] == "26.54"
ok = ok and all(c["Trade_ID"] != old["Trade_ID"] for c in t2.get_closed_today())
# entry levels: NIFTY and Crude keep their own; NIFTY goes back to S1 once, Crude keeps S2
B = tempfile.mkdtemp()
json.dump({"CE": "S2", "PE": "S2", "SELL": "OFF", "v": 2}, open(os.path.join(B, "entry_levels.json"), "w"))
app.BASE_DIR = app.DATA_DIR = B
app.ENTRY_LEVELS_FILE = os.path.join(B, "entry_levels.json")
app._split_entry_levels()
nifty = json.load(open(os.path.join(B, "entry_levels.json")))
crude = json.load(open(os.path.join(B, "instances", "CRUDEOIL", "entry_levels.json")))
ok2 = nifty["PE"] == "S1" and nifty["CE"] == "S1" and crude["PE"] == "S2"
app.set_entry_levels({"PE": "S2"}); app._split_entry_levels()
ok2 = ok2 and json.load(open(os.path.join(B, "entry_levels.json")))["PE"] == "S2"   # a later choice stays
ok = ok and ok2
print("PASS" if ok else f"FAIL {got} levels={ok2}")
sys.exit(0 if ok else 1)
