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
            o.update(type=order_type, price=price, trigger=trigger, qty=qty); self.match()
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
check(wait(lambda: eng.positions["C1"]["state"] == "CLOSED", 8), "Crude squared off at 23:25")   # slower on GitHub's runner

# 9. auto entry over the order-value cap is not sent
eng, b = make({"entry_type": "MARKET", "smart_execution": False, "max_order_value": 5000})
eng.set_auto(True, confirmed=True)
b.tick("999", 100.0)
eng.enter(trade("V1"), inst("999")); settle(eng)
check("V1" not in eng.positions and "cap" in eng.skipped.get("V1", "") and not b.calls, f"capped {eng.skipped}")

# 10. Edit from the dashboard: SL moves the Dhan SL order, new price for a pending manual LIMIT,
#     manual target; refusals for what can't change
eng, b = make()
b.tick("A1", 110.0)
ok, msg, tid = eng.manual_enter(inst("A1", ltp=110), "BUY", 1, "LIMIT", 100.0, sl=90.0, target=130.0); settle(eng)
p = eng.positions[tid]
check(eng.modify_position(tid, target=125)[0], "target on a pending manual entry")
ok, msg = eng.modify_position(tid, price=104.0); settle(eng)
check(ok and b.book[p["entry_oid"]]["price"] == 104.0 and p["manual_px"] == 104.0, f"entry price changed {msg}")
b.tick("A1", 103.0); eng.on_contract_tick("NIFTY", "CE", 26000, "30DEC2026", 103.0); settle(eng)
check(p["state"] == "OPEN" and wait(lambda: p["sl_oid"]), "filled at the new price, SL placed")
check(not eng.modify_position(tid, price=101.0)[0], "no price change once filled")
check(not eng.modify_position(tid, sl=105.0)[0], "SL above LTP refused")
check(not eng.modify_position(tid, sl=0)[0], "SL can't be removed")
ok, msg = eng.modify_position(tid, sl=95.5); settle(eng)
check(ok and b.book[p["sl_oid"]]["trigger"] == 95.5 and p["sl_trigger"] == 95.5, f"Dhan SL moved {msg}")
check(len(b.placed("SL")) == 1, "SL modified, not a second SL")
eng.on_contract_tick("NIFTY", "CE", 26000, "30DEC2026", 124.0); settle(eng)
check(p["state"] == "OPEN" and p["target"] == 125.0, "target changed to 125: 124 keeps it open")
eng.on_contract_tick("NIFTY", "CE", 26000, "30DEC2026", 125.0); settle(eng)
check(wait(lambda: p["state"] == "CLOSED"), "exits at the new target")
eng2, b2 = make({"entry_type": "MARKET", "smart_execution": False})
eng2.set_auto(True, confirmed=True)
b2.tick("A2", 100.0)
eng2.enter(trade("S1"), inst("A2")); settle(eng2)
q = eng2.positions["S1"]; check(wait(lambda: q["sl_oid"]), "strategy SL placed")
check(not eng2.modify_position("S1", target=130)[0], "strategy target can't be edited")
ok, msg = eng2.modify_position("S1", sl=85.0); settle(eng2)
check(ok and b2.book[q["sl_oid"]]["trigger"] == 85.0, "strategy trade's Dhan SL moved")
t = trade("S1", sl=85.0); eng2.on_tick(t, 101.0); settle(eng2)
check(b2.book[q["sl_oid"]]["trigger"] == 85.0, "strategy tick with the same SL keeps it")

# NIFTY (NFO, AJ 28 Dec "both need to work same way"): T5 closes the whole position too, Dhan SL cancelled
eng, b = make({"entry_type": "MARKET", "smart_execution": False, "lots": 4})
eng.set_auto(True, confirmed=True)
b.tick("N5", 100.0)
eng.enter(trade("N5"), inst("N5")); settle(eng)
p = eng.positions["N5"]; check(wait(lambda: p["sl_oid"]), "NIFTY 4 lots open with SL")
sl_id = p["sl_oid"]
b.tick("N5", 160.0)
check(eng.exit(dict(trade("N5"), Target_4=150.0, Target_5=160.0), "Target 5 Hit", 160.0) == "EXIT QUEUED",
      "NIFTY T5: full exit, no runner")
settle(eng, 0.6)
check(wait(lambda: p["state"] == "CLOSED") and b.pos.get("N5", 0) == 0, f"NIFTY flat at Dhan after T5 {b.pos}")
check(b.book[sl_id]["status"] == CANCELLED, "NIFTY Dhan SL cancelled, it cannot open a new position")
check("N5-T5" not in eng.positions, "no half booked / runner for NIFTY")
E.T5_FULL_CLOSE_EXCHANGES = set()     # the runner cases below: the half runner, if it is turned back on

