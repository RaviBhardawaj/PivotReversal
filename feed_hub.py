"""One Dhan WebSocket for NIFTY and Crude Oil (AJ, 28 Dec).

The dashboard runs NIFTY and Crude as two engines (one symbol per engine). Each used to open its
own Dhan live-price socket. Now the main dashboard process runs this hub: it holds the one Dhan
socket, and each engine (NIFTY in the same process, Crude in its companion process) connects to
the hub on 127.0.0.1 instead of to Dhan. The hub subscribes every engine's contracts on its
socket and sends each engine only the prices of the contracts it asked for.

    hub = start_hub(make_feed)    # main process; make_feed() -> an unconnected DhanFeed
    os.environ[HUB_ENV]           # "127.0.0.1:<port>", passed on to the Crude engine
    HubFeed(addr, name)           # what an engine uses in place of DhanFeed (same interface)

The hub opens the Dhan socket when the first engine connects and closes it when the last one
leaves. When the Dhan socket drops, every engine is disconnected; each reconnects (its usual
reconnect) and subscribes again, which opens a new Dhan socket.

Angel One (AJ, 29 Dec): the same for Angel One's WebSocket, the backup when Dhan fails. Angel allows
only a few sockets per account; with every symbol's scanner opening its own, the later ones were
refused ("429 Connection Limit Exceeded") and their retries kept it going. A second hub
(kind="ANGEL", address in PIVOT_ANGEL_HUB) holds the one Angel socket for every engine. After a
failed connect the hub waits 2, 4, 8 ... 30 s before the next (30 s at once after a 429), so engines
reconnecting together cannot hammer the broker.
"""
import json
import socket
import threading
import time

HUB_ENV = "PIVOT_FEED_HUB"
ANGEL_HUB_ENV = "PIVOT_ANGEL_HUB"      # the one shared Angel One socket (AJ, 29 Dec)
HUB_ENVS = {"DHAN": HUB_ENV, "ANGEL": ANGEL_HUB_ENV}
HEARTBEAT_S = 3
MAX_BACKOFF_S = 30                    # between two upstream connects after failures
LIMIT_PAUSE_S = 180                   # after a 429 (too many connections / IP blocked): no connect
GOOD_SOCKET_S = 30                    # a socket that dropped sooner still counts as a failure


def angel_tick_keys(token_list):
    """{(exchange type, token)}: what Angel One's ticks arrive under (exchange_type, token)."""
    keys = set()
    for item in token_list or []:
        try:
            et = int(item.get("exchangeType"))
        except (TypeError, ValueError):
            continue
        for t in item.get("tokens", []):
            keys.add((et, str(t)))
    return keys


def dhan_tick_key(tick):
    return (tick.get("segment"), str(tick.get("token")))


def angel_tick_key(tick):
    try:
        return (int(tick.get("exchange_type")), str(tick.get("token")))
    except (TypeError, ValueError):
        return None


def is_limit_error(err) -> bool:
    """The broker refused the socket for too many connections or requests (HTTP 429): Angel One's
    "Connection Limit Exceeded", Dhan's "Too many requests from this IP hence client id is blocked"."""
    t = str(err or "").lower()
    return "429" in t or "connection limit" in t or "too many requests" in t


def tick_keys(token_list):
    """{(segment, app token)} that the prices of this subscription arrive under (DhanFeed maps
    the index spot tokens to IDX_I and back)."""
    from dhan_data import ANGEL_INDEX_TO_DHAN, APP_BSE_INDEX, EXCHANGE_TYPE_TO_SEG
    keys = set()
    for item in token_list or []:
        et = item.get("exchangeType")
        for t in item.get("tokens", []):
            t = str(t)
            if t in ANGEL_INDEX_TO_DHAN or (et == 3 and t in APP_BSE_INDEX):
                keys.add(("IDX_I", t))
            else:
                keys.add((EXCHANGE_TYPE_TO_SEG.get(et, "NSE_FNO"), t))
    return keys


