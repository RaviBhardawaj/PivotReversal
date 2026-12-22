"""Dhan execution engine (brokers/dhan_execution.py) against its paper broker. No login, no orders.
Run: python3 tests/test_dhan_execution.py"""
import os
import sys
import time
import tempfile
import logging

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from brokers import dhan_execution as X

logging.basicConfig(level=logging.CRITICAL)
TMP = tempfile.mkdtemp()


def cfg(**kw):
    base = dict(client_id="TEST", access_token="", dry_run=True, poll_interval=0.02, entry_wait_seconds=1,
                cancel_confirm_seconds=0.5, state_file=os.path.join(TMP, f"st_{time.time_ns()}.json"))
    base.update(kw)
    return X.DhanConfig(**base)


def wait(pred, t=3.0):
    end = time.time() + t
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


def trade(seg="MCX_COMM", **kw):
    base = dict(security_id="111", exchange_segment=seg, side="BUY", quantity=1, entry_order_type="MARKET",
                ref_price=100, stop_loss_points=10, target_points=20, trail_start_points=10,
                trail_step_points=2, target_trail_step_points=5)
    base.update(kw)
    return X.TradeConfig(**base)


def placed(api, otype):
    return [p for m, path, p in api.calls if m == "POST" and p and p["orderType"] == otype]


# 1. MARKET entry fills -> exactly one SL-limit (not SL-M) at entry - SL, limit 5% below
e = X.DhanExecutionEngine(cfg())
e.on_price("111", "MCX_COMM", 100)
tid = e.submit_signal(trade())
assert wait(lambda: e.trades[tid].status == "OPEN" and e.trades[tid].sl_order_id)
time.sleep(0.2)
sls = placed(e.api, "STOP_LOSS")
assert len(sls) == 1, sls
assert sls[0]["triggerPrice"] == 90.0 and sls[0]["price"] == 85.5 and sls[0]["transactionType"] == "SELL"
assert not placed(e.api, "STOP_LOSS_MARKET")
for k in ("drvExpiryDate", "tag"):
    assert k not in sls[0]
assert len(sls[0]["correlationId"]) <= 30

# 2. MCX trails: +12 -> SL moves to 94 (two 2-pt steps, original formula), modify call carries no legName
e.on_price("111", "MCX_COMM", 112)
e.drain()
assert wait(lambda: e.trades[tid].stop_price == 94.0), e.trades[tid].stop_price
mods = [p for m, path, p in e.api.calls if m == "PUT"]
assert mods and "legName" not in mods[-1] and mods[-1]["triggerPrice"] == 94.0

# 3. trailing target: best 125 (target 20 reached), retrace 5 -> SL cancelled, one MARKET exit, CLOSED
e.on_price("111", "MCX_COMM", 125)
e.on_price("111", "MCX_COMM", 120)
e.drain()
assert wait(lambda: e.trades[tid].status == "CLOSED"), e.trades[tid].status
st = e.trades[tid]
assert st.exit_reason == "Trailing target" and st.exit_price == 120
assert len(placed(e.api, "MARKET")) == 2          # entry + one exit
assert e.api.orders[st.sl_order_id]["orderStatus"] == "CANCELLED"

# 4. NIFTY (NSE_FNO): no SL trailing, no target exit; trade stays open until SL is hit
n = X.DhanExecutionEngine(cfg())
n.on_price("222", "NSE_FNO", 100)
tn = n.submit_signal(trade("NSE_FNO", security_id="222", quantity=75))
assert wait(lambda: n.trades[tn].status == "OPEN" and n.trades[tn].sl_order_id)
for px in (115, 130, 124, 110, 95):
    n.on_price("222", "NSE_FNO", px)
n.drain()
time.sleep(0.2)
assert n.trades[tn].status == "OPEN" and n.trades[tn].stop_price == 90.0
assert not [c for c in n.api.calls if c[0] == "PUT"]
n.on_price("222", "NSE_FNO", 89.5)                 # SL hit at the broker
assert wait(lambda: n.trades[tn].status == "CLOSED")
assert n.trades[tn].exit_reason == "SL hit"
# trailing can be forced on for one trade
assert X.DhanExecutionEngine.trailing_on(trade("NSE_FNO", trailing=True))
assert not X.DhanExecutionEngine.trailing_on(trade("BSE_FNO"))

# 5. LIMIT entry partly filled then timed out: cancelled, ONE SL for the filled quantity
p = X.DhanExecutionEngine(cfg())
p.on_price("333", "NSE_FNO", 101)
tp = p.submit_signal(trade("NSE_FNO", security_id="333", quantity=150, entry_order_type="LIMIT",
                           entry_limit_price=100))
