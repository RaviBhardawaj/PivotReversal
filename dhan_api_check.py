"""Dhan API check: proves every Dhan call the app needs works with your keys.

Run it from the app folder (where .env is):   python3 dhan_api_check.py
or double-click dhan_api_check.command.

It only READS data: no order is placed. Your keys and token are never printed.
Checks: login, instrument list, index and option daily candles, 1-minute / 15-minute /
60-minute candles, LTP + quote REST, option chain, and the live WebSocket feed.
"""
if __name__ == "__main__":     # python3 in Terminal may lack the app's packages: use the app's Python
    import app_python; app_python.use_app_python()

import json
import os
import struct
import sys
import threading
import time
from datetime import datetime, timedelta

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(BASE_DIR, ".env"))
except Exception:
    # no python-dotenv: read KEY=VALUE lines ourselves
    p = os.path.join(BASE_DIR, ".env")
    if os.path.exists(p):
        for line in open(p, encoding="utf-8", errors="ignore"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

from brokers.dhan import DhanAdapter, API  # noqa: E402

RESULTS = []


def check(name, fn):
    t0 = time.time()
    try:
        detail = fn()
        RESULTS.append((name, True, detail))
        print(f"  PASS  {name}: {detail}  ({time.time() - t0:.1f}s)")
    except Exception as e:
        msg = str(e)
        tok = os.getenv("DHAN_ACCESS_TOKEN") or ""
        if tok:
            msg = msg.replace(tok, "***")
        RESULTS.append((name, False, msg[:300]))
        print(f"  FAIL  {name}: {msg[:300]}  ({time.time() - t0:.1f}s)")


def last_weekday(d):
    d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def main():
    print("Dhan API check  " + datetime.now().strftime("%Y-%m-%d %H:%M"))
    creds = {k: (os.getenv(k, "") or "").strip() for k in DhanAdapter.env_keys}
    print("  keys in .env: " + ", ".join(f"{k}={'set' if creds.get(k) else 'missing'}" for k in DhanAdapter.env_keys))
    ad = DhanAdapter(creds, log=lambda *a: None, cache_dir=BASE_DIR)

    check("Login (fund limit)", lambda: f"account {ad.login()[:2]}***, funds {ad.funds()}")
    if not ad.connected:
        print("\nLogin failed, so the other checks were skipped.")
        return summary()

    def post(path, body):
        r = ad._http.post(API + path, json=body, headers=dict(ad._headers(), **{"client-id": ad.creds["DHAN_CLIENT_ID"]}), timeout=15)
        try:
            d = r.json()
        except Exception:
            d = {"raw": r.text[:200]}
        if not (200 <= r.status_code < 300) or (isinstance(d, dict) and d.get("status") == "failure"):
            raise RuntimeError(f"HTTP {r.status_code}: {json.dumps(d)[:250]}")
        return d

    # Instrument list (Dhan scrip master)
    opt = {}

    def scrip():
        ad._load_index()
        n = len(ad._index or {})
        if not n:
            raise RuntimeError("instrument list empty / not downloaded")
        today = datetime.now().strftime("%Y-%m-%d")
        nifty = sorted(k for k in ad._index if k[0] == "NIFTY" and k[1] >= today)
        if nifty:
            exp = nifty[0][1]
            strikes = sorted({k[2] for k in nifty if k[1] == exp})
            mid = strikes[len(strikes) // 2]
            sid, lot = ad._index[("NIFTY", exp, mid, "CE")]
            opt.update(sid=sid, exp=exp, strike=mid, lot=lot)
        return f"{n} index options; NIFTY next expiry {opt.get('exp')} (sample CE {opt.get('strike')} id {opt.get('sid')}, lot {opt.get('lot')})"
    check("Instrument list (scrip master)", scrip)

    day = last_weekday(datetime.now().date() + timedelta(days=1))
    if datetime.now().weekday() < 5 and datetime.now().hour < 16:
        day = last_weekday(datetime.now().date())

    for nm, sid in (("NIFTY", "13"), ("BANKNIFTY", "25"), ("SENSEX", "51")):
        def idx_daily(sid=sid):
            rows = ad.daily_candles(sid, "IDX_I", "INDEX", days=40)
            if not rows:
                raise RuntimeError("no candles")
            r = rows[-1]
            return f"{len(rows)} daily candles, last {r[0]} H {r[2]} L {r[3]} C {r[4]}"
        check(f"{nm} index daily candles", idx_daily)

    def idx_intraday(interval):
        def f():
            body = {"securityId": "13", "exchangeSegment": "IDX_I", "instrument": "INDEX", "interval": interval,
                    "oi": False, "fromDate": f"{(day - timedelta(days=6)).isoformat()} 09:00:00",
                    "toDate": f"{day.isoformat()} 15:35:00"}
            d = post("/charts/intraday", body)
            n = len(d.get("timestamp") or [])
            if not n:
                raise RuntimeError("no bars")
            return f"{n} bars up to {datetime.fromtimestamp(d['timestamp'][-1]).strftime('%Y-%m-%d %H:%M')}"
        return f
    for iv in ("1", "15", "60"):
        check(f"NIFTY index {iv}-minute candles", idx_intraday(iv))

    if opt.get("sid"):
        def opt_daily():
            rows = ad.daily_candles(opt["sid"], "NSE_FNO", "OPTIDX", days=20)
            if not rows:
                raise RuntimeError("no candles (contract may be new)")
            r = rows[-1]
            return f"{len(rows)} candles, last {r[0]} H {r[2]} L {r[3]} C {r[4]}"
        check(f"Option daily candles (NIFTY {opt['exp']} {opt['strike']:g} CE)", opt_daily)

        def opt_1m():
            bars = ad.intraday_bars(opt["sid"], day.isoformat(), "NSE_FNO", "OPTIDX")
            if not bars:
                raise RuntimeError(f"no 1-minute bars for {day}")
            return f"{len(bars)} bars on {day}"
        check("Option 1-minute candles", opt_1m)

    segs = {"IDX_I": [13, 25, 51]}
    if opt.get("sid"):
        segs["NSE_FNO"] = [int(opt["sid"])]

    def ltp():
        d = post("/marketfeed/ltp", segs)
        data = d.get("data") or {}
        n = sum(len(v) for v in data.values() if isinstance(v, dict))
        if not n:
            raise RuntimeError(f"no prices: {json.dumps(d)[:200]}")
        nifty = (data.get("IDX_I") or {}).get("13", {}).get("last_price")
        return f"{n} prices, NIFTY {nifty}"
    check("LTP (REST)", ltp)
    time.sleep(1.1)

    def quote():
        d = post("/marketfeed/ohlc", segs)
        q = ((d.get("data") or {}).get("IDX_I") or {}).get("13") or {}
        if not q:
            raise RuntimeError(f"no OHLC: {json.dumps(d)[:200]}")
        return f"NIFTY ohlc {q.get('ohlc')}"
    check("OHLC quote (REST)", quote)
    time.sleep(1.1)

    def chain():
        ex = post("/optionchain/expirylist", {"UnderlyingScrip": 13, "UnderlyingSeg": "IDX_I"})
        exps = ex.get("data") or []
        if not exps:
            raise RuntimeError("no expiries")
        time.sleep(3.1)          # option chain: 1 request every 3 seconds
        oc = post("/optionchain", {"UnderlyingScrip": 13, "UnderlyingSeg": "IDX_I", "Expiry": exps[0]})
        rows = (oc.get("data") or {}).get("oc") or {}
        return f"{len(exps)} expiries, {exps[0]} has {len(rows)} strikes"
    check("Option chain", chain)

    def ws():
        import websocket
        from urllib.parse import urlencode
        url = "wss://api-feed.dhan.co?" + urlencode({"version": "2", "token": ad.creds["DHAN_ACCESS_TOKEN"],
                                                       "clientId": ad.creds["DHAN_CLIENT_ID"], "authType": "2"})
        got = {"open": False, "pk": 0, "codes": set(), "err": "", "ltp": None}

        def on_open(w):
            got["open"] = True
            lst = [{"ExchangeSegment": "IDX_I", "SecurityId": "13"}]
            if opt.get("sid"):
                lst.append({"ExchangeSegment": "NSE_FNO", "SecurityId": str(opt["sid"])})
            w.send(json.dumps({"RequestCode": 17, "InstrumentCount": len(lst), "InstrumentList": lst}))

        def on_msg(w, m):
            if isinstance(m, (bytes, bytearray)) and len(m) >= 8:
                got["pk"] += 1
                got["codes"].add(m[0])
                if m[0] == 50 and len(m) >= 10:
                    got["err"] = f"server disconnect code {struct.unpack_from('<H', m, 8)[0]}"
                if m[0] in (2, 4, 8) and len(m) >= 12 and struct.unpack_from("<I", m, 4)[0] == 13:
                    got["ltp"] = round(struct.unpack_from("<f", m, 8)[0], 2)

        def on_err(w, e):
            got["err"] = str(e)[:200]

        app = websocket.WebSocketApp(url, on_open=on_open, on_message=on_msg, on_error=on_err)
        kw = {"ping_interval": 10}
        try:                       # python.org builds on macOS have no CA certificates of their own
            import certifi, ssl
            kw["sslopt"] = {"cert_reqs": ssl.CERT_REQUIRED, "ca_certs": certifi.where()}
        except Exception:
            pass
        th = threading.Thread(target=app.run_forever, kwargs=kw, daemon=True)
        th.start()
        time.sleep(8)
        app.close()
        if not got["open"]:
            raise RuntimeError(got["err"] or "could not connect")
        if got["err"] and not got["pk"]:
            raise RuntimeError(got["err"])
        return (f"connected, {got['pk']} packets (codes {sorted(got['codes'])}), NIFTY {got['ltp']}"
                + ("" if got["pk"] else " — no packets: normal when the market is closed"))
    check("Live WebSocket feed", ws)
    return summary()


def summary():
    ok = sum(1 for r in RESULTS if r[1])
    print(f"\nRESULT: {ok} of {len(RESULTS)} checks passed")
    out = os.path.join(BASE_DIR, "dhan_api_check_result.json")
    try:
        with open(out, "w") as f:
            json.dump({"at": datetime.now().isoformat(timespec="seconds"),
                       "results": [{"check": n, "ok": o, "detail": d} for n, o, d in RESULTS]}, f, indent=2)
        print(f"Saved {out}")
    except Exception:
        pass
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
