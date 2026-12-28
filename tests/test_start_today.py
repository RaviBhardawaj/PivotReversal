"""The daily start command (start_today.py, AJ, 28 Dec: "all order map everyday when start server,
one cmd to run everytime"). Checks what it does with the app (start, keep, start fresh) and with
each symbol's scanner (START in the session, levels mapped before 09:00, nothing on a holiday or
after the close), and an end-to-end run against two pretend engines (NIFTY + CRUDE OIL).
It never switches orders to LIVE or turns AUTO-TRADE on: the pretend engines record every call.
Run: python3 tests/test_start_today.py"""
import json, os, sys, tempfile, threading
from datetime import datetime, time as dt_time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
fails = []


def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok:
        fails.append(msg)


import trading_calendar as tc  # noqa: E402

# ---- market phase per symbol
mon = datetime(2026, 12, 28, 8, 30)
import start_today as st  # noqa: E402
at = dt_time(9, 0)
check(st.market_phase("NIFTY", mon, tc, at) == "before", "NIFTY 08:30 on a Monday: before the start time")
check(st.market_phase("NIFTY", mon.replace(hour=10), tc, at) == "session", "NIFTY 10:00: in the session")
check(st.market_phase("NIFTY", mon.replace(hour=16), tc, at) == "closed", "NIFTY 16:00: closed for today")
check(st.market_phase("CRUDEOIL", mon.replace(hour=16), tc, at) == "session", "CRUDE OIL 16:00: still in its session")
check(st.market_phase("CRUDEOIL", mon.replace(hour=23, minute=58), tc, at) == "closed", "CRUDE OIL 23:58 (winter close 23:55): closed")
check(st.market_phase("NIFTY", datetime(2026, 12, 27, 10), tc, at) == "holiday", "Sunday: no session")
check(st.market_phase("SENSEX", datetime(2026, 12, 25, 10), tc, at) == "holiday", "25 Dec (exchange holiday): no session")
check(st.start_time("09:05") == dt_time(9, 5) and st.start_time("bad") == dt_time(9, 0), "start time from GLASS_AUTOSTART_AT")

# ---- the app itself
now = datetime(2026, 12, 28, 10, 0)
today_ts = datetime(2026, 12, 28, 8, 50).timestamp()
yday_ts = datetime(2026, 12, 27, 20, 0).timestamp()
check(st.app_action(None, now, 0, False) == "launch", "not running: start it")
check(st.app_action(None, now, 0, True) == "wait_auto", "not running, auto mode on: wait for auto mode (no second copy)")
check(st.app_action({"ok": True, "started_ts": today_ts, "autostart": True}, now, 0, False) == "keep", "running since today: kept")
check(st.app_action({"ok": True, "started_ts": yday_ts, "autostart": True}, now, 0, False) == "restart", "running since yesterday: started fresh")
check(st.app_action({"ok": True, "started_ts": yday_ts}, now, 2, False) == "keep", "since yesterday but a trade is open today: kept")
check(st.app_action({"ok": True}, now, 0, False) == "restart", "older copy (no start time): started fresh")
check(st.app_action({"ok": True}, now, 1, False) == "keep", "older copy with an open trade: kept")
early = datetime(2026, 12, 28, 8, 40)
check(st.app_action({"ok": True, "started_ts": datetime(2026, 12, 28, 8, 30).timestamp(), "autostart": False}, early, 0, False) == "restart",
      "started today before 09:00 without START by itself: started fresh so START comes at 09:00")
check(st.app_action({"ok": True, "started_ts": today_ts, "autostart": False}, now, 0, False) == "keep",
      "started today without START by itself, in the session: kept (its scanners get START instead)")
check(st.app_action({"ok": True, "started_ts": yday_ts}, now, 0, True) == "keep", "auto mode on: never restarted here")
check(st.app_action({"ok": True, "started_ts": yday_ts}, now, 0, False, no_restart=True) == "keep", "after an update: never restarted again")

