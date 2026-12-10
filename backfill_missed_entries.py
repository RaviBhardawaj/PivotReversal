"""
Backfill classic-scanner BUY entries that the live scanner missed on a given day (e.g. a late start).

Candles: NSE's intraday chart (today only, no login), then Angel One 1-minute, then Dhan 1-minute.

It replays the day's real 1-minute option candles (Dhan) through the SAME state machine the live
scanner uses (StrategyStrikeState, BUY mode, locked strike pivots from strike_pivot_cache.json), and when
the rule fires it records the trade through ForwardTestTracker (same CSV / open-snapshot the sheet is
built from), then replays the candles after the entry through the tracker's own update_tick so SL / targets /
exits are handled by the normal code.

IMPORTANT: run it while the scanner app is STOPPED (the running app rewrites the open-trades snapshot),
then start the app again. Without --apply it works on a scratch copy and changes nothing.

    python3 backfill_missed_entries.py 2026-10-19 PE 23100 23050 23000            # dry run
    python3 backfill_missed_entries.py 2026-10-19 PE 23100 23050 23000 --apply    # write for real
    python3 backfill_missed_entries.py 2026-11-09 auto            # every 15M/1H strike, CE+PE, CURRENT expiry
    python3 backfill_missed_entries.py 2026-11-09 auto --apply    # only (dry run / for real)
    python3 backfill_missed_entries.py 2026-11-09 auto --next     # also the next expiry (only when asked)
    python3 backfill_missed_entries.py 2026-11-20 auto --only=CE --level=S1 --apply   # only CE entries from S1
"""
import importlib.util, json, os, shutil, sys, tempfile
from datetime import datetime as _real_dt

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, HERE)

args = [a for a in sys.argv[1:] if not a.startswith("--")]
APPLY = "--apply" in sys.argv
WITH_NEXT = "--next" in sys.argv          # next-expiry trades only when asked for; far expiries never
_opt = lambda name: next((a.split("=", 1)[1].upper() for a in sys.argv if a.startswith(f"--{name}=")), "")
ONLY_TYPE = _opt("only")                   # --only=CE / --only=PE: one option type
ONLY_LEVEL = _opt("level")                 # --level=S1 / S2 / S3: only entries from that level
AUTO = len(args) == 2 and args[1].lower() == "auto"
if len(args) < 3 and not AUTO:
    sys.exit(__doc__)
DAY, OPT = args[0], args[1].upper()
STRIKES = [] if AUTO else [int(x) for x in args[2:]]
SYMBOL = os.getenv("BACKFILL_SYMBOL", "NIFTY")
EXPIRY = os.getenv("BACKFILL_EXPIRY", "19OCT2026")

