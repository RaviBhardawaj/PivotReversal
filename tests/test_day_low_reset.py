"""LL / HH are today's session low and high: last session's prices loaded before the open
(or a new day) never set them, so the LL stop loss is today's low (AJ, 28 Dec).
Run: python3 tests/test_day_low_reset.py"""
import sys, os, types, importlib.util
from datetime import datetime
tk = types.ModuleType("tkinter")
class _W:
    def __init__(s, *a, **k): pass
    def __getattr__(s, n): return lambda *a, **k: None
for n in ["Tk","Label","Frame","Button","StringVar","BooleanVar","IntVar","Radiobutton","Checkbutton","Toplevel","Entry","Canvas","Scrollbar","Text","Menu","OptionMenu","Spinbox","PhotoImage","Listbox"]:
    setattr(tk, n, _W)
ttk = types.ModuleType("tkinter.ttk"); ttk.Combobox = _W; ttk.Treeview = _W; ttk.Style = _W; ttk.Scrollbar = _W; ttk.Notebook = _W; ttk.Progressbar = _W
mb = types.ModuleType("tkinter.messagebox"); tk.ttk = ttk; tk.messagebox = mb
sys.modules.update({"tkinter": tk, "tkinter.ttk": ttk, "tkinter.messagebox": mb})
os.environ.pop("FORCE_MARKET_OPEN", None)
_src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "Options-angel_live-ok.py")
_spec = importlib.util.spec_from_file_location("app", _src); app = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(app)

piv = {"S3": 30.0, "S2": 40.0, "S1": 50.0, "P": 70.0, "R1": 90.0, "R2": 100.0, "R3": 120.0}
st = app.StrategyStrikeState("PE", 25250, expiry="29DEC2026", mode="BUY")
# Monday 09:00, before the open: last session's prices (low 20, high 140) are loaded
st.update_tick(60.0, piv, datetime(2026, 12, 28, 9, 0), opt_high=140.0, opt_low=20.0)
assert st.day_low == 0 and st.day_high == 0, (st.day_low, st.day_high)
# the session opens: today's low and high from the feed
st.update_tick(80.0, piv, datetime(2026, 12, 28, 9, 16), opt_high=85.0, opt_low=75.0)
assert (st.day_low, st.day_high) == (75.0, 85.0), (st.day_low, st.day_high)
st.update_tick(70.0, piv, datetime(2026, 12, 28, 9, 30), opt_high=85.0, opt_low=68.0)
assert st.day_low == 68.0, st.day_low
# a new trading day starts again
st.update_tick(90.0, piv, datetime(2026, 12, 29, 9, 16), opt_high=92.0, opt_low=88.0)
assert (st.day_low, st.day_high) == (88.0, 92.0), (st.day_low, st.day_high)
print("PASS LL / HH are today's session low and high")
