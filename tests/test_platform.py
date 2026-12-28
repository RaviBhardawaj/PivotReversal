"""One platform (AJ, 28 Dec): the symbol list, each symbol's engine set-up, new symbols in TEST,
the header switch order, and engines started / stopped as the list changes (no real engine runs:
the process start is recorded). Run: python3 tests/test_platform.py"""
import json, os, sys, tempfile, time, types
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
TMP = tempfile.mkdtemp()
os.environ["PIVOT_PLATFORM_FILE"] = os.path.join(TMP, "platform_symbols.json")
import platform_symbols as ps

fails = []
def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok: fails.append(msg)

F = ps.FILE
check(F == os.path.join(TMP, "platform_symbols.json"), "the list file can be pointed elsewhere (tests)")
rows = ps.load()
check([r["symbol"] for r in rows] == ["CRUDEOIL", "SENSEX", "BANKNIFTY", "NATURALGAS"], f"default symbols: {[r['symbol'] for r in rows]}")
check(rows[0]["port"] == 8781, "Crude keeps port 8781")
check([r["symbol"] for r in rows if r["enabled"]] == ["CRUDEOIL"], "after the update only Crude runs next to NIFTY, as today; the others wait in the card")
check(len({r["port"] for r in rows}) == len(rows) and 8780 not in {r["port"] for r in rows}, "every engine has its own port, never NIFTY's")

# exchanges
check(ps.exchange("SENSEX") == "BFO" and ps.exchange("BANKEX") == "BFO", "SENSEX / BANKEX are BSE options (BFO)")
check(ps.exchange("NATURALGAS") == "MCX" and ps.exchange("GOLD") == "MCX" and ps.exchange("CRUDEOIL") == "MCX", "MCX symbols")
check(ps.exchange("BANKNIFTY") == "NFO" and ps.exchange("RELIANCE") == "NFO", "NSE index and stock options (NFO)")

# Crude keeps its old folder and sheet tabs; a new symbol gets instances/<SYMBOL>
env = ps.engine_env({"symbol": "CRUDEOIL", "port": 8781})
check(env == {"PIVOT_SYMBOL": "CRUDEOIL", "PIVOT_EXCHANGE": "MCX", "PIVOT_DATA_DIR": os.path.join("instances", "CRUDEOIL"),
              "PIVOT_SHEET_SUFFIX": "CRUDE"}, f"Crude engine set-up unchanged: {env}")
env = ps.engine_env({"symbol": "SENSEX", "port": 8782})
check(env["PIVOT_DATA_DIR"] == os.path.join("instances", "SENSEX") and env["PIVOT_EXCHANGE"] == "BFO"
      and env["PIVOT_SHEET_SUFFIX"] == "SENSEX", f"SENSEX set-up: {env}")

# add / duplicates / bad names / limit
ok, msg, rows = ps.add("reliance")
check(ok and rows[-1] == {"symbol": "RELIANCE", "port": 8785, "enabled": True}, f"add RELIANCE: {msg} {rows[-1]}")
check(json.load(open(F))["symbols"][-1]["symbol"] == "RELIANCE", "saved to the file")
check(not ps.add("RELIANCE")[0], "a symbol is never added twice")
check(not ps.add("nifty")[0], "NIFTY (the main dashboard) is never a companion")
check(not ps.add("rm -rf /")[0] and not ps.add("")[0], "bad names are refused")
check(ps.clean_symbol("crude") == "CRUDEOIL" and ps.clean_symbol("Natgas") == "NATURALGAS", "common short names")
for s in ("SBIN", "TCS"):
    ps.add(s)
