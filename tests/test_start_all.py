"""One START for every symbol (AJ, 28 Dec: "one live scanner run on all symbols, not to restart for
every symbol"). START on any symbol's page starts every other symbol's engine too, each with
{"only": true} so it is not passed on again; it does so also when this page's scanner already runs;
a peer that is closed or loading does not hold up the others; the 09:00 start by itself starts only
its own symbol; STOP of the live scanner stops every symbol the same way. The scanners list says which run and why any
does not. Nothing here touches LIVE or AUTO-TRADE. Run: python3 tests/test_start_all.py"""
import json, os, sys, threading, time, types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import tempfile
os.environ["PIVOT_TOKEN_DIR"] = tempfile.mkdtemp()      # START claims the Dhan login: not in the app folder
import glass_dashboard as gd

fails = []


def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok:
        fails.append(msg)


# ---- pretend peers: CRUDE OIL (idle), SENSEX (still loading), BANKNIFTY (not answering at first)
posts = []


def peer(name, state):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass

        def _send(self, obj):
            b = json.dumps(obj).encode()
            self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

        def do_GET(self): self._send(state)

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            posts.append((name, self.path, body))
            if self.path == "/api/stop":
                state.update(stop_enabled=False, feed_running=False, user_stopped=True)
                return self._send({"ok": True})
            if not (state.get("controls") or {}).get("expiry"):
                return self._send({"ok": False, "error": "Please select an expiry"})
            if state.get("stop_enabled"):
                return self._send({"ok": False, "error": "The scanner is already starting or running"})
            state.update(stop_enabled=True, feed_running=True)
            self._send({"ok": True})
    s = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


crude_st = {"ready": True, "controls": {"expiry": "16JAN2027"}}
sensex_st = {"ready": False, "controls": {"expiry": ""}}
crude, sensex = peer("CRUDE OIL", crude_st), peer("SENSEX", sensex_st)
os.environ["GLASS_PEERS"] = json.dumps([
    {"label": "CRUDE OIL", "symbol": "CRUDEOIL", "url": f"http://127.0.0.1:{crude.server_address[1]}/"},
    {"label": "SENSEX", "symbol": "SENSEX", "url": f"http://127.0.0.1:{sensex.server_address[1]}/"}])
os.environ.pop("GLASS_PLATFORM", None)
os.environ["GLASS_START_PEERS"] = "1"

# start_peers with short retries, keep_peers_running off (its own test covers it)
real_start_peers = gd.start_peers
gd.start_peers = lambda: real_start_peers(tries=20, wait_s=0.1)
gd.keep_peers_running = lambda dash, every_s=30.0: None

here = {"res": {"ok": True}}
dash = gd.GlassDashboard.__new__(gd.GlassDashboard)
dash.user_stopped = True
dash._start_here = lambda: here["res"]

r = dash.start({})
time.sleep(0.6)
check(r.get("ok"), "START on this page: ok")
check(dash.user_stopped is False, "START clears this page's STOP")
check(("CRUDE OIL", "/api/start", {"only": True}) in posts, "CRUDE OIL got START with only=true (not passed on again)")
check(crude_st.get("stop_enabled"), "CRUDE OIL's scanner runs")
# SENSEX still loading: retried, and starts once it has loaded; CRUDE is not held up by it
sensex_st.update(ready=True, controls={"expiry": "01JAN2027"})
time.sleep(0.6)
check(sensex_st.get("stop_enabled"), "SENSEX was loading: started once loaded, without a second press")

# Already running here: START still starts the others (e.g. the warning's button in the cockpit)
posts.clear()
crude_st.update(stop_enabled=False, feed_running=False)
here["res"] = {"ok": False, "error": "The scanner is already starting or running"}
r = dash.start({})
time.sleep(0.6)
check(r.get("ok") and "every other symbol" in r.get("message", ""), "this page already runs: START says so and starts the others")
check(crude_st.get("stop_enabled"), "CRUDE OIL started from a page whose own scanner already ran")

# only=true (sent to peers, and by the 09:00 start by itself): this engine only
posts.clear()
crude_st.update(stop_enabled=False, feed_running=False)
here["res"] = {"ok": True}
dash.start({"only": True})
time.sleep(0.4)
check(not posts, "only=true: no other symbol is started from here")
src = open(os.path.join(os.path.dirname(gd.__file__), "glass_server.py")).read()
check("dash.start()" not in src and src.count('dash.start({"only": True, "auto": True})') == 2,
      "the start by itself at 09:00 (and the closed-market wake start) start their own symbol only")
# STOP on any page stops every symbol's scanner (chosen on the card), each peer with only=true
posts.clear()
stopped_here = []
dash.on_tk = lambda fn: fn()
dash.app = types.SimpleNamespace(stop_feed=lambda: stopped_here.append(1))
r = dash.stop({})
check(r.get("ok") and stopped_here == [1] and dash.user_stopped, "STOP: this symbol stopped, marked stopped by the user")
check(("CRUDE OIL", "/api/stop", {"only": True}) in posts and ("SENSEX", "/api/stop", {"only": True}) in posts,
      "STOP: every other symbol got STOP with only=true")
posts.clear()
dash.stop({"only": True})
check(not posts, "STOP only=true (sent to peers): no one else is stopped from there")
src_d = open(gd.__file__).read()
check("eng.kill()" in src_d.split("def kill(self, body)")[1].split("\n    def ")[0] and "stop_peers" not in
      src_d.split("def kill(self, body)")[1].split("\n    def ")[0], "the red STOP that exits positions stays per symbol")

# ---- why a scanner is not running
st = gd.scanner_status
check(st({"feed_running": True}, "session")["status"] == "running", "running")
check(st({"stop_enabled": True}, "closed")["reason"].startswith("running (market closed"), "running after the close: says last prices only")
check(st(None)["status"] == "starting", "engine not up yet: starting")
check(st({"_error": "not answering"})["reason"] == "its engine is not answering", "engine not answering")
check(st({"launcher_running": True, "ready": True})["status"] == "blocked", "old launcher open: blocked")
check(st({"user_stopped": True, "ready": True, "controls": {"expiry": "x"}})["status"] == "stopped", "stopped with STOP")
check(st({"ready": False})["status"] == "loading", "loading")
ok = {"ready": True, "controls": {"expiry": "x"}}
check(st(ok, "holiday")["reason"].startswith("no session today"), "holiday: no session today")
check(st(ok, "closed")["status"] == "closed", "after the close: closed")
check(st(ok, "before")["status"] == "waiting", "before 09:00: waiting")
check(st(ok, "session")["status"] == "off", "in the session, not started: press START")

# ---- the list itself, from this engine's snapshot and the peers
dash.snap_lock = threading.Lock()
dash.snap = {"feed_running": True}
dash.futures_state = lambda: {"up": False, "watchlist": {"symbols": []}}
res = dash.platform_scanners()
names = [x["label"] for x in res["scanners"]]
check(names[1:] == ["CRUDE OIL", "SENSEX", "FUTURES"], f"every symbol and the futures watchlist listed ({names})")
check(res["scanners"][0]["running"] and res["running"] >= 1, "this engine: running")
check(res["scanners"][-1]["status"] == "none", "futures: no future on the watchlist")

crude.shutdown(); sensex.shutdown()
print("\nALL PASSED" if not fails else f"\n{len(fails)} FAILED")
sys.exit(1 if fails else 0)
