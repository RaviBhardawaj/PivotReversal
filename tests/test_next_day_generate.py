"""Generate after the close (AJ, 29 Dec 15:53: Generate for ALL gave NIFTY, SENSEX and BANKNIFTY 0 orders,
"waiting for levels of 7 strike(s)", while the Dhan token was being cancelled by another login and
Angel refused its API key). Checks: the reason is said in plain words; strikes still without levels are
fetched again by themselves (only those) until they are all in; a market still open is "waiting", not
failed; an expired contract is dropped from the live-level retries; the Dhan data login retries in 20 s
when another engine is logging in, not after 5 minutes; a fresh Dhan token gets a few seconds before it
counts as refused; keys never reach a log line. Run: python3 tests/test_next_day_generate.py"""
import sys, os, types, importlib.util, json, time, logging
from datetime import datetime, date
tk = types.ModuleType("tkinter")


class _W:
    def __init__(s, *a, **k): pass
    def __getattr__(s, n): return lambda *a, **k: None


for n in ["Tk", "Label", "Frame", "Button", "StringVar", "BooleanVar", "IntVar", "Radiobutton", "Checkbutton", "Toplevel",
          "Entry", "Canvas", "Scrollbar", "Text", "Menu", "OptionMenu", "Spinbox", "PhotoImage", "Listbox"]:
    setattr(tk, n, _W)
ttk = types.ModuleType("tkinter.ttk"); ttk.Combobox = _W; ttk.Treeview = _W; ttk.Style = _W; ttk.Scrollbar = _W; ttk.Notebook = _W; ttk.Progressbar = _W
mb = types.ModuleType("tkinter.messagebox"); tk.ttk = ttk; tk.messagebox = mb
sys.modules.update({"tkinter": tk, "tkinter.ttk": ttk, "tkinter.messagebox": mb})
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
_src = os.path.join(HERE, "..", "Options-angel_live-ok.py")
_spec = importlib.util.spec_from_file_location("app", _src); app = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(app)
import glass_dashboard as gd  # noqa: E402
import log_redact  # noqa: E402

fails = []


def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok:
        fails.append(msg)


# ---- the reason, in plain words
r = gd.plain_data_reason("no candle for 2026-12-29 yet (Angel: skipped (login refused in the last 2 minutes); "
                         "Dhan: Dhan login failed: Dhan login (PIN + TOTP) waits 120 s: another part of the app just logged in)")
check("cancelled by another Dhan login" in r and "one computer only" in r, f"Dhan login taken by another login: said plainly ({r[:90]}…)")
r = gd.plain_data_reason("Angel: AG8004 Invalid API Key (still refused after a fresh login)")
check("refuses the API key" in r and "static IP" in r, "Angel AG8004: says to check the key and its static IP")
check(gd.plain_data_reason("") == "", "no reason: empty")
check(gd.plain_data_reason("odd error") == "odd error", "unknown reason: shown as it is")

# ---- expired contracts leave the live-level retries
check(app.expiry_before("29DEC2026", date(2026, 12, 30)), "29DEC2026 is before the 30 Dec session")
check(not app.expiry_before("05JAN2027", date(2026, 12, 30)), "05JAN2027 still trades on 30 Dec")
check(not app.expiry_before(None, date(2026, 12, 30)) and not app.expiry_before("", date(2026, 12, 30)), "no expiry: kept")

# ---- missing strikes are fetched again by themselves, only those, until all are in
calls = []
fake = types.SimpleNamespace(next_day_plan={"NIFTY": {"setups": [], "missing_levels": ["25000 CE", "25000 PE"]}})


def fetch(sym, exp, force_fetch=True, mode="session"):
    calls.append(("fetch", sym, exp, force_fetch, mode))


def build(sym, exp):
    n = len([c for c in calls if c[0] == "fetch"])
    plan = {"setups": [1, 2] if n >= 2 else [], "missing_levels": [] if n >= 2 else ["25000 CE"]}
    fake.next_day_plan[sym] = plan
    return plan


fake.fetch_and_map_all_strikes, fake.build_next_day_orders = fetch, build
real_after = app.tcal.is_after_close
app.tcal.is_after_close = lambda now, sym=None: True
started = app.FeedEngine.retry_next_session_levels(fake, "NIFTY", "05JAN2027", every_s=0.02)
again = app.FeedEngine.retry_next_session_levels(fake, "NIFTY", "05JAN2027", every_s=0.02)
time.sleep(0.4)
check(started and not again, "one retry loop per symbol")
f = [c for c in calls if c[0] == "fetch"]
check(len(f) == 2 and all(c[3] is False and c[4] == "next" for c in f),
      f"missing strikes fetched again ({len(f)} times), only the missing ones (force_fetch=False), next-session levels")
check(fake.next_day_plan["NIFTY"]["setups"] == [1, 2] and not fake.next_day_plan["NIFTY"]["missing_levels"],
      "stops once every strike has its levels")