oid = p.trades[tp].entry_order_id
with p.api._lock:
    p.api.orders[oid].update(orderStatus="PART_TRADED", filledQty=75, averageTradedPrice=100)
    p.api.orders[oid]["orderStatus"] = "PENDING"   # still working for the rest
assert wait(lambda: p.trades[tp].sl_order_id)
time.sleep(0.2)
with p.api._lock:
    p.api.orders[oid]["filledQty"] = 100            # more fills: SL quantity is raised, not a new SL
assert wait(lambda: p.trades[tp].filled_qty == 100)
assert wait(lambda: p.api.orders[oid]["orderStatus"] == "CANCELLED", 3)   # timeout cancel
time.sleep(0.2)
assert len(placed(p.api, "STOP_LOSS")) == 1
assert p.api.orders[p.trades[tp].sl_order_id]["quantity"] == 100
assert p.trades[tp].status == "OPEN"

# 6. unfilled LIMIT entry times out -> cancelled, FAILED, no SL; it no longer counts as open
u = X.DhanExecutionEngine(cfg(max_open_trades=1))
u.on_price("444", "NSE_FNO", 110)
tu = u.submit_signal(trade("NSE_FNO", security_id="444", entry_order_type="LIMIT", entry_limit_price=100))
assert wait(lambda: u.trades[tu].status == "FAILED")
assert not placed(u.api, "STOP_LOSS")
u.submit_signal(trade("NSE_FNO", security_id="444", entry_order_type="LIMIT", entry_limit_price=100))

# 7. SL rejected by the broker -> emergency flatten with one MARKET exit, closed
r = X.DhanExecutionEngine(cfg())
r.on_price("555", "MCX_COMM", 100)
tr = r.submit_signal(trade(security_id="555"))
assert wait(lambda: r.trades[tr].sl_order_id)
with r.api._lock:
    r.api.orders[r.trades[tr].sl_order_id]["orderStatus"] = "REJECTED"
assert wait(lambda: r.trades[tr].status == "CLOSED")
assert len(placed(r.api, "MARKET")) == 2 and r.trades[tr].exit_reason == "Emergency flatten"

# 8. SL cancel not confirmed -> no market exit (no double exit), EXIT_REVIEW
class StuckCancel(X.PaperDhan):
    def request(self, method, path, payload=None):
        if method == "DELETE" and path.endswith(self.stuck):
            self.calls.append((method, path, None))
            return {"orderStatus": "PENDING"}
        return super().request(method, path, payload)
api = StuckCancel(); api.stuck = "never"
s = X.DhanExecutionEngine(cfg(), api=api)
s.on_price("666", "MCX_COMM", 100)
ts = s.submit_signal(trade(security_id="666"))
assert wait(lambda: s.trades[ts].sl_order_id)
api.stuck = s.trades[ts].sl_order_id
assert s.exit_trade(ts)
assert s.trades[ts].status == "EXIT_REVIEW"
assert len(placed(api, "MARKET")) == 1             # only the entry

# 9. order-value cap applies to MARKET entries; a MARKET entry with no price is refused
v = X.DhanExecutionEngine(cfg(max_order_value=10000))
for bad in (trade(ref_price=200, quantity=75), trade(security_id="999", ref_price=0)):
    try:
        v.submit_signal(bad)
        raise AssertionError("should be refused")
    except RuntimeError:
        pass

# 10. restart: open trade is loaded from the state file and still managed
sf = os.path.join(TMP, "restart.json")
a = X.DhanExecutionEngine(cfg(state_file=sf))
a.on_price("777", "MCX_COMM", 100)
ta = a.submit_signal(trade(security_id="777"))
assert wait(lambda: a.trades[ta].sl_order_id)
time.sleep(0.1)
b = X.DhanExecutionEngine(cfg(state_file=sf), api=a.api)   # same broker, new process
assert b.trades[ta].status == "OPEN" and b.trades[ta].sl_order_id == a.trades[ta].sl_order_id
a.trades[ta].status = "STOPPED"                           # old process gone
b.on_price("777", "MCX_COMM", 89)
assert wait(lambda: b.trades[ta].status == "CLOSED")

# 11. live mode without credentials refuses to send anything
live = X.DhanExecutionEngine(cfg(dry_run=False, client_id="", state_file=""))
try:
    live.submit_signal(trade(security_id="888"))
    raise AssertionError("should need credentials")
except X.DhanAPIError:
    pass

print("DHAN EXECUTION TESTS PASSED")
