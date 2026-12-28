"""
Cloud sync: sends the glass dashboard's data to Supabase, so the private web page on
pages.dev shows it, and runs the buttons pressed there.

Started by glass_server.py (one per market: NIFTY and CRUDEOIL) when PIVOT_ENGINE_TOKEN is in .env.
Nothing else in the app changes: the page data is read from the same functions the local page uses,
and a button pressed on the web page is sent to this computer's own dashboard at
http://127.0.0.1:<port>/api/..., exactly as if it was pressed on the local page.

.env settings:
    PIVOT_ENGINE_TOKEN   the engine's password for Supabase (required; made by cloud/setup)
    PIVOT_CLOUD_URL      Supabase project URL      (default: the PivotReversal project)
    PIVOT_CLOUD_KEY      Supabase publishable key  (default: the PivotReversal project's)
    PIVOT_CLOUD=0        turns the sync off
    PIVOT_WEB_ALLOW_LIVE=1  lets the web page switch orders to LIVE (off: the web page stays TEST only)

What is sent: the dashboard state (every second while the scanner runs, every 30 s otherwise), the
next-day plan, recent orders, AI panel and mapped strikes (every minute), and every order-engine
trade with its TEST / LIVE mode, and every forward-test trade (as TEST, 1 lot), for the report page. Keys, settings and the .env are never sent.
"""

import base64
import gzip
import hashlib
import json
import os
import threading
import time
import traceback
from datetime import datetime

import requests

DEFAULT_URL = "https://gczjnyttdipbvburocbm.supabase.co"
DEFAULT_KEY = "sb_publishable_hZIhleqxReusgLtnaLdhyQ_BF1byci_"

# Buttons the web page may never press (keys stay on this computer)
BLOCKED_PATHS = {"/api/settings/keys", "/api/settings/use", "/api/settings/test", "/api/ai/key"}
CMD_MAX_AGE_S = 60          # a press older than this is not run (the engine was offline)

FAST_S, SLOW_S, EXTRA_S, PLAN_S, TRADES_S, CMD_S = 1, 30, 60, 300, 15, 1


def pack(obj) -> str:
    """JSON → gzip → base64 (about 10x smaller; the page unpacks it with DecompressionStream)."""
    raw = json.dumps(obj, default=str, separators=(",", ":")).encode("utf-8")
    return base64.b64encode(gzip.compress(raw, 6)).decode("ascii")


def unpack(s: str):
    return json.loads(gzip.decompress(base64.b64decode(s)).decode("utf-8"))


def _fingerprint(obj) -> str:
    if isinstance(obj, dict):
        obj = {k: v for k, v in obj.items() if k not in ("now", "taken_at")}
    return hashlib.sha1(json.dumps(obj, default=str, sort_keys=True).encode("utf-8")).hexdigest()


def trade_rows(market: str, orders: dict, day: str):
    """Order-engine positions (orders['positions'] from GlassDashboard.live_state) → trades rows."""
    mode = "TEST" if orders.get("test_mode") else "LIVE"
    out = []
    for p in orders.get("positions") or []:
        if not p.get("id"):
            continue
        out.append({
            "market": market, "mode": mode, "trade_id": str(p["id"]), "day": day,
            "contract": p.get("contract"), "symbol": p.get("symbol"), "strike": p.get("strike"),
            "opt_type": p.get("type"), "expiry": p.get("expiry"), "source": p.get("source"),
            "side": p.get("side"), "qty": p.get("qty"), "lots": p.get("lots"),
            "entry": p.get("entry"), "exit": p.get("exit"), "pnl": p.get("pnl"),
            "state": p.get("state"), "reason": p.get("reason"),
        })
    return out


LOT_SIZES = {"NIFTY": 65, "CRUDEOIL": 100}


def _num(v):
    try:
        return float(str(v).replace(",", "").strip())
    except Exception:
        return None


