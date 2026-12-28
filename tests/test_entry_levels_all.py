"""Use these entry levels on every symbol (AJ, 28 Dec: SELL on for NIFTY, the stocks kept SELL Off).
The NIFTY page sends its levels to each running symbol's engine (here: two fake engines, a stock and
MCX); each saves them itself. Run: python3 tests/test_entry_levels_all.py"""
import json, os, sys, threading, types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import glass_dashboard as gd

got = {}
def peer(sym, ok=True):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
            got[sym] = (self.path, body)
            data = json.dumps({"ok": ok}).encode()
            self.send_response(200); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
    s = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return {"symbol": sym, "label": sym, "url": f"http://127.0.0.1:{s.server_address[1]}"}

peers = [peer("RELIANCE"), peer("CRUDEOIL"), {"symbol": "BSE", "label": "BSE", "url": "http://127.0.0.1:9"}]
os.environ.pop("GLASS_PLATFORM", None); os.environ.pop("PIVOT_SYMBOL", None)
os.environ["GLASS_PEERS"] = json.dumps(peers)

saved = {"CE": "S1", "PE": "S1", "SELL": "R2"}
m = types.SimpleNamespace(ENTRY_LEVEL_CHOICES={"CE": ("S1", "S2", "S1S2", "OFF"), "PE": ("S1", "S2", "S1S2", "OFF"),
                                               "SELL": ("R2", "R1", "R1R2", "OFF")},
                          get_entry_levels=lambda: dict(saved),
                          set_entry_levels=lambda d: saved.update(d) or dict(saved))
dash = gd.GlassDashboard.__new__(gd.GlassDashboard)
dash.m = m
r = dash.platform_entry_levels({})
assert r["ok"] and r["done"] == ["NIFTY", "RELIANCE", "CRUDEOIL"] and r["failed"] == ["BSE"], r
for sym in ("RELIANCE", "CRUDEOIL"):
    assert got[sym] == ("/api/entry-levels", {"CE": "S1", "PE": "S1", "SELL": "R2"}), got
assert "SELL R2" in r["message"] and "BSE" in r["message"], r["message"]
print("1 this page's levels saved on every running symbol; one not running is named:", r["message"])
r = dash.platform_entry_levels({"SELL": "R1R2"})
assert saved["SELL"] == "R1R2" and got["RELIANCE"][1] == {"SELL": "R1R2"}, (saved, got)
assert not dash.platform_entry_levels({"SELL": "R9"})["ok"]
print("2 one side only (SELL R1 → R2) to every symbol; an unknown level is refused: OK")
print("ENTRY LEVELS FOR ALL TESTS PASSED")
