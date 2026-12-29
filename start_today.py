#!/usr/bin/env python3
"""
Start today (AJ, 28 Dec): the one command to run every day.

    bash ~/Downloads/"Pivot Reversal Strategy"/start_today.command
    (or double-click "start_today.command" in Finder)

It makes sure that today, for every symbol switched on (NIFTY and each symbol in the Symbols card:
CRUDE OIL, SENSEX, BANKNIFTY ...) and the futures watchlist:
  - the app runs, started today (fresh login, fresh strikes and levels for today),
  - each scanner runs (START), so the strikes are mapped and Upcoming trades lists every planned
    entry with its SL and targets, without pressing START on each page.

What it does, by case:
  - App not running: starts it (run_glass_dashboard.command, which presses START by itself at
    09:00 IST, or at once when started later in a session).
  - App already running since today: leaves it running. A scanner that should run now and does not
    is started.
  - App running since an earlier day, or an older copy that does not start by itself: started
    fresh, but only when no trade is open today (a restart with an open trade is never done here).
  - Auto mode on ("Auto Mode On.command"): auto mode runs the app, so this only checks it and
    starts a scanner that should run and does not; it never starts a second copy.
  - Before 09:00: each symbol's strike levels are mapped at once (so Upcoming trades shows the
    planned trades) and each scanner starts by itself at 09:00.
  - Weekend / holiday / after a market's close: that market is shown as closed; nothing is started,
    and its next-day orders are generated (NSE / BSE after 15:30, MCX after its own close).
Orders are never switched to LIVE and AUTO-TRADE is never turned on here: each symbol keeps its own
TEST / LIVE and AUTO-TRADE setting. The trading rules are not touched.

Options: --no-browser (don't open the dashboard), --after-update (used by the update command, which
has just started the app: never restarts or starts a second copy, only waits for it), --wait N
(minutes to wait for the app, default 6, or START_TODAY_WAIT).
"""
import argparse
import csv
import json
import os
import subprocess
import sys
import time
import urllib.request
from datetime import date, datetime, time as dt_time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

MAIN_PORT = int(os.getenv("GLASS_DASHBOARD_PORT", "8780") or 8780)
AUTO_PLIST = "com.pivotreversal.auto"


# ---------------------------------------------------------------- pure decisions (tested)
def start_time(value=None) -> dt_time:
    """GLASS_AUTOSTART_AT (default 09:00): when the scanners start by themselves."""
    try:
        h, m = str(value or os.getenv("GLASS_AUTOSTART_AT") or "09:00").split(":")
        return dt_time(int(h), int(m))
    except Exception:
        return dt_time(9, 0)


def market_phase(symbol: str, now: datetime, tc, at: dt_time = None) -> str:
    """'holiday' (weekend / exchange holiday), 'before' (before the start time), 'session' (the
    scanner should run now) or 'closed' (after the market's close today)."""
    d = now.date()
    if not tc.is_trading_day(d, symbol):
        return "holiday"
    at = at or start_time()
    _, close = tc.session_times(symbol, d)
    if now.time() < at:
        return "before"
    if now.time() >= close:
        return "closed"
    return "session"


def app_action(health, now: datetime, open_today: int, auto_mode: bool, no_restart: bool = False) -> str:
    """What to do with the app itself.
    health: /api/health of the main engine (None when the app is not up).
    Returns 'launch', 'wait_auto', 'keep' or 'restart'."""
    if not health:
        return "wait_auto" if auto_mode else "launch"
    if auto_mode or no_restart:
        return "keep"
    ts = health.get("started_ts")
    if not ts:
        # an older copy (from before this command): it does not say when it started or whether
        # it starts its scanners by itself
        return "keep" if open_today else "restart"
    started = datetime.fromtimestamp(float(ts))
    if started.date() < now.date():
        return "keep" if open_today else "restart"       # yesterday's app: fresh login and levels
    if not health.get("autostart") and now.time() < start_time() and not open_today:
        return "restart"         # started today without the daily start: it would not press START at 09:00
    return "keep"


