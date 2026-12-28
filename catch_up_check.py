"""Why did (or didn't) the START catch-up add a trade? Read-only (AJ, 28 Dec).

For today's strikes of one market, replays the 1-minute candles through the same rules as the
START catch-up (catch_up_missed_entries) and prints, per strike: the levels, the day's low, the
setup steps it went through, and the result: the entry it would have taken (time, price, SL,
targets) and whether that trade is still open or already hit its SL / a target, or the exact
reason there is no trade. Changes nothing: no trade file, no orders, no Google Sheet.
It never makes a new Dhan or Angel One login: it only uses the token the running app saved.

    python3 catch_up_check.py CRUDEOIL               # every CE / PE strike of today's Crude list
    python3 catch_up_check.py CRUDEOIL CE 7550 7900  # only these
    python3 catch_up_check.py NIFTY PE
"""
if __name__ == "__main__":     # python3 in Terminal may lack the app's packages: use the app's Python
    import app_python; app_python.use_app_python()
import os, sys, csv, importlib.util
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
args = [a.upper() for a in sys.argv[1:]]
SYMBOL = args[0] if args else "CRUDEOIL"
ONLY_TYPE = next((a for a in args[1:] if a in ("CE", "PE")), None)
ONLY_STRIKES = {int(a) for a in args[1:] if a.isdigit()}
if SYMBOL == "CRUDEOIL":
    os.environ.update({"PIVOT_SYMBOL": "CRUDEOIL", "PIVOT_EXCHANGE": "MCX",
                       "PIVOT_DATA_DIR": os.path.join("instances", "CRUDEOIL"), "PIVOT_SHEET_SUFFIX": "CRUDE"})
os.environ.setdefault("PIVOT_TOKEN_DIR", HERE)


def load_app():
    spec = importlib.util.spec_from_file_location("pivot_app", os.path.join(HERE, "Options-angel_live-ok.py"))
    app = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(app)
    return app


