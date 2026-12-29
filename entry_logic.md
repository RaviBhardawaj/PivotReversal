# Pivot Reversal: entry and exit logic (as coded, 8 Oct 2026)

Source: `Options-angel_live-ok.py`. `StrategyStrikeState` runs the state machine, the main feed loop handles entry and alerts, and `ForwardTestTracker` handles exits.

## 1. Which strikes can trade
- Index pivots as TradingView "Pivots Auto" (Fibonacci): **15M = the previous session's** H/L/C (daily pivot),
  **1H = the previous completed calendar week's** H/L/C (weekly pivot), from the index's daily candles (20 Dec;
  before that 1H used a rolling 5 days of hourly bars).
- Only strikes from the **15M** and **1H** pivots of the index:
  - The strikes come from the index zones ticked in the **Strike zones** card, per timeframe and side
    (S3, S2, S1, P, R1, R2, R3). Default: 15M CALL at S2 / PUT at R2, 1H CALL at S1 / PUT at R1.
  - Only ticked zones' strikes are subscribed and traded; a change applies to the running scanner at once.
- A strike that isn't in a 15M or 1H set gets an empty `trade_tf`. It is never entered, recorded or alerted.
- Entries happen only in the live market (09:15–15:30).
- Setups, entries and exits only use **real trades from today** (exchange trade time 09:15 or later) with today's traded high/low. Before the first trade of the day the feed still shows yesterday's close and high/low; those are ignored.