# 11. T5 runner: 4 lots → 2 booked at T5, 2 run with the Dhan SL cut to 2 lots and moved to T4;
#     SL quantity is cut BEFORE the half is sold; runner closes at T4 by the Dhan SL
eng, b = make({"entry_type": "MARKET", "smart_execution": False, "lots": 4})
eng.set_auto(True, confirmed=True)
b.tick("R1", 100.0)
eng.enter(trade("R1"), inst("R1")); settle(eng)
p = eng.positions["R1"]; check(p["qty"] == 300 and wait(lambda: p["sl_oid"]), "4 lots open with SL")
sl_id = p["sl_oid"]
b.tick("R1", 160.0)
t = dict(trade("R1"), Target_4=150.0, Target_5=160.0)
check(eng.exit(t, "Target 5 Hit", 160.0) == "T5: HALF EXIT QUEUED", "T5 goes to the runner rule")
settle(eng, 0.6)
mods = [c for c in b.calls if c[0] == "modify" and c[1] == sl_id]
first_sell_exit = next(i for i, c in enumerate(b.calls) if c[0] == "place" and c[1] == "SELL" and c[3] != "SL")
check(mods and b.calls.index(mods[-1]) < first_sell_exit, "SL cut before the booked half is sold")
check(b.book[sl_id]["qty"] == 150 and b.book[sl_id]["trigger"] == 150.0, f"runner SL 2 lots at T4 {b.book[sl_id]}")
h = eng.positions["R1-T5"]
check(wait(lambda: h["state"] == "CLOSED") and h["filled"] == 150 and h["exit_px"] == 160.0, f"half booked {h['state']}")
check(p["state"] == "OPEN" and p["filled"] == 150 and p.get("runner"), "runner open with 2 lots")
check(b.pos.get("R1") == 150, f"Dhan holds 2 lots {b.pos}")
b.tick("R1", 180.0); eng.on_contract_tick("NIFTY", "CE", 26000, "30DEC2026", 180.0); settle(eng)
check(p["state"] == "OPEN", "runner rides past T5")
b.tick("R1", 149.0); settle(eng, 0.5)
check(wait(lambda: p["state"] == "CLOSED") and b.pos.get("R1", 0) == 0, "runner closed by the Dhan SL at T4")
check(eng.pop_forced_close("R1") is None, "forward test already closed at T5: no second close")
check(round(eng.realized_rs) == round((160 - 100) * 150 + (149 - 100) * 150), f"P&L both halves {eng.realized_rs}")
# Crude (MCX, AJ 28 Dec "close full for now"): T5 closes the whole position, the Dhan SL is cancelled first
E.T5_FULL_CLOSE_EXCHANGES = {"MCX", "NFO", "BFO", "NSE", "BSE"}
eng, b = make({"entry_type": "MARKET", "smart_execution": False, "lots": 4})
eng.set_auto(True, confirmed=True)
b.tick("M1", 100.0)
eng.enter(trade("M1"), inst("M1", exchange="MCX")); settle(eng)
p = eng.positions["M1"]; check(wait(lambda: p["sl_oid"]), "Crude 4 lots open with SL")
sl_id = p["sl_oid"]
b.tick("M1", 160.0)
check(eng.exit(dict(trade("M1"), Target_4=150.0, Target_5=160.0), "Target 5 Hit", 160.0) == "EXIT QUEUED",
      "Crude T5: full exit, no runner")