class _Client:
    def __init__(self, conn, addr):
        self.conn, self.addr = conn, addr
        self.name = str(addr)
        self.lists = []            # every token list it subscribed, applied again on a new socket
        self.keys = set()
        self.lock = threading.Lock()
        self.alive = True

    def send(self, obj) -> bool:
        if not self.alive:
            return False
        try:
            data = (json.dumps(obj, separators=(",", ":"), default=str) + "\n").encode()
        except (TypeError, ValueError):
            return True
        try:
            with self.lock:
                self.conn.sendall(data)
            return True
        except OSError:
            self.alive = False
            return False

    def close(self):
        self.alive = False
        for f in (lambda: self.conn.shutdown(socket.SHUT_RDWR), self.conn.close):
            try:
                f()
            except OSError:
                pass


class FeedHub:
    """One upstream price socket (Dhan's, or Angel One's with kind="ANGEL") shared by every engine.
    Angel One allows only a few sockets per account (HTTP 429 "Connection Limit Exceeded" past it),
    so the engines never open their own: the hub opens one, waits longer between connects after a
    failure, and refreshes the login every 3rd failed connect (refresh())."""

    def __init__(self, make_feed, host="127.0.0.1", port=0, log=print, kind="DHAN", refresh=None):
        self.make_feed, self.log = make_feed, log
        self.kind = kind
        self.label = "Angel One" if kind == "ANGEL" else "Dhan"
        self.keys_of = angel_tick_keys if kind == "ANGEL" else tick_keys
        self.key_of = angel_tick_key if kind == "ANGEL" else dhan_tick_key
        self.refresh = refresh
        self.lock = threading.RLock()
        self.clients = []
        self.feed = None           # the upstream socket (DhanFeed / SmartWebSocketV2) while one is up
        self.open = False
        self._gen = 0
        self.fails = 0             # upstream connects in a row that ended without opening
        self._opened_gen = None
        self._last_try = 0.0
        self._retry_at = 0.0       # a delayed connect is waiting (backoff)
        self._opened_at = 0.0
        self.pause_until = 0.0     # after a 429: no upstream connect before this time
        self.connects = 0          # upstream sockets opened so far (tests, log)
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind((host, port))
        self.srv.listen(8)
        self.address = "%s:%d" % self.srv.getsockname()[:2]
        self.running = True
        threading.Thread(target=self._accept, name="feed-hub", daemon=True).start()
        threading.Thread(target=self._heartbeat, name="feed-hub-hb", daemon=True).start()

    # ── engines ──
    def _accept(self):
        while self.running:
            try:
                conn, addr = self.srv.accept()
            except OSError:
                return
            if not self.running:
                conn.close()
                return
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            c = _Client(conn, addr)
            with self.lock:
                self.clients.append(c)
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def _serve(self, c):
        self._ensure_feed()
        with self.lock:
            if self.open:
                c.send({"open": 1})
        buf = b""
        try:
            while c.alive:
                data = c.conn.recv(65536)
                if not data:
                    break
                buf += data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    self._from_client(c, msg)
        except OSError:
            pass
        self._drop(c)

    def _mode(self, mode):
        """Dhan's hub always subscribed with mode 0 (DhanFeed picks its own); Angel's keeps the
        engine's mode (3 = SnapQuote: LTP, OHLC, OI, best bid/ask)."""
        if self.kind != "ANGEL":
            return 0
        try:
            return int(mode) if int(mode) in (1, 2, 3) else 3
        except (TypeError, ValueError):
            return 3

    def _subscribe(self, feed, c, mode, lst):
        try:
            feed.subscribe("hub01", self._mode(mode), lst)
        except Exception as e:
            self.log(f"[FEED HUB] subscribe for {c.name} failed: {e}")

    def _from_client(self, c, msg):
        if "hello" in msg:
            c.name = str(msg["hello"])
            self.log(f"[FEED HUB] {c.name} joined the shared {self.label} socket")
        if "sub" in msg:
            lst = msg.get("sub") or []
            mode = msg.get("mode", 3)
            with self.lock:
                c.lists.append((mode, lst))
                c.keys |= self.keys_of(lst)
                feed = self.feed if self.open else None
            if feed:
                self._subscribe(feed, c, mode, lst)

    def _drop(self, c):
        c.close()
        with self.lock:
            if c in self.clients:
                self.clients.remove(c)
            last = not self.clients
            feed = self.feed
            if last:
                self.feed, self.open = None, False
                self._gen += 1
        if last and feed:
            self.log(f"[FEED HUB] no engine left: {self.label} socket closed")
            try:
                feed.close_connection()
            except Exception:
                pass

    # ── the upstream socket ──
    def backoff_s(self) -> float:
        """Wait before the next upstream connect: 0 after a good socket, then 2, 4, 8 ... 30 s."""
        return 0.0 if not self.fails else float(min(2 ** self.fails, MAX_BACKOFF_S))

    def wait_s(self, now=None) -> float:
        """Seconds until the next upstream connect may start (backoff, or the pause after a 429)."""
        now = now or time.time()
        return max(self._last_try + self.backoff_s() - now, self.pause_until - now, 0.0)

    def _ensure_feed(self):
        with self.lock:
            if self.feed is not None or not self.running or not self.clients:
                return
            wait = self.wait_s()
            if wait > 0:
                # engines reconnecting at once must not hammer the broker: one delayed connect
                if not self._retry_at:
                    self._retry_at = time.time() + wait
                    t = threading.Timer(wait, self._retry)
                    t.daemon = True
                    t.start()
                return
            if self.refresh and self.fails and self.fails % 3 == 0:
                try:
                    self.log(f"[FEED HUB] refreshing the {self.label} login before reconnecting")
                    self.refresh()
                except Exception as e:
                    self.log(f"[FEED HUB] {self.label} login refresh failed: {e}")
            self._last_try = time.time()
            self._gen += 1
            gen = self._gen
            try:
                feed = self.make_feed()
            except Exception as e:
                self.fails += 1
                self.log(f"[FEED HUB] {self.label} socket not available: {e}")
                for c in list(self.clients):
                    c.send({"error": f"{self.label}: {e}"})
                    c.close()
                return
            self.feed, self.open = feed, False
            self.connects += 1
        feed.on_open = lambda ws: self._on_open(gen)
        feed.on_data = lambda ws, tick: self._on_tick(gen, tick)
        feed.on_error = lambda ws, err: self._on_error(gen, err)
        feed.on_close = lambda ws: None
        threading.Thread(target=self._run_feed, args=(feed, gen), name=f"feed-hub-{self.kind.lower()}",
                         daemon=True).start()

    def _retry(self):
        with self.lock:
            self._retry_at = 0.0
        self._ensure_feed()

    def _run_feed(self, feed, gen):
        try:
            feed.connect()
        except Exception as e:
            self._on_error(gen, f"connect: {e}")
        self._feed_ended(gen)

    def _on_open(self, gen):
        with self.lock:
            if gen != self._gen:
                return
            self.open = True
            self._opened_gen = gen
            self._opened_at = time.time()
            clients, feed = list(self.clients), self.feed
        self.log(f"[FEED HUB] {self.label} socket open, shared by {len(clients)} engine(s)")
        for c in clients:
            for mode, lst in list(c.lists):
                self._subscribe(feed, c, mode, lst)
            c.send({"open": 1})

    def _on_tick(self, gen, tick):
        if gen != self._gen:
            return
        key = self.key_of(tick) if isinstance(tick, dict) else None
        if key is None:
            return
        with self.lock:
            clients = [c for c in self.clients if key in c.keys]
        for c in clients:
            c.send({"t": tick})

    def _on_error(self, gen, err):
        if gen != self._gen:
            return
        self.log(f"[FEED HUB] {self.label} socket: {err}")
        with self.lock:
            limit = is_limit_error(err)
            if limit:
                # the broker counts too many connects: retrying soon only keeps the block going
                self.fails = max(self.fails, 5)
                self.pause_until = time.time() + LIMIT_PAUSE_S
            clients = list(self.clients)
        if limit:
            self.log(f"[FEED HUB] {self.label} refused the connection (429): next try in {LIMIT_PAUSE_S} s")
        for c in clients:
            c.send({"error": str(err)})

    def _feed_ended(self, gen):
        """The upstream socket is gone: every engine reconnects (and so opens a new one, after the
        backoff when it never opened)."""
        with self.lock:
            if gen != self._gen:
                return
            if self._opened_gen != gen or time.time() - self._opened_at < GOOD_SOCKET_S:
                self.fails += 1       # never opened, or opened and dropped at once
            else:
                self.fails = 0
            self.feed, self.open = None, False
            self._gen += 1
            clients = list(self.clients)
        if clients:
            self.log(f"[FEED HUB] {self.label} socket closed: engines reconnect")
        for c in clients:
            c.close()

    def _heartbeat(self):
        while self.running:
            time.sleep(HEARTBEAT_S)
            with self.lock:
                feed = self.feed if self.open else None
                clients = list(self.clients)
            if not feed:
                continue
            pong = getattr(feed, "last_pong_timestamp", None) or 0
            if time.time() - pong > 30:
                continue          # the upstream socket went quiet: engines' watchdogs see it too
            for c in clients:
                c.send({"hb": 1})

    def stop(self):
        self.running = False
        for f in (lambda: self.srv.shutdown(socket.SHUT_RDWR), self.srv.close):
            try:
                f()
            except OSError:
                pass
        with self.lock:
            clients, feed = list(self.clients), self.feed
            self.feed, self.open = None, False
            self._gen += 1
        for c in clients:
            c.close()
        if feed:
            try:
                feed.close_connection()
            except Exception:
                pass


