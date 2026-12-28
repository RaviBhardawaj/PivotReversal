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

import tempfile, platform_symbols as ps
BASE = tempfile.mkdtemp()
ps.FILE = os.path.join(BASE, "platform_symbols.json")
json.dump({"symbols": [{"symbol": "RELIANCE", "port": 8782, "enabled": True}, {"symbol": "CRUDEOIL", "port": 8781, "enabled": True},
                       {"symbol": "BSE", "port": 8783, "enabled": True}, {"symbol": "NATURALGAS", "port": 8784, "enabled": False}]},
          open(ps.FILE, "w"))
os.makedirs(os.path.join(BASE, "instances", "NATURALGAS"))
json.dump({"CE": "S1S2", "PE": "S1S2", "SELL": "OFF", "v": 2, "split": True, "note": "kept"},
          open(os.path.join(BASE, "instances", "NATURALGAS", "entry_levels.json"), "w"))
saved = {"CE": "S1", "PE": "S1", "SELL": "R2"}
m = types.SimpleNamespace(BASE_DIR=BASE, ENTRY_LEVELS_VERSION=2, ENTRY_LEVEL_CHOICES={"CE": ("S1", "S2", "S1S2", "OFF"), "PE": ("S1", "S2", "S1S2", "OFF"),
                                               "SELL": ("R2", "R1", "R1R2", "OFF")},
                          get_entry_levels=lambda: dict(saved),
                          set_entry_levels=lambda d: saved.update(d) or dict(saved))
dash = gd.GlassDashboard.__new__(gd.GlassDashboard)
dash.m = m
r = dash.platform_entry_levels({})
assert r["ok"] and r["done"] == ["NIFTY", "RELIANCE", "CRUDEOIL", "BSE", "NATURALGAS"] and not r["failed"], r
for sym in ("BSE", "NATURALGAS"):           # not running / switched off: saved in its own folder
    f = json.load(open(os.path.join(BASE, "instances", sym, "entry_levels.json")))
    assert (f["CE"], f["PE"], f["SELL"], f["v"]) == ("S1", "S1", "R2", 2), (sym, f)
assert json.load(open(os.path.join(BASE, "instances", "NATURALGAS", "entry_levels.json")))["note"] == "kept"
for sym in ("RELIANCE", "CRUDEOIL"):
    assert got[sym] == ("/api/entry-levels", {"CE": "S1", "PE": "S1", "SELL": "R2"}), got
assert "SELL R2" in r["message"] and "NATURALGAS" in r["message"], r["message"]
print("1 levels saved on every symbol, running (sent) or not (its own file):", r["message"])
r = dash.platform_entry_levels({"SELL": "R1R2"})
assert saved["SELL"] == "R1R2" and got["RELIANCE"][1] == {"SELL": "R1R2"}, (saved, got)
assert not dash.platform_entry_levels({"SELL": "R9"})["ok"]
print("2 one side only (SELL R1 → R2) to every symbol; an unknown level is refused: OK")
# 3. a symbol added later starts with this page's levels; an existing file is never replaced
assert gd.write_entry_levels_file(m, "TCS", saved, only_new=True)
assert json.load(open(os.path.join(BASE, "instances", "TCS", "entry_levels.json")))["SELL"] == "R1R2"
assert not gd.write_entry_levels_file(m, "TCS", {"SELL": "OFF"}, only_new=True)
print("3 a new symbol takes this page's entry levels (SELL R1 → R2): OK")
print("ENTRY LEVELS FOR ALL TESTS PASSED")
