"""upcoming_trades.py: the trades that have not triggered yet, for every symbol (AJ, 28 Dec).

For each symbol's traded strikes (the 15M and 1H strikes of the ticked strike zones) this lists the
BUY (and, when switched on, SELL) setups the strategy is waiting for, with the entry level, the
stop-loss and T1 to T5, before the trade triggers. Nothing here decides a trade: the setups come from
next_day_orders.build_setups (the same rules as the Next-day plan: Entry levels card, targets beyond
the entry only), and the stage of each setup is read from the engine's live strategy state.

The stop-loss of a trade is the LL (BUY) / HH (SELL) at the moment of entry, so before the trigger it
is not final. A setup that has not swept its level yet shows "LL at entry" with the plan's reference
(the level below / above). Once the level is swept it shows the LL / HH so far, marked provisional:
it moves further while price keeps going through the level.

Pure functions only (no engine import), so the dashboard and the tests share them.
"""

OPEN_STATUSES = ("Active", "Target 1 Hit", "Target 2 Hit", "Target 3 Hit", "Target 4 Hit", "Target 5 Hit")
NEAR_PCT = 1.0          # the strategy counts a sweep when price comes within 1% of the level

# Order on the card: the setups closest to triggering first
STAGE_RANK = {"confirmed": 0, "break": 1, "retest": 2, "reclaim": 3, "sweep": 4, "reentry": 5, "near": 6,
              "waiting": 7, "levels": 8}


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def state_view(st) -> dict:
    """The fields of one StrategyStrikeState the card needs (read under the feed lock)."""
    g = lambda k, d=0.0: getattr(st, k, d)      # noqa: E731
    return {"state": str(g("state", "WAITING") or "WAITING"), "trigger_level": str(g("trigger_level", "") or ""),
            "trade_status": str(g("trade_status", "Waiting") or "Waiting"), "ll": _f(g("ll")), "hh": _f(g("hh")),
            "conf_high": _f(g("conf_high")), "conf_low": _f(g("conf_low")), "retest_done": bool(g("retest_done", False)),
            "sl_hit_count": int(_f(g("sl_hit_count"))), "last_ltp": _f(g("last_ltp")),
            "s2_reached": g("s2_reached_day", None) == _today(), "r2_reached": g("r2_reached_day", None) == _today()}


def _today():
    from datetime import date
    return date.today()


def states_from_feed(strategy_states: dict) -> dict:
    """{(opt_type, strike, expiry, side): state_view} from the engine's strategy_states (only the
    per-side keys; the legacy (type, strike[, expiry]) keys point at the same objects)."""
    out = {}
    for k, st in (strategy_states or {}).items():
        if not isinstance(k, tuple) or len(k) not in (3, 4) or k[-1] not in ("BUY", "SELL"):
            continue
        ot, stk = k[0], k[1]
        exp = k[2] if len(k) == 4 else ""
        try:
            out[(str(ot), int(_f(stk)), str(exp or "").upper(), k[-1])] = state_view(st)
        except Exception:
            continue
    return out


def _state_level(sv: dict) -> str:
    s = sv.get("state", "")
    for lv in ("S1", "S2", "S3", "R1", "R2", "R3"):
        if s.endswith("_" + lv):
            return lv
    return sv.get("trigger_level", "")


def _stage(setup: dict, sv: dict, ltp: float) -> tuple:
    """(key, text) of where the setup stands."""
    buy = setup.get("side") == "BUY"
    lvl, entry = setup.get("level", ""), _f(setup.get("entry_price"))
    s = (sv or {}).get("state", "WAITING")
    if sv and s != "WAITING" and _state_level(sv) in ("", lvl):
        if s.startswith("SWEEP"):
            x = sv.get("ll") if buy else sv.get("hh")
            return "sweep", (f"Swept {lvl}" + (f", {'LL' if buy else 'HH'} {x:.2f}" if x else "")
                             + f": waiting for price back {'above' if buy else 'below'} {lvl}")
        if s.startswith("RECLAIM"):
            return "reclaim", (f"Back {'above' if buy else 'below'} {lvl}: waiting for a 5-minute candle to close "
                               f"{'above' if buy else 'below'} it")
        if s.startswith("RETEST"):
            c = sv.get("conf_high") if buy else sv.get("conf_low")
            return "retest", f"Retesting {lvl}" + (f": entry on a break {'above' if buy else 'below'} {c:.2f}" if c else "")
        if s.startswith("TRADING_IN_FAVOR"):
            c = sv.get("conf_high") if buy else sv.get("conf_low")
            return "break", f"Confirmation candle in: entry on a break {'above' if buy else 'below'} " + (f"{c:.2f}" if c else "its high" if buy else "its low")
        if s.startswith("CONFIRMED"):
            return "confirmed", "Entry confirmed: being recorded"
    if sv and "Closed" in sv.get("trade_status", "") and "SL Hit" in sv.get("trade_status", ""):
        return "reentry", f"SL hit once today: one re-entry allowed on a fresh {lvl} sweep (new {'LL' if buy else 'HH'})"
    if ltp > 0 and entry > 0:
        gap = (ltp - entry) / entry * 100
        if abs(gap) <= NEAR_PCT:
            return "near", f"Price at {lvl} (within 1%): a sweep can start any moment"
        if buy and ltp < entry:
            return "waiting", f"Below {lvl}: the sweep is counted on today's live trades"
        if not buy and ltp > entry:
            return "waiting", f"Above {lvl}: the sweep is counted on today's live trades"
    return "waiting", f"Waiting for a sweep of {lvl}"


