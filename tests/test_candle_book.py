"""Live candles for the dashboard charts (candle_book.py): ticks fold into 1-minute candles,
history merges under them, and 5-minute candles are built from the 1-minute ones."""
import os
import sys
import threading
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from candle_book import CandleBook, MAX_MINUTES  # noqa: E402

D = datetime(2026, 12, 29)
K = ("OPT", "PE", 82100, "31DEC2026")
fails = 0


def check(name, ok, info=""):
    global fails
    print(("PASS " if ok else "FAIL ") + name + (f"  ({info})" if info and not ok else ""))
    fails += 0 if ok else 1


def t(h, m, s=0):
    return D.replace(hour=h, minute=m, second=s)


# A. ticks in one minute make one candle: first = open, max/min, last = close
b = CandleBook()
for px, s in ((120, 1), (125, 10), (118, 30), (122, 59)):
    b.add(K, px, t(9, 50, s))
b.add(K, 130, t(9, 51, 2))
bars = b.bars(K, 1)
check("A1 two 1-minute candles", len(bars) == 2, bars)
check("A2 o/h/l/c of the first minute", bars[0][1:] == [120, 125, 118, 122], bars[0])
check("A3 the new minute opens at its first tick", bars[1][1:] == [130, 130, 130, 130], bars[1])

# B. bad prices are ignored
b.add(K, 0, t(9, 52)); b.add(K, None, t(9, 52)); b.add(K, "x", t(9, 52))
check("B1 zero, None and text are ignored", len(b.bars(K, 1)) == 2)

# C. 5-minute candles from 1-minute ones, on the clock (09:50-09:54, 09:55-…)
c = CandleBook()
for i, px in enumerate((100, 104, 99, 101, 103, 110, 108)):
    c.add(K, px, t(9, 50 + i, 5))
five = c.bars(K, 5)
check("C1 two 5-minute candles", len(five) == 2, five)
check("C2 first: open 100, high 104, low 99, close 103", five[0][1:] == [100, 104, 99, 103], five[0])
check("C3 second starts at 09:55", datetime.fromtimestamp(five[1][0]) == t(9, 55), five[1])
check("C4 unknown timeframe falls back to 1 minute", len(c.bars(K, 7)) == 7)

# D. history fills the morning; the forming live minute keeps its live close
h = CandleBook()
h.add(K, 221.1, t(11, 47, 20))
h.seed(K, [(t(9, 15), 130, 131, 129, 130.5), (t(9, 16), 130.5, 133, 130, 132),
           (t(11, 47), 219, 223, 218, 220)])
one = h.bars(K, 1)
check("D1 history and live together", len(one) == 3, one)
check("D2 morning minute from history", one[0][1:] == [130, 131, 129, 130.5], one[0])
check("D3 forming minute: history open, live close", one[-1][1] == 219 and one[-1][4] == 221.1, one[-1])
check("D4 seeded state", h.state(K) == "ok")
h.seed(K, [(t(9, 17), 0, 1, 1, 1), ("bad",)])
check("D5 bad history rows are skipped", len(h.bars(K, 1)) == 3)

# E. history is fetched once per key, in the background, and an error is kept for a retry
calls = []
done = threading.Event()


def fetch(key):
    calls.append(key)
    done.set()
    return [(t(9, 15), 10, 11, 9, 10.5)]


e = CandleBook(fetch=fetch, min_gap_s=0)
st = e.ensure_seeded(K)
done.wait(3)
for _ in range(50):
    if e.state(K) == "ok":
        break
    threading.Event().wait(0.02)
e.ensure_seeded(K)
check("E1 first request starts the fetch", st == "pending")
check("E2 one fetch only", len(calls) == 1, calls)
check("E3 history arrived", e.bars(K, 1) and e.bars(K, 1)[0][1] == 10)

bad = CandleBook(fetch=lambda k: (_ for _ in ()).throw(RuntimeError("DH-904 rate limit")), min_gap_s=0)
bad.ensure_seeded(K, wait=True)
check("E4 the error is kept", bad.state(K).startswith("history: DH-904"), bad.state(K))
bad.retry_failed()
check("E5 retry_failed clears it", bad.state(K) == "")
check("E6 no source", CandleBook().ensure_seeded(K) == "no history source")

# F. only the newest day is returned, and old minutes are trimmed
f = CandleBook()
f.add(K, 50, datetime(2026, 12, 28, 15, 0))
f.add(K, 60, t(9, 15))
check("F1 newest day only", len(f.bars(K, 1)) == 1 and f.bars(K, 1)[0][1] == 60)
g = CandleBook()
for i in range(MAX_MINUTES + 30):
    g.add(K, 100 + i % 7, datetime(2026, 12, 20) .replace(hour=0) + __import__("datetime").timedelta(minutes=i))
check("F2 at most MAX_MINUTES kept", len(g._bars[K]) == MAX_MINUTES)

# G. a failed or empty history is asked again by itself after RETRY_S (AJ, 29 Dec: charts showed
#    only the minutes since the page opened)
import candle_book as _cb
calls = []
def flaky(key):
    calls.append(1)
    if len(calls) == 1:
        raise RuntimeError("Dhan: 429 too many requests")
    if len(calls) == 2:
        return []
    return [(t(9, 15), 10, 11, 9, 10.5)]
h = CandleBook(fetch=flaky, min_gap_s=0)
h.ensure_seeded(K, wait=True)
check("G1 error noted", str(h.state(K)).startswith("history:"), h.state(K))
h.ensure_seeded(K, wait=True)
check("G2 not asked again at once", len(calls) == 1, len(calls))
h._err_at[K] -= _cb.RETRY_S + 1
h.ensure_seeded(K, wait=True)
check("G3 asked again a minute later; empty answer is not 'ok'", len(calls) == 2 and str(h.state(K)).startswith("history:"), (len(calls), h.state(K)))
h._err_at[K] -= _cb.RETRY_S + 1
h.ensure_seeded(K, wait=True)
check("G4 third try loads the morning", len(calls) == 3 and h.state(K) == "ok" and len(h.bars(K, 1)) >= 1, (len(calls), h.state(K)))

print("ALL PASS" if not fails else f"{fails} FAILED")
sys.exit(1 if fails else 0)
