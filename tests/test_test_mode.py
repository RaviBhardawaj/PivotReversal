"""TEST MODE: the full order flow runs on live prices with brokers/paper.py, nothing reaches Dhan.
Run: python3 tests/test_test_mode.py"""
import sys, os, time, json, tempfile
from datetime import datetime
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from brokers import engine as E
from brokers.paper import PaperBroker
from brokers.base import FILLED, PENDING, CANCELLED, BrokerError

n = 0
def check(cond, msg):
    global n
    if not cond:
        raise AssertionError(msg)
    n += 1

def wait(pred, t=6.0):
    end = time.time() + t
    while time.time() < end:
        if pred(): return True
        time.sleep(0.02)
    return pred()

def settle(eng, s=0.2):
    time.sleep(s); eng._jobs.join(); time.sleep(0.1); eng._jobs.join()

# ── paper fill rules ──
pb = PaperBroker(log=lambda *a: None); pb.login()
ins = {"token": "1", "tsym": "X", "exchange": "NFO", "ltp": 100.0, "bid": 99.0, "ask": 101.0}
o1 = pb.place(pb.resolve(ins), "BUY", 75, "LIMIT", price=100.0)
check(pb.orders()[o1].status == PENDING, "mid LIMIT rests while the ask is above")
pb.quote("1", 100.5, 100.0, 100.5); check(pb.orders()[o1].status == PENDING, "ask 100.5 > 100: still resting")
pb.quote("1", 99.9, 99.8, 100.0); st = pb.orders()[o1]
check(st.status == FILLED and st.avg_price == 100.0, f"filled at the ask when it comes down {st}")
check(pb.positions() == {"1": 75}, "holding 75")
s1 = pb.place(pb.resolve(ins), "SELL", 75, "SL", price=76.0, trigger=80.0)
pb.quote("1", 85, 84.9, 85.1); check(pb.orders()[s1].status == PENDING, "SL not triggered above 80")
pb.modify(s1, ins, "SELL", 75, "SL", price=86.0, trigger=90.0)
check(pb.orders()[s1].status == PENDING, "SL moved to 90")
pb.quote("1", 89.5, 89.4, 89.6); st = pb.orders()[s1]
check(st.status == FILLED and st.avg_price == 89.4, f"SL triggered, sold at the bid {st}")
check(pb.positions() == {}, "flat")
m1 = pb.place(pb.resolve(ins), "BUY", 75, "MARKET")
check(pb.orders()[m1].avg_price == 89.6, "MARKET buys at the ask")
c1 = pb.place(pb.resolve(ins), "BUY", 75, "LIMIT", price=50.0); pb.cancel(c1)
check(pb.orders()[c1].status == CANCELLED, "cancel")
try:
    pb.cancel(c1); check(False, "second cancel must fail")
except BrokerError:
    check(True, "cancel of a closed order raises")
print("paper fills ok")

# ── the engine in TEST mode never builds the real Dhan adapter ──
class NoDhan:
    env_keys = []
    def __new__(cls, *a, **k):
        raise AssertionError("real Dhan adapter used in TEST mode")
E.ADAPTERS["DHAN"] = NoDhan

class Clock:
    t = datetime(2026, 12, 23, 10, 0, 0)
    def __call__(self): return self.t

tmp = tempfile.mkdtemp()
json.dump({"test_mode": True, "lots": 2}, open(os.path.join(tmp, "order_settings.json"), "w"))
olog = []
def mk():
    return E.OrderEngine(tmp, log=lambda *a: None, alert=lambda *a: None, clock=Clock(),
                         order_logger=lambda **k: olog.append(k), poll_s=0.05, reconcile_s=0.2)
eng = mk()
ok, msg = eng.connect()
check(ok and "TEST MODE" in msg and eng.test_mode, f"connected in test mode {msg}")
check(eng.state_file.endswith("order_state_test.json"), "test trades saved apart")
check(eng.summary()["test_mode"] is True, "dashboard sees test mode")
eng.set_auto(True, confirmed=True)

