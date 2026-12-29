"""Dhan market data: candles for the index / stock pivots and the live WebSocket feed.

Data sources in this app are Dhan (first) and Angel One (backup) only.
  * intraday / daily candles -> POST /v2/charts/intraday and /v2/charts/historical
  * live prices              -> wss://api-feed.dhan.co (binary), handed to the feed engine as the
                                same tick dicts the Angel WebSocket gives (prices in paise), so
                                the strategy code does not care which broker sent a tick.

Dhan's Data APIs plan must be active on the account: on the Free Plan Dhan answers DH-902 /
806 "Data APIs not Subscribed" and the app uses Angel One instead. dhan_api_check.py tests it.
"""

import json
import struct
import time
from datetime import datetime, timedelta, timezone

API = "https://api.dhan.co/v2"
FEED_URL = "wss://api-feed.dhan.co"
IST = timezone(timedelta(hours=5, minutes=30))

# Index security IDs in Dhan's IDX_I segment
INDEX_IDS = {"NIFTY": "13", "BANKNIFTY": "25", "FINNIFTY": "27", "MIDCPNIFTY": "442",
             "SENSEX": "51", "BANKEX": "69"}
# The app's spot tokens (Angel instrument list) of those indices -> Dhan IDX_I security ID
ANGEL_INDEX_TO_DHAN = {"99926000": "13", "99926009": "25", "99926037": "27", "99926074": "442",
                       "99919000": "51", "99919012": "69"}
# The app's own BSE index spot tokens (EXCHANGE_CONFIG["BFO"]): "1" = SENSEX, "500112" = BANKEX
APP_BSE_INDEX = {"1": "51", "500112": "69"}
# The app's exchange-type numbers -> Dhan feed segment
EXCHANGE_TYPE_TO_SEG = {1: "NSE_EQ", 2: "NSE_FNO", 3: "BSE_EQ", 4: "BSE_FNO", 5: "MCX_COMM", 7: "BSE_FNO"}
# Dhan feed packet header byte 3 -> segment name
_SEG_CODE = {0: "IDX_I", 1: "NSE_EQ", 2: "NSE_FNO", 3: "NSE_CURRENCY", 4: "BSE_EQ",
             5: "MCX_COMM", 7: "BSE_CURRENCY", 8: "BSE_FNO"}

PLAN_ERRORS = ("DH-902", "DATA APIS PLAN", "NOT SUBSCRIBED", "806")


class DhanDataError(RuntimeError):
    pass


def is_plan_error(e) -> bool:
    return any(k in str(e).upper() for k in PLAN_ERRORS)


# ═══════════════════════════════════════════════════════════
# CANDLES
# ═══════════════════════════════════════════════════════════
def intraday_candles(ad, security_id, segment, instrument, interval, from_dt, to_dt):
    """Intraday candles [(datetime IST, open, high, low, close), ...] oldest first, from a
    logged-in DhanAdapter. interval: 1, 5, 15, 25 or 60 (minutes); up to 90 days per call."""
    body = {"securityId": str(security_id), "exchangeSegment": segment, "instrument": instrument,
            "interval": str(interval), "oi": False,
            "fromDate": from_dt.strftime("%Y-%m-%d %H:%M:%S"),
            "toDate": to_dt.strftime("%Y-%m-%d %H:%M:%S")}
    last = ""
    for attempt in range(3):
        try:
            r = ad._http.post(API + "/charts/intraday", json=body, headers=ad._headers(), timeout=20)
        except Exception as e:
            last = f"network error: {type(e).__name__}"
            time.sleep(1.0)
            continue
        try:
            d = r.json() if r.content else {}
        except Exception:
            d = {}
        if 200 <= r.status_code < 300 and isinstance(d, dict) and d.get("timestamp") is not None:
            out = []
            ts, o, h, l, c = (d.get(k) or [] for k in ("timestamp", "open", "high", "low", "close"))
            for i in range(min(len(ts), len(o), len(h), len(l), len(c))):
                try:
                    t = datetime.fromtimestamp(float(ts[i]), IST).replace(tzinfo=None)
                    out.append((t, float(o[i]), float(h[i]), float(l[i]), float(c[i])))
                except Exception:
                    continue
            return sorted(out)
        last = f"Dhan intraday HTTP {r.status_code}: {json.dumps(d)[:250] if isinstance(d, dict) else str(d)[:250]}"
        if "DH-904" in last or r.status_code == 429:
            time.sleep(1.5 * (attempt + 1))
            continue
        break
    raise DhanDataError(last or "Dhan intraday: no data")


