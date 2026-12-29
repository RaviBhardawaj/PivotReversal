"""Options trading / Futures trading switches (AJ, 29 Dec): the switch file, the option scanner's
live-price connection closing when Options is OFF and nothing is open (and reopening when switched
on or while a trade is open), no new option entries while OFF, and the dashboard's switch API.
(The futures side is tested in test_futures_watchlist.py, section M.)
Run: python3 tests/test_trading_switches.py"""
import os, sys, types, importlib.util, tempfile, time

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
W = tempfile.mkdtemp()
os.environ["PIVOT_SWITCH_FILE"] = os.path.join(W, "trading_switches.json")
tk = types.ModuleType("tkinter")
class _W:
    def __init__(s, *a, **k): pass
    def __getattr__(s, n): return lambda *a, **k: None
for n in ["Tk", "Label", "Frame", "Button", "StringVar", "BooleanVar", "IntVar", "Radiobutton", "Checkbutton", "Toplevel",
          "Entry", "Canvas", "Scrollbar", "Text", "Menu", "OptionMenu", "Spinbox", "PhotoImage", "Listbox"]:
    setattr(tk, n, _W)
ttk = types.ModuleType("tkinter.ttk"); ttk.Combobox = ttk.Treeview = ttk.Style = ttk.Scrollbar = ttk.Notebook = ttk.Progressbar = _W
mb = types.ModuleType("tkinter.messagebox"); tk.ttk = ttk; tk.messagebox = mb
sys.modules.update({"tkinter": tk, "tkinter.ttk": ttk, "tkinter.messagebox": mb})
_spec = importlib.util.spec_from_file_location("app", os.path.join(ROOT, "Options-angel_live-ok.py"))
app = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(app)
import trading_switches as ts

fails = []
def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok:
        fails.append(msg)

# the switch file
check(ts.options_on() and ts.futures_on(), "no file: options and futures both on (nothing changes)")
st = ts.set_switch("options", False)
check(st["options"] is False and st["futures"] is True and st["changed"].get("options"), "options OFF saved, futures untouched")
check(not ts.options_on(), "read back from the file")
try:
    ts.set_switch("stocks", False); ok = False
except ValueError:
    ok = True
check(ok, "an unknown switch is refused")

# the option scanner's connection
fe = app.FeedEngine()
fe.running = True
fe.token_list = [{"exchangeType": 2, "tokens": ["1"]}]
fe.forward_tracker.get_active_trades = lambda: []
app.live_order_manager.engine.positions = {}
made, closed = [], []
class Sock:
    def __init__(s): s.on_open = s.on_data = s.on_error = s.on_close = None
    def close_connection(s): closed.append(1)
fe._new_ws = lambda: (made.append(1), Sock())[1]
app.get_live_source = lambda: "ANGEL"
fe.start_ws()
check(fe._switch_idle and not made and fe.sws is None, "Options OFF, nothing open: START opens no connection")
fe._reconnect_pending = False
fe._schedule_reconnect("socket closed")
time.sleep(0.2)
check(not made, "and no reconnect while idle")
ts.set_switch("options", True)
check(not fe._apply_options_switch() and made == [1] and fe.sws is not None, "switched ON: the connection opens")
ts.set_switch("options", False)
fe.forward_tracker.get_active_trades = lambda: [{"Type": "CE"}]
check(not fe._apply_options_switch() and not closed, "switched OFF with a trade open: the connection stays for its SL / targets")
fe.forward_tracker.get_active_trades = lambda: []
app.live_order_manager.engine.positions = {"t1": {"state": "OPEN"}}
check(not fe.options_idle(), "a broker position open also keeps it")
app.live_order_manager.engine.positions = {"t1": {"state": "CLOSED"}}
check(fe._apply_options_switch() and closed and fe.sws is None, "last trade closed: the connection closes")
fe.running = False

# entries gated in the strike loop
src = open(os.path.join(ROOT, "Options-angel_live-ok.py"), encoding="utf-8").read()
check(src.count("and _options_on") == 2 and "_options_on = trading_switches.options_on()" in src,
      "no new BUY or SELL option entry while Options trading is OFF (exits are not gated)")

# the dashboard API
import glass_dashboard as gd
class D: pass
d = D()
r = gd.GlassDashboard.set_switch(d, {"kind": "futures", "on": False})
check(r["ok"] and r["switches"] == {"options": False, "futures": False} and "no new" in r["message"], "API: futures OFF")
r = gd.GlassDashboard.set_switch(d, {"kind": "options", "on": True})
check(r["ok"] and r["switches"]["options"] is True, "API: options ON")
check(not gd.GlassDashboard.set_switch(d, {"kind": "x", "on": True})["ok"], "API: unknown switch refused")

print("\n" + ("PASS" if not fails else f"FAIL: {len(fails)}"))
sys.exit(1 if fails else 0)