def _day(v) -> str:
    """'2026-12-24', '24/12/2026', '24-Dec-2026' or '2026-12-24 09:30' → '2026-12-24' ('' if not a date)."""
    v = str(v or "").strip()[:11].strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d-%b-%Y", "%d %b %Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(v, fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return ""


def forward_rows(market: str, rows):
    """Forward-test trades (forward_test_trades.csv, also shown on the Google Sheet) → trades rows.
    Each signal counts as 1 lot: P&L ₹ = points × lot size (NIFTY 65, Crude Oil 100)."""
    market = (market or "").upper()
    lot = LOT_SIZES.get(market, 1)
    out = []
    for r in rows or []:
        tid, day = str(r.get("Trade_ID") or "").strip(), _day(r.get("Date"))
        if not tid or not day:
            continue
        pts = _num(r.get("PnL_Pts")) or 0.0
        closed = str(r.get("Status", "")).strip().upper() == "CLOSED"
        strike, typ = r.get("Strike"), str(r.get("Type") or "").strip()
        reason = str(r.get("Exit_Reason") or "").strip()
        out.append({
            "market": market, "mode": "TEST", "trade_id": "FT-" + tid, "day": day,
            "contract": f"{market} {str(strike).split('.')[0]} {typ}".strip(), "symbol": market,
            "strike": _num(strike), "opt_type": typ, "expiry": None,
            "source": "Forward test · " + (str(r.get("Timeframe") or "").strip() or "15M Intraday"),
            "side": str(r.get("Action") or "").strip().upper(), "qty": lot, "lots": 1,
            "entry": _num(r.get("Entry_Price")), "exit": _num(r.get("Exit_Price")),
            "pnl": round(pts * lot, 2) if closed else None,
            "state": "Closed" if closed else "Open",
            "reason": (f"{reason} · " if reason and reason != "ACTIVE" else "") + f"{pts:+.1f} pts",
        })
    return out


def read_forward_csv(path):
    import csv
    try:
        with open(path, newline="", encoding="utf-8", errors="ignore") as f:
            return list(csv.DictReader(f))
    except FileNotFoundError:
        return []


class CloudSync:
    def __init__(self, dash, port, market=None, url=None, key=None, token=None, session=None):
        self.dash = dash
        self.port = int(port)
        self.market = (market or os.getenv("PIVOT_SYMBOL") or "NIFTY").strip().upper()
        self.url = (url or os.getenv("PIVOT_CLOUD_URL") or DEFAULT_URL).rstrip("/")
        self.key = key or os.getenv("PIVOT_CLOUD_KEY") or DEFAULT_KEY
        self.token = token or os.getenv("PIVOT_ENGINE_TOKEN", "").strip()
        self.http = session or requests.Session()
        self.http.headers.update({"apikey": self.key, "Content-Type": "application/json"})
        self._last = {}            # kind -> fingerprint of what was sent
        self._trades_sent = {}     # trade key -> fingerprint
        self._err_at = 0.0
        self._state_sent_at = 0.0
        self.stop_ev = threading.Event()

    # ── Supabase calls ──
    def rpc(self, fn, **args):
        r = self.http.post(f"{self.url}/rest/v1/rpc/{fn}", data=json.dumps(args, default=str), timeout=15)
        if r.status_code >= 300:
            raise RuntimeError(f"{fn}: HTTP {r.status_code} {r.text[:200]}")
        return r.json() if r.text else None

    def push(self, kind, obj, force=False):
        fp = _fingerprint(obj)
        if not force and self._last.get(kind) == fp:
            return False
        self.rpc("engine_push", p_token=self.token, p_market=self.market, p_kind=kind,
                 p_data=pack({"pushed_at": time.time(), "data": obj}))
        self._last[kind] = fp
        return True

    def push_trades(self, orders):
        rows = trade_rows(self.market, orders, datetime.now().strftime("%Y-%m-%d"))
        ft_file = getattr(getattr(self.dash, "m", None), "FORWARD_TEST_FILE", None)
        if ft_file:
            rows += forward_rows(self.market, read_forward_csv(ft_file))
        fresh = []
        for r in rows:
            k = (r["mode"], r["trade_id"])
            fp = _fingerprint(r)
            if self._trades_sent.get(k) != fp:
                fresh.append((k, fp, r))
        if fresh:
            self.rpc("engine_trades", p_token=self.token, p_rows=[r for _, _, r in fresh])
            for k, fp, _ in fresh:
                self._trades_sent[k] = fp
        return len(fresh)

    # ── button presses from the web page ──
    def run_command(self, c):
        path = str(c.get("path") or "")
        age = time.time() - _ts(c.get("created_at"))
        if not path.startswith("/api/") or path in BLOCKED_PATHS:
            return {"ok": False, "error": "This button only works on the computer running the app"}
        if path == "/api/orders/mode" and not (c.get("body") or {}).get("test", True) \
                and os.getenv("PIVOT_WEB_ALLOW_LIVE") != "1":
            return {"ok": False, "error": "LIVE mode can't be turned on from the web page (TEST only for now)"}
        if age > CMD_MAX_AGE_S:
            return {"ok": False, "error": "Too old: the engine was offline when it was pressed"}
        try:
            r = requests.post(f"http://127.0.0.1:{self.port}{path}", json=c.get("body") or {}, timeout=40)
            try:
                return r.json()
            except ValueError:
                return {"ok": False, "error": f"HTTP {r.status_code}"}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def poll_commands(self):
        for c in self.rpc("engine_take_commands", p_token=self.token, p_market=self.market) or []:
            res = self.run_command(c)
            print(f"[CLOUD] Web button {c.get('path')} by {c.get('created_by') or '-'}: "
                  f"{'OK' if res.get('ok', True) is not False else res.get('error', 'refused')}")
            self.rpc("engine_command_done", p_token=self.token, p_id=c["id"], p_result=res)

    # ── loop ──
    def _note(self, e):
        if time.time() - self._err_at > 60:
            self._err_at = time.time()
            print(f"[CLOUD] ⚠️ Web dashboard sync: {e}")

    def _extras(self, with_plan):
        d = self.dash
        out = {}
        jobs = [("orders_recent", d.recent_orders), ("ai", d.ai_state), ("mapped_strikes", d.mapped_strikes_get)]
        if with_plan:
            jobs.append(("next_day_plan", d.next_day_plan))
        for kind, fn in jobs:
            try:
                out[kind] = fn()
            except Exception as e:
                out[kind] = {"ok": False, "error": str(e)}
        return out

    def loop(self):
        next_state = next_extra = next_trades = next_plan = 0.0
        while not self.stop_ev.is_set():
            now = time.time()
            try:
                if now >= next_state:
                    st = self.dash.live_state()
                    # sent when it changes, and at least every 25 s so the page knows the engine is on
                    if self.push("state", st, force=now - self._state_sent_at > 25):
                        self._state_sent_at = now
                    running = bool(st.get("feed_running"))
                    next_state = now + (FAST_S if running else SLOW_S)
                    if now >= next_trades and isinstance(st.get("orders"), dict):
                        self.push_trades(st["orders"])
                        next_trades = now + TRADES_S
                if now >= next_extra:
                    with_plan = now >= next_plan
                    for kind, obj in self._extras(with_plan).items():
                        self.push(kind, obj)
                    next_extra = now + EXTRA_S
                    if with_plan:
                        next_plan = now + PLAN_S
                self.poll_commands()
            except Exception as e:
                self._note(e)
                if os.getenv("PIVOT_CLOUD_DEBUG") == "1":
                    traceback.print_exc()
            self.stop_ev.wait(CMD_S)

    def start(self):
        threading.Thread(target=self.loop, name="cloud-sync", daemon=True).start()
        print(f"[CLOUD] 🌐 Sending {self.market} to the web dashboard ({self.url.split('//')[-1]})")
        return self


def _ts(v) -> float:
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except Exception:
        return time.time()


def engine_setting(key, token=None, timeout=8):
    """A switch set on the web dashboard (e.g. autopilot → {"on": true}); None if it can't be read."""
    token = token or os.getenv("PIVOT_ENGINE_TOKEN", "").strip()
    if not token:
        return None
    return _rpc_anon("engine_setting", timeout=timeout, p_token=token, p_key=key)


def _rpc_anon(fn, timeout=8, **args):
    url = (os.getenv("PIVOT_CLOUD_URL") or DEFAULT_URL).rstrip("/")
    key = os.getenv("PIVOT_CLOUD_KEY") or DEFAULT_KEY
    r = requests.post(f"{url}/rest/v1/rpc/{fn}", json=args, timeout=timeout,
                      headers={"apikey": key, "Content-Type": "application/json"})
    if r.status_code >= 300:
        raise RuntimeError(f"{fn}: HTTP {r.status_code} {r.text[:200]}")
    return r.json() if r.text else None


def heartbeat(note="waiting"):
    """The cloud server's auto_runner says it is alive (every 2 minutes, also overnight), so the
    Mac knows the cloud copy runs and stays out of the way."""
    token = os.getenv("PIVOT_ENGINE_TOKEN", "").strip()
    if token:
        _rpc_anon("engine_push", p_token=token, p_market="RUNNER", p_kind="heartbeat",
                  p_data=pack({"pushed_at": time.time(), "data": {
                      "note": note, "host": os.getenv("RAILWAY_PROJECT_NAME") or os.uname().nodename,
                      "service": os.getenv("RAILWAY_SERVICE_NAME", "")}}))


def cloud_engine_running(max_age_s=300) -> bool:
    """True when the cloud server's auto_runner sent a heartbeat in the last few minutes."""
    try:
        for row in _rpc_anon("engine_status") or []:
            if row.get("market") == "RUNNER" and time.time() - _ts(row.get("updated_at")) < max_age_s:
                return True
    except Exception:
        pass
    return False


def start(dash, port):
    """Start the sync for this engine if it is set up (PIVOT_ENGINE_TOKEN in .env). Returns it or None."""
    if os.getenv("PIVOT_CLOUD", "1") == "0":
        return None
    if not os.getenv("PIVOT_ENGINE_TOKEN", "").strip():
        print("[CLOUD] Web dashboard sync is off (no PIVOT_ENGINE_TOKEN in .env)")
        return None
    try:
        return CloudSync(dash, port).start()
    except Exception as e:
        print(f"[CLOUD] ⚠️ Web dashboard sync not started: {e}")
        return None


class CloudTokenStore:
    """The Dhan access token kept in the database (engine token checked), so a restart or
    deploy of the cloud server reuses it instead of logging in again."""
    KEY = "dhan_access_token"

    def __init__(self, token=None):
        self.token = token or os.getenv("PIVOT_ENGINE_TOKEN", "").strip()

    def get(self):
        return _rpc_anon("engine_secret_get", p_token=self.token, p_key=self.KEY) if self.token else None

    def put(self, value):
        if self.token and value:
            _rpc_anon("engine_secret_put", p_token=self.token, p_key=self.KEY, p_value=str(value))


def install_token_store():
    """On the cloud server, Dhan logins use the database token store."""
    if os.getenv("PIVOT_SERVER") != "1" or not os.getenv("PIVOT_ENGINE_TOKEN", "").strip():
        return False
    try:
        from brokers.dhan import DhanAdapter
    except Exception:
        return False
    DhanAdapter.token_store = CloudTokenStore()
    return True
