#!/usr/bin/env python3
"""
Glass Dashboard — the project's own web dashboard, run as a separate app.

    python3 glass_server.py          (or double-click run_glass_dashboard.command)
    → http://127.0.0.1:8780/

It does not open or need the Tk launcher window. It loads the strategy engine from
Options-angel_live-ok.py, logs in to Angel One, and runs the launcher's
control logic without a window (headless_tk.py), so the scanner, reversal rows, filters,
next-day plan and order engine behave exactly as in the launcher. Nothing is copied or changed.

Run it instead of the launcher, not next to it: both would stream the same feed and write the
same sheet and order files. While the launcher is running, START and AUTO-TRADE here are refused.

Settings: GLASS_DASHBOARD_PORT (default 8780), GLASS_NO_BROWSER=1 (don't open the browser).
Every other platform symbol (Crude Oil on 8781, SENSEX, BANKNIFTY, NATURAL GAS ... listed in
platform_symbols.json) starts with it as its own engine; the header switches between them and ALL
shows every symbol's live trades. GLASS_PLATFORM_SYMBOLS=0 starts NIFTY only.
"""

import atexit
import importlib.util
import json
import os
import subprocess
import sys
import threading
import time
import webbrowser

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)
os.chdir(BASE_DIR)

os.environ.setdefault("PIVOT_TOKEN_DIR", BASE_DIR)   # one Dhan token for the NIFTY and Crude engines

import headless_tk  # noqa: E402

tk = headless_tk.install()          # before the engine imports tkinter


def load_engine():
    spec = importlib.util.spec_from_file_location("pivot_engine", os.path.join(BASE_DIR, "Options-angel_live-ok.py"))
    m = importlib.util.module_from_spec(spec)
    sys.modules["pivot_engine"] = m
    spec.loader.exec_module(m)
    return m


def angel_login(m):
    """Log in like the launcher does; on failure keep the dashboard up and retry every minute."""
    try:
        m.Session.login()
        print("   ✅ Angel One login OK")
        return True
    except Exception as e:
        print(f"   ⚠️  Angel One login failed: {e} (retrying every minute)")

    def retry():
        while m.Session.auth_token is None:
            time.sleep(60)
            try:
                m.Session.login()
                print("   ✅ Angel One login OK")
            except Exception as e:
                print(f"   ⚠️  Angel One login retry failed: {e}")
    threading.Thread(target=retry, daemon=True).start()
    return False


def load_scrip(m):
    try:
        m.Session.load_scrip()
        return m.Session.scrip_df is not None
    except Exception as e:
        print(f"   ⚠️  Instrument list not loaded: {e} (retrying every 30 s)")
        return False


CRUDE_ENV = {"PIVOT_SYMBOL": "CRUDEOIL", "PIVOT_EXCHANGE": "MCX",
             "PIVOT_DATA_DIR": os.path.join("instances", "CRUDEOIL"), "PIVOT_SHEET_SUFFIX": "CRUDE"}


def seed_test_mode(data_dir: str) -> bool:
    """A symbol's first start: its order settings are NIFTY's (lots, loss limit, broker) with TEST
    on, so a new symbol never sends a real order until LIVE is switched on on its own page.
    An existing folder (Crude, or a symbol that ran before) is left as it is."""
    path = os.path.join(data_dir, "order_settings.json")
    if os.path.exists(path):
        return False
    os.makedirs(data_dir, exist_ok=True)
    base = {}
    try:
        with open(os.path.join(BASE_DIR, "order_settings.json")) as f:
            base = json.load(f) or {}
    except Exception:
        base = {}
    base.update({"test_mode": True, "symbols": "", "sell_default_v2": True, "fast_exec_v1": True})
    with open(path, "w") as f:
        json.dump(base, f, indent=2)
    return True


