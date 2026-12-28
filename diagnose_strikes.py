"""Why are strikes not mapping on this computer? Read-only check: places no orders, prints no keys.

Checks, in the order the app needs them:
  1. the PC clock and time zone (a clock off by ~30 s gives "Invalid TOTP" at Dhan and Angel)
  2. the keys in .env (names only)
  3. Angel One login (strike levels cannot be mapped without it)
  4. Dhan login
  5. the Angel ScripMaster (instrument list) and the NIFTY option expiries in it
  6. yesterday's daily candle of one NIFTY ATM strike from Dhan and from Angel
  7. the saved strike levels (strike_pivot_cache.json)
Writes everything to diagnose_report.txt as well.
Run: double-click "Diagnose Strikes.bat" (Windows) or  python3 diagnose_strikes.py
"""
if __name__ == "__main__":     # python3 in Terminal may lack the app's packages: use the app's Python
    import app_python; app_python.use_app_python()
import os
import sys
import time
import json
import platform
import traceback
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.chdir(HERE)
REPORT = os.path.join(HERE, "diagnose_report.txt")
_lines = []


def out(msg=""):
    _lines.append(msg)
    try:
        print(msg, flush=True)
    except Exception:
        print(msg.encode("ascii", "replace").decode(), flush=True)


def ok(flag, msg):
    out(f"  [{'OK ' if flag else 'BAD'}] {msg}")
    return flag


def env(*keys):
    for k in keys:
        v = (os.getenv(k) or "").strip()
        if v:
            return v
    return ""


def step(title):
    out("")
    out(title)


