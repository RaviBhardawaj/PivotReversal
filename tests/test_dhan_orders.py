"""Dhan-only order engine: manual LIMIT / MARKET entries, manual and auto exits, SL safety.
Simulated broker, no login, no orders. Run: python3 tests/test_dhan_orders.py"""
import sys, os, time, json, tempfile, threading
from datetime import datetime
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from brokers import engine as E
from brokers.base import BrokerAdapter, BrokerError, OrderStatus, FILLED, PENDING, REJECTED, CANCELLED


class FakeDhan(BrokerAdapter):
    name = "DHAN"
    env_keys = []
    def __init__(self, creds, log=print, **kw):
        super().__init__(creds, log)
        self.ltp, self.book, self.pos, self.n, self.calls = {}, {}, {}, 0, []
        self.cancel_mode = "ok"          # ok | ignore (SL stays live) | delay (takes effect later)
        self.lock = threading.RLock()
    def login(self): return "DHAN1"
    def funds(self): return 100000.0
    def resolve(self, inst):
        o = dict(inst); o["inst_id"] = str(inst["token"]); o["segment"] = "NSE_FNO"; return o
    def _fill(self, o, px):
        o["status"] = FILLED; o["avg"] = px; o["filled"] = o["qty"]
        self.pos[o["iid"]] = self.pos.get(o["iid"], 0) + (1 if o["side"] == "BUY" else -1) * o["qty"]
    def place(self, inst, side, qty, order_type, price=0.0, trigger=0.0, product="INTRADAY", tag=""):
        with self.lock:
            self.calls.append(("place", side, qty, order_type, price, trigger))
            self.n += 1; oid = f"O{self.n}"
            self.book[oid] = dict(oid=oid, iid=inst["inst_id"], side=side, qty=qty, type=order_type, price=price,
                                  trigger=trigger, status=PENDING, avg=0, filled=0, tag=tag, msg="")
            self.match()
            return oid
    def modify(self, order_id, inst, side, qty, order_type, price=0.0, trigger=0.0, product="INTRADAY", tag=""):
        with self.lock:
            self.calls.append(("modify", order_id, order_type, price, trigger))
            o = self.book[order_id]
            if o["status"] != PENDING: raise BrokerError("order not open")
            o.update(type=order_type, price=price, trigger=trigger); self.match()
    def cancel(self, order_id, inst=None, tag=""):
        with self.lock:
            self.calls.append(("cancel", order_id))
            o = self.book[order_id]
            if o["status"] != PENDING: raise BrokerError("order not open")
            if self.cancel_mode == "ok":
                o["status"] = CANCELLED
            elif self.cancel_mode == "delay":
                threading.Timer(0.6, lambda: o.update(status=CANCELLED)).start()
    def match(self):
        with self.lock:
            for o in self.book.values():
                if o["status"] != PENDING: continue
                px = self.ltp.get(o["iid"], 0)
                if not px: continue
                if o["type"] == "MARKET": self._fill(o, px)
                elif o["type"] == "LIMIT":
                    if (o["side"] == "BUY" and px <= o["price"]) or (o["side"] == "SELL" and px >= o["price"]): self._fill(o, px)
                elif o["type"] == "SL":
                    if (o["side"] == "SELL" and px <= o["trigger"]) or (o["side"] == "BUY" and px >= o["trigger"]): self._fill(o, px)
    def tick(self, iid, px):
        self.ltp[iid] = px; self.match()
    def orders(self):
        with self.lock:
            return {k: OrderStatus(k, o["status"], o["avg"], o["filled"], o["msg"], o["tag"]) for k, o in self.book.items()}
    def positions(self):
        return {k: v for k, v in self.pos.items() if v}
    def placed(self, otype=None, side=None):
        return [c for c in self.calls if c[0] == "place" and (otype is None or c[3] == otype) and (side is None or c[1] == side)]


