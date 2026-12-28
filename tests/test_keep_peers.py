"""NIFTY's scanner keeps the Crude engine running: a Crude engine that is up but not started
(and not stopped with its own STOP) is started. Run: python3 tests/test_keep_peers.py"""
import os, sys, json, threading, time, types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import glass_dashboard as gd

state = {"ready": True, "start_enabled": True, "stop_enabled": False, "user_stopped": False,
         "controls": {"expiry": "16JAN2027"}}
starts = []

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, obj):
        b = json.dumps(obj).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self): self._send(state)
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0); self.rfile.read(n)
        starts.append(1); state["stop_enabled"], state["start_enabled"] = True, False
        self._send({"ok": True})

srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
os.environ["GLASS_PEERS"] = json.dumps([{"label": "CRUDE OIL", "url": f"http://127.0.0.1:{srv.server_address[1]}/"}])
feed = types.SimpleNamespace(running=False)
dash = types.SimpleNamespace(m=types.SimpleNamespace(feed=feed))
fails = []
def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok: fails.append(msg)

gd.keep_peers_running(dash, every_s=0.1)
time.sleep(0.5)
check(starts == [], "NIFTY not running: Crude is not started")
feed.running = True
time.sleep(0.6)
check(starts == [1], f"NIFTY running, Crude up but idle: started once ({len(starts)})")
# Crude stopped with its own STOP: left stopped
state.update(stop_enabled=False, start_enabled=True, user_stopped=True)
time.sleep(0.5)
check(starts == [1], "Crude stopped with its own STOP: left stopped")
# Crude engine restarted (crash): idle again, no STOP pressed -> started again
state.update(user_stopped=False)
time.sleep(0.5)
check(len(starts) == 2, f"Crude engine came back idle: started again ({len(starts)})")
# still loading (no expiry yet): waits
state.update(stop_enabled=False, start_enabled=True, controls={"expiry": ""})
time.sleep(0.5)
check(len(starts) == 2, "Crude still loading (no expiry): waits")
srv.shutdown()
print("\n" + ("PASS" if not fails else f"FAIL: {len(fails)}"))
sys.exit(1 if fails else 0)