def main():
    app = load_app()
    # never a new login from here (it would cancel the running app's token)
    from brokers.dhan import DhanAdapter

    def _no_login(self, *a, **k):
        raise RuntimeError("this check never makes a new Dhan login (the app's saved token was refused)")
    DhanAdapter._new_token = _no_login
    os.environ["DHAN_PIN"] = os.environ["DHAN_TOTP_SECRET"] = ""

    def _no_angel(*a, **k):
        raise RuntimeError("Angel One candles not used by this check")
    app._angel_candle_rows = _no_angel

    exch = "MCX" if SYMBOL == "CRUDEOIL" else app.get_symbol_exchange(SYMBOL)
    app.set_active_exchange(exch)
    now = datetime.now()
    day = now.strftime("%Y-%m-%d")
    levels = app.get_entry_levels()
    print(f"{SYMBOL} {day} {now:%H:%M:%S} | entry levels CE {levels['CE']} PE {levels['PE']} | "
          f"market open {app.is_live_market_open(now)} | open {app.market_open_time()} "
          f"| entries until {app.eod_square_off_time()}")
    cache = app.read_json_file(app.STRIKE_PIVOT_CACHE).get("strikes", {})
    ft = os.path.join(app.DATA_DIR, "forward_test_trades.csv")
    today = [r for r in csv.DictReader(open(ft, newline=""))] if os.path.exists(ft) else []
    today = [r for r in today if r.get("Date") == day and r.get("Action") == "BUY"]
    rows = []
    for tok, s in cache.items():
        opt, stk = s.get("opt_type"), int(app._safe_float(s.get("strike", 0)))
        if s.get("symbol", SYMBOL) not in (SYMBOL, "") or opt not in ("CE", "PE"):
            continue
        if (ONLY_TYPE and opt != ONLY_TYPE) or (ONLY_STRIKES and stk not in ONLY_STRIKES):
            continue
        rows.append((opt, stk, (s.get("expiry") or "").upper(), tok, s))
    if not rows:
        _c = app.read_json_file(app.STRIKE_PIVOT_CACHE)
        _ex = next(iter((_c.get("strikes") or {}).items()), None)
        print(f"(levels file: symbol {_c.get('symbol')} basis {_c.get('basis_key')} with "
              f"{len(_c.get('strikes') or {})} strikes; e.g. {str(_ex)[:160]})")
        # the levels exactly as the running app's page shows them (read-only GET)
        import json, urllib.request
        port = 8781 if SYMBOL == "CRUDEOIL" else 8780
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=10) as r:
                state = json.loads(r.read() or b"{}")
        except Exception as e:
            state = {}
            print(f"(the app's page on port {port} did not answer: {e})")
        for r in state.get("rows", []):
            v = r.get("v", {})
            opt, stk = v.get("Type"), int(app._safe_float(v.get("Strike", 0)))
            if opt not in ("CE", "PE") or (ONLY_TYPE and opt != ONLY_TYPE) or (ONLY_STRIKES and stk not in ONLY_STRIKES):
                continue
            if "BUY" not in str(v.get("Side", "BUY")):
                continue
            piv = {k: app._safe_float(v.get(k, 0)) for k in ("S3", "S2", "S1", "P", "R1", "R2", "R3")}
            rows.append((opt, stk, str(v.get("Expiry") or "").upper(), "", piv))
    if not rows:
        print(f"No {SYMBOL} strikes matching {args[1:]} in {app.STRIKE_PIVOT_CACHE} or on the app's page")
        return
    for opt, stk, exp, tok, piv in sorted(rows):
        g = lambda k: round(app._safe_float(piv.get(k, 0)), 2)
        head = f"\n{opt} {stk} {exp}: S3 {g('S3')} S2 {g('S2')} S1 {g('S1')} P {g('P')} R1 {g('R1')}"
        had = [r for r in today if r.get("Type") == opt and int(app._safe_float(r.get("Strike"))) == stk]
        try:
            bars = app.option_minute_bars(SYMBOL, exp, stk, opt, day, tok, exch)
        except Exception as e:
            print(head + f"\n   no 1-min candles: {str(e)[:160]}")
            continue
        o_t = app.market_open_time()
        bars = [b for b in bars or [] if b[0].strftime("%Y-%m-%d") == day and o_t <= b[0].time() and b[0] <= now]
        if not bars:
            print(head + "\n   no 1-min candles yet today")
            continue
        lo_i = min(range(len(bars)), key=lambda i: bars[i][3])
        hi_i = max(range(len(bars)), key=lambda i: bars[i][2])
        print(head + f"\n   candles {bars[0][0]:%H:%M}-{bars[-1][0]:%H:%M} ({len(bars)}) | day low {bars[lo_i][3]} at "
                     f"{bars[lo_i][0]:%H:%M} | day high {bars[hi_i][2]} at {bars[hi_i][0]:%H:%M} | last {bars[-1][4]}")
        try:                               # which Dhan contract the candles are from (AJ, 28 Dec)
            inst = app._dhan_data_login().resolve({"symbol": SYMBOL, "expiry": exp, "strike": stk, "opt_type": opt,
                                                  "exchange": exch, "tsym": f"{SYMBOL} {exp} {stk} {opt}"})
            print(f"   Dhan contract: id {inst.get('inst_id')} {inst.get('segment')} {inst.get('tsym', '')}")
        except Exception as e:
            print(f"   Dhan contract: not resolved ({str(e)[:80]})")
        for j in (lo_i, hi_i):              # the candles around the day low and the day high
            for b in bars[max(0, j - 1): j + 2]:
                print(f"   {b[0]:%H:%M}  O {b[1]:>8}  H {b[2]:>8}  L {b[3]:>8}  C {b[4]:>8}"
                      + ("   <- day low" if b is bars[lo_i] else "   <- day high" if b is bars[hi_i] else ""))
        for b in bars[:8]:                 # the opening candles: did the entry price trade? (AJ, 28 Dec)
            print(f"   {b[0]:%H:%M}  O {b[1]:>8}  H {b[2]:>8}  L {b[3]:>8}  C {b[4]:>8}")
        for r in had:
            e = app._safe_float(r.get("Entry_Price"))
            try:
                et = datetime.strptime(f"{day} {r.get('Entry_Time')}", "%Y-%m-%d %H:%M:%S").replace(second=0)
                eb = next((b for b in bars if b[0].replace(tzinfo=None) == et), None)
            except Exception:
                eb = None
            if eb:
                print(f"   entry candle {eb[0]:%H:%M}: L {eb[3]} H {eb[2]} -> entry {e} "
                      f"{'TRADED in this candle' if eb[3] <= e <= eb[2] else 'did NOT trade in this candle'}")
            print(f"   already in the trade file: {r['Entry_Time']} entry {r['Entry_Price']} SL {r['SL']} "
                  f"{r['Status']} {r.get('Exit_Reason', '')} ({r.get('Order_ID', '')[:40]})")
        if had:
            print("   -> the START catch-up skips a strike that already has a trade today")
            continue
        st = app.StrategyStrikeState(opt, stk, expiry=exp, mode="BUY")
        dh = dl = 0.0
        fire_i = fire_px = None
        last_state = st.state
        for i, (t, o, h, l, c) in enumerate(bars):
            dh = max(dh, h)
            dl = l if not dl else min(dl, l)
            for px in ((o, l, h, c) if c >= o else (o, h, l, c)):
                st.update_tick(px, piv, t, opt_high=dh, opt_low=dl)
                if st.state != last_state:
                    print(f"   {t:%H:%M} {px:>8} {last_state} -> {st.state}  {str(st.signal)[:110]}")
                    last_state = st.state
                if st.state == "CONFIRMED_BUY":
                    fire_px = px
                    break
            if st.state == "CONFIRMED_BUY":
                fire_i = i
                break
        if fire_i is None or not st.targets:
            print(f"   -> no setup fired: ends in {st.state} ({str(st.signal)[:140]})")
            continue
        entry = round(st.entry_price or fire_px, 2)
        sl = st.entry_sl or st.sl
        tg = (list(st.targets) + [0.0] * 5)[:5]
        t_fire = bars[fire_i][0]
        trade = {"Action": "BUY", "Type": opt, "Strike": stk, "Symbol": SYMBOL, "Exchange": exch,
                 "Entry_Price": entry, "SL": sl, "Initial_SL": sl, "Entry_Time": t_fire.strftime("%H:%M:%S"),
                 **{f"Target_{k + 1}": tg[k] for k in range(5)}, "Target_Hit": 0, "Date": day,
                 "Trade_High": entry, "Trade_Low": entry, "Max_Pts": 0.0}
        res = app.replay_trade_bars(dict(trade), bars[fire_i:], eod=app.trade_square_off_time(trade))
        print(f"   -> setup fired at {t_fire:%H:%M} ({st.trigger_level}): entry {entry} SL {sl} T1..T5 {tg}")
        if res:
            print(f"      already closed: {res.get('Exit_Reason')} @ {res.get('Exit_Price')} at {res.get('Exit_Time')} "
                  f"| PnL {res.get('PnL_Pts')}")
        else:
            print(f"      still OPEN now (last {bars[-1][4]}): START's catch-up should have added it")
    print("\nNothing was changed.")


if __name__ == "__main__":
    main()
