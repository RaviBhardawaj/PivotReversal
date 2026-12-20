"""Entry levels per side (AJ, 5 Dec): CE / PE BUY at S1, S2, S1 then S2, or off; SELL at R2, R1 or off.
Run: python3 tests/test_entry_levels.py"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
exec(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "test_strategy_rules.py")).read().split("# Entry rule (AJ, 8 Oct)")[0])
app.ENTRY_LEVELS_FILE = "/nonexistent/entry_levels.json"
app.set_entry_levels({"CE": "S1", "PE": "S1", "SELL": "R2"}, save=False)
assert S1 > S2*1.03 > S3 > 0.05

OPEN  = [(at(9,16),S1*1.08),(at(9,20),S1*1.06),(at(9,25),S1*1.03)]
CH = round(S1*1.012,2)

# 1. waiting: the plan shows S1 (not S2)
st = run(PIV, OPEN, "BUY", "PE")
assert st.state == "WAITING" and st.trigger_level == "S1", (st.state, st.trigger_level)
print("1 waiting: buy level is S1: OK")

# 2. sweep of S1 -> 09:30 candle closes green above S1 -> retest -> break of its high: BUY at S1
SWEEP  = [(at(9,30,10),S1*0.985),(at(9,31),S1*0.97),(at(9,33),S1*1.004),(at(9,34),S1*1.012)]
RETEST = [(at(9,35),S1*1.006),(at(9,36),S1*1.008)]
st = run(PIV, OPEN+SWEEP+RETEST+[(at(9,37),S1*1.016)], "BUY", "PE")
assert st.state == "CONFIRMED_BUY" and st.trigger_level == "S1", (st.state, st.signal)
assert st.entry_price == CH and st.sl == round(S1*0.97,2), (st.entry_price, st.sl)
assert st.targets[:4] == [P,R1,R2,R3] and "S1 setting" in st.signal, (st.targets, st.signal)
print("2 BUY at S1 @ %.2f SL(LL) %.2f targets %s: OK" % (st.entry_price, st.sl, st.targets))

# 3. price falls through S2 (and toward S3) and turns back up: no S2/S3 entry. The S1 setup keeps the LL.
DEEP = [(at(9,30,10),S1*0.98),(at(9,31),S2*1.002),(at(9,32),S2*0.97),(at(9,33),S3*1.02),(at(9,34),S2*1.01),
        (at(9,36),S2*1.02),(at(9,38),S2*1.012),(at(9,41),S2*1.03)]   # S2 reclaim + green candles + break: the old S2 trade
st = run(PIV, OPEN+DEEP, "BUY", "PE")
assert st.trade_status == "Waiting" and st.trigger_level == "S1", (st.state, st.trigger_level, st.signal)
assert st.state.endswith("S1") and st.ll == round(S3*1.02,2), (st.state, st.ll)
print("3 through S2 and back: no S2 entry, still an S1 setup with LL %.2f: OK" % st.ll)

# 3b. ... and it enters only once price is back above S1 with the full structure
UP = [(at(9,45),S1*1.004),(at(9,49),S1*1.012),(at(9,50,5),S1*1.006),(at(9,51),S1*1.016)]
st = run(PIV, OPEN+DEEP+UP, "BUY", "PE")
assert st.state == "CONFIRMED_BUY" and st.trigger_level == "S1" and st.sl == round(S3*1.02,2), (st.state, st.sl, st.signal)
print("3b back above S1: BUY at S1 @ %.2f with SL = deep LL %.2f: OK" % (st.entry_price, st.sl))

# 4. PE set to "S1 then S2": S2 is a buy level again for PE
app.set_entry_levels({"PE": "S1S2"}, save=False)
st = run(PIV, OPEN+DEEP, "BUY", "PE")
assert st.trigger_level in ("S2","S3"), (st.state, st.trigger_level)
app.set_entry_levels({"PE": "S1"}, save=False)
print("4 PE level S1S2: S2 is a buy level again: OK")

# 5. SELL is unchanged (R2)
sell=[(at(9,25),R2*0.95),(at(9,30,10),R2*1.03),(at(9,31),R2*1.045),(at(9,33),R2*0.997),(at(9,34),R2*0.992),
      (at(9,35),R2*0.996),(at(9,36),R2*0.988)]
st = run(PIV, sell, "SELL")
assert st.state == "CONFIRMED_SELL" and st.entry_price == round(R2*0.992,2), (st.state, st.signal)
print("5 SELL at R2 unchanged: OK")

# 6. CE and PE are set separately: CE at S2 trades the S2 structure, PE at S1 does not
app.set_entry_levels({"CE": "S2", "PE": "S1"}, save=False)
S2PATH=[(at(9,25),S2*1.05),(at(9,30,10),S2*0.97),(at(9,31),S2*0.955),(at(9,33),S2*1.003),(at(9,34),S2*1.008),
        (at(9,35),S2*1.004),(at(9,36),S2*1.012)]
ce = run(PIV, S2PATH, "BUY", "CE"); pe = run(PIV, S2PATH, "BUY", "PE")
assert ce.state == "CONFIRMED_BUY" and ce.trigger_level == "S2" and ce.targets[0] == S1, (ce.state, ce.signal)
assert pe.trade_status == "Waiting" and pe.trigger_level == "S1", (pe.state, pe.signal)
print("6 CE at S2 enters at S2, PE at S1 does not: OK")

# 7. OFF: no BUY on that side
app.set_entry_levels({"PE": "OFF"}, save=False)
st = run(PIV, OPEN+SWEEP+RETEST+[(at(9,37),S1*1.016)], "BUY", "PE")
assert st.trade_status == "Waiting" and st.state == "WAITING", (st.state, st.signal)
app.set_entry_levels({"PE": "S1", "CE": "S1"}, save=False)
print("7 PE off: no BUY: OK")

# 8. SELL at R1: sweep above R1 -> red 5M close below R1 -> break of its low; SL = HH, targets P, S1, S2, S3
app.set_entry_levels({"SELL": "R1"}, save=False)
r1p=[(at(9,25),R1*0.95),(at(9,30,10),R1*1.03),(at(9,31),R1*1.045),(at(9,33),R1*0.997),(at(9,34),R1*0.992),
     (at(9,35),R1*0.996),(at(9,36),R1*0.988)]
st = run(PIV, r1p, "SELL")
assert st.state == "CONFIRMED_SELL" and st.trigger_level == "R1", (st.state, st.signal)
assert st.entry_price == round(R1*0.992,2) and st.sl == round(R1*1.045,2), (st.entry_price, st.sl)
assert st.targets[:4] == [P,S1,S2,S3], st.targets
st = run(PIV, sell, "SELL")        # the R2 path above has no R1 rejection candle: no R2 sell with R1 set
assert st.trigger_level != "R2", (st.state, st.signal)
app.set_entry_levels({"SELL": "OFF"}, save=False)
st = run(PIV, sell, "SELL")
assert st.trade_status == "Waiting" and st.state == "WAITING", (st.state, st.signal)
app.set_entry_levels({"SELL": "R2"}, save=False)
print("8 SELL at R1 @ %.2f targets P..S3; SELL off: no trade: OK" % round(R1*0.992,2))

# 9. changing the level while a setup is forming restarts it on the new level
app.set_entry_levels({"PE": "S2"}, save=False)
st = app.StrategyStrikeState("PE",22600,expiry="13OCT2026",mode="BUY"); hi=0; lo=1e9
for ts,p in S2PATH[:3]:
    hi=max(hi,p); lo=min(lo,p); FakeDT.v=ts; st.update_tick(p,PIV,ts,opt_high=hi,opt_low=lo)
assert st.state.endswith("S2"), st.state
app.set_entry_levels({"PE": "S1"}, save=False)
FakeDT.v=at(9,32); st.update_tick(S2*1.0,PIV,at(9,32),opt_high=hi,opt_low=lo)
assert st.trigger_level == "S1" and not st.state.endswith("S2"), (st.state, st.trigger_level)
print("9 level changed mid-setup: S2 setup dropped, now on S1 (%s): OK" % st.state)

# 10. saved to and read back from entry_levels.json; bad values are ignored
import tempfile
tmp = os.path.join(tempfile.mkdtemp(), "entry_levels.json")
app.ENTRY_LEVELS_FILE = tmp
app.set_entry_levels({"CE": "s1s2", "PE": "S2", "SELL": "R9"})
app._entry_levels = dict(app.ENTRY_LEVELS_DEFAULT); app._entry_levels_mtime = None
assert app.get_entry_levels() == {"CE": "S1S2", "PE": "S2", "SELL": "OFF"}, app.get_entry_levels()
print("10 saved and read back:", app.get_entry_levels(), ": OK")
# 11. SELL is Off (hidden) by default; a file from before v2 with SELL R2 starts with SELL Off;
#     switching SELL on is saved and kept
assert app.ENTRY_LEVELS_DEFAULT["SELL"] == "OFF"
import json as _j
with open(tmp, "w") as fh: _j.dump({"CE": "S1", "PE": "S1", "SELL": "R2"}, fh)
app._entry_levels_mtime = None
assert app.get_entry_levels()["SELL"] == "OFF" and not app.sell_enabled(), app.get_entry_levels()
app.set_entry_levels({"SELL": "R2"})
app._entry_levels = dict(app.ENTRY_LEVELS_DEFAULT); app._entry_levels_mtime = None
assert app.get_entry_levels()["SELL"] == "R2" and app.sell_enabled(), app.get_entry_levels()
print("11 SELL off by default, old files start off, switching on is kept: OK")
print("ALL OK")
