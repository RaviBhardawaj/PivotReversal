"""Feed down in market hours (AJ, 29 Dec): the prices on screen are the last ones before the drop,
so no setup, entry, target or SL exit acts on them (feed_fresh); every engine uses the shared
Angel One socket when the dashboard runs one (PIVOT_ANGEL_HUB); a 429 waits 30 s before retrying.
Run: python3 tests/test_feed_stale.py"""
import os, sys, types, importlib.util, time

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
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

fails = []
def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok:
        fails.append(msg)

fe = app.FeedEngine()
fe._ws_session_open = lambda dt=None: True          # market hours
check(not fe.feed_fresh(), "no price yet in market hours: not fresh")
fe._on_data_impl(None, {"token": "", "source": "DHAN"})
check(fe.feed_fresh(), "a price just arrived: fresh")
fe._last_tick_time = time.time()                   # a reconnect resets the watchdog clock ...
fe._last_real_tick = time.time() - app.FEED_STALE_S - 5
check(not fe.feed_fresh(), f"... but {int(app.FEED_STALE_S)}s+ with no price is still a dead feed")
fe._ws_session_open = lambda dt=None: False
check(fe.feed_fresh(), "outside market hours nothing is paused (closed prices are shown as before)")

# the strike loop gates setups, entries and the tracker's SL / target exits on live_tick
src = open(os.path.join(ROOT, "Options-angel_live-ok.py"), encoding="utf-8").read()
check("and _feed_ok)" in src and "_feed_ok = self.feed_fresh()" in src,
      "live_tick (setups, entries, SL / target exits) needs a fresh feed")

# the shared Angel One socket
os.environ["PIVOT_ANGEL_HUB"] = "127.0.0.1:5998"; os.environ["PIVOT_SYMBOL"] = "SENSEX"
s = fe._make_socket("ANGEL")
import feed_hub
check(isinstance(s, feed_hub.HubFeed) and s.addr == ("127.0.0.1", 5998) and s.name == "SENSEX engine",
      "an engine's Angel feed goes through the dashboard's one Angel socket")
logins = []
app.Session.login = staticmethod(lambda *a, **k: logins.append(1))
fe.running, fe.data_source, fe.sws = True, "ANGEL", None
fe._last_reconnect_time = 0.0
fe._ws_fail_count = 2
made = []
fe._new_ws = lambda: made.append(1)
t0 = time.time()
slept = []
real_sleep = app.time.sleep
app.time.sleep = lambda x: slept.append(x)
fe._last_reconnect_time = time.time()
fe._reconnect_ws("error: Handshake status 429 Too Many Requests Connection Limit Exceeded.")
app.time.sleep = real_sleep
check(slept and max(slept) > 25, f"a 429 waits ~30 s before the next try ({[round(x) for x in slept]})")
check(not logins, "through the shared socket the engine does not log in again (the hub does)")
check(made == [1], "then reconnects once")

print("\n" + ("PASS" if not fails else f"FAIL: {len(fails)}"))
sys.exit(1 if fails else 0)