# ═══════════════════════════════════════════════════════════
# LIVE FEED (DhanHQ v2 binary WebSocket)
# ═══════════════════════════════════════════════════════════
def _f(b, o):
    return struct.unpack_from("<f", b, o)[0]


def _i(b, o):
    return struct.unpack_from("<i", b, o)[0]


def _h(b, o):
    return struct.unpack_from("<h", b, o)[0]


def _epoch(ltt: int) -> int:
    """Dhan's feed sends the trade time as IST wall-clock seconds counted like UTC (5:30 ahead of
    a real epoch). Turn it into a real epoch; a real epoch is left as it is."""
    if ltt and ltt - time.time() > 3 * 3600:
        return ltt - 19800
    return ltt


def parse_packet(b: bytes, state: dict):
    """One binary feed packet -> the app's tick dict (prices in paise, like the Angel feed), or
    None. state keeps the previous close / OI per security, which Dhan sends in separate packets."""
    if not isinstance(b, (bytes, bytearray)) or len(b) < 8:
        return None
    code, seg, sid = b[0], b[3], str(struct.unpack_from("<I", b, 4)[0])
    st = state.setdefault((seg, sid), {})
    if code == 6 and len(b) >= 12:                         # previous close (+ previous OI)
        st["prev_close"] = _f(b, 8)
        return None
    if code == 5 and len(b) >= 12:                         # OI
        st["oi"] = _i(b, 8)
        return None
    tick = {"token": sid, "segment": _SEG_CODE.get(seg, str(seg)), "source": "DHAN"}
    if code == 2 and len(b) >= 16:                         # ticker
        tick.update(last_traded_price=_f(b, 8) * 100, last_traded_timestamp=_epoch(_i(b, 12)))
    elif code == 4 and len(b) >= 50:                       # quote
        tick.update(last_traded_price=_f(b, 8) * 100, last_traded_quantity=_h(b, 12),
                    last_traded_timestamp=_epoch(_i(b, 14)), average_traded_price=_f(b, 18) * 100,
                    volume_trade_for_the_day=_i(b, 22), total_sell_quantity=_i(b, 26),
                    total_buy_quantity=_i(b, 30), open_price_of_the_day=_f(b, 34) * 100,
                    high_price_of_the_day=_f(b, 42) * 100, low_price_of_the_day=_f(b, 46) * 100)
    elif code == 8 and len(b) >= 62:                       # full: quote + OI + 5-level depth
        tick.update(last_traded_price=_f(b, 8) * 100, last_traded_quantity=_h(b, 12),
                    last_traded_timestamp=_epoch(_i(b, 14)), average_traded_price=_f(b, 18) * 100,
                    volume_trade_for_the_day=_i(b, 22), total_sell_quantity=_i(b, 26),
                    total_buy_quantity=_i(b, 30), open_interest=_i(b, 34),
                    open_price_of_the_day=_f(b, 46) * 100, high_price_of_the_day=_f(b, 54) * 100,
                    low_price_of_the_day=_f(b, 58) * 100)
        st["oi"] = tick["open_interest"]
        buys, sells = [], []
        for k in range(5):
            o = 62 + k * 20
            if len(b) < o + 20:
                break
            buys.append({"quantity": _i(b, o), "price": _f(b, o + 12) * 100, "no of orders": _h(b, o + 8)})
            sells.append({"quantity": _i(b, o + 4), "price": _f(b, o + 16) * 100, "no of orders": _h(b, o + 10)})
        if buys:
            tick["best_5_buy_data"], tick["best_5_sell_data"] = buys, sells
    else:
        return None
    if "open_interest" not in tick and "oi" in st:
        tick["open_interest"] = st["oi"]
    if st.get("prev_close"):
        tick["closed_price"] = st["prev_close"] * 100
    return tick


