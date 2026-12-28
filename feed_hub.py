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
"""
import json
import socket
import threading
import time

HUB_ENV = "PIVOT_FEED_HUB"
HEARTBEAT_S = 3


def tick_keys(token_list):
    """{(segment, app token)} that the prices of this subscription arrive under (DhanFeed maps
    the index spot tokens to IDX_I and back)."""
    from dhan_data import ANGEL_INDEX_TO_DHAN, EXCHANGE_TYPE_TO_SEG
    keys = set()
    for item in token_list or []:
        et = item.get("exchangeType")
        for t in item.get("tokens", []):
            t = str(t)
            if t in ANGEL_INDEX_TO_DHAN or (et == 3 and t == "1"):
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
        data = (json.dumps(obj, separators=(",", ":")) + "\n").encode()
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
    def __init__(self, make_feed, host="127.0.0.1", port=0, log=print):
        self.make_feed, self.log = make_feed, log
        self.lock = threading.RLock()
        self.clients = []
        self.feed = None           # the Dhan socket (DhanFeed) while one is up
        self.open = False
        self._gen = 0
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

    def _from_client(self, c, msg):
        if "hello" in msg:
            c.name = str(msg["hello"])
            self.log(f"[FEED HUB] {c.name} joined the shared Dhan socket")
        if "sub" in msg:
            lst = msg.get("sub") or []
            with self.lock:
                c.lists.append(lst)
                c.keys |= tick_keys(lst)
                feed = self.feed if self.open else None
            if feed:
                try:
                    feed.subscribe("hub", 0, lst)
                except Exception as e:
                    self.log(f"[FEED HUB] subscribe for {c.name} failed: {e}")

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
            self.log("[FEED HUB] no engine left: Dhan socket closed")
            try:
                feed.close_connection()
            except Exception:
                pass

    # ── the Dhan socket ──
    def _ensure_feed(self):
        with self.lock:
            if self.feed is not None:
                return
            self._gen += 1
            gen = self._gen
            try:
                feed = self.make_feed()
            except Exception as e:
                self.log(f"[FEED HUB] Dhan socket not available: {e}")
                for c in list(self.clients):
                    c.send({"error": f"Dhan: {e}"})
                    c.close()
                return
            self.feed, self.open = feed, False
        feed.on_open = lambda ws: self._on_open(gen)
        feed.on_data = lambda ws, tick: self._on_tick(gen, tick)
        feed.on_error = lambda ws, err: self._on_error(gen, err)
        feed.on_close = lambda ws: None
        threading.Thread(target=self._run_feed, args=(feed, gen), name="feed-hub-dhan", daemon=True).start()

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
            clients, feed = list(self.clients), self.feed
        self.log(f"[FEED HUB] Dhan socket open, shared by {len(clients)} engine(s)")
        for c in clients:
            for lst in list(c.lists):
                try:
                    feed.subscribe("hub", 0, lst)
                except Exception as e:
                    self.log(f"[FEED HUB] subscribe for {c.name} failed: {e}")
            c.send({"open": 1})

    def _on_tick(self, gen, tick):
        if gen != self._gen:
            return
        key = (tick.get("segment"), str(tick.get("token")))
        with self.lock:
            clients = [c for c in self.clients if key in c.keys]
        for c in clients:
            c.send({"t": tick})

    def _on_error(self, gen, err):
        if gen != self._gen:
            return
        self.log(f"[FEED HUB] Dhan socket: {err}")
        with self.lock:
            clients = list(self.clients)
        for c in clients:
            c.send({"error": str(err)})

    def _feed_ended(self, gen):
        """The Dhan socket is gone: every engine reconnects (and so opens a new one)."""
        with self.lock:
            if gen != self._gen:
                return
            self.feed, self.open = None, False
            self._gen += 1
            clients = list(self.clients)
        if clients:
            self.log("[FEED HUB] Dhan socket closed: engines reconnect")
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
                continue          # the Dhan socket went quiet: engines' watchdogs see it too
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


_HUB = None


def start_hub(make_feed, port=0, log=print):
    """Start the hub in this process (once) and publish its address in HUB_ENV."""
    import os
    global _HUB
    if _HUB is None:
        _HUB = FeedHub(make_feed, port=port, log=log)
        os.environ[HUB_ENV] = _HUB.address
        log(f"[FEED HUB] one Dhan socket for NIFTY and Crude on {_HUB.address}")
    return _HUB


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
        self._send({"sub": token_list})

    def close_connection(self):
        self._closing = True
        if self.sock:
            for f in (lambda: self.sock.shutdown(socket.SHUT_RDWR), self.sock.close):
                try:
                    f()
                except OSError:
                    pass
