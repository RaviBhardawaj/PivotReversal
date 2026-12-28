"""One platform, end to end: the real NIFTY dashboard (demo data, tests/run_glass_demo.py) next to a
pretend SENSEX engine. Checks the header switch, the ALL view's trades from both engines, the Symbols
card, adding a symbol, and Generate for ALL running the engines one after the other. With Playwright
installed it also opens the page in a browser. No login, no orders, no market data.
Run: python3 tests/test_platform_e2e.py"""
import json, os, socket, subprocess, sys, tempfile, threading, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")

fails = []
def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok: fails.append(msg)

def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p

builds, build_times = [], []
SENSEX_STATE = {
    "ready": True, "feed_running": True, "market_open": True,
    "orders": {"test_mode": True, "auto": False},
    "entry_levels": {"CE": "S1", "PE": "S1", "SELL": "OFF"},
    "day_points": {"closed": 1, "open": 1, "wins": 1, "losses": 0, "closed_pts": 12.5, "running_pts": 16.7, "total_pts": 29.2},
    "spot": {"symbol": "SENSEX", "price": 84210.35, "zone": "S1-P"},
    "rows": [
        {"k": "SENSEX|05NOV2026|84200|CE|BUY", "tag": "active_buy", "v": {"Expiry": "05NOV2026", "Type": "CE", "Strike": "84200", "Side": "BUY",
         "Status": "Active", "Entry": "241.60", "LTP": "258.30", "SL": "212.00", "T1": "279.40", "T2": "301.0", "T3": "322.6", "T4": "356.0", "T5": "373.8",
         "Trading Zone": "15M", "Order": "TEST"}},
        {"k": "SENSEX|05NOV2026|84000|PE|BUY", "tag": "", "v": {"Expiry": "05NOV2026", "Type": "PE", "Strike": "84000", "Side": "BUY",
         "Status": "Pending", "Entry": "190.00", "LTP": "201.00"}},
    ]}

class Peer(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, obj):
        b = json.dumps(obj).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        self._send({"ok": True} if self.path.startswith("/api/health") else SENSEX_STATE)
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0); self.rfile.read(n)
        if self.path == "/api/next-day/build":
            build_times.append(time.time()); time.sleep(0.5); builds.append("SENSEX")
            return self._send({"ok": True, "symbol": "SENSEX", "orders": 4, "session": "2026-12-29", "missing": [], "message": "SENSEX: 4 order(s)"})
        self._send({"ok": True})

peer_port, main_port = free_port(), free_port()
peer = ThreadingHTTPServer(("127.0.0.1", peer_port), Peer)
threading.Thread(target=peer.serve_forever, daemon=True).start()

tmp = tempfile.mkdtemp()
plat = os.path.join(tmp, "platform_symbols.json")
json.dump({"symbols": [{"symbol": "SENSEX", "port": peer_port, "enabled": True}]}, open(plat, "w"))
env = dict(os.environ, GLASS_PLATFORM="1", GLASS_MAIN_PORT=str(main_port), GLASS_DASHBOARD_PORT=str(main_port),
           PIVOT_PLATFORM_FILE=plat, GLASS_NO_BROWSER="1", GLASS_DEMO_SECONDS="120", GLASS_START_PEERS="0", PYTHONUNBUFFERED="1")
env.pop("PIVOT_SYMBOL", None)
log = open(os.path.join(tmp, "demo.log"), "w")
proc = subprocess.Popen([sys.executable, os.path.join(HERE, "run_glass_demo.py")], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
BASE = f"http://127.0.0.1:{main_port}"

def get(path):
    with urllib.request.urlopen(BASE + path, timeout=10) as r:
        return json.loads(r.read() or b"{}")
def post(path, body):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(), method="POST", headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read() or b"{}")