class Clock:
    def __init__(self, t=datetime(2026, 12, 22, 10, 0, 0)): self.t = t
    def __call__(self): return self.t


BRK = {}
def make(settings=None, clock=None):
    BRK.clear()
    class F:
        env_keys = []
        def __new__(cls, creds, log=print, **kw):
            return BRK.setdefault("b", FakeDhan(creds, log))
    E.ADAPTERS["DHAN"] = F
    tmp = tempfile.mkdtemp()
    if settings:
        json.dump(settings, open(os.path.join(tmp, "order_settings.json"), "w"))
    logs, alerts = [], []
    eng = E.OrderEngine(tmp, log=logs.append, alert=lambda t, m: alerts.append(t), clock=clock or Clock(),
                        poll_s=0.05, reconcile_s=0.2)
    eng.cancel_wait_s = 0.3
    eng._logs, eng._alerts = logs, alerts
    ok, msg = eng.connect()
    assert ok, msg
    return eng, BRK["b"]


def settle(eng, s=0.3):
    time.sleep(s); eng._jobs.join(); time.sleep(0.15); eng._jobs.join()


def wait(pred, t=4.0):
    end = time.time() + t
    while time.time() < end:
        if pred(): return True
        time.sleep(0.02)
    return pred()


def inst(tok="111", lot=75, exchange="NFO", ltp=0.0):
    return {"symbol": "NIFTY", "exchange": exchange, "token": tok, "tsym": f"NIFTY{tok}CE", "expiry": "30DEC2026",
            "strike": 26000, "opt_type": "CE", "lot_size": lot, "ltp": ltp}


def trade(tid, px=100.0, sl=80.0):
    return {"Trade_ID": tid, "Action": "BUY", "Timeframe": "15M Intraday", "Entry_Price": px, "SL": sl}


n = 0
def check(cond, msg):
    global n
    if not cond: raise AssertionError(msg)
    n += 1

# 1. Dhan only: no Angel / XTS orders, no fallback, an old saved "ANGEL" setting becomes Dhan
check(set(E.ADAPTERS) == {"DHAN"}, f"order brokers {set(E.ADAPTERS)}")
check(E.DEFAULT_SETTINGS["broker"] == "DHAN", "default broker Dhan")
eng, b = make({"broker": "ANGEL"})
check(eng.settings["broker"] == "DHAN" and eng.broker_name == "DHAN", "saved ANGEL setting → Dhan")
ok, msg = eng.connect("ANGEL")
check(not ok and "Dhan only" in msg, f"Angel refused: {msg}")

# 2. manual LIMIT entry with AUTO-TRADE off: rests at its price (never chased), SL at broker on fill,
#    target exit from the tick feed; P&L booked
eng, b = make({"chase_after_s": 0.2})
check(not eng.auto_trade, "auto off")
b.tick("111", 104.0)
ok, msg, tid = eng.manual_enter(inst(ltp=104), "BUY", 2, "LIMIT", 100.0, sl=90.0, target=115.0)
check(ok and tid, f"manual accepted: {msg}")
settle(eng, 0.8)
p = eng.positions[tid]
check(b.placed("LIMIT") == [("place", "BUY", 150, "LIMIT", 100.0, 0.0)], f"limit at the given price {b.calls}")
check(p["state"] == "OPENING" and not [c for c in b.calls if c[0] == "modify"], "unfilled limit is not chased")
b.tick("111", 99.5); settle(eng)
check(p["state"] == "OPEN" and p["entry_px"] == 99.5, f"filled {p['state']} {p['entry_px']}")
check(wait(lambda: p["sl_oid"]) and b.book[p["sl_oid"]]["trigger"] == 90.0, "broker SL at the given SL")
eng.on_contract_tick("NIFTY", "CE", 26000, "30DEC2026", 110.0); settle(eng)
check(p["state"] == "OPEN", "below target: still open")
b.tick("111", 115.5)
eng.on_contract_tick("NIFTY", "CE", 26000, "30DEC2026", 115.5); settle(eng)
check(wait(lambda: p["state"] == "CLOSED"), f"target exit {p['state']}")
check(b.book[p["sl_oid"] or "O2"]["status"] == CANCELLED, "SL cancelled before the exit")
check(len(b.placed(side="SELL")) == 2, "one SL + one exit SELL only")
check(p["exit_reason"] == "Target hit (manual)" and round(eng.realized_rs) == round((115.5 - 99.5) * 150), f"pnl {eng.realized_rs}")
check(eng.pop_forced_close(tid) is None, "manual trade has no forward-test close")

