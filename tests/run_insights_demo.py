"""Glass dashboard demo with the setup insights running on a made-up session (Fri 4 Dec 2026):
strike highlights, an index sweep of the prior-day low, the daily report and sample AI cards.
No Angel login, no orders, no Claude calls (the AI cards are filled with sample text).
Run: python3 tests/run_insights_demo.py   then open http://127.0.0.1:8780"""
import math
import os
import runpy
import sys
import tempfile
import threading
import time
from datetime import datetime

BASE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, BASE)
TMP = tempfile.mkdtemp(prefix="insights_demo_")

import setup_insights as si  # noqa: E402
import insights_runner  # noqa: E402

si.REPORT_DIR = TMP
insights_runner.InsightsRunner.start = lambda self: None     # the demo drives tick() itself
import glass_dashboard  # noqa: E402

_start = glass_dashboard.start
box = {}


def start(app, m, port=None):
    srv = _start(app, m, port)
    box["srv"], box["m"] = srv, m
    threading.Thread(target=simulate, daemon=True).start()
    return srv


glass_dashboard.start = start

EXP = "06NOV2026"      # the base demo's expiry
SPOT_PATH = [(0, 25655), (600, 25560), (2400, 25520), (3000, 25481), (3300, 25495), (3600, 25510), (4500, 25560),
             (6300, 25640), (8700, 25668), (10500, 25650), (12900, 25690), (16500, 25612)]


def interp(path, s):
    for (a, x), (b, y) in zip(path, path[1:]):
        if a <= s <= b:
            return x + (y - x) * (s - a) / (b - a)
    return path[-1][1]


