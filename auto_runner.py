#!/usr/bin/env python3
"""
Auto mode: keeps the app running every trading day with no clicks, for NIFTY and Crude Oil.

    python3 auto_runner.py

Each trading day (NSE or MCX) it starts the glass dashboard at 08:45 IST (both engines: NIFTY and
CRUDE OIL, each on its own Dhan WebSocket of the same login; Dhan allows 5), which press START by
themselves at 09:00: WebSocket on, strikes mapped. Open trades are squared off by the app itself
(NIFTY 15:00, Crude 30 minutes before MCX closes: 23:00 in the US summer, 23:25 in winter). It
stops the app at 23:30 and starts it fresh the next trading day (fresh login, fresh levels).
Expiry rolls by itself: each fresh start picks the nearest expiry that has not passed (NIFTY
weekly, Crude monthly) and maps its strikes. If the app crashes or freezes it is started again in 30 s.
Starting the app by hand while auto mode runs opens the running dashboard instead of a second copy.

Cloud server + Mac: on the cloud server (PIVOT_SERVER=1) it sends a heartbeat every 2 minutes. While
that heartbeat is fresh, the Mac's auto mode waits and only takes over when the cloud copy stops, and
hands back when it returns, so only one copy is ever logged in to Dhan. Weekends and holidays it just waits.

It works the same on a Mac, a Windows PC or a Linux server (for example Oracle Cloud's Always Free
server); times are always India time (Asia/Kolkata), whatever the computer's clock zone.
Start it at login with cloud/install_autostart (Mac / Windows / Linux), or run it by hand.

Autopilot (cloud server): the owner's ON/OFF switch on the web dashboard. OFF: no new trades,
open ones run to their exit, then the app stops and does not start again until it is ON.

Orders stay in TEST (simulated, nothing sent to Dhan) in auto mode. Put PIVOT_FORCE_TEST=0 in .env
only once Dhan has your fixed IP and you want LIVE orders.

Settings (.env or environment): PIVOT_RUN_FROM=08:45, PIVOT_RUN_UNTIL=23:30, GLASS_AUTOSTART_AT=09:00,
PIVOT_FORCE_TEST=1.
Output goes to logs/<date>/engine.log.
"""

import os
import signal
import subprocess
import sys
import time
from datetime import datetime, time as dt_time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
os.chdir(BASE_DIR)
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

os.environ["TZ"] = "Asia/Kolkata"
if hasattr(time, "tzset"):
    time.tzset()

try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(BASE_DIR, ".env"))
except Exception:
    pass

if os.getenv("PIVOT_SERVER") == "1":
    # small cloud server (Railway, 0.5 GB): only NIFTY and Crude contracts in memory, no browser
    os.environ.setdefault("PIVOT_KEEP_SYMBOLS", "NIFTY,CRUDEOIL")
    os.environ.setdefault("PIVOT_CLOUD", "1")
    os.environ["PIVOT_FORCE_TEST"] = "1"      # no fixed IP on the free server: orders always TEST

import trading_calendar as tc  # noqa: E402


def _hm(v, default):
    try:
        h, m = str(v or default).split(":")
        return dt_time(int(h), int(m))
    except Exception:
        h, m = default.split(":")
        return dt_time(int(h), int(m))


RUN_FROM = _hm(os.getenv("PIVOT_RUN_FROM"), "08:45")
RUN_UNTIL = _hm(os.getenv("PIVOT_RUN_UNTIL"), "23:30")


def should_run(now: datetime) -> bool:
    d = now.date()
    trading = tc.is_trading_day(d, "NIFTY") or tc.is_trading_day(d, "CRUDEOIL")
    return trading and RUN_FROM <= now.time() < RUN_UNTIL