calls.clear()
fake.next_day_plan["NIFTY"] = {"setups": [1], "missing_levels": []}
check(app.FeedEngine.retry_next_session_levels(fake, "NIFTY", "05JAN2027", every_s=0.02) is False, "nothing missing: no loop")
# the next session has started: the loop ends without fetching
fake2 = types.SimpleNamespace(next_day_plan={"SENSEX": {"setups": [], "missing_levels": ["1 CE"]}},
                              fetch_and_map_all_strikes=fetch, build_next_day_orders=build)
app.tcal.is_after_close = lambda now, sym=None: False
app.FeedEngine.retry_next_session_levels(fake2, "SENSEX", None, every_s=0.02)
time.sleep(0.2)
check(not calls, "market open again (next session): the retry ends, nothing fetched")
app.tcal.is_after_close = real_after

# ---- Generate on a market that is still open: waiting, not failed
dash = gd.GlassDashboard.__new__(gd.GlassDashboard)
dash.snap = {"controls": {"symbol": "CRUDEOIL"}}
dash.m = types.SimpleNamespace(feed=types.SimpleNamespace(), load_next_day_plan=lambda s, n: {},
                               tcal=types.SimpleNamespace(is_after_close=lambda n, s: False,
                                                          market_open_time=lambda s: datetime.min.time(),
                                                          market_close_time=lambda s: datetime.max.time()))
res = dash.next_day_build()
check(res.get("ok") and res.get("waiting") and "after the close" in res.get("message", ""),
      "market still open: 'built after the close', counted as waiting, not failed")

# ---- the Dhan data login: another engine logging in -> try again in 20 s, not 5 minutes
st = app._DHAN_DATA
st.update(ad=None, fail_at=0.0, why="", block_s=300)
os.environ["DHAN_CLIENT_ID"] = "x"
import brokers.dhan as bd  # noqa: E402
real_login = bd.DhanAdapter.login
bd.DhanAdapter.login = lambda self: (_ for _ in ()).throw(bd.BrokerError(
    "Dhan login (PIN + TOTP) waits 112 s: another part of the app just logged in"))
try:
    app._dhan_data_login()
except RuntimeError:
    pass
check(st["block_s"] == 20, f"login busy elsewhere: retried after 20 s ({st['block_s']})")
bd.DhanAdapter.login = lambda self: (_ for _ in ()).throw(bd.BrokerError("Dhan client ID missing"))
st.update(fail_at=0.0)
try:
    app._dhan_data_login()
except RuntimeError:
    pass
check(st["block_s"] == 300, "a real login error: 5 minutes as before")
bd.DhanAdapter.login = real_login
st.update(ad=None, fail_at=0.0, why="", block_s=300)

# ---- a fresh Dhan token gets a few seconds (DH-901 one second after it was made)
class Resp:
    def __init__(s, code, text): s.status_code, s.text, s.content = code, text, text.encode()
    def json(s): return json.loads(s.text)


seq = [Resp(401, '{"errorCode":"DH-901"}'), Resp(200, '{"ok":1}')]
ad = bd.DhanAdapter({"DHAN_CLIENT_ID": "x", "DHAN_ACCESS_TOKEN": "old"}, log=lambda *a: None, cache_dir=os.path.join(HERE, ".."))
ad._load_cached_token = lambda: ad.creds.update(DHAN_ACCESS_TOKEN="newer")
ad._http = types.SimpleNamespace(request=lambda *a, **k: seq.pop(0))
real_sleep = time.sleep
bd_time = __import__("time")
bd_time.sleep = lambda s: None
r2 = ad._recover_token("GET", "/fundlimit", None, Resp(401, '{"errorCode":"DH-906"}'))
bd_time.sleep = real_sleep
check(r2.status_code == 200, "the newer token, refused once (DH-901), works on the next try")

# ---- no key or token in a log line
os.environ["ANGEL_API_KEY"] = "AbCdEf12"
line = ("Error occurred while making a POST request to https://x. Headers: {'X-PrivateKey': 'AbCdEf12', "
        "'Authorization': 'Bearer eyJhbGciOi.abc.def'}, Request: {'clientcode': 'R1', 'password': '1234', 'totp': '987654'}")
clean = log_redact.redact(line)
check("AbCdEf12" not in clean and "eyJhbGciOi" not in clean and "'1234'" not in clean and "987654" not in clean,
      f"API key, JWT, PIN and TOTP removed ({clean[:120]}…)")
log_redact.install()
got = []


class H(logging.Handler):
    def emit(self, rec): got.append(rec.getMessage())


lz = logging.getLogger("logzero_default")
h = H(); lz.addHandler(h); lz.setLevel(logging.ERROR)
lz.error(line)
check(got and "AbCdEf12" not in got[0], "the SmartAPI library's logger writes the line without the key")

print("\nALL PASSED" if not fails else f"\n{len(fails)} FAILED")
sys.exit(1 if fails else 0)
