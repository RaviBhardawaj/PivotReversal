"""Open 5-lot TEST trades show the lots already booked and the right next target (AJ, 1 Jan: the four
NIFTY CE trades showed 0/5 lots and "Next T1 · 8.25 away" with T1 booked and the price above it),
and a chart's entry arrow sits on the candle the entry fell in, not the next one.
Run: python3 tests/test_open_trade_hits.py"""
import os, sys, re, json, shutil, subprocess
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import trade_report as tr

fails = []
def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok:
        fails.append(msg)

def row(entry, ltp, high, targets, hit=None, action="BUY", low=None):
    r = dict(Trade_ID="NIFTY_CE_25300_BUY", Date="2027-01-01", Symbol="NIFTY", Type="CE", Strike=25300, Action=action,
             Entry_Price=entry, SL=entry - 15, Current_Price=ltp, Order_ID="NO ORDER (TEST)", Status="ACTIVE",
             Trade_High=high, Trade_Low=low if low is not None else entry,
             **{f"Target_{i + 1}": v for i, v in enumerate(targets)})
    if hit is not None:
        r["Target_Hit"] = hit
    return r

# 1. the screenshot's trades: T1 reached, 1 of 5 lots booked, points as on screen
cases = [("25300 CE", row(78.20, 118.50, 119.0, [110.25, 130, 150, 170, 190], 1), 38.65),
         ("25400 CE", row(49.50, 74.95, 76.0, [72.35, 90, 110, 130, 150], 1), 24.93),
         ("25650 CE", row(13.25, 17.85, 21.5, [20.95, 30, 40, 50, 60], 1), 5.22),
         ("25750 CE", row(7.95, 9.20, 12.5, [12.20, 16, 20, 24, 28], 1), 1.85)]
for name, r, pts in cases:
    n = tr._norm(r, "ACTIVE", "NIFTY", False)
    check(n["hits"] == 1 and n["lots"] - n["lots_open"] == 1 and n["pts"] == pts,
          f"{name}: T1 hit, 1/5 booked, {n['pts']} pts (want {pts}) -> hits {n['hits']}, lots open {n['lots_open']}")

# 2. targets reached from the high alone (no Target_Hit), SELL from the low, none reached
check(tr.targets_hit(row(78.2, 118.5, 131, [110.25, 130, 150, 170, 190])) == 2, "BUY high past T2: 2 hits")
check(tr.targets_hit(row(100, 80, 100, [90, 80, 70, 60, 50], action="SELL", low=79)) == 2, "SELL low past T2: 2 hits")
check(tr.targets_hit(row(100, 80, 100, [90, 80, 70, 60, 50], action="SELL", low=0)) == 0, "SELL, no low: 0 hits")
check(tr.targets_hit(row(78.2, 90, 95, [110.25, 130, 150, 170, 190])) == 0, "below T1: 0 hits")

# 3. the screens: withRecHits lifts a row still shown "Active" to the record's targets
JS = open(os.path.join(ROOT, "glass_web", "glass.js"), encoding="utf-8").read()
fn = re.search(r"^function withRecHits\(i, t\) \{.*?^\}", JS, re.S | re.M)
check(bool(fn), "glass.js has withRecHits")
AN = open(os.path.join(ROOT, "glass_web", "analyst.js"), encoding="utf-8").read()
arrow = re.search(r"const es = String\(tt\.entry_time\)\.slice\(0, 8\).*?let j = -1; bars\.forEach\(\(b, k\) => \{ if \(hm\(b\) <= es\) j = k; \}\);", AN, re.S)
check(bool(arrow), "analyst.js: entry arrow on the last candle started at or before the entry")
if fn and arrow and shutil.which("node"):
    code = fn.group(0) + ";" + r"""
const out = [];
out.push(withRecHits({hits: 0}, {status: "OPEN", hits: 1}).hits);
out.push(withRecHits({hits: 2}, {status: "OPEN", hits: 1}).hits);
out.push(withRecHits({hits: 0}, {status: "CLOSED", hits: 3}).hits);
out.push(withRecHits({hits: 0}, null).hits);
process.env.TZ = "Asia/Kolkata";
const d0 = Date.UTC(2027, 0, 1, 3, 45) / 1000;            // 09:15 IST
const bars = [0, 1, 2, 3, 4, 5].map((k) => [d0 + k * 300]); // 09:15 .. 09:40 5-min candles
const tt = {entry_time: "09:31:00"};
""" + arrow.group(0) + r"""
out.push(j);
console.log(JSON.stringify(out));"""
    env = dict(os.environ, TZ="Asia/Kolkata")
    out = json.loads(subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True, env=env).stdout)
    check(out == [1, 2, 0, 0, 3], f"record hits on screen rows; 09:31 entry on the 09:30 candle (index 3) -> {out}")
elif fn:
    print("skip node not installed")

print("FAILED: " + "; ".join(fails) if fails else "ALL OK")
sys.exit(1 if fails else 0)
