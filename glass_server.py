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
Crude Oil (MCX) options start with it as a second engine on GLASS_CRUDE_PORT (8781); the page
switches between NIFTY and CRUDE OIL. GLASS_WITH_CRUDE=0 starts NIFTY only.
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
    try:                            # cloud server: the Dhan session survives restarts and deploys
        import cloud_sync
        if cloud_sync.install_token_store():
            print("[GLASS] Dhan session kept in the cloud database (no new login after a restart)")
    except Exception as e:
        print(f"[GLASS] Dhan token store note: {e}")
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


def start_crude_companion(main_port: int):
    """Crude Oil (MCX) options in the same dashboard: a second engine for CRUDEOIL runs next to
    NIFTY's (the engine trades one symbol per process) on GLASS_CRUDE_PORT (8781), with its own
    trades, orders, levels and sheet tabs. The page switches between them with the NIFTY /
    CRUDE OIL buttons. It restarts after a crash and stops with this dashboard.
    GLASS_WITH_CRUDE=0 turns it off."""
    crude_port = int(os.getenv("GLASS_CRUDE_PORT", "8781") or 8781)
    os.environ["GLASS_PEERS"] = json.dumps([{"label": "CRUDE OIL", "url": f"http://127.0.0.1:{crude_port}/", "order": 1}])
    env = dict(os.environ, **CRUDE_ENV)
    env.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8")   # its output is a pipe: cp1252 on Windows otherwise
    env.update({"GLASS_DASHBOARD_PORT": str(crude_port), "GLASS_NO_BROWSER": "1",
                "GLASS_PARENT_PID": str(os.getpid()), "GLASS_WITH_CRUDE": "0",
                "GLASS_PEERS": json.dumps([{"label": "NIFTY", "url": f"http://127.0.0.1:{main_port}/", "order": 0}])})
    env.pop("GLASS_RUN_SECONDS", None)
    state = {"proc": None, "stop": False}

    def pump(proc):
        for line in iter(proc.stdout.readline, ""):
            sys.stdout.write("[CRUDE] " + line)
        proc.stdout.close()

    def run():
        while not state["stop"]:
            print(f"   🛢️  Starting Crude Oil (MCX) engine on port {crude_port}...")
            try:
                proc = subprocess.Popen([sys.executable or "python3", os.path.join(BASE_DIR, "glass_server.py")],
                                        cwd=BASE_DIR, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        text=True, bufsize=1, encoding="utf-8", errors="replace")
            except Exception as e:
                print(f"   ⚠️  Crude Oil engine did not start: {e}")
                return
            state["proc"] = proc
            pump(proc)
            code = proc.wait()
            if state["stop"] or code in (0, 130):
                return
            print(f"   ⚠️  Crude Oil engine exited with code {code}; restarting in 10 s")
            time.sleep(10)

    def stop():
        state["stop"] = True
        p = state["proc"]
        if p and p.poll() is None:
            try:
                p.terminate()
                p.wait(timeout=10)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass

    threading.Thread(target=run, daemon=True).start()
    atexit.register(stop)
    return stop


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
                            and dash.start().get("ok"):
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
                            r = dash.start()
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
    auto_start_feed(srv.dash, symbol)
    import cloud_sync
    cloud_sync.start(srv.dash, srv.server_address[1])
    stop_crude = None
    if not os.getenv("PIVOT_SYMBOL") and os.getenv("GLASS_WITH_CRUDE", "1") != "0":
        stop_crude = start_crude_companion(srv.server_address[1])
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