# 3. manual MARKET entry; checks refuse bad orders
eng, b = make({"max_order_value": 20000})
b.tick("222", 120.0)
ok, msg, _ = eng.manual_enter(inst("222", ltp=120), "SELL", 1, "MARKET")
check(not ok and "buying only" in msg, msg)
ok, msg, _ = eng.manual_enter(inst("222", ltp=120), "BUY", 1, "MARKET", sl=125)
check(not ok and "wrong side" in msg, msg)
ok, msg, _ = eng.manual_enter(inst("222", ltp=120), "BUY", 1, "LIMIT", 0)
check(not ok and "limit price" in msg, msg)
ok, msg, _ = eng.manual_enter(inst("222", ltp=120), "BUY", 3, "MARKET")
check(not ok and "cap" in msg, f"order value cap: {msg}")
ok, msg, tid = eng.manual_enter(inst("222", ltp=120), "BUY", 1, "MARKET", sl=100)
check(ok, msg)
settle(eng)
p = eng.positions[tid]
check(p["state"] == "OPEN" and b.placed("MARKET")[0][2] == 75 and p["entry_px"] == 120.0, f"market fill {p}")
view = eng.positions_view()
check(view and view[0]["id"] == tid and view[0]["source"] == "Manual" and view[0]["can_exit"], f"view {view}")

# 4. manual exit of a STRATEGY trade: SL cancelled, one exit, forward test told "Manual exit"
eng, b = make({"entry_type": "MARKET", "smart_execution": False})
eng.set_auto(True, confirmed=True)
b.tick("333", 100.0)
eng.enter(trade("T1"), inst("333")); settle(eng)
p = eng.positions["T1"]
check(p["state"] == "OPEN" and wait(lambda: p["sl_oid"]), "auto trade open with SL")
ok, msg = eng.exit_position("T1"); settle(eng)
check(ok and wait(lambda: p["state"] == "CLOSED"), f"manual exit closed {p['state']}")
check(eng.pop_forced_close("T1") == (100.0, "Manual exit"), "forward test closes it as Manual exit")
check(len(b.placed(side="SELL")) == 2, "SL + one exit")
ok, msg = eng.exit_position("T1")
check(not ok, "second exit refused")

# 5. manual exit of a PENDING manual LIMIT entry: just cancelled, nothing sold
eng, b = make()
b.tick("444", 110.0)
ok, msg, tid = eng.manual_enter(inst("444", ltp=110), "BUY", 1, "LIMIT", 100.0, sl=90); settle(eng)
eng.exit_position(tid); settle(eng)
p = eng.positions[tid]
check(p["state"] == "CLOSED" and not b.placed(side="SELL"), "pending entry cancelled, no sell")

