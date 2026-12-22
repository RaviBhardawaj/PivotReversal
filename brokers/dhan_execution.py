"""
Dhan Options Execution & Trade Management Engine
=================================================
Markets: NSE_FNO, BSE_FNO, MCX_COMM
Entry: MARKET / LIMIT
Protection: broker-side stop-loss order (SL-limit by default; see SL ORDER TYPE below)
Targets: profit target that becomes a trailing-retracement exit, managed from live ticks

Merged into the Pivot Reversal app as a stand-alone module. It is NOT wired into the app's
auto-trading (brokers/engine.py OrderEngine stays the only thing that sends orders from the
strategy), so the two never send duplicate orders for the same signal.

IMPORTANT:
- Starts with DRY_RUN=true. In dry run every order goes to a built-in paper broker that fills
  MARKET/LIMIT orders and triggers SL orders from the prices given to on_price(), so the whole
  trade lifecycle (entry, SL, trailing, target exit) can be checked without the broker.
- The scanner calls submit_signal() and feeds live prices with on_price(). This module does not
  fetch market data itself.
- Keep this process running while trades are active. Trades are saved to a state file and resumed
  after a restart; reconcile_all() returns the broker's positions and orders for review.
- Dhan order APIs may need a whitelisted static IP. Check the current Dhan docs.
- This is an execution framework, not a profitability guarantee.

APP RULES KEPT
- Trailing (SL trail and the trailing target exit) is on only for MCX (Crude). NIFTY / SENSEX
  options (NSE_FNO / BSE_FNO) keep their SL where it was placed until it is hit, the same rule as
  TRAIL_SL_EXCHANGES in Options-angel_live-ok.py. TradeConfig.trailing=True/False overrides it.

SL ORDER TYPE
- NSE blocked SL-M (stop-loss market) for index options in Sept 2021 and BSE discontinued SL-M,
  so the protective order defaults to STOP_LOSS (SL-limit) with its limit price
  sl_limit_gap_pct beyond the trigger, the same as the app's engine. DHAN_SL_ORDER_TYPE=
  STOP_LOSS_MARKET in .env switches to SL-M where the exchange allows it.

Changes from the pasted version (all covered by tests/test_dhan_execution.py)
- One protective SL per trade: a partial fill places the SL once and later fills raise its
  quantity, instead of placing a new SL on every poll.
- An entry that times out is cancelled and then re-read, so the SL matches the real fill.
- Emergency flatten sends a market exit only after the SL is confirmed cancelled (no double exit).
- Exit orders are watched until filled: EXIT_PENDING becomes CLOSED and stops counting towards
  max_open_trades.
- max_order_value is checked for MARKET entries too (from ref_price or the last tick).
- Broker calls from on_price() run on a worker thread, never on the scanner's tick thread.
- Modify payload uses Dhan v2 fields (no BO/CO legName); place payload drops fields v2 does not
  take (drvExpiryDate, drvStrikePrice, drvOptionType, tag); the tag goes in correlationId.
- logging.basicConfig is no longer called on import, so the app's own logging is untouched.
- target_trail_start_points was never used and is removed; the trailing target starts at
  target_points and exits on a retracement of target_trail_step_points from the best price.
"""

from __future__ import annotations

import os
import json
import time
import uuid
import queue
import logging
import threading
from dataclasses import dataclass, field, asdict, fields
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional, Dict, Any

import requests

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:          # python-dotenv is in requirements.txt; tolerate its absence
    pass

log = logging.getLogger("DhanExecution")


def _env_bool(key: str, default: str) -> bool:
    return (os.getenv(key, default) or default).strip().lower() in ("1", "true", "yes", "on")


# ------------------------- Configuration -------------------------

@dataclass
class DhanConfig:
    client_id: str = field(default_factory=lambda: os.getenv("DHAN_CLIENT_ID", ""))
    access_token: str = field(default_factory=lambda: os.getenv("DHAN_ACCESS_TOKEN", ""))
    base_url: str = field(default_factory=lambda: os.getenv("DHAN_API_BASE", "https://api.dhan.co/v2"))
    dry_run: bool = field(default_factory=lambda: _env_bool("DRY_RUN", "true"))
    sl_order_type: str = field(default_factory=lambda: os.getenv("DHAN_SL_ORDER_TYPE", "STOP_LOSS").upper())
    sl_limit_gap_pct: float = 5.0          # SL-limit price this far beyond the trigger
    request_timeout: int = 8
    poll_interval: float = 1.0
    entry_wait_seconds: int = 30
    cancel_confirm_seconds: float = 5.0
    max_open_trades: int = 5
    max_order_value: float = 500000.0
    tag_prefix: str = "OPTSCN"
    state_file: str = field(default_factory=lambda: os.getenv("DHAN_EXEC_STATE", "dhan_execution_state.json"))


