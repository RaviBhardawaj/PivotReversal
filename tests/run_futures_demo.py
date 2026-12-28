"""The futures watchlist engine (futures_lab.py) with made-up futures and prices: no login, no feed,
no orders. Run it next to tests/run_glass_demo.py and open http://127.0.0.1:8780 to see the Futures
watchlist card fill. Both use PIVOT_FUTURES_DIR (default: a folder in /tmp) for the watchlist.
Run: PIVOT_FUTURES_DIR=/tmp/fut_demo python3 tests/run_futures_demo.py"""
import os
import random
import sys
import tempfile
import threading
import time
from datetime import datetime

BASE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, BASE)
LAB = os.environ.setdefault("PIVOT_FUTURES_DIR", os.path.join(tempfile.gettempdir(), "fut_demo"))
os.environ["PIVOT_DATA_DIR"] = os.path.join(LAB, "_engine")
os.environ.setdefault("FORCE_MARKET_OPEN", "1")
import headless_tk   # noqa: E402
headless_tk.install()
import glass_server as gs   # noqa: E402
import futures_watch as fw   # noqa: E402
import futures_lab   # noqa: E402
import pandas as pd   # noqa: E402

m = gs.load_engine()
EXP = {"NFO": "27JAN2027", "MCX": "19JAN2027"}
SYMS = [("NIFTY", "NFO", "FUTIDX", 65, "10"), ("BANKNIFTY", "NFO", "FUTIDX", 30, "20"), ("RELIANCE", "NFO", "FUTSTK", 500, "10"),
        ("CRUDEOIL", "MCX", "FUTCOM", 100, "100"), ("GOLD", "MCX", "FUTCOM", 100, "100")]
m.Session.scrip_df = pd.DataFrame([{"token": str(5000 + i), "symbol": f"{s}{EXP[ex]}FUT", "name": s, "expiry": EXP[ex],
                                    "exch_seg": ex, "instrumenttype": it, "lotsize": str(lot), "tick_size": tk}
                                   for i, (s, ex, it, lot, tk) in enumerate(SYMS)])
fw.save({"symbols": [{"symbol": s[0]} for s in SYMS], "buy": "S1", "sell": "R1"}, LAB)
# yesterday's candles (H, L, C) of each future
CANDLE = {"NIFTY": (26360, 26010, 26180), "BANKNIFTY": (59980, 59210, 59620), "RELIANCE": (1588, 1561, 1574),
          "CRUDEOIL": (5342, 5226, 5288), "GOLD": (136450, 135020, 135900)}


class FakeFeed:
    on_open = on_data = on_error = on_close = None

    def connect(self):
        self.on_open(self)
        while True:
            time.sleep(3600)

    def subscribe(self, *a):
        pass


lab = futures_lab.FuturesLab(m, lab_dir=LAB, feed_factory=FakeFeed)
lab.sync_watchlist()
for s, r in lab.rows.items():
    h, lo, c = CANDLE[s]
    r.set_levels(m.calc_fib_pivots(h, lo, c), "RANGE")
    r.piv_src, r.piv_day = "Dhan", "2026-12-24"
lab.start(int(os.getenv("FUTURES_LAB_PORT", fw.DEFAULT_PORT)))
today = datetime.now().replace(second=0, microsecond=0)
at = lambda hh, mm, ss=0: today.replace(hour=hh, minute=mm, second=ss)
px = {}


def send(sym, ts, p):
    r = lab.rows[sym]
    px[sym] = p
    with lab.lock:
        lab.on_tick({"segment": r.key[0], "token": r.key[1], "last_traded_price": p * 100, "last_traded_timestamp": ts.timestamp(),
                     "closed_price": CANDLE[sym][2] * 100}, now=ts)


def path(sym, steps):
    for (hh, mm, ss), p in steps:
        send(sym, at(hh, mm, ss), p)


L = {s: r.piv for s, r in lab.rows.items()}
n = L["NIFTY"]
# NIFTY: touched S1, LL under it, back above: BUY near S1, now running towards P
path("NIFTY", [((9, 20, 0), n["P"] - 40), ((9, 40, 0), n["S1"] + 15), ((9, 44, 0), n["S1"] - 6), ((9, 45, 0), n["S1"] - 18),
               ((9, 46, 0), n["S1"] - 4), ((9, 46, 20), n["S1"] + 1), ((9, 46, 21), n["S1"] + 3), ((10, 30, 0), n["S1"] + 60),
               ((11, 50, 0), n["P"] - 25)])
b = L["BANKNIFTY"]
# BANKNIFTY: swept R1 (HH), back below, waits for the 5M close
path("BANKNIFTY", [((9, 20, 0), b["P"] + 60), ((11, 0, 0), b["R1"] - 50), ((11, 58, 0), b["R1"] + 30), ((11, 59, 0), b["R1"] + 72),
                   ((12, 1, 0), b["R1"] - 12)])
c = L["CRUDEOIL"]
# CRUDE: SELL at R1 earlier: sweep, red 5M close below R1, retest, break of its low; now in profit
path("CRUDEOIL", [((9, 5, 0), c["P"] + 5), ((10, 0, 0), c["R1"] - 6), ((10, 2, 0), c["R1"] + 4), ((10, 3, 0), c["R1"] + 9),
                  ((10, 4, 30), c["R1"] - 2), ((10, 5, 0), c["R1"] - 3), ((10, 6, 0), c["R1"] - 5), ((10, 9, 50), c["R1"] - 6),
                  ((10, 10, 0), c["R1"] - 5), ((10, 11, 0), c["R1"] - 1), ((10, 12, 0), c["R1"] - 4), ((10, 13, 0), c["R1"] - 8),
                  ((10, 14, 0), c["R1"] - 9), ((11, 0, 0), c["P"] + 6), ((11, 40, 0), c["P"] - 4)])
rl = L["RELIANCE"]
# RELIANCE: a BUY at S1 hit its SL (the LL) this morning; waiting for a new sweep
path("RELIANCE", [((9, 20, 0), rl["P"] - 2), ((9, 35, 0), rl["S1"] + 1), ((9, 36, 0), rl["S1"] - 1.2), ((9, 37, 0), rl["S1"] - 2.4),
                  ((9, 38, 0), rl["S1"] - 0.4), ((9, 38, 30), rl["S1"] + 0.2), ((9, 38, 31), rl["S1"] + 0.4), ((10, 5, 0), rl["S1"] - 2.6),
                  ((11, 30, 0), rl["S1"] + 3.1)])
g = L["GOLD"]
path("GOLD", [((9, 5, 0), g["P"] - 120), ((11, 45, 0), g["P"] + 140)])
print("[DEMO] futures replayed; live random walk from now on", flush=True)


def walk():
    while True:
        for s in list(px):
            tk = lab.rows[s].c["tick"]
            send(s, datetime.now(), round(round((px[s] + random.choice((-2, -1, 0, 1, 2)) * tk) / tk) * tk, 2))
        time.sleep(1)


threading.Thread(target=walk, daemon=True).start()
secs = int(os.getenv("GLASS_DEMO_SECONDS", "0") or 0)
time.sleep(secs if secs else 10 ** 9)