settle(eng, 0.6)
check(wait(lambda: p["state"] == "CLOSED") and b.pos.get("M1", 0) == 0, f"Crude flat at Dhan after T5 {b.pos}")
check(b.book[sl_id]["status"] == CANCELLED, "Crude Dhan SL cancelled, it cannot open a new position")
check("M1-T5" not in eng.positions, "no half booked / runner for Crude")
E.T5_FULL_CLOSE_EXCHANGES = set()
# one lot: nothing sold at T5, all runs with SL at T4
eng, b = make({"entry_type": "MARKET", "smart_execution": False, "lots": 1})
eng.set_auto(True, confirmed=True)
b.tick("R2", 100.0)
eng.enter(trade("R2"), inst("R2")); settle(eng)
p = eng.positions["R2"]; check(wait(lambda: p["sl_oid"]), "1 lot open")
b.tick("R2", 160.0); eng.exit(dict(trade("R2"), T4=150.0), "Target 5 Hit", 160.0); settle(eng)
check(p["state"] == "OPEN" and b.book[p["sl_oid"]]["trigger"] == 150.0 and len(b.placed(side="SELL")) == 1, "1 lot runs, SL at T4")
# runner off: full exit at T5 as before
eng, b = make({"entry_type": "MARKET", "smart_execution": False, "lots": 2, "t5_runner": False})
eng.set_auto(True, confirmed=True)
b.tick("R3", 100.0)
eng.enter(trade("R3"), inst("R3")); settle(eng)
p = eng.positions["R3"]; check(wait(lambda: p["sl_oid"]), "open")
b.tick("R3", 160.0); eng.exit(dict(trade("R3"), T4=150.0), "Target 5 Hit", 160.0); settle(eng)
check(wait(lambda: p["state"] == "CLOSED") and p["filled"] == 150, "runner off: all exits at T5")
E.T5_FULL_CLOSE_EXCHANGES = {"MCX", "NFO", "BFO", "NSE", "BSE"}   # the shipped rule from here on

# ── 22 Dec: mid-price entry, 1-second steps toward the ask, price cap, speed log ──
from brokers.smart_execution import smart_execution as SX
ot, px, why = SX.compute_buy_entry_price(ltp=100.0, bid=99.0, ask=101.0, signal_ep=100.0)
check(ot == "LIMIT" and px == 100.0, f"wide spread: mid price {px} {why}")
ot, px, why = SX.compute_buy_entry_price(ltp=100.0, bid=100.0, ask=100.4, signal_ep=100.0)
check(px == 100.2, f"tight spread now also starts at the mid, not the ask {px}")
ot, px, why = SX.compute_buy_entry_price(ltp=100.0, bid=100.0, ask=100.05, signal_ep=100.0)
check(px == 100.05, f"one-tick spread: mid rounds to the ask (fills at once) {px}")

eng, b = make()                                   # defaults: SMART_LIMIT, 1 s steps, 2% cap
check(eng.settings["entry_type"] == "SMART_LIMIT" and eng.settings["chase_after_s"] == 1
      and eng.settings["entry_cap_pct"] == 2.0, f"defaults {eng.settings['chase_after_s']} {eng.settings['entry_cap_pct']}")
eng.set_auto(True, confirmed=True)
b.tick("M1", 101.0)                               # sellers at 101, nobody sells at the mid
eng.enter(dict(trade("M1"), Bid=99.0, Ask=101.0), inst("M1")); settle(eng, 0.1)
p = eng.positions["M1"]
check(b.calls[0][:5] == ("place", "BUY", 75, "LIMIT", 100.0), f"first price is the mid {b.calls[0]}")
p["bid"], p["ask"] = 99.0, 101.0
check(wait(lambda: any(c[0] == "modify" for c in b.calls), 2.5), "stepped after ~1 s")
m = [c for c in b.calls if c[0] == "modify"][0]
check(m[2] == "LIMIT" and m[3] == 100.5, f"step 1: half way to the ask {m}")
check(wait(lambda: p["state"] == "OPEN", 3), "filled at the ask on the next step")
mods = [c[3] for c in b.calls if c[0] == "modify" and c[1] == p["entry_oid"]]
check(mods == sorted(mods) and max(mods) <= 101.0, f"steps only go up and never past the ask {mods}")
check(p["entry_px"] == 101.0 and p["slip"] == 1.0, f"paid 101 = +1.00 vs signal {p['entry_px']} {p.get('slip')}")
check(isinstance(p.get("send_ms"), int) and isinstance(p.get("fill_ms"), int) and p["fill_ms"] < 3000,
      f"speed log {p.get('send_ms')} {p.get('fill_ms')}")
row = [r for r in eng.positions_view() if r["id"] == "M1"][0]
check(row["fill_ms"] == p["fill_ms"] and row["slip"] == 1.0, "dashboard gets the speed numbers")
fill_rec = [r for r in eng.order_log if r.get("status") == "FILLED"] if hasattr(eng, "order_log") else []
# fills at the mid right away when someone sells there
eng, b = make()
eng.set_auto(True, confirmed=True)
b.tick("M2", 100.0)
eng.enter(dict(trade("M2"), Bid=99.0, Ask=101.0), inst("M2")); settle(eng)
p = eng.positions["M2"]
check(p["state"] == "OPEN" and p["entry_px"] == 100.0 and not any(c[0] == "modify" for c in b.calls), "filled at the mid, no step")

