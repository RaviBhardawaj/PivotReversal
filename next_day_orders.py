"""
next_day_orders.py — the next session's orders (setups) from the next-day strike levels.

After a market closes the app builds every focus strike's Fibonacci levels for the next
session from the day that just closed (the official daily candle, exactly as TradingView's
Fibonacci pivots draw them). This module turns those levels into the next session's planned
orders with the same strategy rules the live scanner uses:

  * strikes: the 15M and 1H focus strikes of the index's next-session pivots (strike zones)
  * BUY (CE / PE, Entry levels card):
        S1   -> entry S1, SL S2, targets P, R1, R2, R3, R3 + 5%
        S2   -> entry S2 (S1 when S2 <= 0.05), SL S3, targets S1, P, R1, R2, R3
        S1S2 -> S1 first try and S2 second try (both listed)
        OFF  -> no BUY on that side
  * SELL (only when switched on): R2 -> entry R2, SL R3, targets R1, P, S1, S2, S3
                                  R1 -> entry R1, SL R2, targets P, S1, S2, S3, S3 - 5%
                                  R1R2 -> R1 first try and R2 second try (both listed)
The planned SL is the level below the entry (above for SELL); live, the SL is the sweep's
LL / HH as always. Targets at or beyond the entry are dropped.

Pure functions only: the app passes in the levels, focus strikes and entry levels, so the
same code serves every symbol and exchange (NSE index options, MCX crude ...).
"""
from datetime import datetime

LEVEL_KEYS = ("S3", "S2", "S1", "P", "R1", "R2", "R3")


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _buy_plans(lv: dict, choice: str) -> list:
    """[(label, entry, sl, targets)] for one BUY strike."""
    s3, s2, s1, p, r1, r2, r3 = (_f(lv.get(k)) for k in LEVEL_KEYS)
    out = []
    if choice in ("S1", "S1S2") and s1 > 0:
        out.append(("S1", s1, s2 if s2 > 0.05 else round(s1 * 0.90, 2), [p, r1, r2, r3, round(r3 * 1.05, 2)]))
    if choice in ("S2", "S1S2"):
        if s2 > 0.05:
            out.append(("S2", s2, s3 if s3 > 0.05 else round(s2 * 0.90, 2), [s1, p, r1, r2, r3]))
        elif choice == "S2" and s1 > 0:      # S2 <= 0.05: S1 is the only buy level
            out.append(("S1", s1, round(s1 * 0.90, 2), [p, r1, r2, r3, round(r3 * 1.05, 2)]))
    return out


def _sell_plans(lv: dict, choice: str) -> list:
    s3, s2, s1, p, r1, r2, r3 = (_f(lv.get(k)) for k in LEVEL_KEYS)
    out = []
    if choice in ("R1", "R1R2") and r1 > 0 and (choice == "R1" or r2 > r1 > p > 0):
        out.append(("R1", r1, r2 if r2 > 0 else round(r1 * 1.10, 2), [p, s1, s2, s3, round(s3 * 0.95, 2)]))
    if choice in ("R2", "R1R2") and r2 > 0:
        out.append(("R2", r2, r3 if r3 > 0 else round(r2 * 1.10, 2), [r1, p, s1, s2, s3]))
    return out


def _rr(entry, sl, t1, buy):
    risk = (entry - sl) if buy else (sl - entry)
    if risk <= 0 or t1 <= 0:
        return "-"
    return f"{((t1 - entry) if buy else (entry - t1)) / max(risk, 0.5):.1f}:1"


def _tick(symbol: str) -> float:
    """Price tick of the symbol's options: 0.10 for Crude Oil (MCX), else 0.05."""
    return 0.10 if "CRUDE" in str(symbol or "").upper() else 0.05


def _tp(px: float, tick: float) -> float:
    """A price on the exchange tick (the order prices the broker accepts); 0 stays 0."""
    return round(round(px / tick) * tick, 2) if px and px > 0 else 0.0


def find_levels(strike_levels: dict, opt_type: str, strike: int, expiry: str = ""):
    """The levels of one contract from {token: levels} (strike_pivot_cache*.json 'strikes')."""
    for v in (strike_levels or {}).values():
        if (isinstance(v, dict) and v.get("opt_type") == opt_type and int(_f(v.get("strike"))) == int(strike)
                and (not expiry or str(v.get("expiry", "")).upper() == str(expiry).upper())):
            return v
    return None


