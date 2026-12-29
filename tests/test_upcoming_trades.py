"""Upcoming trades (AJ, 28 Dec): every setup that has not triggered yet, with the entry level, the
provisional SL and T1-T5, built with the Next-day plan's rules and the live strategy stage.
No login, no orders, no market data. Run: python3 tests/test_upcoming_trades.py"""
import os, sys, types
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import next_day_orders as ndo
import upcoming_trades as ut

fails = []
def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok: fails.append(msg)

EXP = "29DEC2026"
def lv(ot, k, s3, s2, s1, p, r1, r2, r3, close=0):
    return {"opt_type": ot, "strike": k, "expiry": EXP, "symbol": f"NIFTY{EXP}{k}{ot}", "token": f"{k}{ot}",
            "S3": s3, "S2": s2, "S1": s1, "P": p, "R1": r1, "R2": r2, "R3": r3, "prev_c": close}
levels = {"a": lv("CE", 25800, 20, 40, 55, 80, 105, 120, 145, close=63),
          "b": lv("PE", 25500, 10, 30, 45, 70, 95, 110, 135, close=45.3),
          "c": lv("CE", 26000, 5, 8, 12, 20, 28, 33, 40, close=15)}         # not a traded strike
focus = {"15M": {"buy_pairs": [("CE", 25800), ("PE", 25500)]}, "1H": {"buy_pairs": [("PE", 25500)]}}
EL = {"CE": "S1", "PE": "S1S2", "SELL": "OFF"}
setups, missing = ndo.build_setups("NIFTY", "2026-12-29", EXP, focus, levels, EL)
check(not missing and len(setups) == 3, f"setups from the plan rules: CE S1, PE S1 + S2 ({len(setups)})")
check({(s["type"], s["level"]) for s in setups} == {("CE", "S1"), ("PE", "S1"), ("PE", "S2")}, "only traded strikes, at the Entry levels card's levels")

# ── before any sweep: the SL is "LL at entry" with the plan reference, never a fixed number ──
ltp = {("CE", 25800): 63.0, ("PE", 25500): 45.3}
rows = ut.build_rows("NIFTY", "NIFTY", "2026-12-29", "today", setups, {}, lambda o, k, e: ltp.get((o, k), 0), EL, "live")
ce = next(r for r in rows if r["type"] == "CE")
check(ce["entry"] == 55 and ce["targets"] == [80, 105, 120, 145, 152.25], f"CE S1: entry S1, targets P R1 R2 R3 R3+5% ({ce['entry']} {ce['targets']})")
check(ce["sl"]["value"] == 0 and ce["sl"]["text"] == "LL at entry" and ce["sl"]["ref"] == 40 and ce["sl"]["provisional"],
      f"SL before the sweep: LL at entry, plan reference S2 ({ce['sl']})")
check(ce["stage"] == "waiting" and ce["dist_pct"] == round((63 - 55) / 55 * 100, 2), f"waiting, distance to entry {ce['dist_pct']}%")
pe1 = next(r for r in rows if r["type"] == "PE" and r["level"] == "S1")
check(pe1["stage"] == "near", f"price at S1 (within 1%): near ({pe1['stage_text']})")
check(rows[0] is pe1, "the setup closest to triggering is listed first")

# ── swept: the LL so far, marked provisional ──
St = lambda **k: types.SimpleNamespace(**{"state": "WAITING", "trigger_level": "S1", "trade_status": "Waiting", "ll": 0.0, "hh": 0.0,
                                         "conf_high": 0.0, "conf_low": 0.0, "retest_done": False, "sl_hit_count": 0, "last_ltp": 0.0, **k})
feed_states = {("CE", 25800, EXP, "BUY"): St(state="SWEEP_S1", ll=49.4), ("CE", 25800, EXP, "SELL"): St(trigger_level="R2"),
               ("CE", 25800, EXP): St(), ("PE", 25500, EXP, "BUY"): St()}
states = ut.states_from_feed(feed_states)
check(set(states) == {("CE", 25800, EXP, "BUY"), ("CE", 25800, EXP, "SELL"), ("PE", 25500, EXP, "BUY")}, "per-side states only")
rows = ut.build_rows("NIFTY", "NIFTY", "2026-12-29", "today", setups, states, lambda o, k, e: ltp.get((o, k), 0), EL, "live")
ce = next(r for r in rows if r["type"] == "CE")
check(ce["stage"] == "sweep" and ce["sl"]["value"] == 49.4 and ce["sl"]["provisional"] and "LL 49.40" == ce["sl"]["text"],
      f"swept S1: SL = LL so far, provisional ({ce['sl']['text']})")