# cap: price at order time 100, ask runs to 105 → steps stop at 102, entry cancelled, nothing bought
eng, b = make()
eng.set_auto(True, confirmed=True)
b.tick("M3", 105.0)
eng.enter(dict(trade("M3"), Bid=99.9, Ask=100.1), inst("M3")); settle(eng, 0.1)
p = eng.positions["M3"]; p["bid"], p["ask"] = 104.9, 105.1
check(wait(lambda: p["state"] == "FAILED", 7), f"cancelled when the price ran past the cap {p['state']}")
mods = [c for c in b.calls if c[0] == "modify"]
check(mods and all(c[2] == "LIMIT" and c[3] <= 102.0 for c in mods), f"never above the cap 102 {mods}")
check(not any(c[2] == "MARKET" for c in mods) and b.pos.get("M3", 0) == 0, "no MARKET order, nothing bought")
check(eng.pop_forced_close("M3") == (100.0, "Not filled (price cap)") and "cap" in p["note"], f"reason shown {p['note']}")
# a gap past the level (9 Nov rule) is still taken: cap counts from the price when the order went out
eng, b = make()
eng.set_auto(True, confirmed=True)
b.tick("M4", 103.5)
eng.enter(dict(trade("M4"), Bid=102.5, Ask=103.5), inst("M4")); settle(eng, 0.1)
p = eng.positions["M4"]
check(eng._entry_cap(p) == 105.05, f"cap from the order-time price 103 +2% {eng._entry_cap(p)}")
check(wait(lambda: p["state"] == "OPEN", 4) and p["entry_px"] == 103.5, f"gap entry filled {p['state']}")
# partly filled when the cap is hit: the filled part stays open with its SL
eng, b = make({"lots": 2})
eng.set_auto(True, confirmed=True)
b.tick("M5", 110.0)                               # away from the mid 100: rests unfilled
eng.enter(dict(trade("M5"), Bid=99.9, Ask=100.1), inst("M5")); settle(eng, 0.1)
p = eng.positions["M5"]; o = b.book[p["entry_oid"]]
check(o["status"] == PENDING, "M5 resting")
with b.lock:
    o["filled"], o["avg"] = 75, 100.0                 # 1 of 2 lots filled, then the price runs
    b.pos["M5"] = 75
p["bid"], p["ask"] = 109.9, 110.1
check(wait(lambda: p["state"] != "OPENING", 7), "decided")
check(p["state"] == "OPEN" and p["filled"] == 75, f"part fill kept {p['state']} {p['filled']}")
check(wait(lambda: p.get("sl_oid"), 2), "SL placed for the part fill")

# live order updates: a push from Dhan wakes the monitor at once
eng, b = make({"entry_type": "MARKET", "smart_execution": False})
eng.poll_s = 30                                   # polling alone would take 30 s
time.sleep(0.2)
eng.set_auto(True, confirmed=True)
eng.enter(trade("W1"), inst("W1")); settle(eng, 0.1)
p = eng.positions["W1"]
check(p["state"] == "OPENING", "MARKET waits (no price yet)")
b.tick("W1", 100.0)
t0 = time.time(); eng.on_order_update({"orderNo": p["entry_oid"], "status": "TRADED"})
check(wait(lambda: p["state"] == "OPEN", 2) and time.time() - t0 < 1.0, f"fill seen right after the push {time.time() - t0:.2f}s")
check(eng.ws_updates == 1, "push counted")

# keep-alive: one cheap call while flat in market hours, none at night
class KA(FakeDhan):
    pings = 0
    def keepalive(self):
        KA.pings += 1; return 1.0
    warmed = 0
    def warm(self):
        KA.warmed += 1
BRK.clear()
class F2:
    env_keys = []
    def __new__(cls, creds, log=print, **kw):
        return BRK.setdefault("b", KA(creds, log))
E.ADAPTERS["DHAN"] = F2
tmp = tempfile.mkdtemp()
clk = Clock()
eng = E.OrderEngine(tmp, log=lambda *a: None, alert=lambda *a: None, clock=clk, start_threads=False)
eng.connect()
check(KA.warmed == 1, "contract list loaded at connect")
eng.keepalive_s = 0; eng._keepalive(); eng._keepalive()
check(KA.pings == 2, f"keep-alive calls {KA.pings}")
check(getattr(eng, "_ready_day", None) == eng._today(), "morning readiness check done (token + funds)")
clk.t = datetime(2026, 12, 22, 23, 50); eng._keepalive()
check(KA.pings == 2, "no keep-alive after 23:30")
E.ADAPTERS["DHAN"] = make.__globals__["E"].ADAPTERS["DHAN"]

print(f"DHAN ORDER TESTS PASSED ({n} checks)")