def build_setups(symbol: str, target_date: str, expiry: str, focus: dict, strike_levels: dict,
                 entry_levels: dict) -> tuple:
    """(setups, missing): the planned orders for target_date, and the focus contracts that have
    no next-session levels yet (they get orders once their levels are in)."""
    by_pair = {}                         # (opt_type, strike) -> {"15M", "1H"}
    for tf in ("15M", "1H"):
        for ot, stk in (focus.get(tf) or {}).get("buy_pairs", []) or []:
            if int(stk) > 0:
                by_pair.setdefault((ot, int(stk)), set()).add(tf)
    sell_choice = str(entry_levels.get("SELL", "OFF")).upper()
    setups, missing = [], []
    for (ot, stk) in sorted(by_pair, key=lambda x: (x[0], x[1])):
        tfs = by_pair[(ot, stk)]
        tf_label = "15M & 1H" if len(tfs) == 2 else next(iter(tfs))
        lv = find_levels(strike_levels, ot, stk, expiry)
        if not lv:
            missing.append(f"{stk} {ot}")
            continue
        plans = [("BUY", x) for x in _buy_plans(lv, str(entry_levels.get(ot, "S1")).upper())]
        plans += [("SELL", x) for x in _sell_plans(lv, sell_choice)]
        for side, (lvl, entry, sl, tgts) in plans:
            buy = side == "BUY"
            tk = _f(lv.get("tick")) or _tick(symbol)    # the contract's own tick when the levels carry it
            entry, sl = _tp(entry, tk), _tp(sl, tk)
            tgts = [_tp(t, tk) for t in tgts if t > 0 and ((t > entry) if buy else (t < entry))]
            tgts += [0.0] * (5 - len(tgts))
            exp = lv.get("expiry") or expiry
            setups.append({
                "setup_id": f"{symbol}_{target_date}_{stk}_{ot}_{side}_{lvl}_{exp}",
                "timeframe": tf_label,
                "symbol": symbol,
                "expiry": exp,
                "strike": stk,
                "type": ot,
                "side": side,
                "level": lvl,
                "option_symbol": lv.get("symbol", f"{symbol}{exp}{stk}{ot}"),
                "token": str(lv.get("token", "")),
                "calculated_level": f"{lvl} reclaim" if buy else f"{lvl} reject",
                "entry_condition": (f"Sweep of {lvl} ₹{entry:.2f}, reclaim above it (fast reclaim / 5M confirmation)"
                                    if buy else f"Sweep of {lvl} ₹{entry:.2f}, rejection below it (5M confirmation)"),
                "entry_price": round(entry, 2),
                "planned_ep": round(entry, 2),
                "sl": round(sl, 2),
                "target_1": tgts[0], "target_2": tgts[1], "target_3": tgts[2],
                "target_4": tgts[3], "target_5": tgts[4],
                "rr": _rr(entry, sl, tgts[0], buy),
                "setup": f"★ BUY ({lvl} Reclaim)" if buy else f"▼ SELL ({lvl} Reject)",
                "levels": {k: _f(lv.get(k)) for k in LEVEL_KEYS},
                "candle_date": lv.get("candle_date", ""),
                "level_source": lv.get("source", ""),
                "strategy_status": "WAITING FOR ENTRY",
                "entry_status": "WAITING",
                "target_status": "NOT_ACTIVE",
                "sl_status": "NOT_ACTIVE",
            })
    return setups, missing


def build_plan(symbol: str, target_date: str, expiry: str, mtf: dict, focus: dict, strike_levels: dict,
               entry_levels: dict, spot: float = 0.0, now: datetime = None) -> dict:
    """The stored next-day plan (next_day_plans.json entry) of one symbol and session."""
    now = now or datetime.now()
    setups, missing = build_setups(symbol, target_date, expiry, focus, strike_levels, entry_levels)

    def lv(d):
        return {k: _f((d or {}).get(k)) for k in LEVEL_KEYS}

    l15, l1h = lv(mtf.get("15-Min")), lv(mtf.get("1-Hour"))
    f15, f1h = focus.get("15M") or {}, focus.get("1H") or {}
    return {
        "success": True,
        "plan_id": f"{symbol}_{target_date}",
        "symbol": symbol,
        "generated_date": now.strftime("%Y-%m-%d"),
        "generated_at": now.strftime("%Y-%m-%d %H:%M:%S IST"),
        "target_trading_date": target_date,
        "expiry": expiry,
        "status": "STORED & READY FOR NEXT SESSION" if not missing else f"WAITING FOR LEVELS ({len(missing)})",
        "methodology": "Next-session Fibonacci levels from the day that closed (TradingView Fibonacci pivots)",
        "spot": spot,
        "levels_15m": l15,
        "levels_1h": l1h,
        "support": {"15M": f"S1: {l15['S1']:.1f} | S2: {l15['S2']:.1f}",
                    "1H": f"S1: {l1h['S1']:.1f} | S2: {l1h['S2']:.1f}",
                    "focus_pe": sorted(set(f15.get("pe_strikes", [])) | set(f1h.get("pe_strikes", [])))},
        "resistance": {"15M": f"R1: {l15['R1']:.1f} | R2: {l15['R2']:.1f}",
                       "1H": f"R1: {l1h['R1']:.1f} | R2: {l1h['R2']:.1f}",
                       "focus_ce": sorted(set(f15.get("ce_strikes", [])) | set(f1h.get("ce_strikes", [])))},
        "reference_levels": {"daily_fib": mtf.get("Daily", {}), "weekly_fib": mtf.get("Weekly", {})},
        "entry_levels": dict(entry_levels),
        # the strikes the orders were built for: a change of entry levels rebuilds on the same ones
        "focus_pairs": {tf: [list(x) for x in (focus.get(tf) or {}).get("buy_pairs", []) or []] for tf in ("15M", "1H")},
        "missing_levels": missing,
        "setups": setups,
    }