EXCHANGE_SEGMENTS = {"NSE_FNO", "BSE_FNO", "MCX_COMM"}
TRAILING_SEGMENTS = {"MCX_COMM"}         # app rule: only Crude trails; NIFTY keeps its SL
SIDES = {"BUY", "SELL"}
ENTRY_TYPES = {"MARKET", "LIMIT"}
SL_TYPES = {"STOP_LOSS", "STOP_LOSS_MARKET"}
DONE = {"TRADED"}
DEAD = {"REJECTED", "CANCELLED", "EXPIRED"}
LIVE_STATES = {"ENTRY_PENDING", "OPEN", "EXIT_PENDING"}


class DhanAPIError(RuntimeError):
    pass


def _order_fields(order: Any):
    """(status, filled_qty, avg_price) from a Dhan order record (dict, or list of one)."""
    if isinstance(order, dict) and isinstance(order.get("data"), (dict, list)):
        order = order["data"]
    if isinstance(order, list):
        order = order[0] if order else {}
    if not isinstance(order, dict):
        order = {}
    status = str(order.get("orderStatus") or order.get("status") or "").upper()
    filled = int(float(order.get("filledQty") or order.get("filledQuantity") or 0))
    avg = float(order.get("averageTradedPrice") or order.get("avgTradedPrice") or 0)
    return status, filled, avg


# ------------------------- Broker access -------------------------

class DhanREST:
    """Small REST adapter for the Dhan v2 API with the supplied access token."""

    def __init__(self, config: DhanConfig):
        self.cfg = config
        self.session = requests.Session()
        self.session.headers.update({
            "access-token": self.cfg.access_token,
            "client-id": self.cfg.client_id,
            "Content-Type": "application/json",
            "Accept": "application/json",
        })

    def request(self, method: str, path: str, payload: Optional[dict] = None):
        if not self.cfg.client_id or not self.cfg.access_token:
            raise DhanAPIError("Missing DHAN_CLIENT_ID or DHAN_ACCESS_TOKEN in environment.")
        url = self.cfg.base_url.rstrip("/") + path
        try:
            response = self.session.request(method, url, json=payload, timeout=self.cfg.request_timeout)
        except requests.RequestException as exc:
            raise DhanAPIError(f"Dhan network error: {exc}") from exc
        try:
            body = response.json() if response.content else {}
        except ValueError:
            body = {"raw": response.text}
        if not response.ok:
            raise DhanAPIError(f"Dhan HTTP {response.status_code}: {body}")
        if isinstance(body, dict) and str(body.get("status", "")).lower() == "failure":
            raise DhanAPIError(f"Dhan rejected request: {body}")
        return body

    def place(self, payload: dict):
        return self.request("POST", "/orders", payload)

    def get_order(self, order_id: str):
        return self.request("GET", f"/orders/{order_id}")

    def modify(self, order_id: str, payload: dict):
        return self.request("PUT", f"/orders/{order_id}", payload)

    def cancel(self, order_id: str):
        return self.request("DELETE", f"/orders/{order_id}")

    def order_book(self):
        return self.request("GET", "/orders")

    def positions(self):
        return self.request("GET", "/positions")


class AppDhanREST(DhanREST):
    """Uses the app's DhanAdapter (brokers/dhan.py) for the HTTP calls, so its PIN + TOTP token
    refresh, shared token and DH-904 rate-limit retries apply here too."""

    def __init__(self, config: DhanConfig, adapter):
        self.cfg = config
        self.adapter = adapter

    def request(self, method, path, payload=None):
        try:
            return self.adapter._req(method, path, payload)
        except Exception as exc:
            raise DhanAPIError(str(exc)) from exc


