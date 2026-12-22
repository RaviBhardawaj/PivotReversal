"""Test mode broker: behaves like Dhan, sends nothing.

Every order the engine would send to Dhan (entry LIMIT at the mid price and its steps, MARKET,
the stop-loss order, modifies, cancels, exits, the T5 runner) goes through the same engine code,
but is filled here against the live prices the app is already receiving:

  BUY LIMIT   fills when the ask is at or below the price (at the ask), or a trade prints
              below the price (at the price)
  SELL LIMIT  the same with the bid
  MARKET      BUY at the ask (or LTP), SELL at the bid (or LTP)
  SL (stop)   triggers when LTP crosses the trigger, then fills like a LIMIT at its price

So a test day shows the same steps, fills, SL moves and P&L a live day would, without money.
"""

import threading

from .base import BrokerAdapter, BrokerError, OrderStatus, FILLED, PENDING, CANCELLED, tick_round, inst_tick


class PaperBroker(BrokerAdapter):
    name = "DHAN"
    label = "Dhan TEST MODE (no real orders)"
    env_keys = []
    is_paper = True

    def __init__(self, creds=None, log=print, **kw):
        super().__init__(creds or {}, log)
        self.book = {}            # order id -> dict
        self.net = {}             # inst_id -> net quantity
        self.quotes = {}          # inst_id -> (ltp, bid, ask)
        self._n = 0
        self._lock = threading.RLock()

    # ── session ─────────────────────────────────────────────
    def login(self):
        self.connected = True
        self.account = "TEST"
        return "TEST MODE"

    def funds(self):
        return None

    def resolve(self, inst):
        o = dict(inst)
        o["inst_id"] = str(inst.get("inst_id") or inst.get("token"))
        o.setdefault("segment", "TEST")
        return o

    def seed(self, positions):
        """After an app restart in test mode: rebuild held quantity and live SL orders from the
        saved engine state, so open test trades carry on instead of looking closed."""
        with self._lock:
            for p in positions.values():
                if p.get("state") not in ("OPEN", "CLOSING") or not p.get("filled"):
                    continue
                iid = str(p["inst"].get("inst_id") or p["inst"].get("token"))
                sgn = 1 if p["side"] == "BUY" else -1
                self.net[iid] = self.net.get(iid, 0) + sgn * int(p["filled"])
                if p.get("sl_oid"):
                    self.book[p["sl_oid"]] = dict(
                        oid=p["sl_oid"], iid=iid, side="SELL" if p["side"] == "BUY" else "BUY",
                        qty=int(p["filled"]), type="SL", price=float(p.get("sl_limit") or 0) or
                        float(p.get("sl_trigger") or 0) * 0.95, trigger=float(p.get("sl_trigger") or 0),
                        status=PENDING, triggered=False, avg=0.0, filled=0, tag=p.get("sl_tag", ""),
                        msg="", tick=inst_tick(p["inst"]))
                    self._n = max(self._n, len(self.book))

    # ── prices ──────────────────────────────────────────────
    def quote(self, inst_id, ltp=0.0, bid=0.0, ask=0.0):
        """Live price from the app's feed; fills whatever the new price reaches."""
        if not ltp and not bid and not ask:
            return
        with self._lock:
            old = self.quotes.get(str(inst_id), (0.0, 0.0, 0.0))
            self.quotes[str(inst_id)] = (float(ltp or old[0]), float(bid or old[1]), float(ask or old[2]))
            self._match(str(inst_id))

    def _fill(self, o, px):
        o["status"], o["avg"], o["filled"] = FILLED, round(float(px), 2), o["qty"]
        sgn = 1 if o["side"] == "BUY" else -1
        self.net[o["iid"]] = self.net.get(o["iid"], 0) + sgn * o["qty"]

    def _try(self, o):
        ltp, bid, ask = self.quotes.get(o["iid"], (0.0, 0.0, 0.0))
        buy = o["side"] == "BUY"
        kind = o["type"]
        if kind in ("SL", "SL-M"):
            if not o["triggered"]:
                if not ltp or (buy and ltp < o["trigger"]) or (not buy and ltp > o["trigger"]):
                    return
                o["triggered"] = True
            kind = "MARKET" if o["type"] == "SL-M" else "LIMIT"
        if kind == "MARKET":
            px = (ask if buy else bid) or ltp
            if px:
                self._fill(o, px)
            return
        price = o["price"]
        if buy:
            if ask and ask <= price:
                self._fill(o, ask)
            elif ltp and ltp < price:
                self._fill(o, price)
        else:
            if bid and bid >= price:
                self._fill(o, bid)
            elif ltp and ltp > price:
                self._fill(o, price)

    def _match(self, iid=None):
        for o in list(self.book.values()):
            if o["status"] == PENDING and (iid is None or o["iid"] == iid):
                self._try(o)

    # ── orders ──────────────────────────────────────────────
    def place(self, inst, side, qty, order_type, price=0.0, trigger=0.0, product="INTRADAY", tag=""):
        if int(qty) <= 0:
            raise BrokerError("quantity must be above 0")
        iid = str(inst.get("inst_id") or inst.get("token"))
        with self._lock:
            if iid not in self.quotes:          # first order on this contract: use the order-time quote
                self.quotes[iid] = (float(inst.get("ltp") or 0), float(inst.get("bid") or 0), float(inst.get("ask") or 0))
            self._n += 1
            oid = f"TEST{self._n}"
            tick = inst_tick(inst)
            self.book[oid] = dict(oid=oid, iid=iid, side=side, qty=int(qty), type=order_type,
                                  price=tick_round(price, tick), trigger=tick_round(trigger, tick),
                                  status=PENDING, triggered=False, avg=0.0, filled=0, tag=tag, msg="", tick=tick)
            self._try(self.book[oid])
            return oid

    def modify(self, order_id, inst, side, qty, order_type, price=0.0, trigger=0.0, product="INTRADAY", tag=""):
        with self._lock:
            o = self.book.get(order_id)
            if not o or o["status"] != PENDING:
                raise BrokerError("order not open")
            o.update(type=order_type, qty=int(qty), price=tick_round(price, o["tick"]),
                     trigger=tick_round(trigger, o["tick"]))
            if order_type in ("SL", "SL-M"):
                o["triggered"] = False
            self._try(o)

    def cancel(self, order_id, inst=None, tag=""):
        with self._lock:
            o = self.book.get(order_id)
            if not o or o["status"] != PENDING:
                raise BrokerError("order not open")
            o["status"] = CANCELLED

    def orders(self):
        with self._lock:
            return {k: OrderStatus(k, o["status"], o["avg"], o["filled"], o["msg"], o["tag"])
                    for k, o in self.book.items()}

    def positions(self):
        with self._lock:
            return {k: v for k, v in self.net.items() if v}