spec = importlib.util.spec_from_file_location("opt", os.path.join(HERE, "Options-angel_live-ok.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class FakeClock(_real_dt):
    _now = None

    @classmethod
    def now(cls, tz=None):
        return cls._now or _real_dt.now(tz)


def nse_ticks_to_bars(points, day):
    """NSE intraday chart points [[epoch_ms, price], ...] -> 1-minute candles of `day`, 09:15-15:29.
    NSE stamps IST wall-clock time as if it were UTC; real UTC epochs are moved to IST."""
    from datetime import timezone, timedelta as _td
    ist = timezone(_td(hours=5, minutes=30))
    raw = []
    for p in points or []:
        try:
            ms, px = float(p[0]), float(p[1])
        except (TypeError, ValueError, IndexError):
            continue
        if px > 0:
            raw.append((ms, px))
    if not raw:
        return []
    as_utc = [_real_dt.fromtimestamp(ms / 1000, timezone.utc).replace(tzinfo=None) for ms, _ in raw]
    in_session = sum(1 for t in as_utc if "09:15" <= t.strftime("%H:%M") <= "15:30")
    if in_session < len(as_utc) / 2:       # real UTC epochs: show them in IST
        as_utc = [_real_dt.fromtimestamp(ms / 1000, ist).replace(tzinfo=None) for ms, _ in raw]
    buckets = {}
    for t, (_, px) in sorted(zip(as_utc, raw)):
        if t.strftime("%Y-%m-%d") != day or not ("09:15" <= t.strftime("%H:%M") <= "15:29"):
            continue
        k = t.replace(second=0, microsecond=0)
        b = buckets.get(k)
        buckets[k] = [px, px, px, px] if b is None else [b[0], max(b[1], px), min(b[2], px), px]
    return [(k,) + tuple(v) for k, v in sorted(buckets.items())]


def nse_minute_bars(symbol, expiry, strike, opt_type, day):
    """Today's 1-minute candles of one option rebuilt from NSE's intraday chart (no broker login)."""
    import nse_feed
    exp = nse_feed.parse_expiry(expiry)
    sym = str(symbol).upper()
    ident = f"{'OPTIDX' if sym in getattr(nse_feed, 'INDEX_SYMBOLS', ('NIFTY', 'BANKNIFTY', 'FINNIFTY', 'MIDCPNIFTY')) else 'OPTSTK'}" \
            f"{sym}{exp:%d-%m-%Y}{opt_type.upper()}{float(strike):.2f}"
    c, last = nse_feed.client(), ""
    for path, params in (("/api/chart-databyindex", {"index": ident}),
                         ("/api/NextApi/apiClient/GetQuoteApi",
                          {"functionName": "getSymbolChartData", "symbol": ident, "days": "1D"})):
        try:
            d = c.get_json(path, params)
        except Exception as e:
            last = str(e)
            continue
        if isinstance(d, dict) and isinstance(d.get("data"), dict):
            d = d["data"]
        pts = (d.get("grapthData") or d.get("graphData") or []) if isinstance(d, dict) else d
        bars = nse_ticks_to_bars(pts, day)
        if bars:
            return bars
        last = f"{path}: no points for {day}"
    raise RuntimeError(f"{ident}: {last}")


if True:
    # own candle chain, so the script works with any app file: NSE chart (today), Angel, Dhan
    def _angel_bars(exch, token, day):
        rows = m._angel_candle_rows({"exchange": exch, "symboltoken": str(token), "interval": "ONE_MINUTE",
                                     "fromdate": f"{day} 09:15", "todate": f"{day} 15:30"})
        out = []
        for r in rows:
            try:
                t = _real_dt.fromisoformat(str(r[0])).replace(tzinfo=None)
            except ValueError:
                continue
            if t.strftime("%Y-%m-%d") == day and "09:15" <= t.strftime("%H:%M") <= "15:29" and min(r[2:5]) > 0:
                out.append((t,) + tuple(r[1:5]))
        return sorted(out)

    def _option_minute_bars(symbol, expiry, strike, opt_type, day, token=None):
        exch = "BFO" if str(symbol).upper() in ("SENSEX", "BANKEX") else "NFO"
        why = []
        if day == _real_dt.now().strftime("%Y-%m-%d"):
            try:
                b = nse_minute_bars(symbol, expiry, strike, opt_type, day)
                if b:
                    return b
                why.append("NSE: no chart data")
            except Exception as e:
                why.append(f"NSE: {e}")
        if token and hasattr(m, "_angel_candle_rows"):
            try:
                b = _angel_bars(exch, token, day)
                if b:
                    return b
                why.append("Angel: no candles")
            except Exception as e:
                why.append(f"Angel: {e}")
        try:
            b = m.dhan_minute_bars(symbol, expiry, strike, opt_type, day)
            if b:
                return b
            why.append("Dhan: no candles")
        except Exception as e:
            why.append(f"Dhan: {e}")
        raise RuntimeError("; ".join(why))
    m.option_minute_bars = _option_minute_bars

m.datetime = FakeClock                     # the tracker stamps entry / exit times from this clock

if APPLY:
    csv_path, state_path = m.FORWARD_TEST_FILE, os.path.splitext(m.FORWARD_TEST_FILE)[0] + "_open.json"
else:
    tmp = tempfile.mkdtemp(prefix="backfill_dry_")
    csv_path = os.path.join(tmp, "forward_test_trades.csv")
    for src in (m.FORWARD_TEST_FILE, os.path.splitext(m.FORWARD_TEST_FILE)[0] + "_open.json"):
        if os.path.exists(src):
            shutil.copy(src, os.path.join(tmp, os.path.basename(src)))
    state_path = os.path.splitext(csv_path)[0] + "_open.json"
    print(f"[dry run] working on a scratch copy in {tmp}")

ft = m.ForwardTestTracker(csv_path)
ft.paper_only = True                       # backfill never sends a broker order

cache = json.load(open("strike_pivot_cache.json"))["strikes"]
existing = set()
with open(csv_path, newline="") as f:
    import csv as _csv
    for r in _csv.DictReader(f):
        existing.add((r.get("Date"), r.get("Symbol"), r.get("Type"), str(r.get("Strike")), r.get("Expiry"), r.get("Action")))

# BUY trade ids already in the CSV / open snapshot: SYMBOL_TYPE_STRIKE_EXPIRY_YYYYMMDD_...
# (a SELL on the same contract does not block a missed BUY: the id has no side, so check Action)
existing_ids = set()
with open(csv_path, newline="") as f:
    for r in _csv.DictReader(f):
        if r.get("Action") == "BUY":
            existing_ids.add(str(r.get("Trade_ID", "")))
for t in list(getattr(ft, "active_trades", {}).values()):
    if t.get("Action") == "BUY":
        existing_ids.add(str(t.get("Trade_ID", "")))

def tf_of(stk):
    f15 = f1h = set()
    try:
        foc = json.load(open("multi_symbol_levels.json"))[SYMBOL]["focus"]
        f15 = set(foc.get("15M", {}).get("all_4", []) + foc.get("15M", {}).get("all_6", []))
        f1h = set(foc.get("1H", {}).get("all_4", []) + foc.get("1H", {}).get("all_6", []))
    except Exception:
        pass
    if stk in f15 and stk in f1h: return "15M / 1H"
    if stk in f15: return "15M Intraday"
    if stk in f1h: return "1H Structure"
    return ""

def day_expiries(day, expiries, with_next=False):
    """The current expiry on `day` (nearest one not yet expired), plus the next one if asked."""
    d = _real_dt.strptime(day, "%Y-%m-%d").date()
    def _dt(e):
        try:
            return _real_dt.strptime(str(e).upper(), "%d%b%Y").date()
        except ValueError:
            return None
    open_ = sorted({e for e in expiries if _dt(e) and _dt(e) >= d}, key=_dt)
    return open_[:2] if with_next else open_[:1]

if AUTO:
    ALLOWED = day_expiries(DAY, [s.get("expiry") for s in cache.values()], WITH_NEXT)
    print(f"Expiries replayed: {', '.join(ALLOWED) or 'none'}"
          + ("" if WITH_NEXT else "  (current only; add --next for the next expiry)"))
    ft.set_allowed_expiries(ALLOWED or None)
    jobs = sorted({(s.get("opt_type"), int(s["strike"]), s.get("expiry")) for s in cache.values()
                   if s.get("opt_type") in ("CE", "PE") and tf_of(int(s["strike"]))
                   and s.get("expiry") in ALLOWED})
else:
    jobs = [(OPT, stk, EXPIRY) for stk in STRIKES]
if ONLY_TYPE:
    jobs = [j for j in jobs if j[0] == ONLY_TYPE]
print(f"{len(jobs)} contracts to replay" + (f" ({ONLY_TYPE} only)" if ONLY_TYPE else "")
      + (f", entries from {ONLY_LEVEL} only" if ONLY_LEVEL else ""))

for OPT, stk, EXPIRY in jobs:
    TF = tf_of(stk) or "15M Intraday"
    key = (DAY, SYMBOL, OPT, str(stk), EXPIRY, "BUY")
    id_prefix = f"{SYMBOL}_{OPT}_{stk}_{EXPIRY}_{DAY.replace('-', '')}"
    if key in existing or any(i.startswith(id_prefix) for i in existing_ids):
        print(f"{EXPIRY} {stk} {OPT}: a BUY already exists for {DAY} - skipped")
        continue
    piv = next((s for s in cache.values()
                if s.get("opt_type") == OPT and int(s["strike"]) == stk and s.get("expiry") == EXPIRY), None)
    if not piv:
        print(f"{stk} {OPT}: no strike levels in strike_pivot_cache.json - skipped")
        continue
    tok = str(piv.get("token") or next((k for k, s in cache.items() if s is piv), ""))
    try:
        bars = m.option_minute_bars(SYMBOL, EXPIRY, stk, OPT, DAY, token=tok)
    except Exception as e:
        print(f"{stk} {OPT}: no 1-min candles ({e}) - skipped")
        continue

    st = m.StrategyStrikeState(OPT, stk, expiry=EXPIRY, mode="BUY")
    dh = dl = 0.0
    entry_i = None
    entry_px = 0.0
    for i, (t, o, h, l, c) in enumerate(bars):
        tt = t.replace(tzinfo=None)
        dh = max(dh, h)
        dl = l if not dl else min(dl, l)
        for px in ((o, l, h, c) if c >= o else (o, h, l, c)):
            st.update_tick(px, piv, tt, opt_high=dh, opt_low=dl)
            entry_px = px
            if st.state == "CONFIRMED_BUY":
                break
        if st.state == "CONFIRMED_BUY":
            entry_i = i
            break
    if entry_i is None:
        print(f"{stk} {OPT}: rule never fired on {DAY} - no entry")
        continue
    if ONLY_LEVEL and st.trigger_level != ONLY_LEVEL:
        print(f"{stk} {OPT}: first entry was from {st.trigger_level}, not {ONLY_LEVEL} - skipped")
        continue

    t_entry = bars[entry_i][0].replace(tzinfo=None)
    FakeClock._now = t_entry
    # same as the live app: recorded at the price that traded when the rule fired
    tr = ft.log_entry(SYMBOL, OPT, stk, "BUY", round(entry_px, 2), st.entry_sl,
                      *st.targets[:5], opt_piv=piv, timeframe=TF,
                      token=str(next((k for k, s in cache.items() if s is piv), "")), exchange="NFO",
                      expiry=EXPIRY)
    if not tr:
        print(f"{stk} {OPT}: tracker refused the entry (a trade on this contract is still open, e.g. a SELL)")
        continue
    tr["Order_ID"] = "BACKFILLED: rule replay of the day's 1-min candles"
    ft._save_snapshot()
    print(f"{EXPIRY} {stk} {OPT} [{TF}]: BACKFILLED BUY @ {round(entry_px, 2)} (conf high {st.entry_price}) at {t_entry:%H:%M} | SL {st.entry_sl} | T {st.targets}")

    for (t, o, h, l, c) in bars[entry_i + 1:]:
        FakeClock._now = t.replace(tzinfo=None)
        for px in ((o, l, h, c) if c >= o else (o, h, l, c)):
            ft.update_tick(OPT, stk, px, EXPIRY, SYMBOL)
        if tr.get("Status") != "ACTIVE":
            break
    print(f"    -> now {tr.get('Status')} | last {tr.get('Current_Price')} | hit T{tr.get('Target_Hit')} | "
          f"{tr.get('Exit_Reason')} | PnL {tr.get('PnL_Pts')} pts")

FakeClock._now = None
print("\nDone." + ("" if APPLY else " (dry run - nothing written to the real files)"))