try:
    for _ in range(120):
        try:
            if get("/api/health").get("ok"):
                break
        except Exception:
            time.sleep(0.5)
    else:
        raise SystemExit("demo dashboard did not start:\n" + open(os.path.join(tmp, "demo.log")).read()[-3000:])

    for _ in range(60):                         # the page's first snapshot of the table
        if get("/api/state").get("rows"):
            break
        time.sleep(0.5)
    time.sleep(1.6)                             # past the platform cache
    mk = get("/api/markets")
    labels = [m["label"] for m in mk["markets"]]
    check(labels == ["NIFTY", "SENSEX"], f"header switch lists NIFTY then SENSEX: {labels}")
    check(mk.get("platform") is True, "the NIFTY page knows it runs the platform")

    p = get("/api/platform")
    by = {m["symbol"]: m for m in p["markets"]}
    check(set(by) == {"NIFTY", "SENSEX"}, f"/api/platform has both engines: {sorted(by)}")
    check(by["SENSEX"]["up"] and by["SENSEX"]["test_mode"], "SENSEX engine up, in TEST")
    check([r["v"]["Strike"] for r in by["SENSEX"]["rows"]] == ["84200"], "only SENSEX's trade rows are sent (not its pending strikes)")
    check(by["SENSEX"]["day_points"]["total_pts"] == 29.2, "SENSEX day points carried")
    check(by["NIFTY"]["self"] and len(by["NIFTY"]["rows"]) >= 1, f"NIFTY's own trades included ({len(by['NIFTY']['rows'])})")

    # a peer that is down does not break the page
    peer_state_backup = dict(SENSEX_STATE)
    json.dump({"symbols": [{"symbol": "SENSEX", "port": peer_port, "enabled": True}, {"symbol": "GOLD", "port": free_port(), "enabled": True}]}, open(plat, "w"))
    time.sleep(1.6)
    t0 = time.time(); p = get("/api/platform"); dt = time.time() - t0
    g = [m for m in p["markets"] if m["symbol"] == "GOLD"]
    check(g and g[0]["up"] is False and dt < 5, f"an engine still starting shows as starting, page answers in {dt:.1f} s")
    check([m["label"] for m in get("/api/markets")["markets"]] == ["NIFTY", "SENSEX", "GOLD"], "a symbol added to the list shows in the switch at once")

    # Symbols card actions (NIFTY page)
    r = post("/api/platform/change", {"action": "add", "symbol": "banknifty"})
    check(r["ok"] and "TEST" in r["message"], f"add BANKNIFTY: {r}")
    check("BANKNIFTY" in [x["symbol"] for x in json.load(open(plat))["symbols"]], "BANKNIFTY saved to the list")
    r = post("/api/platform/change", {"action": "add", "symbol": "BANKNIFTY"})
    check(not r["ok"], "the same symbol twice is refused")
    r = post("/api/platform/change", {"action": "off", "symbol": "GOLD"})
    check(r["ok"] and not [x for x in json.load(open(plat))["symbols"] if x["symbol"] == "GOLD"][0]["enabled"], "switch GOLD off")
    r = post("/api/platform/change", {"action": "remove", "symbol": "GOLD"})
    check(r["ok"] and "GOLD" not in [x["symbol"] for x in json.load(open(plat))["symbols"]], "remove GOLD")
    post("/api/platform/change", {"action": "remove", "symbol": "BANKNIFTY"})
    r = post("/api/platform/change", {"action": "explode", "symbol": "X"})
    check(not r["ok"], "unknown action refused")

    # Generate for ALL: NIFTY (before its close here: refused with a reason) then SENSEX, one after the other
    r = post("/api/platform/generate-all", {})
    check(r["ok"], f"Generate for ALL started: {r.get('message')}")
    r2 = post("/api/platform/generate-all", {})
    for _ in range(60):
        g = get("/api/platform")["gen"]
        if not g.get("running"):
            break
        time.sleep(0.3)
    res = {x["symbol"]: x for x in g["results"]}
    check(g["done"] == g["total"] == 2, f"every symbol built: {g['done']} of {g['total']}")
    check(res["SENSEX"]["ok"] and res["SENSEX"]["orders"] == 4, "SENSEX built its next-day orders")
    check("NIFTY" in res and (res["NIFTY"]["ok"] or res["NIFTY"].get("error")), f"NIFTY answered: {res['NIFTY'].get('message') or res['NIFTY'].get('error')}")
    check(builds == ["SENSEX"], "each engine is asked once")
    check(not r2["ok"] or builds.count("SENSEX") == 1, "a second press while running does not start a second run")

    # in the browser
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        print("skip browser part (Playwright not installed)")
    else:
        with sync_playwright() as pw:
            exe = "/opt/pw-browsers/chromium"
            b = pw.chromium.launch(**({"executable_path": exe, "args": ["--no-sandbox"]} if os.path.exists(exe) else {}))
            pg = b.new_page(viewport={"width": 1440, "height": 1000})
            errs = []
            pg.on("pageerror", lambda e: errs.append(str(e)))
            pg.goto(BASE + "/")
            pg.wait_for_selector("#mkt-switch a[data-all]", timeout=15000)
            nav = pg.inner_text("#mkt-switch")
            check("NIFTY" in nav and "SENSEX" in nav and "ALL" in nav and "＋" in nav, f"page switch: {nav.split()}")
            pg.wait_for_timeout(1500)
            own = pg.inner_text("#lt-body")
            check("SENSEX" not in own, "NIFTY view shows NIFTY's trades only")
            pg.click("#mkt-switch a[data-all]")
            pg.wait_for_function("document.querySelector('#lt-body').innerText.includes('SENSEX')", timeout=8000)
            allv = pg.inner_text("#lt-body")
            check("84200" in allv and "NIFTY" in allv, "ALL view: SENSEX and NIFTY trades in one table")
            check("All symbols" in pg.text_content("#u-title"), "ALL view: the first card counts symbols")
            check("Day total" in pg.inner_text("#lt-summary"), "ALL view: day total over every symbol")
            SHOTS = os.getenv("PLATFORM_SHOTS")
            if SHOTS: pg.screenshot(path=os.path.join(SHOTS, "1_all_symbols_live_trades.png"))
            check(pg.evaluate("location.hash") == "#all", "ALL is remembered in the address (#all)")
            pg.click("#mkt-switch a[data-self]")
            pg.wait_for_timeout(1500)
            check("SENSEX" not in pg.inner_text("#lt-body"), "back to NIFTY only")
            pg.click("#mkt-switch a[data-plus]")
            pg.wait_for_timeout(800)
            check(pg.evaluate("document.getElementById('pl-card').open"), "＋ opens the Symbols card")
            card = pg.inner_text("#pl-body")
            if SHOTS: pg.locator("#pl-card").screenshot(path=os.path.join(SHOTS, "2_symbols_card.png"))
            check("SENSEX" in card and "TEST" in card, "Symbols card lists SENSEX in TEST")
            pg.fill("#pl-add", "NATURALGAS"); pg.click("#pl-addb"); pg.wait_for_timeout(2500)
            check("NATURALGAS" in [x["symbol"] for x in json.load(open(plat))["symbols"]], "adding from the card saves the symbol")
            pg.click("#b-genall"); pg.wait_for_timeout(800)
            check(not pg.evaluate("document.getElementById('m-gen').hidden") and "SENSEX" in pg.inner_text("#gen-body"),
                  "Generate for ALL window shows the last run")
            pg.keyboard.press("Escape"); pg.evaluate("document.getElementById('m-gen').hidden = true")
            # shorter page: sections open and close, Live trades open, the rest closed with a summary
            fold = lambda i: pg.evaluate(f"document.getElementById('{i}').classList.contains('folded')")
            check(not fold("live-card"), "Live trades starts open")
            check(all(fold(i) for i in ("ord-card", "wl-card", "sc-card", "ms-card", "mtf-card")), "the other sections start closed")
            pg.wait_for_timeout(1200)
            check("strikes" in pg.text_content("#wl-card .fold-now"), f"closed Watchlist shows a summary: {pg.text_content('#wl-card .fold-now')}")
            check(pg.is_hidden("#d-table") and pg.is_hidden("#mo-form"), "a closed section hides its body")
            pg.click("#wl-card .fold-hint")
            check(not fold("wl-card") and pg.is_visible("#d-table"), "Show opens it")
            pg.click("#live-card .fold-title")
            check(fold("live-card"), "clicking the title closes Live trades")
            pg.reload(); pg.wait_for_selector("#mkt-switch a[data-all]", timeout=15000)
            check(not fold("wl-card") and fold("live-card"), "what was open or closed is remembered after a reload")
            pg.click("#live-card .fold-title"); pg.click("#wl-card .fold-title")
            h = pg.evaluate("document.documentElement.scrollHeight")
            check(h < 2600, f"page height with sections closed: {h}px")
            pg.screenshot(path=os.path.join(SHOTS or tmp, "3_page_sections_closed.png" if SHOTS else "platform_all.png"))
            print("screenshot:", os.path.join(tmp, "platform_all.png"))
            check(not errs, f"no page errors: {errs[:3]}")
            b.close()
finally:
    proc.terminate()
    try: proc.wait(10)
    except Exception: proc.kill()
    peer.shutdown()

print("\n" + ("ALL PASSED" if not fails else f"{len(fails)} FAILED"))
sys.exit(1 if fails else 0)