class PaperDhan:
    """Dry-run broker. Keeps an order book; MARKET fills at the last price, LIMIT when the price
    reaches it, SL / SL-M when the trigger is crossed. Prices come from on_price()."""

    def __init__(self):
        self.ltp: Dict[str, float] = {}
        self.orders: Dict[str, dict] = {}
        self.calls = []
        self.fill_market = True          # tests can hold MARKET fills
        self._lock = threading.RLock()

    def _key(self, o):
        return f"{o['exchangeSegment']}:{o['securityId']}"

    def on_price(self, segment, security_id, ltp):
        with self._lock:
            self.ltp[f"{segment}:{security_id}"] = float(ltp)
            for o in self.orders.values():
                if o["orderStatus"] in ("PENDING", "TRIGGERED") and self._key(o) == f"{segment}:{security_id}":
                    self._try_fill(o)

    def _try_fill(self, o):
        px = self.ltp.get(self._key(o))
        if not px:
            return
        buy = o["transactionType"] == "BUY"
        t = o["orderType"]
        if t in SL_TYPES and o["orderStatus"] == "PENDING":
            trig = float(o["triggerPrice"])
            if (buy and px >= trig) or (not buy and px <= trig):
                o["orderStatus"] = "TRIGGERED"
            else:
                return
        if t in ("MARKET", "STOP_LOSS_MARKET"):
            if t == "MARKET" and not self.fill_market:
                return
            fill = px
        else:
            lim = float(o["price"])
            if (buy and px > lim) or (not buy and px < lim):
                return
            fill = min(px, lim) if buy else max(px, lim)
        o.update(orderStatus="TRADED", filledQty=o["quantity"], averageTradedPrice=round(fill, 2))

    def request(self, method, path, payload=None):
        with self._lock:
            self.calls.append((method, path, dict(payload) if payload else None))
            parts = path.strip("/").split("/")
            if method == "POST" and path == "/orders":
                oid = "DRY-" + uuid.uuid4().hex[:10]
                o = dict(payload, orderId=oid, orderStatus="PENDING", filledQty=0, averageTradedPrice=0)
                self.orders[oid] = o
                self._try_fill(o)
                return {"orderId": oid, "orderStatus": "TRANSIT"}
            if method == "GET" and path == "/orders":
                return [dict(o) for o in self.orders.values()]
            if method == "GET" and path == "/positions":
                return []
            if len(parts) == 2 and parts[0] == "orders":
                o = self.orders.get(parts[1])
                if o is None:
                    raise DhanAPIError(f"Unknown order {parts[1]}")
                if method == "GET":
                    return dict(o)
                if method == "DELETE":
                    if o["orderStatus"] in ("PENDING", "TRIGGERED"):
                        o["orderStatus"] = "CANCELLED"
                    return {"orderId": o["orderId"], "orderStatus": o["orderStatus"]}
                if method == "PUT":
                    if o["orderStatus"] not in ("PENDING", "TRIGGERED"):
                        raise DhanAPIError(f"Order {o['orderId']} is {o['orderStatus']}")
                    for k in ("orderType", "quantity", "price", "triggerPrice"):
                        if k in payload:
                            o[k] = payload[k]
                    self._try_fill(o)
                    return {"orderId": o["orderId"], "orderStatus": o["orderStatus"]}
        raise DhanAPIError(f"Paper broker: unsupported {method} {path}")

    place = lambda self, p: self.request("POST", "/orders", p)
    get_order = lambda self, oid: self.request("GET", f"/orders/{oid}")
    modify = lambda self, oid, p: self.request("PUT", f"/orders/{oid}", p)
    cancel = lambda self, oid: self.request("DELETE", f"/orders/{oid}")
    order_book = lambda self: self.request("GET", "/orders")
    positions = lambda self: self.request("GET", "/positions")


# ------------------------- Trades -------------------------

@dataclass
class TradeConfig:
    security_id: str
    exchange_segment: str
    side: str                          # BUY or SELL (entry direction)
    quantity: int                      # NSE/BSE: units (lot multiple). MCX: as Dhan expects it
    product_type: str = "INTRADAY"     # INTRADAY or MARGIN; confirm instrument eligibility
    entry_order_type: str = "MARKET"   # MARKET or LIMIT
    entry_limit_price: float = 0.0
    ref_price: float = 0.0             # expected price for a MARKET entry (order-value check)
    stop_loss_points: float = 10.0     # absolute option premium points
    target_points: float = 20.0        # trailing target activates here
    trail_start_points: float = 10.0
    trail_step_points: float = 2.0
    target_trail_step_points: float = 5.0
    tick_size: float = 0.05
    trailing: Optional[bool] = None    # None = app rule (MCX only); True/False to override
    tag: str = "scanner"


@dataclass
class TradeState:
    trade_id: str
    cfg: TradeConfig
    entry_order_id: str = ""
    sl_order_id: str = ""
    exit_order_id: str = ""
    entry_price: float = 0.0
    filled_qty: int = 0
    remaining_qty: int = 0
    stop_price: float = 0.0
    target_price: float = 0.0
    best_price: float = 0.0
    exit_price: float = 0.0
    exit_reason: str = ""
    status: str = "ENTRY_PENDING"
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def to_dict(self):
        d = {f.name: getattr(self, f.name) for f in fields(self) if f.name not in ("lock", "cfg")}
        d["cfg"] = asdict(self.cfg)
        return d

    @classmethod
    def from_dict(cls, d):
        d = dict(d)
        cfg_keys = {f.name for f in fields(TradeConfig)}
        cfg = TradeConfig(**{k: v for k, v in d.pop("cfg").items() if k in cfg_keys})
        keys = {f.name for f in fields(cls)} - {"lock", "cfg"}
        return cls(cfg=cfg, **{k: v for k, v in d.items() if k in keys})