def simulate():
    time.sleep(1.5)
    m, srv = box["m"], box["srv"]
    dash, feed = srv.dash, m.feed
    m.FORWARD_TEST_FILE = os.path.join(TMP, "forward_test_trades.csv")
    with open(m.FORWARD_TEST_FILE, "w") as f:
        f.write("Trade_ID,Date,Entry_Time,Timeframe,Symbol,Type,Strike,Action,Entry_Price,SL,Target_1,Target_2,Target_3,Target_4,"
                "Target_5,Trade_High,Trade_Low,Max_Pts,Exit_Price,Exit_Time,Exit_Reason,PnL_Pts,Status\n"
                "a,2026-12-04,10:25:00,15M Intraday,NIFTY,CE,25600,BUY,61.8,57.4,72,96.3,118,131,150,98,58,36,96.0,12:10:00,Target 2 Hit,34.2,CLOSED\n"
                "b,2026-12-04,11:05:00,1H Structure,NIFTY,CE,25550,BUY,118.4,109.9,127.1,140,152,160,170,129,112,10,127.1,11:58:00,Target 1 Hit,8.7,CLOSED\n"
                "c,2026-12-04,13:10:00,15M Intraday,NIFTY,PE,25700,BUY,52.6,49.1,58.1,64,70,76,82,58.4,51,5.8,58.1,13:42:00,Target 1 Hit,5.5,CLOSED\n"
                "d,2026-12-04,14:20:00,15M Intraday,NIFTY,PE,25600,BUY,71.3,61.5,80,94,101,110,120,73,61.5,1.7,61.5,14:41:00,SL Hit,-9.8,CLOSED\n")
    run = dash.insights
    strikes = list(range(25400, 25851, 50))
    with feed.lock:
        feed.running = True
        feed.spot_token["NIFTY"] = "SPOT"
        feed.live_data["SPOT"] = {"ltp": 25655, "close": 25631.5, "oi": 0, "vol": 0, "chg": 0.0, "high": 25655, "low": 25655, "open": 25655}
        feed.mtf_pivots["Daily"] = m.calc_fib_pivots(25742, 25488, 25631.5)
        for k in strikes:
            for ot in ("CE", "PE"):
                tok = f"T{k}{ot}"
                feed.token_to_meta[tok] = {"symbol": "NIFTY", "strike": k, "opt_type": ot, "expiry": EXP, "token": tok}
                feed.strike_pivots[tok] = {"P": 0}
        # option P levels chosen so the last minutes show each highlight
        for k, ot, p in ((25600, "CE", 96.3), (25550, "CE", 133.7), (25600, "PE", 94.0), (25650, "PE", 127.8),
                         (25500, "CE", 188.5)):
            feed.strike_pivots[f"T{k}{ot}"] = {"P": p}
    end = SPOT_PATH[-1][0]

    def opt(k, ot, spot, s):
        base = max(4.0, (spot - k if ot == "CE" else k - spot) * 0.55 + 95)
        left = end - s
        if (k, ot) == (25600, "CE") and left < 420:
            return 84 + (420 - left) * 18.4 / 420 - (3 if (left // 20) % 3 == 0 else 0) * 0.1
        if (k, ot) == (25550, "CE") and left < 420:
            return 124 + (420 - left) * 17.9 / 420
        if (k, ot) == (25600, "PE") and 300 <= left <= 600:
            x = 600 - left
            return 90 + 4.6 * math.sin(math.pi * min(x, 150) / 150) if x < 150 else 94.6 - (x - 150) * 5.4 / 150
        if (k, ot) == (25650, "PE") and 300 <= left <= 600:
            x = 600 - left
            return 124 + 4.3 * math.sin(math.pi * min(x, 150) / 150) if x < 150 else 128.3 - (x - 150) * 6.3 / 150
        if (k, ot) == (25500, "CE") and 300 <= left <= 600:
            x = 600 - left
            return 195 - 7.1 * math.sin(math.pi * min(x, 150) / 150) if x < 150 else 187.9 + (x - 150) * 5.5 / 150
        if (k, ot) == (25600, "PE") and left < 300:
            return 89.0 - (420 - left) * 0.002
        if (k, ot) == (25650, "PE") and left < 300:
            return 122.0
        if (k, ot) == (25500, "CE") and left < 300:
            return 193.4
        return base

    t0 = datetime(2026, 12, 4, 9, 15, 0)
    for s in range(0, end + 1):
        spot = interp(SPOT_PATH, s) + 3 * math.sin(s / 37)
        with feed.lock:
            feed.spot_price["NIFTY"] = spot
            for k in strikes:
                for ot in ("CE", "PE"):
                    px = round(opt(k, ot, spot, s), 2)
                    feed.live_data[f"T{k}{ot}"] = {"ltp": px, "oi": 4_000_000, "vol": 15_000_000, "chg": 0.0, "high": px, "low": px, "close": px, "open": px}
        run.tick(now=datetime.fromtimestamp(t0.timestamp() + s))
    run.build_report(with_ai=False)
    rep = si.load_report("2026-12-04", TMP)
    si.write_report(rep, {"model": "claude-opus-5-5 (sample text)", "summary": "Today's edge came from the 10:05 sweep of the prior-day low, reclaimed by 10:15. Both CE buys after it won; the one loss was a PE buy on an option-only sweep while the index still made higher lows.",
                          "worked": ["CE buys after the index LL sweep: 2 of 2"], "failed": ["PE buy at 14:20 against higher index lows"],
                          "rules_to_test": ["Only take PE buys at S2 when the index has also swept a high or broken its last higher low"],
                          "next_session_watch": ["Prior-day high 25,742 untaken: a wick above it that closes back below is the PE reversal setup"]}, TMP)
    a = run.analyst
    with a.lock:
        a.market_read, a.market_read_at = "NIFTY swept the prior-day low at 10:05 and has made higher lows since; liquidity above 25,742 is untaken.", "15:00"
        a.items = [
            {"kind": "BUY_CE", "title": "NIFTY swept the prior-day low and reclaimed it", "strike": 25600, "opt_type": "CE", "level": "S2",
             "entry": 61.8, "sl": 57.4, "targets": [72.0, 96.3], "confidence": 74, "time": "10:16", "trigger": "Index LL_SWEEP of prev_day_low 25488",
             "why": "Index took out 25,488 by 7 points and closed back above it. 25600 CE swept its S2 at the same time and is rising; 25600 PE was rejected at P.",
             "invalid_if": "A 5-minute close below 25,481."},
            {"kind": "AVOID", "title": "25600 PE S2 setup is an option-only sweep", "strike": 25600, "opt_type": "PE", "level": "S2",
             "entry": 71.3, "sl": 61.5, "targets": [], "confidence": 29, "time": "14:19", "trigger": "25600 PE (ATM) swept S2 and reclaimed it",
             "why": "The index is still making higher lows and has not swept any high. Today setups without an index sweep behind them failed.",
             "invalid_if": "Upgrade if NIFTY breaks its last higher low."}]
    print(f"[DEMO] insights simulated; report in {TMP}")


os.environ.setdefault("GLASS_NO_BROWSER", "1")
runpy.run_path(os.path.join(BASE, "tests", "run_glass_demo.py"), run_name="__main__")