inst = {"symbol": "NIFTY", "exchange": "NFO", "token": "T1", "tsym": "NIFTY26000CE", "expiry": "30DEC2026",
        "strike": 26000, "opt_type": "CE", "lot_size": 75, "ltp": 100.0}
trade = {"Trade_ID": "A1", "Action": "BUY", "Timeframe": "15M Intraday", "Entry_Price": 100.0, "SL": 80.0,
         "Bid": 99.0, "Ask": 101.0}
eng.enter(trade, inst); settle(eng)
p = eng.positions["A1"]
check(p["state"] == "OPENING" and p["entry_order_px"] == 100.0, f"entry at the mid, resting {p['state']} {p.get('entry_order_px')}")
eng.on_tick(trade, 100.4, bid=100.2, ask=100.4)      # live ticks; the steps reach the ask
check(wait(lambda: p["state"] == "OPEN"), f"filled by a step {p['state']}")
check(p["entry_px"] <= 100.5, f"paid {p['entry_px']}")
check(wait(lambda: p.get("sl_oid")) and p["sl_trigger"] == 80.0, "SL order placed (simulated)")
check(all(r["mode"] == "TEST-DHAN" for r in olog) and olog, "order log rows marked TEST")
t2 = dict(trade, SL=95.0); eng.on_tick(t2, 110.0, bid=109.9, ask=110.1); settle(eng)
check(p["sl_trigger"] == 95.0, "SL trail works in test mode")
eng.on_tick(t2, 94.0, bid=93.9, ask=94.1); settle(eng)
check(wait(lambda: p["state"] == "CLOSED"), f"SL hit on live price {p['state']}")
fc = eng.pop_forced_close("A1")
check(fc and fc[1] == "SL Hit (broker)", f"strategy told the SL filled {fc}")
check(round(eng.realized_rs) == round((p["exit_px"] - p["entry_px"]) * 150), f"P&L {eng.realized_rs}")

# manual test order, then mode switch refused while it is open
ok, msg, tid = eng.manual_enter(dict(inst, token="T2"), "BUY", 1, "MARKET", 0, 90.0, 0)
check(ok, f"manual test order {msg}")
mp = eng.positions[tid]
eng.broker.quote("T2", 100.0, 99.9, 100.1)
check(wait(lambda: mp["state"] == "OPEN") and mp["entry_px"] == 100.1, f"manual MARKET filled {mp['state']}")
ok, msg = eng.set_test_mode(False)
check(not ok and "open" in msg.lower(), f"no switch with a trade open: {msg}")

# restart in test mode: the open test trade carries on (not closed as 'gone from broker')
settle(eng); eng._save_state()
eng2 = mk(); eng2.connect()
q = eng2.positions[tid]
time.sleep(0.6)
check(q["state"] == "OPEN", f"restored test position still open {q['state']}")
eng2.broker.quote("T2", 89.0, 88.9, 89.1); settle(eng2)
check(wait(lambda: q["state"] == "CLOSED"), "its SL still works after the restart")
eng.positions[tid]["state"] = "CLOSED"           # the first engine is gone too

# switch to LIVE: separate state, auto off; the live adapter is the real one (blocked here)
class FakeLive:
    env_keys = []
    def __new__(cls, *a, **k):
        from brokers.paper import PaperBroker as P
        b = P(); b.is_paper = False; b.login = lambda: "LIVE1"
        return b
E.ADAPTERS["DHAN"] = FakeLive
ok, msg = eng2.set_test_mode(False)
check(ok and not eng2.test_mode and eng2.auto_trade is False, f"to LIVE {msg}")
check(eng2.state_file.endswith("order_state.json") and eng2.positions == {}, "live state is separate and empty")
ok, msg = eng2.set_test_mode(True)
check(ok and any(x["state"] == "CLOSED" for x in eng2.positions.values()), "back to TEST: today's test trades are back")
print(f"TEST MODE TESTS PASSED ({n} checks)")