class Companions:
    """Every platform symbol other than NIFTY runs as its own engine next to the NIFTY dashboard,
    as Crude Oil always has (AJ, 28 Dec: one platform for every symbol). The list is
    platform_symbols.json; a symbol added, switched off or removed on the dashboard starts or
    stops within 10 s. Each engine restarts after a crash and stops with this dashboard."""

    def __init__(self, main_port: int, every_s: float = 10.0, restart_s: float = 10.0):
        import platform_symbols as ps
        self.ps, self.main_port, self.every_s = ps, main_port, every_s
        self.restart_s = restart_s  # wait before an engine that stopped or failed to start is tried again
        self.procs = {}          # symbol -> {"proc", "stop", "port"}
        self.lock = threading.Lock()
        self.running = True
        os.environ["GLASS_PLATFORM"] = "1"
        os.environ["GLASS_MAIN_PORT"] = str(main_port)
        self.sync()
        threading.Thread(target=self._watch, name="companions", daemon=True).start()

    def _watch(self):
        while self.running:
            time.sleep(self.every_s)
            try:
                self.sync()
            except Exception as e:
                print(f"   \u26a0\ufe0f  Platform symbols: {e}")

    def sync(self):
        rows = self.ps.load()
        os.environ["GLASS_PEERS"] = json.dumps(self.ps.peers_for(rows, self.main_port))
        want = {r["symbol"]: r for r in rows if r["enabled"]}
        with self.lock:
            if not self.running:                    # stopped while this pass was waiting: start nothing
                return
            for sym in [s for s in self.procs if s not in want or self.procs[s]["port"] != want[s]["port"]]:
                self._stop(sym)
            for sym, r in want.items():
                if sym not in self.procs:
                    self._start(r, rows)

    def _start(self, row, rows):
        sym, port = row["symbol"], row["port"]
        env = dict(os.environ, **self.ps.engine_env(row))
        if sym not in self.ps.LEGACY and seed_test_mode(os.path.join(BASE_DIR, env["PIVOT_DATA_DIR"])):
            print(f"   \U0001f9ea {sym}: new on the platform, orders start in TEST")
        env.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8")   # its output is a pipe: cp1252 on Windows otherwise
        env.update({"GLASS_DASHBOARD_PORT": str(port), "GLASS_NO_BROWSER": "1", "GLASS_COMPANION": "1",
                    "GLASS_PARENT_PID": str(os.getpid()), "GLASS_WITH_CRUDE": "0",
                    "GLASS_PEERS": json.dumps(self.ps.peers_for(rows, self.main_port, me=sym))})
        env.pop("GLASS_RUN_SECONDS", None)
        st = {"proc": None, "stop": False, "port": port}
        self.procs[sym] = st
        tag = self.ps.label(sym)

        def pump(proc):
            for line in iter(proc.stdout.readline, ""):
                sys.stdout.write(f"[{tag}] " + line)
            proc.stdout.close()

        def run():
            while not st["stop"]:
                print(f"   \u25b6\ufe0f  Starting {tag} engine on port {port}...")
                try:
                    proc = subprocess.Popen([sys.executable or "python3", os.path.join(BASE_DIR, "glass_server.py")],
                                            cwd=BASE_DIR, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                            text=True, bufsize=1, encoding="utf-8", errors="replace")
                except Exception as e:                 # never leaves the symbol without an engine
                    print(f"   \u26a0\ufe0f  {tag} engine did not start: {e}; trying again in {self.restart_s} s")
                    time.sleep(self.restart_s)
                    continue
                st["proc"] = proc
                pump(proc)
                code = proc.wait()
                if st["stop"] or code in (0, 130):
                    return
                print(f"   \u26a0\ufe0f  {tag} engine exited with code {code}; restarting in {self.restart_s} s")
                time.sleep(self.restart_s)

        threading.Thread(target=run, name=f"engine-{sym}", daemon=True).start()

    def _stop(self, sym):
        st = self.procs.pop(sym, None)
        if not st:
            return
        st["stop"] = True
        p = st["proc"]
        if p and p.poll() is None:
            print(f"   \u23f9\ufe0f  Stopping {self.ps.label(sym)} engine")
            try:
                p.terminate()
                p.wait(timeout=10)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass

    def stop(self):
        self.running = False
        with self.lock:
            for sym in list(self.procs):
                self._stop(sym)