ok, msg, _ = ps.add("HDFCBANK")
check(not ok and "at most" in msg, f"no more than {ps.MAX_ENGINES} engines switched on next to NIFTY: {msg}")
check(ps.MAX_ENGINES == 4, "the limit is 4 (5 engines with NIFTY)")
ok, msg, rows = ps.set_enabled("SENSEX", True)
check(not ok, "switching one on is refused while the limit is reached")
ok, msg, rows = ps.set_enabled("TCS", False)
check(ok and not [r for r in rows if r["symbol"] == "TCS"][0]["enabled"], "switch a symbol off")
ok, msg, rows = ps.set_enabled("SENSEX", True)
check(ok, "room again after one is switched off: SENSEX on")
ok, msg, rows = ps.remove("TCS")
check(ok and "TCS" not in [r["symbol"] for r in rows], f"remove: {msg}")
ps.set_enabled("SENSEX", False)
# header switch: NIFTY first, then the list order; switched-off symbols not listed
rows = ps.load()
ps.set_enabled("SENSEX", True); rows = ps.load()
peers = ps.peers_for(rows, 8780, me="SENSEX")
check(peers[0] == {"label": "NIFTY", "url": "http://127.0.0.1:8780/", "order": 0, "symbol": "NIFTY"}, "a symbol's switch starts with NIFTY")
check("SENSEX" not in [p["symbol"] for p in peers], "a page does not list itself")
check(ps.order_of(rows, "SENSEX") == 2 and ps.order_of(rows, "NIFTY") == 0, "the page sits at its own place in the switch")
ps.set_enabled("SBIN", False)
check("SBIN" not in [p["symbol"] for p in ps.peers_for(ps.load(), 8780)], "a switched-off symbol leaves the switch")

# a broken file never stops the app
open(F, "w").write("{broken")
check([r["symbol"] for r in ps.load()][:1] == ["CRUDEOIL"], "unreadable list: the default symbols")
json.dump({"symbols": [{"symbol": "SENSEX", "port": 8780}, {"symbol": "SENSEX", "port": 9000}, {"symbol": "GOLD", "port": "x"}]}, open(F, "w"))
r = ps.load()
check([x["symbol"] for x in r] == ["SENSEX", "GOLD"] and r[0]["port"] != 8780 and r[1]["port"] > 1024,
      f"duplicates dropped, NIFTY's port and bad ports replaced: {r}")

# ── glass_server: new symbols start in TEST, Crude untouched, engines follow the list ──
import importlib
sys.modules["headless_tk"] = types.SimpleNamespace(install=lambda: None)
gs = importlib.import_module("glass_server")
base = tempfile.mkdtemp()
gs.BASE_DIR = base
json.dump({"lots": 3, "test_mode": False, "max_loss_rs": 9000, "symbols": "NIFTY"}, open(os.path.join(base, "order_settings.json"), "w"))
d = os.path.join(base, "instances", "SENSEX")
check(gs.seed_test_mode(d), "first start of SENSEX: order settings written")
st = json.load(open(os.path.join(d, "order_settings.json")))
check(st["test_mode"] is True and st["lots"] == 3 and st["max_loss_rs"] == 9000 and st["symbols"] == "",
      f"NIFTY's lots and limits, TEST on, no symbol filter: {st}")
json.dump({"test_mode": False}, open(os.path.join(d, "order_settings.json"), "w"))
check(not gs.seed_test_mode(d) and json.load(open(os.path.join(d, "order_settings.json")))["test_mode"] is False,
      "a symbol switched to LIVE stays LIVE after a restart")

started, killed = [], []
class FakeProc:
    def __init__(self, cmd, env=None, **k):
        self.env, self.stdout, self.code = env, types.SimpleNamespace(readline=lambda: "", close=lambda: None), None
        started.append(env)
    def poll(self): return self.code
    def wait(self, timeout=None):
        while self.code is None: time.sleep(0.05)
        return self.code
    def terminate(self): killed.append(self.env["PIVOT_SYMBOL"]); self.code = 0
    kill = terminate