# ---- each engine
ready = {"ready": True, "controls": {"expiry": "30DEC2026"}}
check(st.engine_action("session", dict(ready)) == "start", "session, loaded, not running: START")
check(st.engine_action("session", dict(ready, stop_enabled=True)) == "running", "session, running: left as it is")
check(st.engine_action("session", {"ready": False}) == "loading", "session, still loading: wait")
check(st.engine_action("before", dict(ready)) == "map", "before 09:00: levels mapped now (START comes at 09:00)")
check(st.engine_action("closed", dict(ready)) == "closed", "after the close: nothing started")
check(st.engine_action("holiday", dict(ready)) == "holiday", "holiday: nothing started")
check(st.engine_action("session", None) == "loading", "engine not answering yet: wait")

# ---- open trades today only (old ACTIVE rows of earlier days do not count)
d = tempfile.mkdtemp()
os.makedirs(os.path.join(d, "instances", "CRUDEOIL"))
hdr = "Trade_ID,Date,Status\n"
open(os.path.join(d, "forward_test_trades.csv"), "w").write(hdr + "a,2026-12-28,ACTIVE\nb,2026-12-28,CLOSED\nc,2026-12-01,ACTIVE\n")
open(os.path.join(d, "instances", "CRUDEOIL", "forward_test_trades.csv"), "w").write(hdr + "d,2026-12-28,ACTIVE\n")
check(st.open_trades_today(d, datetime(2026, 12, 28).date()) == 2, "open trades today: NIFTY 1 + CRUDE 1 (old ACTIVE row ignored)")

# ---- end to end: two pretend engines, app already running since today, in the session
calls = []


def engine(sym, running):
    state = {"ready": True, "controls": {"expiry": "30DEC2026"}, "stop_enabled": running}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, body):
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            calls.append((sym, "GET", self.path))
            if self.path == "/api/health":
                return self._send({"ok": True, "started_ts": datetime.now().timestamp(), "autostart": True})
            if self.path == "/api/state":
                return self._send(state)
            if self.path == "/api/platform/upcoming":
                return self._send({"ok": True, "markets": [{"label": "NIFTY", "rows": [1, 2, 3]}, {"label": "CRUDE OIL", "rows": [1]}]})
            self._send({"ok": False})

        def do_POST(self):
            calls.append((sym, "POST", self.path))
            if self.path == "/api/start":
                state["stop_enabled"] = True
                return self._send({"ok": True})
            self._send({"ok": False, "error": "unexpected"})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


nifty, crude = engine("NIFTY", running=False), engine("CRUDEOIL", running=True)
pf = os.path.join(d, "platform_symbols.json")
json.dump({"symbols": [{"symbol": "CRUDEOIL", "port": crude.server_address[1], "enabled": True},
                       {"symbol": "SENSEX", "port": 8782, "enabled": False}]}, open(pf, "w"))
import platform_symbols as ps  # noqa: E402
ps.FILE = pf
st.MAIN_PORT = nifty.server_address[1]
st.BASE_DIR = d
open(os.path.join(d, ".env"), "w").write("X=1\n")
st.market_phase = lambda sym, now, tc, at=None: "session"
st.auto_mode_on = lambda: False
st.pids = lambda pat: []
st.time.sleep = lambda s: None
launched = []
st.launch_app = lambda: launched.append(1)
st.stop_app = lambda *a: launched.append("stop") or True
code = st.main(["--no-browser"])
check(code == 0, "daily start finished")
check(not launched, "app already running since today: not started again or restarted")
check(("NIFTY", "POST", "/api/start") in calls, "NIFTY's scanner was not running: START pressed")
check(("CRUDEOIL", "POST", "/api/start") not in calls, "CRUDE OIL already running: no second START")
check(("SENSEX", "POST", "/api/start") not in [c for c in calls], "SENSEX switched off: not touched")
posts = {c[2] for c in calls if c[1] == "POST"}
check(posts <= {"/api/start", "/api/map-levels"}, f"only START / map levels pressed, never LIVE or AUTO-TRADE ({sorted(posts)})")

print("\nALL PASSED" if not fails else f"\n{len(fails)} FAILED")
sys.exit(1 if fails else 0)