_HUBS = {}


def start_hub(make_feed, port=0, log=print, kind="DHAN", refresh=None):
    """Start the hub of this kind (DHAN / ANGEL) in this process (once) and publish its address in
    HUB_ENV / ANGEL_HUB_ENV, which every engine started after it inherits."""
    import os
    if kind not in _HUBS:
        h = FeedHub(make_feed, port=port, log=log, kind=kind, refresh=refresh)
        _HUBS[kind] = h
        os.environ[HUB_ENVS[kind]] = h.address
        log(f"[FEED HUB] one {h.label} socket for every symbol on {h.address}")
    return _HUBS[kind]


class HubFeed:
    """An engine's live-price socket through the hub: the DhanFeed interface (on_open / on_data /
    on_error / on_close, connect() blocks until the connection ends, subscribe(),
    close_connection(), last_pong_timestamp)."""

    def __init__(self, address, name="engine"):
        host, port = str(address).rsplit(":", 1)
        self.addr, self.name = (host, int(port)), name
        self.on_open = self.on_data = self.on_error = self.on_close = None
        self.last_pong_timestamp = None
        self.disconnect_code = None
        self.sock = None
        self._closing = False
        self._lock = threading.Lock()

    def _send(self, obj):
        data = (json.dumps(obj, separators=(",", ":")) + "\n").encode()
        with self._lock:
            self.sock.sendall(data)

    def connect(self):
        self.sock = socket.create_connection(self.addr, timeout=10)
        self.sock.settimeout(None)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.last_pong_timestamp = time.time()
        self._send({"hello": self.name})
        buf, opened = b"", False
        try:
            while not self._closing:
                data = self.sock.recv(262144)
                if not data:
                    break
                self.last_pong_timestamp = time.time()
                buf += data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    if "t" in msg:
                        if self.on_data:
                            self.on_data(self, msg["t"])
                    elif "open" in msg and not opened:
                        opened = True
                        if self.on_open:
                            self.on_open(self)
                    elif "error" in msg and self.on_error and not self._closing:
                        self.on_error(self, msg["error"])
        except OSError as e:
            if not self._closing and self.on_error:
                self.on_error(self, f"feed hub: {e}")
        if not self._closing and self.on_close:
            self.on_close(self)

    def subscribe(self, correlation_id, mode, token_list):
        self._send({"sub": token_list, "mode": mode})

    def close_connection(self):
        self._closing = True
        if self.sock:
            for f in (lambda: self.sock.shutdown(socket.SHUT_RDWR), self.sock.close):
                try:
                    f()
                except OSError:
                    pass
