"""One Dhan socket shared by NIFTY and Crude (feed_hub.py): each engine gets only its own prices,
the socket opens once, and every engine reconnects when it drops.
Run: python3 tests/test_feed_hub.py"""
import os, sys, threading, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import feed_hub

fails = []
def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok:
        fails.append(msg)

def wait(cond, s=3.0):
    end = time.time() + s
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


class FakeDhan:
    """Stands in for DhanFeed: connect() blocks until end() or close_connection()."""
    made = []
    def __init__(self):
        self.on_open = self.on_data = self.on_error = self.on_close = None
        self.subs, self.last_pong_timestamp = [], time.time()
        self.done = threading.Event()
        FakeDhan.made.append(self)
    def connect(self):
        self.on_open(self)
        self.done.wait()
    def subscribe(self, cid, mode, token_list):
        self.subs.append(token_list)
    def tick(self, seg, tok, ltp):
        self.on_data(self, {"token": tok, "segment": seg, "last_traded_price": ltp, "source": "DHAN"})
    def close_connection(self):
        self.done.set()
    end = close_connection


hub = feed_hub.FeedHub(FakeDhan, log=lambda *a: None)


def engine(name, sub):
    f = feed_hub.HubFeed(hub.address, name=name)
    got = {"open": 0, "ticks": [], "closed": 0, "errors": []}
    f.on_open = lambda ws: (got.__setitem__("open", got["open"] + 1), ws.subscribe("x", 3, sub))
    f.on_data = lambda ws, t: got["ticks"].append((t["segment"], t["token"]))
    f.on_close = lambda ws: got.__setitem__("closed", got["closed"] + 1)
    f.on_error = lambda ws, e: got["errors"].append(e)
    threading.Thread(target=f.connect, daemon=True).start()
    return f, got


nifty, n = engine("NIFTY", [{"exchangeType": 2, "tokens": ["40001", "40002"]}, {"exchangeType": 1, "tokens": ["99926000"]}])
crude, c = engine("CRUDEOIL", [{"exchangeType": 5, "tokens": ["40001", "50002"]}])
check(wait(lambda: n["open"] == 1 and c["open"] == 1), "both engines told the socket is open")
check(len(FakeDhan.made) == 1, f"one Dhan socket for both ({len(FakeDhan.made)})")
d = FakeDhan.made[0]
check(wait(lambda: len(d.subs) == 2), f"both engines' contracts subscribed on it ({len(d.subs)})")
d.tick("NSE_FNO", "40001", 100)
d.tick("MCX_COMM", "40001", 200)       # same number on MCX: Crude's, not NIFTY's
d.tick("MCX_COMM", "50002", 300)
d.tick("IDX_I", "99926000", 2600000)   # NIFTY spot (mapped back to the app's token)
d.tick("NSE_FNO", "77777", 1)          # nobody's
check(wait(lambda: len(n["ticks"]) == 2 and len(c["ticks"]) == 2), "ticks delivered")
check(sorted(n["ticks"]) == [("IDX_I", "99926000"), ("NSE_FNO", "40001")], f"NIFTY gets only its prices {n['ticks']}")
check(sorted(c["ticks"]) == [("MCX_COMM", "40001"), ("MCX_COMM", "50002")], f"Crude gets only its prices {c['ticks']}")

# a later subscription (new strikes) goes onto the same socket
crude.subscribe("x", 3, [{"exchangeType": 5, "tokens": ["50003"]}])
check(wait(lambda: len(d.subs) == 3), "a later subscription is added to the same socket")
d.tick("MCX_COMM", "50003", 1)
check(wait(lambda: ("MCX_COMM", "50003") in c["ticks"]), "and its prices arrive")

# NIFTY stops: Crude keeps the socket
nifty.close_connection()
time.sleep(0.3)
check(not d.done.is_set(), "NIFTY stopping leaves the socket up for Crude")
d.tick("MCX_COMM", "50002", 301)
check(wait(lambda: len(c["ticks"]) == 4), "Crude still gets prices")

# the Dhan socket drops: Crude is disconnected (its reconnect opens a new one)
d.end()
check(wait(lambda: c["closed"] == 1), "Crude told the connection ended, so it reconnects")
crude2, c2 = engine("CRUDEOIL", [{"exchangeType": 5, "tokens": ["50002"]}])
check(wait(lambda: c2["open"] == 1 and len(FakeDhan.made) == 2), "reconnect opens a new Dhan socket")
d2 = FakeDhan.made[1]
check(wait(lambda: len(d2.subs) == 1), "and subscribes again")
crude2.close_connection()
check(wait(lambda: d2.done.is_set()), "last engine gone: the Dhan socket is closed")

# hub not running: connect fails, the engine's reconnect handles it
hub.stop()
f = feed_hub.HubFeed(hub.address, "x")
try:
    f.connect(); ok = False
except OSError:
    ok = True
check(ok, "no hub: connect() raises (the engine retries, as for a Dhan failure)")

print("\n" + ("PASS" if not fails else f"FAIL: {len(fails)}"))
sys.exit(1 if fails else 0)