class DhanFeed:
    """Live prices from Dhan's WebSocket with the interface the feed engine uses for a socket:
    on_open / on_data / on_error / on_close callbacks, connect() (blocks until the socket ends),
    subscribe(), close_connection() and last_pong_timestamp."""

    TICKER, QUOTE, FULL = 15, 17, 21
    MAX_PER_MESSAGE = 100

    def __init__(self, client_id, access_token, mode=FULL):
        self.client_id, self.access_token, self.mode = str(client_id), str(access_token), mode
        self.on_open = self.on_data = self.on_error = self.on_close = None
        self.wsapp = None
        self.last_pong_timestamp = None
        self.disconnect_code = None
        self._state = {}
        self._closing = False
        self._back = {}            # (dhan segment, dhan id) -> the app's token (index spot tokens)

    def url(self):
        from urllib.parse import urlencode
        return FEED_URL + "?" + urlencode({"version": "2", "token": self.access_token,
                                           "clientId": self.client_id, "authType": "2"})

    def connect(self):
        import websocket
        sslopt = None
        try:                                  # macOS python.org builds often lack CA certificates
            import certifi, ssl
            sslopt = {"cert_reqs": ssl.CERT_REQUIRED, "ca_certs": certifi.where()}
        except Exception:
            pass
        self.wsapp = websocket.WebSocketApp(
            self.url(), on_open=self._open, on_message=self._msg, on_error=self._err,
            on_close=self._close, on_pong=self._pong)
        self.last_pong_timestamp = time.time()
        self.wsapp.run_forever(ping_interval=10, ping_timeout=8, sslopt=sslopt)

    def _open(self, ws):
        self.last_pong_timestamp = time.time()
        if self.on_open:
            self.on_open(ws)

    def _pong(self, ws, *a):
        self.last_pong_timestamp = time.time()

    def _msg(self, ws, message):
        self.last_pong_timestamp = time.time()
        if not isinstance(message, (bytes, bytearray)):
            return
        off = 0
        while off + 8 <= len(message):        # one frame can hold several packets
            ln = struct.unpack_from("<H", message, off + 1)[0]
            if ln < 8 or off + ln > len(message):
                ln = len(message) - off
            pk = bytes(message[off:off + ln])
            off += ln
            if pk[0] == 50:                   # Dhan closes the socket and says why
                self.disconnect_code = _h(pk, 8) if len(pk) >= 10 else 0
                if self.on_error:
                    self.on_error(ws, f"Dhan feed disconnected (code {self.disconnect_code})")
                continue
            tick = parse_packet(pk, self._state)
            if tick and self.on_data:
                seg_id = (tick["segment"], tick["token"])
                if seg_id in self._back:
                    tick["token"] = self._back[seg_id]
                self.on_data(ws, tick)

    def _err(self, ws, error):
        if self.on_error and not self._closing:
            self.on_error(ws, error)

    def _close(self, ws, *a):
        if self.on_close and not self._closing:
            self.on_close(ws)

    def instruments(self, token_list):
        """[(request code, {"ExchangeSegment", "SecurityId"}), ...] for the app's token list
        [{"exchangeType": n, "tokens": [...]}, ...]. Index spot tokens go to IDX_I."""
        out = []
        for item in token_list:
            et = item.get("exchangeType")
            for t in item.get("tokens", []):
                t = str(t)
                if t in ANGEL_INDEX_TO_DHAN or (et == 3 and t in APP_BSE_INDEX):
                    did = ANGEL_INDEX_TO_DHAN.get(t) or APP_BSE_INDEX[t]
                    self._back[("IDX_I", did)] = t
                    out.append((self.QUOTE, {"ExchangeSegment": "IDX_I", "SecurityId": did}))
                else:
                    out.append((self.mode, {"ExchangeSegment": EXCHANGE_TYPE_TO_SEG.get(et, "NSE_FNO"),
                                            "SecurityId": t}))
        return out

    def subscribe(self, correlation_id, mode, token_list):
        by_code = {}
        for code, inst in self.instruments(token_list):
            by_code.setdefault(code, []).append(inst)
        for code, inst in by_code.items():
            for i in range(0, len(inst), self.MAX_PER_MESSAGE):
                chunk = inst[i:i + self.MAX_PER_MESSAGE]
                self.wsapp.send(json.dumps({"RequestCode": code, "InstrumentCount": len(chunk),
                                            "InstrumentList": chunk}))

    def close_connection(self):
        self._closing = True
        try:
            if self.wsapp:
                try:
                    self.wsapp.send(json.dumps({"RequestCode": 12}))
                except Exception:
                    pass
                self.wsapp.close()
        except Exception:
            pass