def log(msg):
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} [RUNNER] {msg}"
    print(line, flush=True)
    try:
        d = os.path.join(BASE_DIR, "logs", f"{datetime.now():%Y-%m-%d}")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "engine.log"), "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def start_app(wake=False):
    d = os.path.join(BASE_DIR, "logs", f"{datetime.now():%Y-%m-%d}")
    os.makedirs(d, exist_ok=True)
    out = open(os.path.join(d, "engine.log"), "a", encoding="utf-8")
    env = dict(os.environ, PIVOT_FORCE_TEST=os.getenv("PIVOT_FORCE_TEST", "1"), GLASS_NO_BROWSER="1", GLASS_AUTOSTART="1", GLASS_AUTO_TRADE="1" if SERVER else os.getenv("GLASS_AUTO_TRADE", "0"), PYTHONUTF8="1",
               PYTHONIOENCODING="utf-8", PIVOT_NO_UTF8_RELAUNCH="1", PYTHONUNBUFFERED="1",
               GLASS_WAKE_START="1" if wake else "0")
    kw = {}
    if os.name == "nt":
        kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    proc = subprocess.Popen([sys.executable, "-X", "utf8", os.path.join(BASE_DIR, "glass_server.py")],
                            cwd=BASE_DIR, env=env, stdout=out, stderr=subprocess.STDOUT, **kw)
    proc._log = out
    log(f"App started (pid {proc.pid}): NIFTY + CRUDE OIL, web dashboard sync on")
    return proc


def stop_app(proc, why):
    if proc is None or proc.poll() is not None:
        return
    log(f"Stopping the app: {why}")
    try:
        if os.name == "nt":
            proc.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            proc.send_signal(signal.SIGINT)        # glass_server stops the feed and Crude engine cleanly
        proc.wait(timeout=60)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    try:
        proc._log.close()
    except Exception:
        pass


def healthy(port=None) -> bool:
    """The dashboard answers on its port (a frozen app does not)."""
    import urllib.request
    port = port or int(os.getenv("GLASS_DASHBOARD_PORT", "8780") or 8780)
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=15) as r:
            return r.status == 200
    except Exception:
        return False


SERVER = os.getenv("PIVOT_SERVER") == "1"     # the cloud server (Railway); unset on the Mac


def cloud_alive() -> bool:
    if SERVER or os.getenv("PIVOT_FORCE_LOCAL") == "1":
        return False
    try:
        import cloud_sync
        return cloud_sync.cloud_engine_running()
    except Exception:
        return False


PAUSE_FILE = os.path.join(BASE_DIR, ".autopilot_off")   # the engine opens no new trades while it exists
_autopilot = {"on": True, "at": 0.0}


def autopilot_on() -> bool:
    """Autopilot switch on the web dashboard (owner only), read every minute. ON: the daily run as
    usual. OFF: no new trades (open ones still run to their exit), and no start the next day.
    If the switch can't be read, the last value stays (ON at first). Orders are TEST either way."""
    if time.time() - _autopilot["at"] > 60:
        _autopilot["at"] = time.time()
        try:
            import cloud_sync
            v = cloud_sync.engine_setting("autopilot")
            if isinstance(v, dict) and "on" in v:
                if bool(v["on"]) != _autopilot["on"]:
                    log(f"Autopilot turned {'ON' if v['on'] else 'OFF'} on the web dashboard")
                _autopilot["on"] = bool(v["on"])
        except Exception as e:
            log(f"Autopilot switch not read ({str(e)[:80]}); keeping it {'ON' if _autopilot['on'] else 'OFF'}")
    try:
        if _autopilot["on"]:
            if os.path.exists(PAUSE_FILE):
                os.remove(PAUSE_FILE)
        elif not os.path.exists(PAUSE_FILE):
            open(PAUSE_FILE, "w").write("Autopilot OFF on the web dashboard\n")
    except OSError:
        pass
    return _autopilot["on"]


WAKE_KEEP_S = 30 * 60
_wake = {"at": 0.0, "checked": 0.0}


