"""One Angel One socket for every symbol, and no reconnect storm on either feed (AJ, 29 Dec).

With 6 scanners each opening its own Angel socket, Angel refused the later ones (429 "Connection
Limit Exceeded"); Dhan then blocked the IP ("Too many requests from this IP") because each engine's
reconnect opened a new upstream socket at once. Here: the Angel hub routes ticks by (exchange type,
token) and keeps the engine's mode, the hub waits longer after each failed connect (a socket that
drops at once counts as failed), and after a 429 it does not connect again for LIMIT_PAUSE_S.
Run: python3 tests/test_feed_hub_angel.py"""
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


class FakeAngel:
    """Stands in for SmartWebSocketV2: connect() blocks until end(); refuse=True answers 429."""
    made, refuse, drop_at_once = [], False, False
    def __init__(self):
        self.on_open = self.on_data = self.on_error = self.on_close = None
        self.subs, self.last_pong_timestamp = [], time.time()
        self.done = threading.Event()
        FakeAngel.made.append(self)
    def connect(self):
        if FakeAngel.refuse:
            self.on_error(self, "Handshake status 429 Too Many Requests ... Connection Limit Exceeded.")
            return
        self.on_open(self)
        if FakeAngel.drop_at_once:
            self.on_error(self, "Connection to remote host was lost.")
            return
        self.done.wait()
    def subscribe(self, cid, mode, token_list):
        self.subs.append((mode, token_list))
    def tick(self, et, tok, ltp):
        self.on_data(self, {"token": tok, "exchange_type": et, "last_traded_price": ltp,
                            "best_5_buy_data": [{"price": 1.0}]})
    def close_connection(self):
        self.done.set()
    end = close_connection


refreshed = []
hub = feed_hub.FeedHub(FakeAngel, log=lambda *a: None, kind="ANGEL", refresh=lambda: refreshed.append(1))


def engine(name, sub, mode=3):
    f = feed_hub.HubFeed(hub.address, name=name)
    got = {"open": 0, "ticks": [], "closed": 0, "errors": []}
    f.on_open = lambda ws: (got.__setitem__("open", got["open"] + 1), ws.subscribe("oc001", mode, sub))
    f.on_data = lambda ws, t: got["ticks"].append((t["exchange_type"], t["token"]))
    f.on_close = lambda ws: got.__setitem__("closed", got["closed"] + 1)
    f.on_error = lambda ws, e: got["errors"].append(e)
    threading.Thread(target=f.connect, daemon=True).start()
    return f, got


# six scanners, one Angel socket
names = ["NIFTY", "CRUDEOIL", "SENSEX", "BANKNIFTY", "BSE", "MIDCPNIFTY"]
subs = {"NIFTY": [{"exchangeType": 2, "tokens": ["40001"]}, {"exchangeType": 1, "tokens": ["99926000"]}],
        "CRUDEOIL": [{"exchangeType": 5, "tokens": ["40001"]}],
        "SENSEX": [{"exchangeType": 4, "tokens": ["80001"]}, {"exchangeType": 3, "tokens": ["99919000"]}],
        "BANKNIFTY": [{"exchangeType": 2, "tokens": ["40002"]}],
        "BSE": [{"exchangeType": 1, "tokens": ["19585"]}],
        "MIDCPNIFTY": [{"exchangeType": 2, "tokens": ["40003"]}]}
eng = {n: engine(n, subs[n]) for n in names}
check(wait(lambda: all(g["open"] == 1 for _, g in eng.values())), "every engine told the Angel socket is open")
check(len(FakeAngel.made) == 1, f"one Angel socket for all six scanners ({len(FakeAngel.made)})")
a = FakeAngel.made[0]
check(wait(lambda: len(a.subs) == 6), f"every engine's contracts subscribed on it ({len(a.subs)})")
check(all(m == 3 for m, _ in a.subs), "the engines' mode (3, SnapQuote) is kept on Angel")
a.tick(2, "40001", 100)        # NIFTY's option
a.tick(5, "40001", 200)        # same number on MCX: Crude's
a.tick(3, "99919000", 7000000) # SENSEX spot
a.tick(2, "77777", 1)          # nobody's
n, c, s = eng["NIFTY"][1], eng["CRUDEOIL"][1], eng["SENSEX"][1]
check(wait(lambda: n["ticks"] and c["ticks"] and s["ticks"]), "ticks delivered")
check(n["ticks"] == [(2, "40001")], f"NIFTY gets only its prices {n['ticks']}")
check(c["ticks"] == [(5, "40001")], f"Crude gets only its prices {c['ticks']}")
check(s["ticks"] == [(3, "99919000")], f"SENSEX gets only its prices {s['ticks']}")

# the socket drops at once after opening: the next connects wait longer each time
for f, _ in eng.values():
    f.close_connection()
check(wait(lambda: a.done.is_set()), "last engine gone: the Angel socket is closed")
FakeAngel.drop_at_once = True
made0 = len(FakeAngel.made)
t0 = time.time()
storm = [engine(f"E{i}", [{"exchangeType": 2, "tokens": ["40001"]}]) for i in range(6)]
time.sleep(2.5)
for f, _ in storm:          # each engine reconnects at once, again and again
    f.close_connection()
storm = [engine(f"E{i}", [{"exchangeType": 2, "tokens": ["40001"]}]) for i in range(6)]
time.sleep(2.5)
n_made = len(FakeAngel.made) - made0
check(1 <= n_made <= 3, f"engines reconnecting together do not hammer the broker: {n_made} connects in 5 s")
check(hub.fails >= 1 and hub.backoff_s() >= 2, f"a socket that drops at once counts as failed (fails {hub.fails})")
for f, _ in storm:
    f.close_connection()
time.sleep(0.3)

# 429: no connect for LIMIT_PAUSE_S
FakeAngel.drop_at_once = False
hub.fails, hub._last_try = 0, 0.0
FakeAngel.refuse = True
made0 = len(FakeAngel.made)
e1, g1 = engine("NIFTY", subs["NIFTY"])
check(wait(lambda: len(FakeAngel.made) == made0 + 1), "the first connect goes out")
check(wait(lambda: g1["closed"] == 1), "the engine is told it failed")
check(hub.wait_s() > feed_hub.LIMIT_PAUSE_S - 10, f"after a 429 the hub waits {int(hub.wait_s())} s")
e2, g2 = engine("NIFTY", subs["NIFTY"])
time.sleep(1.0)
check(len(FakeAngel.made) == made0 + 1, "no new connect while the 429 pause runs")
e2.close_connection()
time.sleep(0.2)

# the pause ends: one connect, with a fresh login every 3rd failure
FakeAngel.refuse = False
hub.pause_until, hub._last_try, hub.fails = 0.0, 0.0, 3
e3, g3 = engine("NIFTY", subs["NIFTY"])
check(wait(lambda: g3["open"] == 1), "after the pause the socket opens again")
check(refreshed, "the Angel login is refreshed before the connect after 3 failures")
e3.close_connection()

check(feed_hub.is_limit_error("Too many requests from this IP hence client id is blocked 429"),
      "Dhan's IP block counts as a 429 too")
check(not feed_hub.is_limit_error("Connection to remote host was lost."), "an ordinary drop is not a 429")
check(feed_hub.angel_tick_key({"exchange_type": 2, "token": "40001"}) == (2, "40001"), "Angel tick key")
hub.stop()

print("\n" + ("PASS" if not fails else f"FAIL: {len(fails)}"))
sys.exit(1 if fails else 0)