# 6. exit waits for Dhan to confirm the SL cancel: never two SELLs
eng, b = make({"entry_type": "MARKET", "smart_execution": False})
eng.set_auto(True, confirmed=True)
b.tick("555", 100.0)
eng.enter(trade("T6"), inst("555")); settle(eng)
p = eng.positions["T6"]; check(wait(lambda: p["sl_oid"]), "SL placed")
b.cancel_mode = "ignore"                         # Dhan never confirms
eng.exit(trade("T6"), "Target 1 Hit", 120.0); settle(eng, 2.0)
check(len(b.placed(side="SELL")) == 1, f"exit held while SL still live {b.placed(side='SELL')}")
check(p["state"] == "CLOSING" and "not confirmed" in p["note"] and eng._alerts, f"alerted {p['note']}")
eng, b = make({"entry_type": "MARKET", "smart_execution": False})
eng.set_auto(True, confirmed=True)
b.tick("556", 100.0)
eng.enter(trade("T7"), inst("556")); settle(eng)
p = eng.positions["T7"]; check(wait(lambda: p["sl_oid"]), "SL placed")
b.cancel_mode = "delay"                          # confirmed a moment later
eng.exit(trade("T7"), "Target 1 Hit", 120.0); settle(eng, 1.5)
check(wait(lambda: p["exit_oid"]) and len(b.placed(side="SELL")) == 2, "exit sent once the cancel is confirmed")

# 7. SL rejected at Dhan: placed again once while the position is held; not when it is gone
eng, b = make({"entry_type": "MARKET", "smart_execution": False})
eng.set_auto(True, confirmed=True)
b.tick("666", 100.0)
eng.enter(trade("T8"), inst("666")); settle(eng)
p = eng.positions["T8"]; check(wait(lambda: p["sl_oid"]), "SL placed")
b.book[p["sl_oid"]]["status"] = REJECTED
check(wait(lambda: len(b.placed("SL")) == 2 and p["sl_oid"] and b.book[p["sl_oid"]]["status"] == PENDING), "SL re-placed once")
b.book[p["sl_oid"]]["status"] = CANCELLED; settle(eng, 0.6)
check(len(b.placed("SL")) == 2, "only one re-place")
eng, b = make({"entry_type": "MARKET", "smart_execution": False})
eng.set_auto(True, confirmed=True)
b.tick("667", 100.0)
eng.enter(trade("T9"), inst("667")); settle(eng)
p = eng.positions["T9"]; check(wait(lambda: p["sl_oid"]), "SL placed")
b.pos.clear(); b.book[p["sl_oid"]]["status"] = CANCELLED     # closed in the Dhan app (SL cancelled with it)
check(wait(lambda: p["state"] == "CLOSED"), "closed at broker noticed")
check(len(b.placed("SL")) == 1, "no SL re-placed for a position that is gone")
check(eng.pop_forced_close("T9")[1] == "Closed at broker", "forward test closes it")

# 8. safety-net square-off by contract: Crude (MCX) not at 15:00, NIFTY at 15:00
clk = Clock(datetime(2026, 12, 22, 14, 0, 0))
eng, b = make({"entry_type": "MARKET", "smart_execution": False}, clock=clk)
eng.set_auto(True, confirmed=True)
b.tick("777", 100.0); b.tick("888", 100.0)
eng.enter(trade("N1"), inst("777")); eng.enter(trade("C1"), inst("888", lot=100, exchange="MCX")); settle(eng)
check(eng.positions["N1"]["state"] == "OPEN" and eng.positions["C1"]["state"] == "OPEN", "both open")
clk.t = datetime(2026, 12, 22, 15, 1, 0); settle(eng, 0.5)
check(eng.positions["N1"]["state"] == "CLOSED", "NIFTY squared off at 15:00")
check(eng.positions["C1"]["state"] == "OPEN", "Crude still open after 15:00")
clk.t = datetime(2026, 12, 22, 23, 26, 0); settle(eng, 0.5)
check(eng.positions["C1"]["state"] == "CLOSED", "Crude squared off at 23:25")

# 9. auto entry over the order-value cap is not sent
eng, b = make({"entry_type": "MARKET", "smart_execution": False, "max_order_value": 5000})
eng.set_auto(True, confirmed=True)
b.tick("999", 100.0)
eng.enter(trade("V1"), inst("999")); settle(eng)
check("V1" not in eng.positions and "cap" in eng.skipped.get("V1", "") and not b.calls, f"capped {eng.skipped}")

print(f"DHAN ORDER TESTS PASSED ({n} checks)")