gs.subprocess = types.SimpleNamespace(Popen=FakeProc, PIPE=-1, STDOUT=-2)
json.dump({"symbols": [{"symbol": "CRUDEOIL", "port": 8781}, {"symbol": "SENSEX", "port": 8782}]}, open(F, "w"))
c = gs.Companions(8780, every_s=0.2)
time.sleep(0.5)
syms = sorted(e["PIVOT_SYMBOL"] for e in started)
check(syms == ["CRUDEOIL", "SENSEX"], f"one engine per symbol: {syms}")
e = [x for x in started if x["PIVOT_SYMBOL"] == "SENSEX"][0]
check(e["GLASS_DASHBOARD_PORT"] == "8782" and e["PIVOT_EXCHANGE"] == "BFO" and e["GLASS_NO_BROWSER"] == "1", "SENSEX engine on its port, BSE")
check(json.loads(e["GLASS_PEERS"])[0]["symbol"] == "NIFTY", "its header switch lists NIFTY first")
check(not os.path.exists(os.path.join(base, "instances", "CRUDEOIL", "order_settings.json")), "Crude's order settings are never touched")
check(os.environ.get("GLASS_PLATFORM") == "1" and "SENSEX" in os.environ.get("GLASS_PEERS", ""), "NIFTY's switch lists the platform")
ps.add("GOLD")
time.sleep(0.6)
check("GOLD" in [x["PIVOT_SYMBOL"] for x in started], "a symbol added on the dashboard starts without a restart")
ps.set_enabled("SENSEX", False)
time.sleep(0.6)
check("SENSEX" in killed, "a symbol switched off stops")
check(len([x for x in started if x["PIVOT_SYMBOL"] == "CRUDEOIL"]) == 1, "the other engines are not restarted")
c.stop()
n = len(started); time.sleep(0.5)
check(len(started) == n, "nothing starts again after the dashboard stops")
check(sorted(set(killed)) == ["CRUDEOIL", "GOLD", "SENSEX"], f"every engine stops with the dashboard: {sorted(set(killed))}")

# one engine failing never stops the others, and it is tried again
started.clear(); killed.clear()
os.environ["PIVOT_TOKEN_DIR"] = base; os.environ["PIVOT_FEED_HUB"] = "127.0.0.1:5999"
fail_once = {"SENSEX": 1}
class FlakyProc(FakeProc):
    def __init__(self, cmd, env=None, **k):
        sym = env["PIVOT_SYMBOL"]
        if fail_once.get(sym):
            fail_once[sym] -= 1; started.append({"PIVOT_SYMBOL": sym + "-failed"})
            raise OSError("could not start")
        super().__init__(cmd, env, **k)
        if sym == "GOLD" and len([x for x in started if x.get("PIVOT_SYMBOL") == "GOLD"]) == 1:
            self.code = 1                          # GOLD crashes straight away the first time
gs.subprocess = types.SimpleNamespace(Popen=FlakyProc, PIPE=-1, STDOUT=-2)
json.dump({"symbols": [{"symbol": "CRUDEOIL", "port": 8781}, {"symbol": "SENSEX", "port": 8782}, {"symbol": "GOLD", "port": 8783}]}, open(F, "w"))
c = gs.Companions(8780, every_s=0.2, restart_s=0.3)
time.sleep(1.5)
names = [x["PIVOT_SYMBOL"] for x in started]
check(names.count("CRUDEOIL") == 1, f"Crude starts once while the others fail: {names}")
check("SENSEX-failed" in names and names.count("SENSEX") == 1, "an engine that could not start is tried again and runs")
check(names.count("GOLD") == 2, "an engine that crashed is restarted")
e = [x for x in started if x.get("PIVOT_SYMBOL") == "CRUDEOIL"][0]
check(e.get("PIVOT_TOKEN_DIR") == base, "every engine reads the one shared Dhan token (no logins cancelling each other)")
check(e.get("PIVOT_FEED_HUB") == "127.0.0.1:5999", "every engine uses the one shared Dhan price socket")
c.stop()

print("\n" + ("ALL PASSED" if not fails else f"{len(fails)} FAILED"))
sys.exit(1 if fails else 0)