def _done_today(setup: dict, sv: dict, entry_levels: dict) -> bool:
    """True when the strategy takes no more trades on this setup today (open trades are in Live trades)."""
    if not sv:
        return False
    ts = sv.get("trade_status", "")
    if ts in OPEN_STATUSES:
        return True                                     # running: shown in Live trades
    if "Closed" not in ts:
        return False
    if "SL Hit" not in ts:
        return True                                     # target, 15:00 close ...: no more trades on it today
    if sv.get("sl_hit_count", 0) >= 2:
        return True                                     # the re-entry hit its SL too
    # "S1 then S2" (AJ, 29 Dec): after an S1 SL the re-entry is at S1 again while S2 is untouched;
    # once S2 has been reached today the S1 try is over and the re-entry is the S2 try
    if (setup.get("side") == "BUY" and setup.get("level") == "S1" and sv.get("s2_reached")
            and str(entry_levels.get(setup.get("type"), "")).upper() == "S1S2"):
        return True
    # "R1 then R2" (SELL): the mirror
    if (setup.get("side") == "SELL" and setup.get("level") == "R1" and sv.get("r2_reached")
            and str(entry_levels.get("SELL", "")).upper() == "R1R2"):
        return True
    return False


def build_rows(symbol: str, label: str, session: str, phase: str, setups: list, states: dict = None,
               ltp_of=None, entry_levels: dict = None, source: str = "") -> list:
    """The upcoming-trade rows of one symbol. phase: "today" (the session running or about to open)
    or "next" (after the close: the next session's stored plan). ltp_of(opt_type, strike, expiry)."""
    states, entry_levels = states or {}, entry_levels or {}
    rows = []
    s1_taken_over = set()            # "S1 then S2": S2 reached, the S1 try is over for the day
    for stp in setups or []:
        if stp.get("side") == "BUY" and stp.get("level") == "S2":
            sv = states.get((stp.get("type"), int(_f(stp.get("strike"))), str(stp.get("expiry") or "").upper(), "BUY"))
            if sv and (_state_level(sv) == "S2" and sv.get("state") != "WAITING"):
                s1_taken_over.add((stp.get("type"), int(_f(stp.get("strike"))), str(stp.get("expiry") or "").upper()))
    for stp in setups or []:
        ot, stk = stp.get("type", "CE"), int(_f(stp.get("strike")))
        exp, side = str(stp.get("expiry") or "").upper(), stp.get("side", "BUY")
        buy = side == "BUY"
        sv = states.get((ot, stk, exp, side)) if phase == "today" else None
        if phase == "today" and _done_today(stp, sv, entry_levels):
            continue
        if phase == "today" and buy and stp.get("level") == "S1" and (ot, stk, exp) in s1_taken_over:
            continue
        ltp = 0.0
        if ltp_of and phase == "today":
            try:
                ltp = _f(ltp_of(ot, stk, exp))
            except Exception:
                ltp = 0.0
        if ltp <= 0 and sv:
            ltp = _f(sv.get("last_ltp"))
        entry = _f(stp.get("entry_price"))
        key, text = _stage(stp, sv, ltp) if phase == "today" else ("levels", f"Next session: waiting for a sweep of {stp.get('level')}")
        swept = key in ("sweep", "reclaim", "retest", "break", "confirmed")
        x = (sv or {}).get("ll" if buy else "hh", 0.0) if swept else 0.0
        if x and ((buy and x < entry) or (not buy and x > entry)):
            sl = {"value": round(x, 2), "text": f"{'LL' if buy else 'HH'} {x:.2f}", "provisional": True,
                  "note": (f"Provisional: the {'lowest low' if buy else 'highest high'} of the sweep so far. It is fixed at entry and "
                           f"moves {'lower' if buy else 'higher'} if price keeps going through {stp.get('level')}.")}
        else:
            ref = _f(stp.get("sl"))
            sl = {"value": 0.0, "ref": round(ref, 2), "text": f"{'LL' if buy else 'HH'} at entry", "provisional": True,
                  "note": (f"Set at entry: the {'lowest low' if buy else 'highest high'} of the sweep before the "
                           f"{'reclaim' if buy else 'rejection'}. Plan reference: {ref:.2f} (the level {'below' if buy else 'above'}).")}
        tg = [round(_f(stp.get(f"target_{i}")), 2) for i in range(1, 6)]
        risk = (entry - sl["value"]) if buy else (sl["value"] - entry)
        rr = f"{((tg[0] - entry) if buy else (entry - tg[0])) / risk:.1f}:1" if sl["value"] and risk > 0 and tg[0] > 0 else stp.get("rr", "-")
        rows.append({
            "symbol": symbol, "label": label or symbol, "session": session, "phase": phase, "source": source,
            "setup_id": stp.get("setup_id", ""), "timeframe": stp.get("timeframe", ""),
            "contract": stp.get("option_symbol") or f"{symbol} {stk} {ot}", "strike": stk, "type": ot, "expiry": exp,
            "side": side, "level": stp.get("level", ""), "entry": round(entry, 2), "sl": sl,
            "targets": tg, "rr": rr, "ltp": round(ltp, 2),
            "dist_pct": round((ltp - entry) / entry * 100, 2) if ltp > 0 and entry > 0 else None,
            "stage": key, "stage_text": text,
            "condition": stp.get("entry_condition", ""),
        })
    rows.sort(key=lambda r: (STAGE_RANK.get(r["stage"], 9), abs(r["dist_pct"]) if r["dist_pct"] is not None else 999,
                             r["type"], r["strike"]))
    return rows
