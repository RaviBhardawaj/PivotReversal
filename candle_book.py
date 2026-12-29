"""Live candles for the dashboard charts, built from the prices the engine already receives.

No new broker connection: a sampler reads the shared feed's last price once a second and folds
it into 1-minute candles. The session's earlier minutes come once per contract from the same
1-minute history the catch-up uses (Dhan first, Angel One as the backup), so a chart opened at
11:47 still starts at the open. History wins for the minutes it covers; live prices own the
minute that is forming and every minute after the history ends.

Bars are (minute datetime, open, high, low, close). Pure logic, no network: the caller passes
the fetch function, so the tests run on made-up prices.
"""
import threading
import time
from datetime import datetime, timedelta

MAX_MINUTES = 900          # a little over one MCX session; older minutes are dropped
TF_OK = (1, 3, 5, 15, 30, 60)


def _minute(t: datetime) -> datetime:
    return t.replace(second=0, microsecond=0)


RETRY_S = 60.0               # a contract whose history failed is asked again after this


class CandleBook:
    """1-minute candles per key. A key is any hashable, e.g. ("OPT", "PE", 82100, "31DEC2026")."""

    def __init__(self, fetch=None, min_gap_s: float = 0.4, now=None):
        self._bars = {}            # key -> {minute: [o, h, l, c]}
        self._seeded = {}          # key -> "ok" | "pending" | error text
        self._err_at = {}          # key -> when its history last failed (asked again after RETRY_S)
        self._lock = threading.Lock()
        self._fetch = fetch        # fetch(key) -> [(datetime, o, h, l, c), ...]
        self._fetch_lock = threading.Lock()   # one history request at a time (Dhan: 5 a second)
        self._min_gap = min_gap_s
        self._last_fetch = 0.0
        self._now = now or datetime.now

    # ── live prices ──
    def add(self, key, price: float, t: datetime = None):
        """Fold one price into the key's forming 1-minute candle."""
        try:
            px = float(price)
        except (TypeError, ValueError):
            return
        if px <= 0:
            return
        m = _minute(t or self._now())
        with self._lock:
            book = self._bars.setdefault(key, {})
            b = book.get(m)
            if b is None:
                book[m] = [px, px, px, px]
                if len(book) > MAX_MINUTES:
                    for old in sorted(book)[:len(book) - MAX_MINUTES]:
                        del book[old]
            else:
                b[1] = max(b[1], px)
                b[2] = min(b[2], px)
                b[3] = px

    # ── history ──
    def seed(self, key, bars):
        """Merge history: it replaces the live minutes it covers, except the newest live minute
        when the history ends at that same minute (it may still be forming)."""
        clean = []
        for b in bars or []:
            try:
                t, o, h, l, c = b[0], float(b[1]), float(b[2]), float(b[3]), float(b[4])
            except (TypeError, ValueError, IndexError):
                continue
            if min(o, h, l, c) <= 0:
                continue
            if getattr(t, "tzinfo", None):
                t = t.replace(tzinfo=None)
            clean.append((_minute(t), [o, h, l, c]))
        with self._lock:
            book = self._bars.setdefault(key, {})
            newest_live = max(book) if book else None
            for m, ohlc in clean:
                if m == newest_live and m in book:
                    live = book[m]   # keep the live close; widen with the history's range
                    book[m] = [ohlc[0], max(ohlc[1], live[1]), min(ohlc[2], live[2]), live[3]]
                else:
                    book[m] = ohlc
            # nothing came back (e.g. the data API had no candles yet): noted, asked again later
            self._seeded[key] = "ok" if clean else "history: no candles came back"
            if not clean:
                self._err_at[key] = time.time()

    def ensure_seeded(self, key, wait: bool = False):
        """Fetch the key's history once, in the background unless wait. Returns its state."""
        with self._lock:
            st = self._seeded.get(key)
            if st not in (None, "ok", "pending") and time.time() - self._err_at.get(key, 0) >= RETRY_S:
                st = None              # a failed history is asked again a minute later, by itself
            if st is not None or self._fetch is None:
                return st or "no history source"
            self._seeded[key] = "pending"

        def run():
            with self._fetch_lock:
                gap = self._min_gap - (time.time() - self._last_fetch)
                if gap > 0:
                    time.sleep(gap)
                try:
                    bars = self._fetch(key)
                    self._last_fetch = time.time()
                    self.seed(key, bars)
                except Exception as e:      # noted, and tried again on a later request
                    self._last_fetch = time.time()
                    with self._lock:
                        self._seeded[key] = f"history: {str(e)[:160]}"
                        self._err_at[key] = time.time()
        if wait:
            run()
        else:
            threading.Thread(target=run, name="candle-seed", daemon=True).start()
        return "pending"

    def retry_failed(self):
        """Forget history errors so the next request tries again."""
        with self._lock:
            for k, v in list(self._seeded.items()):
                if v not in ("ok", "pending"):
                    del self._seeded[k]

    # ── read ──
    def bars(self, key, tf: int = 1, day=None):
        """Candles of tf minutes, oldest first, as [epoch seconds, o, h, l, c]. day: only that
        date (default: the newest day the key has)."""
        tf = int(tf) if int(tf) in TF_OK else 1
        with self._lock:
            items = sorted((m, list(v)) for m, v in self._bars.get(key, {}).items())
        if not items:
            return []
        want = day or items[-1][0].date()
        out, cur = [], None
        for m, (o, h, l, c) in items:
            if m.date() != want:
                continue
            mins = m.hour * 60 + m.minute
            start = m.replace(hour=0, minute=0) + timedelta(minutes=mins - mins % tf)
            if cur and cur[0] == start:
                cur[2] = max(cur[2], h)
                cur[3] = min(cur[3], l)
                cur[4] = c
            else:
                cur = [start, o, h, l, c]
                out.append(cur)
        return [[int(b[0].timestamp()), round(b[1], 2), round(b[2], 2), round(b[3], 2), round(b[4], 2)] for b in out]

    def state(self, key):
        with self._lock:
            return self._seeded.get(key, "")

    def keys(self):
        with self._lock:
            return list(self._bars)
