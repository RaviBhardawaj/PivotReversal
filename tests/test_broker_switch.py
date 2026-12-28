"""Broker ON / OFF (AJ, 28 Dec): "make this for live test mode only when broker not connected, add
switch on broker and switch off button". Broker ON = LIVE (orders to Dhan), OFF = TEST (simulated on
live prices). When Dhan does not connect, the engine runs in TEST by itself and nothing can reach
Dhan; it never leaves real open positions behind. Run: python3 tests/test_broker_switch.py"""
import json, os, sys, tempfile, time, threading
from datetime import datetime
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(HERE, ".."))
from brokers import engine as E
from brokers.base import BrokerAdapter, BrokerError, OrderStatus, FILLED, PENDING
fails = []
def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok: fails.append(msg)
def wait(pred, t=8.0):
    end = time.time() + t
    while time.time() < end:
        if pred(): return True
        time.sleep(0.02)
    return pred()

REAL = {"logins": 0, "placed": [], "down": False}
class FakeDhan(BrokerAdapter):
    name = "DHAN"; env_keys = []
    def __init__(self, creds, log=print, **kw):
        super().__init__(creds, log); self.book = {}; self.n = 0; self.pos = {}
    def login(self):
        REAL["logins"] += 1
        if REAL["down"]:
            raise BrokerError("DH-906 Invalid Token")
        self.connected = True; return "1100"
    def funds(self): return 1e6
    def resolve(self, inst):
        o = dict(inst); o["inst_id"] = str(inst["token"]); o["segment"] = "NFO"; return o
    def place(self, inst, side, qty, order_type, price=0.0, trigger=0.0, product="INTRADAY", tag=""):
        REAL["placed"].append((side, order_type)); self.n += 1; oid = f"D{self.n}"
        st = FILLED if order_type in ("MARKET", "LIMIT") else PENDING
        self.book[oid] = {"st": st, "px": price or 100.0, "qty": qty, "tag": tag}
        if st == FILLED:
            self.pos[inst["inst_id"]] = self.pos.get(inst["inst_id"], 0) + (qty if side == "BUY" else -qty)
        return oid
    def modify(self, *a, **k): pass
    def cancel(self, order_id, inst=None, tag=""): self.book[order_id]["st"] = "CANCELLED"
    def orders(self):
        return {k: OrderStatus(k, o["st"], o["px"], o["qty"] if o["st"] == FILLED else 0, "", o["tag"]) for k, o in self.book.items()}
    def positions(self): return {k: v for k, v in self.pos.items() if v}
E.ADAPTERS["DHAN"] = FakeDhan

class Clock:
    t = datetime(2026, 12, 29, 10, 0, 0)
    def __call__(self): return self.t
def make(settings):
    d = tempfile.mkdtemp()
    json.dump(settings, open(os.path.join(d, "order_settings.json"), "w"))
    logs = []
    eng = E.OrderEngine(d, log=logs.append, alert=lambda t, m: None, clock=Clock(), order_logger=lambda **k: None,
                        poll_s=0.05, reconcile_s=0.2)
    eng._logs = logs
    return eng, d
def trade(tid): return {"Trade_ID": tid, "Action": "BUY", "Timeframe": "15M Intraday", "Entry_Price": 100.0, "SL": 80.0}
def inst(tok): return {"symbol": "NIFTY", "exchange": "NFO", "token": tok, "tsym": f"NIFTY{tok}CE", "expiry": "30DEC2026",
                        "strike": 26000, "opt_type": "CE", "lot_size": 75}
base = {"test_mode": False, "entry_type": "MARKET", "smart_execution": False, "max_loss_rs": 0}

# 1. Dhan connects: broker ON, LIVE
eng, d = make(base)
ok, msg = eng.connect()
check(ok and eng.connected and not eng.test_mode and eng.summary()["broker_note"] == "", f"Dhan connected: broker ON, LIVE ({msg})")

# 2. Dhan does not connect at start: TEST by itself, nothing can reach Dhan, live prices unaffected
REAL["down"] = True; REAL["placed"].clear()
eng, d = make(base)
eng.auto_trade = True                                    # it was trading when the app restarted
ok, msg = eng.connect()
s = eng.summary()
check(eng.test_mode and eng.connected and s["test_mode"], "Dhan down: the engine runs in TEST")
check("Dhan not connected" in s["broker_note"] and "BROKER ON" in s["broker_note"], f"the page says why: {s['broker_note']}")
check(json.load(open(os.path.join(d, "order_settings.json")))["test_mode"] is True, "TEST is saved: a restart never sends real orders by surprise")
check(eng.auto_trade, "auto-trade carries on, simulated")
eng.enter(trade("P1"), inst("11")); time.sleep(0.6); eng._jobs.join()

check(wait(lambda: "P1" in eng.positions and eng.positions["P1"]["state"] in E.OPEN_STATES), "a signal is traded in TEST (simulated order)")
check(REAL["placed"] == [], "nothing was sent to Dhan")

# 3. BROKER ON while Dhan is still down: stays TEST with the reason
eng2, d2 = make(base); eng2.connect()
ok, msg = eng2.set_test_mode(False)
check(not ok and eng2.test_mode and "Dhan not connected" in msg, f"broker ON with Dhan down: refused, stays TEST ({msg[:70]})")

# 4. Dhan back: BROKER ON goes LIVE, the note clears
REAL["down"] = False
ok, msg = eng2.set_test_mode(False)
check(ok and not eng2.test_mode and eng2.summary()["broker_note"] == "", f"Dhan back: broker ON, LIVE ({msg})")
check(not eng2.auto_trade, "switching the broker ON never turns auto-trade on by itself")

# 5. BROKER OFF with a real position open is refused (its exit stays with Dhan and the engine)
eng3, d3 = make(base); eng3.connect(); eng3.set_auto(True, confirmed=True)
eng3.enter(trade("L1"), inst("22")); time.sleep(0.6); eng3._jobs.join()
check(wait(lambda: "L1" in eng3.positions and eng3.positions["L1"]["state"] == "OPEN"), "real position open")
ok, msg = eng3.set_test_mode(True)
check(not ok and not eng3.test_mode and "Close the open positions" in msg, f"broker OFF refused with a real position open ({msg})")

# 6. Dhan lost while that real position is open: stays LIVE, never switched away, told plainly
REAL["down"] = True
ok, msg = eng3.connect()
s = eng3.summary()
check(not ok and not eng3.test_mode, "Dhan lost with a real position open: not switched to TEST")
check("real position" in s["broker_note"] and "SL orders" in s["broker_note"], f"the page says what to do: {s['broker_note'][:90]}")
check("L1" in eng3.positions and eng3.positions["L1"]["state"] == "OPEN", "the real position is still tracked")
REAL["down"] = False

print("\n" + ("ALL PASSED" if not fails else f"{len(fails)} FAILED"))
sys.exit(1 if fails else 0)