def engine_action(phase: str, state) -> str:
    """For one engine: 'start' (press START now), 'running', 'loading', or the phase itself."""
    if state is None:
        return "loading"
    if phase != "session":
        if state.get("stop_enabled"):
            return "running"
        if phase == "before":
            # before 09:00: map the strike levels now (the Upcoming trades card's Load levels), so the
            # planned trades show; START itself comes at 09:00 with the opening prices
            if not state.get("ready") or not (state.get("controls") or {}).get("expiry"):
                return "loading"
            return "map"
        return phase
    if state.get("stop_enabled") or state.get("feed_running"):
        return "running"
    if not state.get("ready") or not (state.get("controls") or {}).get("expiry"):
        return "loading"
    return "start"


def open_trades_today(base_dir: str, today: date) -> int:
    """Trades still open today, every symbol (forward_test_trades.csv rows ACTIVE with today's date)."""
    files = [os.path.join(base_dir, "forward_test_trades.csv")]
    inst = os.path.join(base_dir, "instances")
    if os.path.isdir(inst):
        files += [os.path.join(inst, d, "forward_test_trades.csv") for d in sorted(os.listdir(inst))]
    n, day = 0, today.isoformat()
    for f in files:
        try:
            with open(f, newline="", encoding="utf-8", errors="replace") as fh:
                n += sum(1 for r in csv.DictReader(fh)
                         if str(r.get("Status", "")).strip().upper() == "ACTIVE" and str(r.get("Date", ""))[:10] == day)
        except OSError:
            pass
    return n


# ---------------------------------------------------------------- the app's HTTP side
def get(port, path, timeout=5):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except Exception:
        return None


def post(port, path, timeout=40, body=None):
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body or {}).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except Exception as e:
        return {"ok": False, "error": str(e)[:120]}


def health(port=None):
    h = get(port or MAIN_PORT, "/api/health", timeout=8)
    return h if isinstance(h, dict) and h.get("ok") else None


def engines():
    """[(symbol, label, port)]: NIFTY and every symbol switched on in the Symbols card."""
    import platform_symbols as ps
    out = [(ps.MAIN_SYMBOL, ps.MAIN_SYMBOL, MAIN_PORT)]
    for r in ps.load():
        if r.get("enabled"):
            out.append((r["symbol"], ps.label(r["symbol"]), int(r["port"])))
    return out


# ---------------------------------------------------------------- processes (Mac / Linux)
def auto_mode_on() -> bool:
    if sys.platform == "darwin":
        try:
            if subprocess.run(["launchctl", "list", AUTO_PLIST], capture_output=True, timeout=10).returncode == 0:
                return True
        except Exception:
            pass
    return bool(pids("auto_runner.py"))


def pids(pattern):
    try:
        out = subprocess.run(["pgrep", "-f", pattern], capture_output=True, text=True, timeout=10).stdout
        return [int(x) for x in out.split() if x.strip().isdigit() and int(x) != os.getpid()]
    except Exception:
        return []


def stop_app(wait_s=60):
    """Stop the running app cleanly: its restart loop first (so it does not come back with the old
    settings), then the dashboard, which stops the other symbols' engines and the futures watchlist."""
    subprocess.run(["pkill", "-f", "run_glass_dashboard[.]command"], capture_output=True)
    subprocess.run(["pkill", "-INT", "-f", "glass_server[.]py"], capture_output=True)
    end = time.time() + wait_s
    while time.time() < end:
        if not pids("glass_server[.]py") and not health():
            return True
        time.sleep(2)
    subprocess.run(["pkill", "-TERM", "-f", "glass_server[.]py"], capture_output=True)
    time.sleep(5)
    subprocess.run(["pkill", "-9", "-f", "glass_server[.]py"], capture_output=True)
    time.sleep(2)
    return not health()


