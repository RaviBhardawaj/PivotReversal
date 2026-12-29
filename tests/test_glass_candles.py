"""GET /api/candles on the glass dashboard: an open trade's contract and the spot get live
candles from the feed's prices only while the feed is live, and history is asked once."""
import os
import sys
import threading
import time
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import glass_dashboard as gd  # noqa: E402

fails = 0


def check(name, ok, info=""):
    global fails
    print(("PASS " if ok else "FAIL ") + name + (f"  ({info})" if info and not ok else ""))
    fails += 0 if ok else 1


class Tracker:
    def get_active_trades(self):
        return [{"Symbol": "SENSEX", "Type": "PE", "Strike": 82100, "Expiry": "31DEC2026"}]


class Feed:
    def __init__(self):
        self.lock = threading.Lock()
        self.spot_price = {"SENSEX": 82410.2}
        self.forward_tracker = Tracker()
        self.fresh = True
        self.running = True
        self.session = True
        self.px = 221.1

    def _ws_session_open(self):
        return self.session

    def feed_fresh(self):
        return self.fresh

    def get_strike_ltp(self, ot, stk, exp=None):
        return self.px if (ot, stk) == ("PE", 82100) else 50.0


class LOM:
    @staticmethod
    def find_token(ot, stk, exp="", symbol=""):
        return "12345"


class M:
    feed = Feed()
    LiveOrderManager = LOM
    calls = []

    @classmethod
    def option_minute_bars(cls, sym, exp, stk, ot, day, token="", exch=None, now=None):
        cls.calls.append(("opt", sym, exp, stk, ot, token))
        d = datetime.now().replace(second=0, microsecond=0) - timedelta(minutes=10)
        return [(d, 130, 131, 129, 130.5)]

    @staticmethod
    def underlying_instrument(sym):
        return "99926000", "BSE", 51, "IDX_I", "INDEX"

    @staticmethod
    def _dhan_data_login():
        return object()

    @classmethod
    def dhan_intraday_candles(cls, ad, did, seg, inst, interval, a, b):
        cls.calls.append(("spot", did, interval))
        return []


dash = gd.GlassDashboard(app=None, m=M)
dash.snap = {"controls": {"symbol": "SENSEX"}}
dash.start_candles()
time.sleep(2.3)
keys = dash._candle_keys()
check("A1 sampler watches the open trade and the spot",
      ("OPT", "SENSEX", "PE", 82100, "31DEC2026") in keys and ("SPOT", "SENSEX") in keys, keys)

r = dash.candles({"symbol": "sensex", "type": "pe", "strike": "82100", "expiry": "31dec2026", "tf": "1"})
check("B1 ok", r.get("ok"), r)
check("B2 live candles from the feed", r["bars"] and r["bars"][-1][4] == 221.1, r.get("bars"))
check("B3 live flag", r["live"] is True)
for _ in range(50):
    if dash.candle_book.state(("OPT", "SENSEX", "PE", 82100, "31DEC2026")) == "ok":
        break
    time.sleep(0.05)
r = dash.candles({"symbol": "SENSEX", "type": "PE", "strike": "82100", "expiry": "31DEC2026", "tf": "5"})
check("B4 history merged under the live minutes", r["bars"][0][1] == 130 and r["history"] == "ok", r)
dash.candles({"symbol": "SENSEX", "type": "PE", "strike": "82100", "expiry": "31DEC2026"})
check("B5 history asked once, with the contract's token",
      [c for c in M.calls if c[0] == "opt"] == [("opt", "SENSEX", "31DEC2026", 82100, "PE", "12345")], M.calls)

s = dash.candles({"spot": "SENSEX", "tf": "5"})
check("C1 spot candles", s.get("ok") and s["bars"] and s["bars"][-1][4] == 82410.2, s)
for _ in range(40):
    if dash.candle_book.state(("SPOT", "SENSEX")) not in ("pending", ""):
        break
    time.sleep(0.05)
check("C2 spot history from Dhan 1-minute candles", ("spot", 51, 1) in M.calls, M.calls)

M.feed.fresh = False
M.feed.px = 999.0
n_before = dash.candles({"symbol": "SENSEX", "type": "PE", "strike": "82100", "expiry": "31DEC2026"})["bars"][-1]
time.sleep(1.5)
after = dash.candles({"symbol": "SENSEX", "type": "PE", "strike": "82100", "expiry": "31DEC2026"})
check("D1 no candle from a dead feed", after["bars"][-1] == n_before and after["live"] is False, after["bars"][-1])

M.feed.fresh = True
M.feed.session = False
time.sleep(1.5)
closed = dash.candles({"symbol": "SENSEX", "type": "PE", "strike": "82100", "expiry": "31DEC2026"})
check("D2 no candle outside the session (prices are only closes then)", closed["bars"][-1] == n_before and closed["live"] is False, closed["bars"][-1])
M.feed.session = True
M.feed.running = False
check("D3 scanner stopped: not live", dash.candles({"spot": "SENSEX"})["live"] is False)

bad = dash.candles({"symbol": "SENSEX", "type": "XX", "strike": "1"})
check("E1 bad request is refused", bad.get("ok") is False)

print("ALL PASS" if not fails else f"{fails} FAILED")
sys.exit(1 if fails else 0)