class FuturesProcess:
    """The futures watchlist's one light engine (futures_lab.py, TEST only): running while the
    watchlist has a future, stopped when it is empty; restarted after a crash; stops with NIFTY."""

    def __init__(self, every_s: float = 10.0, restart_s: float = 10.0):
        import futures_watch as fw
        self.fw, self.every_s, self.restart_s = fw, every_s, restart_s
        self.proc, self.want, self.running = None, False, True
        self.lock = threading.Lock()
        threading.Thread(target=self._watch, name="futures-process", daemon=True).start()

    def _watch(self):
        while self.running:
            try:
                want = bool(self.fw.enabled_symbols(self.fw.load()))
                with self.lock:
                    if want and not self.want:
                        self.want = True
                        threading.Thread(target=self._run, name="futures-engine", daemon=True).start()
                    elif not want and self.want:
                        self.want = False
                        self._kill()
            except Exception as e:
                print(f"   \u26a0\ufe0f  Futures watchlist: {e}")
            time.sleep(self.every_s)

    def _run(self):
        env = dict(os.environ, PIVOT_DATA_DIR="futures_lab", PIVOT_SHEET_SUFFIX="FUT", PIVOT_EXCHANGE="NFO",
                   GLASS_PARENT_PID=str(os.getpid()), GLASS_COMPANION="1", GLASS_NO_BROWSER="1",
                   PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
        for k in ("PIVOT_SYMBOL", "GLASS_RUN_SECONDS", "GLASS_DASHBOARD_PORT"):
            env.pop(k, None)
        while self.running and self.want:
            print("   \u25b6\ufe0f  Starting the futures watchlist engine (TEST only)...")
            try:
                p = subprocess.Popen([sys.executable or "python3", os.path.join(BASE_DIR, "futures_lab.py")], cwd=BASE_DIR,
                                     env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
                                     encoding="utf-8", errors="replace")
            except Exception as e:
                print(f"   \u26a0\ufe0f  Futures engine did not start: {e}; trying again in {self.restart_s} s")
                time.sleep(self.restart_s)
                continue
            self.proc = p
            for line in iter(p.stdout.readline, ""):
                sys.stdout.write("[FUTURES] " + line if not line.startswith("[FUTURES]") else line)
            code = p.wait()
            if not (self.running and self.want):
                return
            print(f"   \u26a0\ufe0f  Futures engine exited with code {code}; restarting in {self.restart_s} s")
            time.sleep(self.restart_s)

    def _kill(self):
        p = self.proc
        if p and p.poll() is None:
            print("   \u23f9\ufe0f  Stopping the futures watchlist engine (no future on the list)")
            try:
                p.terminate()
                p.wait(timeout=10)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass

    def stop(self):
        self.running = False
        with self.lock:
            self.want = False
            self._kill()


def start_futures():
    f = FuturesProcess()
    atexit.register(f.stop)
    return f.stop


def start_companions(main_port: int):
    c = Companions(main_port)
    atexit.register(c.stop)
    return c.stop


def start_crude_companion(main_port: int):
    """Kept for older scripts: Crude now starts as one of the platform symbols."""
    return start_companions(main_port)


def watch_parent():
    """The Crude Oil engine stops when the NIFTY dashboard that started it is gone."""
    ppid = os.getenv("GLASS_PARENT_PID")
    if not ppid:
        return

    def alive(pid):
        if os.name == "nt":      # os.kill(pid, 0) would end the process on Windows
            import ctypes
            k = ctypes.windll.kernel32
            h = k.OpenProcess(0x1000, False, pid)          # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return False
            code = ctypes.c_ulong()
            ok = k.GetExitCodeProcess(h, ctypes.byref(code))
            k.CloseHandle(h)
            return bool(ok) and code.value == 259          # STILL_ACTIVE
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return os.getppid() == pid

    def run():
        while True:
            time.sleep(5)
            try:
                ok = alive(int(ppid))
            except Exception:
                ok = True
            if not ok:
                print("NIFTY dashboard stopped: stopping the Crude Oil engine.")
                os._exit(0)
    threading.Thread(target=run, daemon=True).start()


def auto_trade_test(dash, symbol):
    """GLASS_AUTO_TRADE=1 (cloud server, Autopilot ON): after START, turn AUTO-TRADE on so the order
    engine takes each entry, in TEST only (simulated, nothing sent to Dhan). Never while orders are
    LIVE, never while Autopilot is OFF. Waits up to 10 minutes for the broker to connect."""
    if os.getenv("GLASS_AUTO_TRADE") != "1":
        return

    def run():
        base = os.path.dirname(os.path.abspath(__file__))
        for _ in range(40):
            try:
                eng = dash.m.live_order_manager.engine
                if os.path.exists(os.path.join(base, ".autopilot_off")):
                    print(f"[AUTO] {symbol}: Autopilot is OFF: AUTO-TRADE stays off")
                    return
                if not eng.test_mode:
                    print(f"[AUTO] {symbol}: orders are LIVE: AUTO-TRADE is not turned on by itself")
                    return
                if getattr(eng, "auto_trade", False):
                    return
                if eng.connected:
                    r = dash.auto_trade({"on": True, "confirmed": True})
                    print(f"[AUTO] {symbol}: AUTO-TRADE in TEST: {r.get('message') or r.get('error')}")
                    if r.get("ok"):
                        return
            except Exception as e:
                print(f"[AUTO] {symbol}: auto-trade note: {e}")
            time.sleep(15)
    threading.Thread(target=run, name="auto-trade", daemon=True).start()


def seed_closed_once(dash, symbol, wait=90):
    """Market closed: load the last prices once if the socket's own open did not (the index
    price at the top stays 0 otherwise). Waits for the strikes to be mapped first."""
    try:
        time.sleep(wait)
        feed = dash.m.feed
        if not feed.token_list or dash.m.is_live_market_open():
            return
        note = getattr(feed, "closed_note", "") or ""
        spot = float((getattr(feed, "spot_price", {}) or {}).get(symbol, 0) or 0)
        if not note or (spot <= 0 and not note.startswith("loading")):
            feed.seed_closed_prices()
    except Exception as e:
        print(f"[AUTO] {symbol}: last prices note: {e}")


def auto_start_feed(dash, symbol):
    """GLASS_AUTOSTART=1 (set by auto_runner.py): press START by itself on a trading day, at
    GLASS_AUTOSTART_AT (default 09:00 IST, for NIFTY and Crude alike), or GLASS_AUTOSTART_LEAD
    minutes before the market opens when no time is set, until the market closes. START connects
    the WebSocket and maps the strikes. Tries again every 15 s until the scanner runs; once a day."""
    if os.getenv("GLASS_AUTOSTART") != "1":
        return
    import trading_calendar as tc
    from datetime import datetime, timedelta
    lead = timedelta(minutes=int(os.getenv("GLASS_AUTOSTART_LEAD", "20") or 20))
    at = (os.getenv("GLASS_AUTOSTART_AT", "09:00") or "").strip()

    def run():
        done_day = None
        if os.getenv("GLASS_WAKE_START") == "1":
            # started from the web while the market is closed: START once, so the strikes are
            # mapped and the last prices show (no trades: entries need the market open)
            for _ in range(40):
                time.sleep(15)
                try:
                    with dash.snap_lock:
                        snap = dict(dash.snap)
                    running = bool(snap.get("stop_enabled"))
                    if not running and snap.get("ready") and (snap.get("controls") or {}).get("expiry") \
                            and dash.start({"only": True}).get("ok"):
                        print(f"[AUTO] ▶️  {symbol}: started from the web (market closed): mapping strikes, last prices")
                        running = True
                    if running:
                        # already running (resumed after a restart) or just started: make sure
                        # the last prices are loaded, also the index price at the top
                        seed_closed_once(dash, symbol)
                        break
                except Exception as e:
                    print(f"[AUTO] {symbol}: wake start note: {e}")
        while True:
            now = datetime.now()
            try:
                # an expiry that has passed while the app kept running: move to the next one by itself
                c_exp = ((dash.snap or {}).get("controls") or {}).get("expiry")
                if c_exp and dash.m.expiry_is_past(c_exp):
                    dash.roll_expiry()
            except Exception as e:
                print(f"[AUTO] {symbol}: expiry roll note: {e}")
            try:
                if done_day != now.date() and tc.is_trading_day(now.date(), symbol):
                    o, c = tc.session_times(symbol, now.date())
                    if at:
                        hh, mm = (int(x) for x in at.split(":"))
                        opens = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
                    else:
                        opens = datetime.combine(now.date(), o) - lead
                    closes = datetime.combine(now.date(), c)
                    if opens <= now < closes:
                        with dash.snap_lock:
                            snap = dict(dash.snap)
                        if snap.get("stop_enabled"):
                            done_day = now.date()          # already running
                            auto_trade_test(dash, symbol)
                        elif snap.get("ready") and (snap.get("controls") or {}).get("expiry"):
                            r = dash.start({"only": True})
                            if r.get("ok"):
                                print(f"[AUTO] ▶️  {symbol}: scanner started by itself at {now:%H:%M}")
                                done_day = now.date()
                                auto_trade_test(dash, symbol)
                            elif time.time() % 300 < 15:
                                print(f"[AUTO] {symbol}: not started yet: {r.get('error')}")
            except Exception as e:
                print(f"[AUTO] {symbol}: auto start note: {e}")
            time.sleep(15)
    threading.Thread(target=run, name="auto-start", daemon=True).start()


def main():
    watch_parent()
    print("Loading the strategy engine...")
    m = load_engine()
    print("Logging in to Angel One...")
    angel_login(m)
    print("Loading instrument list (cached once per day)...")
    scrip_ok = load_scrip(m)

    import glass_dashboard
    root = tk.Tk()
    app = m.ControlPanel(root)        # the launcher's controls and logic, no window
    if not scrip_ok:
        def retry_scrip():
            while not load_scrip(m):
                time.sleep(30)
            app.root.after(0, app._on_exchange_change)     # fill symbols and expiries once it is in
        threading.Thread(target=retry_scrip, daemon=True).start()
    srv = glass_dashboard.start(app, m)
    if srv is None:
        print("Glass dashboard could not start (see above).")
        sys.exit(1)
    headless_tk.SINK.append(lambda kind, title, msg: srv.dash.note(f"{title}: {msg}" if title else msg,
                                                                   "error" if kind in ("error", "warning") else "info"))
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    symbol = (os.getenv("PIVOT_SYMBOL") or "NIFTY").strip().upper()
    if os.getenv("PIVOT_FORCE_TEST") == "1":       # auto mode: orders stay simulated until LIVE is allowed
        try:
            eng = m.live_order_manager.engine
            if not eng.test_mode:
                ok, msg = eng.set_test_mode(True)
                print(f"[AUTO] Orders set to TEST (no real orders): {msg}")
        except Exception as e:
            print(f"[AUTO] ⚠️ Could not set TEST mode: {e}")
    hub = None
    if not os.getenv("PIVOT_SYMBOL") and os.getenv("GLASS_SHARED_FEED", "1") != "0":
        # one Dhan live-price socket for NIFTY and Crude (AJ, 28 Dec): both engines connect to
        # this hub; the Crude engine gets its address through the environment
        try:
            import feed_hub

            def make_feed():
                ad = m._dhan_data_login()
                return m.DhanFeed(ad.creds.get("DHAN_CLIENT_ID", ""), ad._headers().get("access-token", ""))
            hub = feed_hub.start_hub(make_feed)
        except Exception as e:
            print(f"   ⚠️  Shared Dhan socket not started ({e}): each engine opens its own")
        if m.angel_backup_allowed():
            # and one Angel One socket, the backup when Dhan fails (AJ, 29 Dec): Angel refuses more
            # than a few sockets per account ("429 Connection Limit Exceeded" with 6 scanners)
            try:
                def make_angel_feed():
                    if m.Session.obj is None or not m.Session.feed_token:
                        m.Session.login()
                    return m.SmartWebSocketV2(m.Session.auth_token, m.API_KEY, m.CLIENT_ID,
                                              m.Session.feed_token, max_retry_attempt=0)
                feed_hub.start_hub(make_angel_feed, kind="ANGEL", refresh=m.Session.login)
            except Exception as e:
                print(f"   ⚠️  Shared Angel One socket not started ({e}): each engine opens its own")
    auto_start_feed(srv.dash, symbol)
    stop_crude = None
    if not os.getenv("PIVOT_SYMBOL") and os.getenv("GLASS_PLATFORM_SYMBOLS", "1") != "0":
        # every platform symbol (Crude, SENSEX, BANKNIFTY ...) as its own engine (platform_symbols.json)
        stop_crude = start_companions(srv.server_address[1])
        import glass_dashboard as _gd
        _gd.keep_peers_running(srv.dash)     # the other symbols run whenever NIFTY's scanner runs
    stop_futures = None
    if not os.getenv("PIVOT_SYMBOL") and os.getenv("GLASS_FUTURES", "1") != "0":
        stop_futures = start_futures()       # the futures watchlist (TEST), one light process for every future
    if os.getenv("GLASS_NO_BROWSER") != "1":
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    print(f"\n✨ Glass dashboard ready: {url}   (Ctrl+C to stop)\n")
    seconds = os.getenv("GLASS_RUN_SECONDS")       # used by the demo/test only
    if seconds:
        root.after(int(seconds) * 1000, root.quit)
    try:
        root.mainloop()
    except KeyboardInterrupt:
        print("\nStopping...")
    finally:
        try:
            m.feed.running = False
            m.feed.stop_ws()
        except Exception:
            pass
        if stop_crude:
            stop_crude()
        if stop_futures:
            stop_futures()
        if hub:
            hub.stop()
        srv.shutdown()


if __name__ == "__main__":
    if sys.platform == "win32" and not sys.flags.utf8_mode and os.getenv("PIVOT_NO_UTF8_RELAUNCH") != "1":
        # Started as plain "python glass_server.py" on Windows: files and pipes would be cp1252, and
        # the ₹ / arrows / emoji the app writes break saving and printing. Run again in UTF-8 mode.
        env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8", PIVOT_NO_UTF8_RELAUNCH="1")
        sys.exit(subprocess.call([sys.executable, "-X", "utf8", os.path.abspath(__file__)] + sys.argv[1:], env=env))
    main()