class DhanExecutionEngine:
    """
    Scanner integration:
        engine = DhanExecutionEngine()
        engine.reconcile_all()                               # after every start: review broker state
        trade_id = engine.submit_signal(TradeConfig(...))
        engine.on_price(security_id, exchange_segment, ltp)  # call on each live tick
    """

    def __init__(self, config: Optional[DhanConfig] = None, api=None, start_threads: bool = True):
        self.cfg = config or DhanConfig()
        if self.cfg.sl_order_type not in SL_TYPES:
            raise ValueError(f"sl_order_type must be one of {sorted(SL_TYPES)}")
        self.api = api or (PaperDhan() if self.cfg.dry_run else DhanREST(self.cfg))
        self.trades: Dict[str, TradeState] = {}
        self.last_ltp: Dict[str, float] = {}
        self._lock = threading.RLock()
        self._jobs: "queue.Queue" = queue.Queue()
        self._pending: set = set()          # (trade_id, job) queued but not run, to skip duplicates
        self._load_state()
        if start_threads:
            threading.Thread(target=self._worker, name="dhan-exec-worker", daemon=True).start()
            for st in list(self.trades.values()):
                self._resume(st)

    # ---- helpers ----
    @staticmethod
    def _round_tick(price: float, tick: float) -> float:
        if tick <= 0:
            raise ValueError("tick_size must be positive")
        units = (Decimal(str(price)) / Decimal(str(tick))).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        return float(units * Decimal(str(tick)))

    @staticmethod
    def _order_id(response: dict) -> str:
        data = response.get("data", response) if isinstance(response, dict) else response
        if isinstance(data, list) and data:
            data = data[0]
        if not isinstance(data, dict):
            raise DhanAPIError(f"Unexpected order response: {response}")
        if str(data.get("orderStatus", "")).upper() == "REJECTED":
            raise DhanAPIError(f"Dhan rejected the order: {response}")
        oid = data.get("orderId") or data.get("order_id")
        if not oid:
            raise DhanAPIError(f"No orderId in Dhan response: {response}")
        return str(oid)

    @staticmethod
    def trailing_on(c: TradeConfig) -> bool:
        return c.trailing if c.trailing is not None else c.exchange_segment in TRAILING_SEGMENTS

    def _exit_side(self, state: TradeState) -> str:
        return "SELL" if state.cfg.side == "BUY" else "BUY"

    def _correlation(self, leg: str, tid: str) -> str:
        # Dhan: up to 30 characters, letters, digits, '-' and '_'
        return f"{self.cfg.tag_prefix}_{leg}_{tid}"[:30]

    def _base_payload(self, c: TradeConfig, side: str, qty: int, order_type: str,
                      price: float = 0.0, trigger: float = 0.0, corr: str = "") -> dict:
        return {
            "dhanClientId": self.cfg.client_id,
            "correlationId": corr or self._correlation("X", uuid.uuid4().hex[:12]),
            "transactionType": side,
            "exchangeSegment": c.exchange_segment,
            "productType": c.product_type,
            "orderType": order_type,
            "validity": "DAY",
            "securityId": str(c.security_id),
            "quantity": int(qty),
            "disclosedQuantity": 0,
            "price": float(price),
            "triggerPrice": float(trigger),
            "afterMarketOrder": False,
            "amoTime": "OPEN",
            "boProfitValue": 0,
            "boStopLossValue": 0,
        }

    def _sl_limit(self, state: TradeState, trigger: float) -> float:
        if self.cfg.sl_order_type == "STOP_LOSS_MARKET":
            return 0.0
        gap = self.cfg.sl_limit_gap_pct / 100.0
        px = trigger * (1 - gap) if state.cfg.side == "BUY" else trigger * (1 + gap)
        return max(self._round_tick(px, state.cfg.tick_size), state.cfg.tick_size)

    def _order(self, oid: str):
        return _order_fields(self.api.get_order(oid))

    # ---- persistence ----
    def _save_state(self):
        if not self.cfg.state_file:
            return
        try:
            with self._lock:
                data = {"trades": [t.to_dict() for t in self.trades.values()]}
            tmp = self.cfg.state_file + ".tmp"
            with open(tmp, "w") as f:
                json.dump(data, f, indent=1)
            os.replace(tmp, self.cfg.state_file)
        except Exception as exc:
            log.error("Could not save execution state: %s", exc)

    def _load_state(self):
        if not self.cfg.state_file or not os.path.exists(self.cfg.state_file):
            return
        try:
            with open(self.cfg.state_file) as f:
                for d in json.load(f).get("trades", []):
                    st = TradeState.from_dict(d)
                    self.trades[st.trade_id] = st
            log.info("Loaded %d trade(s) from %s", len(self.trades), self.cfg.state_file)
        except Exception as exc:
            log.error("Execution state file unreadable (%s); starting empty", exc)

    def _resume(self, st: TradeState):
        if st.status == "ENTRY_PENDING" and st.entry_order_id:
            self._spawn(self._await_entry, st)
        elif st.status == "OPEN":
            self._spawn(self._monitor_stop_order, st)
        elif st.status == "EXIT_PENDING" and st.exit_order_id:
            self._spawn(self._monitor_exit, st)

    # ---- threads ----
    @staticmethod
    def _spawn(fn, *args):
        threading.Thread(target=fn, args=args, daemon=True).start()

    def _queue(self, tid: str, job: str):
        with self._lock:
            if (tid, job) in self._pending:
                return
            self._pending.add((tid, job))
        self._jobs.put((tid, job))

    def _worker(self):
        while True:
            tid, job = self._jobs.get()
            with self._lock:
                self._pending.discard((tid, job))
                st = self.trades.get(tid)
            try:
                if st is not None:
                    getattr(self, job)(st)
            except Exception:
                log.exception("%s %s failed", tid, job)
            finally:
                self._jobs.task_done()

    def drain(self, timeout: float = 5.0):
        """Wait until queued broker actions have run (tests and shutdown)."""
        end = time.monotonic() + timeout
        while self._jobs.unfinished_tasks and time.monotonic() < end:
            time.sleep(0.01)

    # ---- entry ----
    def submit_signal(self, c: TradeConfig) -> str:
        """Submit one scanner signal. Entry fill is awaited before the SL goes in."""
        c.side = c.side.upper()
        c.entry_order_type = c.entry_order_type.upper()
        c.security_id = str(c.security_id)
        if c.exchange_segment not in EXCHANGE_SEGMENTS:
            raise ValueError(f"Unsupported segment: {c.exchange_segment}")
        if c.side not in SIDES or c.entry_order_type not in ENTRY_TYPES:
            raise ValueError("side must be BUY/SELL and entry_order_type MARKET/LIMIT")
        if not c.security_id or c.quantity <= 0:
            raise ValueError("security_id and positive quantity are required")
        if c.entry_order_type == "LIMIT" and c.entry_limit_price <= 0:
            raise ValueError("entry_limit_price is required for LIMIT entry")
        if min(c.stop_loss_points, c.target_points, c.trail_step_points, c.target_trail_step_points) <= 0:
            raise ValueError("SL, target and trailing steps must be positive")

        with self._lock:
            active = sum(t.status in LIVE_STATES or t.status == "EXIT_REVIEW" for t in self.trades.values())
            if active >= self.cfg.max_open_trades:
                raise RuntimeError("Maximum open trade limit reached.")
            ref = (c.entry_limit_price if c.entry_order_type == "LIMIT"
                   else c.ref_price or self.last_ltp.get(f"{c.exchange_segment}:{c.security_id}", 0.0))
            if self.cfg.max_order_value > 0:
                if ref <= 0:
                    raise RuntimeError("MARKET entry needs ref_price (or a tick first) for the order-value check.")
                if ref * c.quantity > self.cfg.max_order_value:
                    raise RuntimeError("Order value exceeds configured max_order_value.")
            tid = uuid.uuid4().hex[:12]
            state = TradeState(trade_id=tid, cfg=c)
            self.trades[tid] = state

        price = c.entry_limit_price if c.entry_order_type == "LIMIT" else 0.0
        payload = self._base_payload(c, c.side, c.quantity, c.entry_order_type, price,
                                     corr=self._correlation("E", tid))
        try:
            state.entry_order_id = self._order_id(self.api.place(payload))
        except Exception:
            state.status = "FAILED"
            self._save_state()
            raise
        log.info("%s entry submitted: %s", tid, state.entry_order_id)
        self._save_state()
        self._spawn(self._await_entry, state)
        return tid

    def _apply_fill(self, state: TradeState, filled: int, avg: float):
        """Record a new fill; place the SL on the first fill, raise its quantity on later ones."""
        with state.lock:
            if filled <= state.filled_qty or avg <= 0:
                return
            first = state.filled_qty == 0
            state.filled_qty = state.remaining_qty = filled
            state.entry_price = avg
            if first:
                state.best_price = avg
                state.status = "OPEN"
        if first:
            self._place_initial_exits(state)
        elif state.sl_order_id:
            try:
                self._modify_stop(state, state.stop_price)
            except Exception:
                log.exception("%s could not raise SL quantity to %d; flattening", state.trade_id, filled)
                self._emergency_flatten(state)
        self._save_state()

    def _await_entry(self, state: TradeState):
        deadline = time.monotonic() + self.cfg.entry_wait_seconds
        status = ""
        while time.monotonic() < deadline:
            try:
                status, filled, avg = self._order(state.entry_order_id)
                self._apply_fill(state, filled, avg)
                if status in DONE or status in DEAD:
                    break
            except Exception as exc:
                log.error("Entry status check failed for %s: %s", state.trade_id, exc)
            time.sleep(self.cfg.poll_interval)
        else:
            # Never leave a late/unfilled entry working past the wait; then re-read the final fill.
            try:
                self.api.cancel(state.entry_order_id)
            except Exception as exc:
                log.error("Could not cancel timed-out entry %s: %s", state.entry_order_id, exc)
            end = time.monotonic() + self.cfg.cancel_confirm_seconds
            while True:
                try:
                    status, filled, avg = self._order(state.entry_order_id)
                    self._apply_fill(state, filled, avg)
                    if status in DONE or status in DEAD or time.monotonic() >= end:
                        break
                except Exception as exc:
                    log.error("Entry re-check failed for %s: %s", state.trade_id, exc)
                    if time.monotonic() >= end:
                        break
                time.sleep(0.25)
            if status not in DONE and status not in DEAD:
                with state.lock:
                    if state.status == "OPEN":
                        state.status = "EXIT_REVIEW"
                log.error("%s entry cancel not confirmed; check the broker", state.trade_id)
        with state.lock:
            if state.filled_qty == 0 and state.status == "ENTRY_PENDING":
                state.status = "FAILED"
                log.warning("%s entry not filled (%s)", state.trade_id, status or "timeout")
        self._save_state()

    # ---- exits ----
    def _place_initial_exits(self, state: TradeState):
        c = state.cfg
        if c.side == "BUY":
            sl, target = state.entry_price - c.stop_loss_points, state.entry_price + c.target_points
        else:
            sl, target = state.entry_price + c.stop_loss_points, state.entry_price - c.target_points
        state.stop_price = max(self._round_tick(sl, c.tick_size), c.tick_size)
        state.target_price = self._round_tick(target, c.tick_size)
        payload = self._base_payload(c, self._exit_side(state), state.filled_qty, self.cfg.sl_order_type,
                                     self._sl_limit(state, state.stop_price), state.stop_price,
                                     self._correlation("SL", state.trade_id))
        try:
            state.sl_order_id = self._order_id(self.api.place(payload))
        except Exception:
            log.exception("%s failed to place protective SL; emergency flatten", state.trade_id)
            self._emergency_flatten(state)
            return
        log.info("%s SL at %.2f (%s); target %.2f; trailing %s", state.trade_id, state.stop_price,
                 self.cfg.sl_order_type, state.target_price, "on" if self.trailing_on(c) else "off")
        self._save_state()
        self._spawn(self._monitor_stop_order, state)

    def _monitor_stop_order(self, state: TradeState):
        """Watch the broker SL so a filled or dead SL is noticed."""
        while state.status == "OPEN" and state.sl_order_id:
            try:
                status, filled, avg = self._order(state.sl_order_id)
                if status in DONE:
                    with state.lock:
                        if state.status == "OPEN":
                            state.status, state.exit_price, state.exit_reason = "CLOSED", avg, "SL hit"
                    log.info("%s protective SL executed at %.2f; trade closed", state.trade_id, avg)
                    self._save_state()
                    return
                if status in DEAD and state.status == "OPEN":
                    log.error("%s protective SL is %s; emergency flatten", state.trade_id, status)
                    self._emergency_flatten(state, sl_dead=True)
                    return
            except Exception:
                log.exception("SL status check failed for %s", state.trade_id)
            time.sleep(max(self.cfg.poll_interval, 0.5))

    def _modify_stop(self, state: TradeState, new_stop: float):
        payload = {
            "dhanClientId": self.cfg.client_id,
            "orderId": state.sl_order_id,
            "orderType": self.cfg.sl_order_type,
            "quantity": int(state.remaining_qty),
            "price": self._sl_limit(state, new_stop),
            "triggerPrice": float(new_stop),
            "disclosedQuantity": 0,
            "validity": "DAY",
        }
        self.api.modify(state.sl_order_id, payload)
        state.stop_price = new_stop

    def _job_trail_sl(self, state: TradeState):
        with state.lock:
            if state.status != "OPEN" or not state.sl_order_id:
                return
            want = state.__dict__.get("_want_stop", 0.0)
            better = want > state.stop_price if state.cfg.side == "BUY" else want < state.stop_price
            if not want or not better:
                return
        try:
            self._modify_stop(state, want)
            log.info("%s SL trailed to %.2f", state.trade_id, want)
            self._save_state()
        except Exception:
            log.exception("%s SL modification failed", state.trade_id)

    def _cancel_confirmed(self, oid: str) -> str:
        """Cancel an order and wait for the broker's word. Returns TRADED, CANCELLED/REJECTED/EXPIRED,
        or '' when not confirmed in time."""
        try:
            self.api.cancel(oid)
        except Exception as exc:
            log.warning("Cancel %s raised %s; checking its status", oid, exc)
        end = time.monotonic() + self.cfg.cancel_confirm_seconds
        while True:
            try:
                status, _, _ = self._order(oid)
                if status in DONE or status in DEAD:
                    return status
            except Exception:
                log.exception("Status check for %s failed", oid)
            if time.monotonic() >= end:
                return ""
            time.sleep(0.25)

    def _job_target_exit(self, state: TradeState):
        """Trailing target fired: cancel the SL (confirmed), then one MARKET exit."""
        with state.lock:
            if state.status != "OPEN":
                return
            state.status = "EXIT_PENDING"
            state.exit_reason = "Trailing target"
        self._close(state)

    def _close(self, state: TradeState, sl_dead: bool = False):
        try:
            if state.sl_order_id and not sl_dead:
                st = self._cancel_confirmed(state.sl_order_id)
                if st in DONE:
                    _, _, avg = self._order(state.sl_order_id)
                    state.status, state.exit_price, state.exit_reason = "CLOSED", avg, "SL hit"
                    log.info("%s SL filled while exiting; no extra exit sent", state.trade_id)
                    return
                if not st:
                    raise DhanAPIError("SL cancellation not confirmed; market exit withheld")
            payload = self._base_payload(state.cfg, self._exit_side(state), state.remaining_qty, "MARKET",
                                         corr=self._correlation("X", state.trade_id))
            state.exit_order_id = self._order_id(self.api.place(payload))
            state.status = "EXIT_PENDING"
            log.info("%s exit submitted (%s): %s", state.trade_id, state.exit_reason, state.exit_order_id)
            self._spawn(self._monitor_exit, state)
        except Exception:
            # Do not reopen management blindly: the operator reconciles with the broker.
            state.status = "EXIT_REVIEW"
            log.exception("%s exit needs broker reconciliation", state.trade_id)
        finally:
            self._save_state()

    def _monitor_exit(self, state: TradeState):
        end = time.monotonic() + max(60.0, self.cfg.entry_wait_seconds)
        while state.status == "EXIT_PENDING" and time.monotonic() < end:
            try:
                status, filled, avg = self._order(state.exit_order_id)
                if status in DONE:
                    state.status, state.exit_price = "CLOSED", avg
                    log.info("%s exit filled at %.2f; trade closed", state.trade_id, avg)
                    break
                if status in DEAD:
                    state.status = "EXIT_REVIEW"
                    log.error("%s exit order %s; close it in the broker app", state.trade_id, status)
                    break
            except Exception:
                log.exception("Exit status check failed for %s", state.trade_id)
            time.sleep(self.cfg.poll_interval)
        else:
            if state.status == "EXIT_PENDING":
                state.status = "EXIT_REVIEW"
                log.error("%s exit not confirmed; check the broker", state.trade_id)
        self._save_state()

    def _emergency_flatten(self, state: TradeState, sl_dead: bool = False):
        with state.lock:
            if state.status not in ("OPEN", "ENTRY_PENDING") or state.filled_qty <= 0:
                return
            state.status = "EXIT_PENDING"
            state.exit_reason = "Emergency flatten"
        self._close(state, sl_dead=sl_dead or not state.sl_order_id)

    # ---- ticks ----
    def on_price(self, security_id: str, exchange_segment: str, ltp: float):
        """Call from the scanner's live tick callback. Cheap: broker calls go to the worker."""
        if ltp <= 0:
            return
        security_id = str(security_id)
        self.last_ltp[f"{exchange_segment}:{security_id}"] = float(ltp)
        if isinstance(self.api, PaperDhan):
            self.api.on_price(exchange_segment, security_id, ltp)
        with self._lock:
            matching = [t for t in self.trades.values()
                        if t.cfg.security_id == security_id and t.cfg.exchange_segment == exchange_segment
                        and t.status == "OPEN"]
        for state in matching:
            with state.lock:
                c = state.cfg
                if not self.trailing_on(c):
                    continue                       # NIFTY / SENSEX: SL stays put, no target trailing
                buy = c.side == "BUY"
                state.best_price = max(state.best_price, ltp) if buy else min(state.best_price, ltp)
                favourable = (state.best_price - state.entry_price) if buy else (state.entry_price - state.best_price)
                if favourable >= c.trail_start_points:
                    steps = int((favourable - c.trail_start_points) // c.trail_step_points) + 1
                    base = state.entry_price - c.stop_loss_points if buy else state.entry_price + c.stop_loss_points
                    cand = self._round_tick(base + (steps if buy else -steps) * c.trail_step_points, c.tick_size)
                    if (buy and state.stop_price < cand < ltp) or (not buy and ltp < cand < state.stop_price):
                        state.__dict__["_want_stop"] = cand
                        self._queue(state.trade_id, "_job_trail_sl")
                if favourable >= c.target_points:
                    retrace = (state.best_price - ltp) if buy else (ltp - state.best_price)
                    if retrace >= c.target_trail_step_points:
                        self._queue(state.trade_id, "_job_target_exit")

    # ---- operator ----
    def exit_trade(self, trade_id: str, reason: str = "Manual exit"):
        """Close one open trade now: SL cancelled (confirmed), then a MARKET exit."""
        state = self.trades[trade_id]
        with state.lock:
            if state.status != "OPEN":
                return False
            state.status, state.exit_reason = "EXIT_PENDING", reason
        self._close(state)
        return True

    def reconcile_all(self):
        """Broker positions and order book for operator review after startup. Unknown positions
        are not adopted or changed."""
        positions = self.api.positions()
        orders = self.api.order_book()
        log.warning("Reconciliation: review broker positions and orders before trading.")
        return {"positions": positions, "orders": orders, "tracked": self.snapshot()}

    def cancel_trade_exits(self, trade_id: str):
        """Manual operator action; does not itself close the open position."""
        state = self.trades[trade_id]
        if state.sl_order_id:
            self.api.cancel(state.sl_order_id)

    def snapshot(self):
        with self._lock:
            return [{
                "trade_id": t.trade_id, "security_id": t.cfg.security_id,
                "segment": t.cfg.exchange_segment, "side": t.cfg.side,
                "entry": t.entry_price, "qty": t.filled_qty, "sl": t.stop_price,
                "target": t.target_price, "exit": t.exit_price, "exit_reason": t.exit_reason,
                "status": t.status, "trailing": self.trailing_on(t.cfg),
                "entry_order_id": t.entry_order_id, "sl_order_id": t.sl_order_id,
                "exit_order_id": t.exit_order_id,
            } for t in self.trades.values()]


# ------------------------- Scanner adapter example -------------------------

if __name__ == "__main__":
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s | %(levelname)s | %(message)s",
        handlers=[logging.StreamHandler(), logging.FileHandler("dhan_execution.log", encoding="utf-8")],
    )
    engine = DhanExecutionEngine()
    print("Mode:", "DRY RUN (paper broker)" if engine.cfg.dry_run else "LIVE ORDERS")
    print(json.dumps(engine.reconcile_all()["tracked"], indent=1))

    # Replace these sample values with the scanner's selected option contract.
    if _env_bool("RUN_EXAMPLE", "false"):
        signal = TradeConfig(
            security_id=os.getenv("EXAMPLE_SECURITY_ID", "REPLACE_WITH_DHAN_SECURITY_ID"),
            exchange_segment="NSE_FNO",  # BSE_FNO or MCX_COMM
            side="BUY",
            quantity=75,                 # example only; use current contract lot multiple
            entry_order_type="LIMIT",
            entry_limit_price=100.00,
            stop_loss_points=8.0,
            target_points=16.0,
            trail_start_points=8.0,
            trail_step_points=2.0,
            target_trail_step_points=4.0,
            tag="MY_OPTIONS_SCANNER",
        )
        if engine.cfg.dry_run:
            engine.on_price(signal.security_id, signal.exchange_segment, 100.0)
        trade_id = engine.submit_signal(signal)
        print("Trade submitted:", trade_id)
        while True:
            print(engine.snapshot())
            time.sleep(2)