def main():
    out(f"Strike mapping check  {datetime.now():%d %b %Y %H:%M:%S} (PC time)")
    out(f"  {platform.platform()} | Python {platform.python_version()} | folder {HERE}")
    out(f"  UTF-8 mode: {bool(sys.flags.utf8_mode)}, console encoding: {getattr(sys.stdout, 'encoding', '?')}")

    # 1. Clock and time zone
    step("1. PC clock and time zone")
    try:
        import requests
        r = requests.head("https://apiconnect.angelone.in", timeout=10)
        server = parsedate_to_datetime(r.headers["Date"])
        skew = (datetime.now(timezone.utc) - server).total_seconds()
        ok(abs(skew) <= 15, f"clock is {skew:+.0f} s from internet time"
           + ("" if abs(skew) <= 15 else "  <-- TOTP logins fail. Settings > Time & language > Date & time: "
              "'Set time automatically' ON, then 'Sync now'"))
    except Exception as e:
        ok(False, f"could not read internet time ({e}); check the internet connection")
    off = datetime.now().astimezone().utcoffset()
    ok(off == timedelta(hours=5, minutes=30),
       f"time zone offset {off} ({time.tzname[0]})"
       + ("" if off == timedelta(hours=5, minutes=30) else
          "  <-- set the time zone to (UTC+05:30) Chennai, Kolkata, Mumbai, New Delhi: the app uses PC time for market hours"))

    # 2. .env
    step("2. Keys in .env")
    envf = os.path.join(HERE, ".env")
    if not ok(os.path.exists(envf), f".env {'found' if os.path.exists(envf) else 'MISSING in ' + HERE}"):
        return
    from dotenv import load_dotenv
    load_dotenv(envf)
    for group, keys in (("Angel", ("ANGEL_API_KEY", "ANGEL_CLIENT_ID", "ANGEL_MPIN", "ANGEL_TOTP_SECRET")),
                        ("Dhan", ("DHAN_CLIENT_ID", "DHAN_PIN", "DHAN_TOTP_SECRET"))):
        missing = [k for k in keys if not env(k) or env(k).startswith("your_")]
        ok(not missing, f"{group}: " + ("all keys filled" if not missing else "missing/placeholder: " + ", ".join(missing)))

    # 3. Angel login
    step("3. Angel One login (needed for the instrument list and strike tokens)")
    angel = None
    try:
        import pyotp
        from SmartApi import SmartConnect
        a = SmartConnect(api_key=env("ANGEL_API_KEY", "API_KEY"))
        s = a.generateSession(env("ANGEL_CLIENT_ID", "CLIENT_ID"), env("ANGEL_MPIN", "MPIN", "PASSWORD"),
                              pyotp.TOTP(env("ANGEL_TOTP_SECRET", "TOTP_SECRET").replace(" ", "")).now())
        if s and s.get("status"):
            angel = a
            ok(True, "login OK")
        else:
            ok(False, f"login refused: {(s or {}).get('message', 'no response')} {(s or {}).get('errorcode', '')}")
    except Exception as e:
        ok(False, f"login error: {e}")

    # 4. Dhan login
    step("4. Dhan login (first source of candles and live prices)")
    dh = None
    try:
        from brokers.dhan import DhanAdapter
        creds = {k: env(k) for k in DhanAdapter.env_keys}
        dh = DhanAdapter(creds, log=lambda *a: None, cache_dir=HERE)
        ok(True, f"login OK ({dh.login()})")
    except Exception as e:
        dh = None
        ok(False, f"login failed: {e}")

    # 5. ScripMaster
    step("5. Angel instrument list (ScripMaster)")
    tok = strike = exp = None
    try:
        import pandas as pd
        import requests
        t0 = time.time()
        r = requests.get("https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json", timeout=90)
        r.raise_for_status()
        df = pd.DataFrame(r.json())
        ok(True, f"downloaded {len(df)} instruments in {time.time() - t0:.0f} s")
        o = df[(df["name"] == "NIFTY") & (df["exch_seg"] == "NFO") & (df["instrumenttype"] == "OPTIDX")].copy()
        o["exp_dt"] = pd.to_datetime(o["expiry"], format="%d%b%Y", errors="coerce")
        o = o[o["exp_dt"] >= pd.Timestamp(datetime.now().date())]
        if ok(not o.empty, f"NIFTY options in the list: {len(o)}"):
            exp = o.sort_values("exp_dt").iloc[0]["expiry"]
            sub = o[o["expiry"] == exp].copy()
            sub["k"] = (sub["strike"].astype(float) / 100).astype(int)
            ks = sorted(sub["k"].unique())
            strike = ks[len(ks) // 2]
            spot = None
            if angel:
                try:
                    q = angel.ltpData("NSE", "Nifty 50", "99926000")
                    spot = float(q["data"]["ltp"])
                    strike = int(round(spot / 50) * 50)
                except Exception:
                    pass
            row = sub[(sub["k"] == strike) & sub["symbol"].str.endswith("CE")]
            tok = str(row.iloc[0]["token"]) if not row.empty else None
            out(f"  nearest expiry {exp}, NIFTY spot {spot or '?'}, test strike {strike} CE token {tok}")
    except Exception as e:
        ok(False, f"could not load the list: {e}")

    # 6. Previous-day candle
    step("6. Previous trading day's candle for the test strike (the levels come from it)")
    if tok:
        if dh:
            try:
                c = dh.daily_candles(tok, "NSE_FNO", "OPTIDX")
                c = [x for x in (c or []) if str(x[0]) < datetime.now().strftime("%Y-%m-%d")]
                ok(bool(c), f"Dhan daily candle: {c[-1] if c else 'none returned'}")
            except Exception as e:
                ok(False, f"Dhan daily candle failed: {e}")
        if angel:
            try:
                d0 = datetime.now() - timedelta(days=7)
                g = angel.getCandleData({"exchange": "NFO", "symboltoken": tok, "interval": "ONE_DAY",
                                         "fromdate": f"{d0:%Y-%m-%d} 09:00", "todate": f"{datetime.now():%Y-%m-%d %H:%M}"})
                d = [x for x in (g.get("data") or []) if str(x[0])[:10] < datetime.now().strftime("%Y-%m-%d")]
                ok(bool(d), f"Angel daily candle: {d[-1] if d else (g.get('message') or 'none returned')}")
            except Exception as e:
                ok(False, f"Angel daily candle failed: {e}")
    else:
        out("  skipped (no strike token)")

    # 7. Saved levels
    step("7. Saved strike levels")
    p = os.path.join(HERE, "strike_pivot_cache.json")
    if os.path.exists(p):
        try:
            d = json.load(open(p, encoding="utf-8"))
            st = d.get("strikes") or {}
            out(f"  strike_pivot_cache.json: {d.get('symbol')} {d.get('basis_key')}, {len(st)} strikes, "
                f"saved {datetime.fromtimestamp(os.path.getmtime(p)):%d %b %H:%M}")
        except Exception as e:
            ok(False, f"strike_pivot_cache.json unreadable: {e}")
    else:
        out("  strike_pivot_cache.json not created yet (no strike has been mapped on this PC)")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        out(traceback.format_exc())
    out("")
    out(f"Report saved: {REPORT}  (copy its text into the chat)")
    with open(REPORT, "w", encoding="utf-8") as f:
        f.write("\n".join(_lines) + "\n")