## 2. Option levels for each strike
- Fib pivots come from the option's **previous-day** candle: P, S1–S3, R1–R3.
  - The candle must be of exactly the expected trading day; an older candle is never used.
  - Dhan's daily candle first (Angel as backup). If the daily candle isn't published yet, the day is rebuilt from Dhan's 1-minute candles and replaced by the official candle later.
  - From 15:35 (and at weekends/holidays) every strike shows the **next** session's levels, built from the day that just closed.
  - **Next-day levels and orders (21 Dec).** At 15:45 (any time at weekends / holidays) the app builds the next
    session's strike levels from the day that just closed and, from them, the next session's **orders** (`next_day_orders.py`:
    15M + 1H focus strikes, the Entry levels card's BUY / SELL level, planned SL = the level below, targets as below),
    stored as `NIFTY_<session>` in `next_day_plans.json` and shown in the Next-Day Plan. When the official daily candle is
    not out yet the levels are rebuilt from 1-minute candles; every 15 minutes the app checks again and replaces them with
    the official candle (what TradingView's Fibonacci pivots use) and rebuilds the orders. The Next-Day Plan shows the plan
    of the session on screen, never an older one (before 21 Dec it showed the oldest plan in the file).
  - Sessions, closes and holidays are in `trading_calendar.py` (NSE / BSE close 15:30; 25 Dec 2026 listed; add more in
    `market_holidays.json` as `{"NSE": ["2027-01-26"]}`), so a plan made on 24 Dec is for 28 Dec, not the holiday.
- They are fixed for the whole session. New ones are never derived from today's running high/low.
- **Level lock:** a strike keeps the levels it first saw. They change only if the strike's levels actually change.
  - If that happens while a trade is open, the trade keeps its entry, SL and targets until it exits.
  - The new levels apply to the next setup.

## 3. BUY entry (CE or PE), support side
**Entry levels are set per side on the glass dashboard (AJ, 5 Dec)**, card "Entry levels", saved in `entry_levels.json`:
- **CE BUY / PE BUY** (each on its own): **S1** (default), **S2**, **S1 → S2** (S1 first, S2 second try, below), or **Off**.
  - S1: every BUY at S1 with the structure below (read "the level" as S1). S2 and S3 are not buy levels; if price falls through S2 the S1 setup stays open and keeps lowering the LL, and the entry still needs price back above S1 (SL = that deep LL). Targets P, R1, R2, R3, R3 + 5%.
  - S2: every BUY at S2 (S1 only when S2 ≤ 0.05). S3 is never a buy level (AJ, 21 Dec, `BUY_AT_S3` off): if S2 breaks, the S2 setup stays open, the LL keeps the lowest price, and the buy comes only when price is back above S2. Targets S1, P, R1, R2, R3.
- **SELL** (CE and PE): **Off** (default: every SELL strike is hidden and nothing is sold), **R2** (R3 takes over above R2), or **R1** (targets P, S1, S2, S3, S3 − 5%).
- A change applies from the next setup: a setup still forming restarts on the new level; an open trade keeps its entry, SL and targets. After an SL the one re-entry uses the side's level.
- The app prints `[START] Entry levels: CE BUY … | PE BUY … | SELL …` when it starts, and `[ENTRY LEVELS] …` on each change.

**Fast reclaim buy (AJ, 21 Dec, `FAST_RECLAIM_BUY`, on).** Once price has **touched** the BUY level (its low reaches the level) and then trades back above it, the BUY is taken at once near the level. There is no wait for a 5-minute candle to close, and the app does not buy at that candle's high. Entry price = the level, SL = LL, and the same no-chase room applies (1% above the level, or up to 30% of the risk and below T1). If price runs further first, the app waits for it to come back near the level. If it falls below the level again, it is a new sweep with a new LL. **Fresh touch only (AJ, 29 Dec, 25500 CE):** the touch must be a live tick at or under the level in this setup. A strike that starts watching (START, a reset) while price is already above the level never counts the day's earlier low as the touch; it waits for a real tick at the level, or uses the confirmation-candle steps. A setup that only came within 1% of the level without touching it still uses the confirmation-candle steps below.

**Far entry skip (AJ, 21 Dec, `BUY_SKIP_FAR_ENTRY`, on).** When the confirmation candle's high is already at or above the level's first target (P for S1, S1 for S2), no trade is taken. Example: 25600 PE, S1 28.26, P 78.45, confirmation high 94.80.

The rest of this section describes the structure as first written for S2 (used when the switch is off: S2, or S1 when S2 ≤ 0.05).
1. **Sweep.** LTP trades below the level, or comes within 1% of it.
   - State becomes `SWEEP_S2`, and the lowest price is recorded as **LL**.
   - The levels are frozen at that moment.
2. **Reclaim.** LTP gets back above the level, and the state becomes `RECLAIM_S2`.
3. **Confirmation candle.** A 5-minute candle that has fully **closed**, green, at or above the level.
   - It must be the sweep candle or a later one. A green candle from before the sweep never counts, and a candle that is still forming never counts.
   - Its high is the **confirmation high**.
   - If its wick touched the level (within 1.5%), the retest counts as done.
4. **Retest.** Otherwise, price has to dip back within 1.5% of the level while holding above LL. A break above the confirmation high before the retest does not enter.
5. **Entry: break above the confirmation high.** After the retest, LTP trades above the confirmation candle's high, and the state becomes `CONFIRMED_BUY`.
   - If price falls back below the level first, a new confirmation candle is needed. The LL stays the lowest price of the whole sweep: a shallower dip never moves the SL closer.

When the entry is confirmed:
- **Entry price** is the confirmation candle's high. The forward test records the live LTP at that moment.
- **No chasing, with a little room (AJ, 9 Nov).** The live price must be at most 1% (min 0.50) above the confirmation high, or, when the break jumps past that band, at most 30% of the risk (entry − LL) above it and still below T1. Further than that, the app waits for price to come back.
- **Never stuck.** If a confirmed BUY can't be recorded (strike not traded, outside the zone, or the tracker refuses it), the strike goes back to waiting for the break, not to a phantom "Active".
- **No room, no trade.** If the confirmation high is already at or above T1, the setup is skipped.
- **SL** is LL. Fallbacks, in order: the day low, then S3 (or S2 for an S1 entry), then entry minus 10%.
- **Targets:**
  - From S2: S1, P, R1, R2, R3.
  - From S1: P, R1, R2, R3, R3 + 5%.

### S1 first, S2 second try (AJ, 17 + 23 Nov; the "S1 → S2" entry level)
When S2 > 0.05, the **first** buy try is at **S1**, with exactly the S2 structure above (sweep or 1% near-touch, reclaim, first 5-minute candle closing back above S1, retest, break of that candle's high). **S2 is the second try.**
- **S1 while S2 is untouched.** As long as the day's low and the live price have stayed above S2 + 1%, the buy level is S1 (the dashboard shows the S1 plan).
- **S2 takes over.** Once price reaches S2 (within 1%), a half-formed S1 setup is dropped and the normal S2 setup runs with its own LL. For the rest of the day the buy level is S2.
- **After an S1 trade.** If it hits its SL, the one allowed re-entry is at S1 again (fresh sweep, new LL, fresh touch, reclaim) while S2 is untouched, and from a fresh S2 sweep once price has reached S2 (AJ, 29 Dec; before, it was always S2). If it hits a target or closes at 3 PM, the strike takes no more BUYs that day.
- **SL** is the S1 sweep LL (above S2). **Targets:** P, R1, R2, R3, R3 + 5% (levels at/below the entry are skipped, as for S2). Chase room, T1 guard and alerts are the same as S2.
- Switch: `S1_CONTINUATION_BUY = False` in `Options-angel_live-ok.py` goes back to buying at S2 only.
- Log lines start with `[S1 FIRST]`; the app prints `S1-first BUY is ON` when it starts.

**Late START catch-up (AJ, 21 Dec).** When the app is started after the open (NIFTY or Crude), each traded
BUY strike's 1-minute candles from the open are replayed through the same rules once its levels are loaded.
A setup that already fired goes into the live trades at its entry price, SL and targets (Order_ID
`CAUGHT UP: ...`), then is walked through the candles after the entry: one that already hit its SL or T5 is
booked as closed, one still running carries on live. No broker order is sent for it, because price has
already moved away from the entry. The replay books the entry at the price that traded when the rule fired (not the level), and only where the live loop would buy (entry band / chase room, below T1, inside S2–R2) (29 Dec). Log lines start with `[CATCH-UP]`.
**Above entry at START (AJ, 21 Dec, `CATCH_UP_ABOVE_ENTRY`, on).** A ticked BUY strike with no setup today that is
already trading above its entry level (the CE/PE BUY level; S1 for "S1 then S2") is also added at START, from that
entry price: SL = the LL (the lowest low of the day up to the entry minute, as the live setups; never S3: 10% under the entry only when it never traded below it), targets from S2: S1, P, R1, R2, R3; from S1: P, R1, R2, R3, R3 + 5%. Entry time is the first
minute it traded at or above the entry (Order_ID `ADDED ABOVE ENTRY ...`); no broker order. A trade an earlier build booked as "SL Hit" at S3 is redone with the LL at the next START. With the S1 setting, a strike below S1 that is still running above S2 is added from S2 (targets S1, P, R1, R2, R3). NIFTY and Crude (AJ, 22 Dec): only from a minute after the session's first minute (09:16 NIFTY, 09:01 Crude) that really traded at the entry price (low ≤ entry ≤ high, close at or above it); a strike that stayed above its entry all day gets no trade.

## 4. SELL entry, resistance side (mirror image)
1. **Sweep.** LTP goes above R2, or comes within 1% of it. The highest price is recorded as **HH**.
2. **Rejection.** LTP drops back below R2.
3. **Confirmation candle.** A fully closed 5-minute candle, red, below R2, from the sweep candle or later. Its low is the **confirmation low**.
4. **Retest** of R2 (within 1.5%), holding below HH. A wick into R2 on the confirmation candle counts.
5. **Entry: break below the confirmation low.** After the retest, LTP trades below the confirmation candle's low, and the **SELL is confirmed** at that low. No chasing: at most 1% below it. Skipped if the low is already at or below T1 (R1).
- Live SELL orders are on by default, same as BUY (setting "Take SELL setups"). Every setup is recorded in the sheets; one that gets no order shows the reason (Orders sheet row NO ORDER, and the trade's Order_ID).

When the entry is confirmed:
- **SL** is HH: the highest price of the whole sweep, which keeps rising with price through the rejection, candle close and retest until the entry. Never R3 or R2; with no HH above the entry there is no trade.
- **Targets:** R1, P, S1, S2, S3.

## 5. Exits (forward test and paper orders)
- **SL hit:** the trade closes at LTP.
- **First SL = the whole LL (AJ, 21 Dec):** the lowest low the strike made before the reclaim (the day low up to the entry), not only the low of the last touch near the level. Open BUYs not past T1 get it at START.
- **Trailing SL (AJ, 21 Dec; NIFTY off again 22 Dec, `TRAIL_SL_EXCHANGES = {"MCX"}`), Crude only:** NIFTY keeps the LL / HH until it is hit, T5 or 15:00. Crude: entered with the LL (BUY) / HH (SELL); after T1 the SL moves to cost (entry), after T2 to T1, after T3 to T2, after T4 to T3. The broker SL order follows.
- **3:00 PM:** every open trade closes at LTP.
- **Re-entry:** after the first SL hit on a strike, one re-entry is allowed with a new LL/HH SL. A second SL hit blocks that strike for the day.
  - **Same rules as the first entry (AJ, 29 Dec).** Once price is back at the BUY / SELL level (the same 1% band as the first sweep), the strike starts again from WAITING with nothing kept from the old trade or its setup. The sweep, new LL / HH, fresh touch, fast reclaim, confirmation candle and retest then work exactly as for the first entry; the old SL hit is never itself the sweep. With "S1 → S2" (AJ, 29 Dec evening) the re-entry after an S1 SL is at **S1 again while S2 is untouched today**, and at S2 once price has reached S2 (S2 + 1%, the day low counts, so an SL move down to S2 does too); "R1 → R2" is the mirror at R1 / R2. The Upcoming trades list follows the same rule. Options and futures use the same code; the late-START catch-up replays only the first setup of the day.
- Active trades are no longer force-closed mid-session. The old "stale reset" is off.

## 6. Alerts
- **Entry alerts** (macOS banner and sound) fire only on confirmed entries for 15M/1H strikes in live market, once per signal per day.
- **Exit alerts:**
  - Fire on SL hit, the final target, and the 3 PM close.
  - Only for trades whose timeframe is 15M or 1H.
- Every alert is also written to `alerts_history.csv`.

## Known gaps vs the PDF spec (not changed)
- A sweep is counted when price comes within 1% of S2/R2, not only on a real break through it.
- Targets are a 5-step ladder; the spec says the next pivot only.