def woken() -> bool:
    """Owner pressed "start now" on the web dashboard (market closed, e.g. to map strikes and see the
    next day's plan): the app runs for 30 minutes after the last press, also on holidays. It does not
    press START outside market hours, so no trades are taken."""
    if time.time() - _wake["checked"] > 20:
        _wake["checked"] = time.time()
        try:
            import cloud_sync
            v = cloud_sync.engine_setting("wake")
            if isinstance(v, dict) and v.get("at"):
                _wake["at"] = float(v["at"])
        except Exception:
            pass
    return time.time() - _wake["at"] < WAKE_KEEP_S


def open_forward_trades() -> int:
    """Forward-test trades still open, NIFTY and Crude (their CSV rows say ACTIVE)."""
    import csv
    n = 0
    for f in (os.path.join(BASE_DIR, "forward_test_trades.csv"),
              os.path.join(BASE_DIR, "instances", "CRUDEOIL", "forward_test_trades.csv")):
        try:
            with open(f, newline="") as fh:
                n += sum(1 for r in csv.DictReader(fh) if str(r.get("Status", "")).strip() == "ACTIVE")
        except OSError:
            pass
    return n


def main():
    log(f"Auto mode on: runs each trading day {RUN_FROM:%H:%M}-{RUN_UNTIL:%H:%M} IST")
    proc, waited_note, started_at, misses = None, 0.0, 0.0, 0
    beat_at, cloud_note, cloud_check = 0.0, 0.0, 0.0
    try:
        while True:
            now = datetime.now()
            if SERVER and time.time() - beat_at > 120:
                beat_at = time.time()
                try:
                    import cloud_sync
                    cloud_sync.heartbeat("running" if proc is not None and proc.poll() is None else "waiting")
                except Exception as e:
                    log(f"Heartbeat not sent: {e}")
            idle = proc is None or proc.poll() is not None
            if should_run(now) and not SERVER and not idle and time.time() - cloud_check > 120:
                cloud_check = time.time()
                if cloud_alive():
                    stop_app(proc, "the cloud server is running the app again")
                    proc, idle = None, True
            if should_run(now) and idle and cloud_alive():
                # The cloud server runs the app: this computer is only the fallback (one Dhan login)
                proc = None
                if time.time() - cloud_note > 1800:
                    cloud_note = time.time()
                    log("The cloud server is running the app; this computer waits (it takes over if the cloud stops)")
            elif should_run(now) and SERVER and not autopilot_on():
                # Autopilot OFF: no new trades; a running app keeps managing open trades, then stops
                if proc is not None and proc.poll() is None:
                    if time.time() - started_at > 240 and open_forward_trades() == 0:
                        stop_app(proc, "Autopilot is OFF and no trade is open")
                        proc = None
                elif time.time() - waited_note > 3 * 3600:
                    waited_note = time.time()
                    log("Autopilot is OFF on the web dashboard: not starting today")
            elif should_run(now):
                if proc is None or proc.poll() is not None:
                    if proc is not None:
                        log(f"App exited with code {proc.returncode}; starting it again in 30 s")
                        time.sleep(30)
                    proc = start_app()
                    started_at, misses = time.time(), 0
                elif time.time() - started_at > 240:          # give it 4 minutes to log in and load
                    misses = 0 if healthy() else misses + 1
                    if misses >= 6:                            # about 2 minutes without an answer
                        stop_app(proc, "it stopped answering (frozen)")
                        proc = start_app()
                        started_at, misses = time.time(), 0
            elif SERVER and woken():
                if proc is None or proc.poll() is not None:
                    log("Started from the web dashboard (market closed): mapping strikes and the next-day plan")
                    proc = start_app(wake=True)
                    started_at, misses = time.time(), 0
            else:
                if proc is not None:
                    stop_app(proc, "outside trading hours")
                    proc = None
                if time.time() - waited_note > 3 * 3600:
                    waited_note = time.time()
                    log("Waiting for the next trading day")
            time.sleep(20)
    except KeyboardInterrupt:
        pass
    finally:
        stop_app(proc, "auto mode stopped")


if __name__ == "__main__":
    main()