def launch_app():
    """run_glass_dashboard.command in its own Terminal window (it keeps the Mac awake, restarts the
    app after a crash and presses START by itself)."""
    cmd = os.path.join(BASE_DIR, "run_glass_dashboard.command")
    env = dict(os.environ, GLASS_NO_BROWSER="1")
    if os.getenv("START_TODAY_LAUNCH"):            # tests: a stand-in for the Terminal window
        subprocess.Popen(os.environ["START_TODAY_LAUNCH"], shell=True, cwd=BASE_DIR, env=env, start_new_session=True)
    elif sys.platform == "darwin":
        subprocess.run(["open", "-a", "Terminal", cmd])
    else:
        subprocess.Popen(["bash", cmd], cwd=BASE_DIR, env=env, start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def wait_up(minutes):
    end = time.time() + minutes * 60
    n = 0
    while time.time() < end:
        h = health()
        if h:
            print("")
            return h
        n += 1
        print("." if n % 30 else ".\n   ", end="", flush=True)
        time.sleep(4)
    print("")
    return None


# ---------------------------------------------------------------- main
PHASE_TEXT = {"holiday": "no session today (weekend or holiday)",
              "before": "starts by itself at {at}",
              "closed": "market closed for today (tomorrow's plan is built after the close)"}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Start the app and every scanner for today")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--after-update", action="store_true")
    ap.add_argument("--wait", type=float, default=float(os.getenv("START_TODAY_WAIT", "6") or 6))
    a = ap.parse_args(argv)

    os.environ.setdefault("TZ", "Asia/Kolkata")          # trading hours are India time
    if hasattr(time, "tzset"):
        time.tzset()
    import trading_calendar as tc

    now = datetime.now()
    at = start_time()
    print(f"\n  Start today: {now:%a %d %b %Y %H:%M} IST\n")
    if pids("[Pp]ython.*Options-angel_live-ok[.]py"):
        print("  ⚠️  The old Python launcher (Options-angel_live-ok.py) is running: START is blocked while it runs.")
        print("     Close that window, then run this command again.")
        return 1
    if not os.path.exists(os.path.join(BASE_DIR, ".env")):
        print(f"  ❌ .env not found in {BASE_DIR} (Angel One / Dhan keys are needed).")
        return 1

    auto = auto_mode_on()
    h = health()
    open_today = open_trades_today(BASE_DIR, now.date())
    act = app_action(h, now, open_today, auto or a.after_update, a.after_update)
    if auto:
        print("  Auto mode is ON: it runs the app every trading day (08:45 to 23:30 IST).")
    started = datetime.fromtimestamp(float(h["started_ts"])) if h and h.get("started_ts") else None
    if act == "restart":
        why = "an older copy that does not start its scanners by itself" if not started or started.date() == now.date() \
            else f"from {started:%d %b %H:%M}"
        print(f"  The running app is {why}: starting it fresh for today...")
        if not stop_app():
            print("  ⚠️  The running app did not stop. Close its Terminal window, then run this command again.")
            return 1
        act = "launch"
    if act == "launch":
        print("  Starting the app (fresh Angel One / Dhan login, today's strikes and levels)", end="", flush=True)
        launch_app()
        h = wait_up(a.wait)
    elif act == "wait_auto":
        d = now.date()
        trading = tc.is_trading_day(d, "NIFTY") or tc.is_trading_day(d, "CRUDEOIL")
        if not a.after_update and not (trading and dt_time(8, 45) <= now.time() < dt_time(23, 30)):
            print("  The app is not running now: auto mode starts it at 08:45 IST on the next trading day.")
            return 0
        print("  Waiting for the app to come up" + ("" if a.after_update else " (auto mode starts it)"), end="", flush=True)
        h = wait_up(a.wait)
    elif started and started.date() == now.date():
        print(f"  The app is running since {started:%H:%M} today: kept running.")
    elif open_today and not auto:
        print(f"  {open_today} trade(s) open today: the running app is kept as it is (no restart with an open trade).")
    else:
        print("  The app is running: kept running.")
    if not h:
        print("  ⚠️  The app did not answer yet. Look at the Glass Dashboard Terminal window (login or loading),")
        print("     then run this command again.")
        return 1
    print(f"  ✅ App up: http://127.0.0.1:{MAIN_PORT}/\n")

    # Every engine: wait until it has loaded (expiry picked), then START where the session is on
    rows = []
    for sym, label, port in engines():
        phase = market_phase(sym, datetime.now(), tc, at)
        st, end = None, time.time() + (180 if phase == "session" else 20)
        while True:
            st = get(port, "/api/state", timeout=10)
            act_e = engine_action(phase, st)
            if act_e != "loading" or time.time() > end:
                break
            time.sleep(5)
        if act_e == "map":
            r = post(port, "/api/map-levels")
            act_e = "mapped" if (r or {}).get("ok") else "before"
        if act_e == "start":
            r = post(port, "/api/start", body={"only": True})     # this symbol only: a closed market stays as it is
            err = str((r or {}).get("error", ""))
            act_e = "started" if (r or {}).get("ok") else ("running" if "already" in err else "failed: " + err[:80])
        rows.append((sym, label, port, phase, act_e))

    print("  Symbol        Scanner")
    for sym, label, port, phase, act_e in rows:
        if act_e == "mapped":
            txt = f"levels mapped now; starts by itself at {at:%H:%M}"
        elif act_e in ("running", "started"):
            txt = "running" if act_e == "running" else "started now"
        elif act_e == "loading":
            txt = "still loading (it starts by itself once loaded)" if phase == "session" else \
                PHASE_TEXT.get(phase, phase).format(at=f"{at:%H:%M}")
        elif act_e.startswith("failed"):
            txt = "⚠️ not started: " + act_e[8:]
        else:
            txt = PHASE_TEXT.get(act_e, act_e).format(at=f"{at:%H:%M}")
        print(f"  {label:<13} {txt}")

    # Next-day orders for every market that has closed (AJ, 29 Dec: "if i run today.command it need to
    # generate new order if nse market is close, same goes to mcx"): NSE / BSE symbols after 15:30,
    # MCX after its own close, all day at the weekend or on a holiday. A market still open is left alone.
    gen = [x for x in rows if x[3] in ("closed", "holiday")]
    if gen:
        print("\n  Next-day orders (markets closed now):")
    for sym, label, port, phase, _ in gen:
        r = post(port, "/api/next-day/build", timeout=900) or {}
        if r.get("ok") and r.get("missing"):
            txt = f"{r.get('orders', 0)} order(s) for {r.get('session', '')}, {len(r['missing'])} strike(s) still without levels" \
                  + (f": {r['why']}" if r.get("why") else "") + " (fetched again every 5 minutes by itself)"
        elif r.get("ok"):
            txt = r.get("message") or f"{r.get('orders', 0)} order(s) for {r.get('session', '')}"
        else:
            txt = "⚠️ " + str(r.get("error") or "not built")
        print(f"  {label:<13} {txt}")
    open_now = [x[1] for x in rows if x[3] in ("session", "before")]
    if gen and open_now:
        print(f"  {', '.join(open_now)}: market open; next-day orders after its close (run this command again then)")

    # The planned trades (Upcoming trades) and the futures watchlist
    if any(x[4] in ("started", "mapped") for x in rows):
        print("\n  Mapping strikes and levels", end="", flush=True)
        for _ in range(8):                      # mapping takes a few seconds per symbol
            time.sleep(4)
            print(".", end="", flush=True)
        print("")
    up = get(MAIN_PORT, "/api/platform/upcoming", timeout=20) or {}
    markets = up.get("markets") if isinstance(up, dict) else None
    if isinstance(markets, list) and markets:
        print("\n  Upcoming trades mapped (entry, SL, T1-T5 for each planned trade):")
        for mk in markets:
            n = len(mk.get("rows") or [])
            note = mk.get("note") or ""
            print(f"  {str(mk.get('label') or mk.get('symbol')):<13} {n} planned trade(s)" + (f"  ({note})" if note and not n else ""))
    try:
        import futures_watch as fw
        fsyms = fw.enabled_symbols(fw.load())
        fs = get(int(os.getenv("FUTURES_LAB_PORT", fw.DEFAULT_PORT) or fw.DEFAULT_PORT), "/state", timeout=5)
        if not fsyms:
            print("\n  Futures watchlist: empty (add a future on the dashboard to watch it)")
        elif fs:
            print(f"\n  Futures watchlist: running, {len(fs.get('rows') or [])} future(s), TEST only")
        else:
            print(f"\n  Futures watchlist: {len(fsyms)} future(s), its engine is starting (it starts with the app)")
    except Exception:
        pass

    print("\n  Orders: each symbol keeps its own TEST / LIVE and AUTO-TRADE setting (nothing changed here).")
    if not a.no_browser:
        url = f"http://127.0.0.1:{MAIN_PORT}/"
        try:
            if sys.platform == "darwin":
                subprocess.run(["open", url])
            else:
                import webbrowser
                webbrowser.open(url)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    try:
        import app_python
        app_python.use_app_python()
    except Exception:
        pass
    sys.exit(main())