check(ce["rr"] == f"{(80 - 55) / (55 - 49.4):.1f}:1", f"R:R from the LL so far ({ce['rr']})")
for st, key in (("RECLAIM_S1", "reclaim"), ("RETEST_S1", "retest"), ("TRADING_IN_FAVOR_BUY", "break"), ("CONFIRMED_BUY", "confirmed")):
    s = ut.states_from_feed({("CE", 25800, EXP, "BUY"): St(state=st, ll=49.4, conf_high=58.2)})
    r = next(r for r in ut.build_rows("NIFTY", "NIFTY", "x", "today", setups, s, None, EL) if r["type"] == "CE")
    check(r["stage"] == key, f"{st} -> {key}: {r['stage_text']}")

# ── triggered or done for the day: not upcoming ──
for ts in ("Active", "Target 2 Hit"):
    s = ut.states_from_feed({("CE", 25800, EXP, "BUY"): St(state="CONFIRMED_BUY", trade_status=ts, ll=49.4)})
    check(not [r for r in ut.build_rows("NIFTY", "NIFTY", "x", "today", setups, s, None, EL) if r["type"] == "CE"],
          f"{ts}: in Live trades, not upcoming")
s = ut.states_from_feed({("CE", 25800, EXP, "BUY"): St(trade_status="Target 5 Hit Closed")})
check(not [r for r in ut.build_rows("NIFTY", "NIFTY", "x", "today", setups, s, None, EL) if r["type"] == "CE"], "closed at a target: no more trades today")
s = ut.states_from_feed({("CE", 25800, EXP, "BUY"): St(trade_status="SL Hit Closed", sl_hit_count=1)})
r = [r for r in ut.build_rows("NIFTY", "NIFTY", "x", "today", setups, s, None, EL) if r["type"] == "CE"]
check(len(r) == 1 and r[0]["stage"] == "reentry", "first SL hit: the one re-entry is upcoming")
s = ut.states_from_feed({("CE", 25800, EXP, "BUY"): St(trade_status="SL Hit Closed", sl_hit_count=2)})
check(not [r for r in ut.build_rows("NIFTY", "NIFTY", "x", "today", setups, s, None, EL) if r["type"] == "CE"], "second SL hit: blocked for the day")
# "S1 then S2" (29 Dec): after an S1 SL with S2 untouched the re-entry can be at S1 again (and S2 stays
# listed); once S2 has been reached today the S1 try is over and only S2 is left
s = ut.states_from_feed({("PE", 25500, EXP, "BUY"): St(trade_status="SL Hit Closed", sl_hit_count=1)})
r = sorted(x["level"] for x in ut.build_rows("NIFTY", "NIFTY", "x", "today", setups, s, None, EL) if x["type"] == "PE")
check(r == ["S1", "S2"], f"S1 then S2 after an S1 SL, S2 untouched: S1 re-entry still upcoming ({r})")
import datetime as _dt
s = ut.states_from_feed({("PE", 25500, EXP, "BUY"): St(trade_status="SL Hit Closed", sl_hit_count=1, s2_reached_day=_dt.date.today())})
r = [x["level"] for x in ut.build_rows("NIFTY", "NIFTY", "x", "today", setups, s, None, EL) if x["type"] == "PE"]
check(r == ["S2"], f"S1 then S2 after an S1 SL, S2 reached: only the S2 second try ({r})")
s = ut.states_from_feed({("PE", 25500, EXP, "BUY"): St(state="SWEEP_S2", trigger_level="S2", ll=27.5)})
r = [(x["level"], x["stage"]) for x in ut.build_rows("NIFTY", "NIFTY", "x", "today", setups, s, None, EL) if x["type"] == "PE"]
check(r == [("S2", "sweep")], f"S2 reached: the S1 try is dropped, S2 swept ({r})")

# ── SELL on, and the next session's stored plan ──
EL2 = {"CE": "OFF", "PE": "S2", "SELL": "R2"}
st2, _ = ndo.build_setups("NIFTY", "2026-12-29", EXP, focus, levels, EL2)
sell = [x for x in ut.build_rows("NIFTY", "NIFTY", "x", "today", st2, {}, None, EL2) if x["side"] == "SELL"]
check(len(sell) == 2 and all(x["sl"]["text"] == "HH at entry" for x in sell), "SELL setups: HH at entry")
nxt = ut.build_rows("NIFTY", "NIFTY", "2026-12-29", "next", setups, states, lambda *a: 99, EL, "plan")
check(len(nxt) == 3 and all(x["stage"] == "levels" and x["sl"]["value"] == 0 and x["ltp"] == 0 for x in nxt),
      "next session: planned setups, no live stage or price, SL at entry")

# ── the strategy itself is untouched by this module ──
src = open(os.path.join(HERE, "..", "upcoming_trades.py")).read()
check("import " not in src.split('"""', 2)[2].split("def ")[0].replace("import next_day_orders", ""), "no engine import")

print("\nAll upcoming-trade checks passed." if not fails else f"\n{len(fails)} check(s) failed.")
sys.exit(1 if fails else 0)
