"""Redo today's NIFTY BUY trades from S1 with the real LL as SL (AJ, 22 Dec).
For every NIFTY BUY contract traded today: entry = the strike's S1, at the first 1-minute candle
after the opening minute that really traded at S1; SL = the LL, the lowest price traded today up
to that minute (below S1); targets P, R1, R2, R3, R3 + 5%; no trailing (NIFTY); exit from the
1-minute candles after the entry (SL, T5 or 15:00), else it stays open in Live trades.
A contract that never traded at S1, or has no traded low under S1, is only listed (unchanged).
No broker orders. Stop the app first, then:
    python3 redo_today_s1.py            # preview only, changes nothing
    python3 redo_today_s1.py --apply    # backs up the trade files, then rewrites today's rows"""
import csv, os, sys, json, shutil, importlib.util
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
APPLY = "--apply" in sys.argv
DAY = datetime.now().strftime("%Y-%m-%d")
FT = os.path.join(HERE, "forward_test_trades.csv")


def load_app():
    spec = importlib.util.spec_from_file_location("pivot_app", os.path.join(HERE, "Options-angel_live-ok.py"))
    app = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(app)
    return app


def main():
    app = load_app()
    app.set_active_exchange("NFO")
    rows = [r for r in csv.DictReader(open(FT, newline="")) if r.get("Date") == DAY
            and r.get("Symbol") == "NIFTY" and r.get("Action") == "BUY" and r.get("Status") != "REMOVED"]
    cache = app.read_json_file(app.STRIKE_PIVOT_CACHE).get("strikes", {})
    piv_of = {}
    for tok, s in cache.items():
        try:
            piv_of[(s.get("opt_type"), int(float(s.get("strike", 0))), (s.get("expiry") or "").upper())] = (tok, s)
        except (TypeError, ValueError):
            pass
    contracts = {}
    for r in rows:
        key = (r["Type"], int(float(r["Strike"])), app.trade_expiry(r["Trade_ID"]))
        contracts.setdefault(key, []).append(r)
    # a contract whose rows were taken out by an earlier run that could not put the new one back
    # (its old rows are kept in forward_test_trades_redone.csv): redone again from there
    redone = os.path.splitext(FT)[0] + "_redone.csv"
    if os.path.exists(redone):
        for r in csv.DictReader(open(redone, newline="")):
            if r.get("Date") == DAY and r.get("Symbol") == "NIFTY" and r.get("Action") == "BUY":
                key = (r["Type"], int(float(r["Strike"])), app.trade_expiry(r["Trade_ID"]))
                if key not in contracts:
                    contracts[key] = [dict(r, Status=r.get("Status") or "LOST")]
                    print(f"{r['Type']} {r['Strike']}: missing from the trade file — redone from the saved copy")
    warm = app._t_add(app.market_open_time("NFO"), app.ENTRY_WARMUP_MIN)
    plans, skipped = [], []
    for (opt, stk, exp), olds in contracts.items():
        tok, piv = piv_of.get((opt, stk, exp), (None, None))
        if not piv or not app._safe_float(piv.get("S1")):
            skipped.append((opt, stk, exp, "no S1 level in strike_pivot_cache.json")); continue
        g = lambda k: round(app._safe_float(piv.get(k, 0)), 2)
        s1 = g("S1")
        try:
            bars = app.option_minute_bars("NIFTY", exp, stk, opt, DAY, tok, "NFO")
        except Exception as e:
            skipped.append((opt, stk, exp, f"1-min candles unavailable: {str(e)[:100]}")); continue
        bars = [b for b in bars or [] if b[0].strftime("%Y-%m-%d") == DAY and b[0].time() >= app.market_open_time("NFO")]
        fire = next((i for i, b in enumerate(bars) if b[0].time() >= warm and b[3] <= s1 <= b[2]), None)
        if fire is None:
            lo = min((b[3] for b in bars), default=0)
            skipped.append((opt, stk, exp, f"never traded at S1 {s1} today (day low {lo})")); continue
        lows = [b[3] for b in bars[:fire + 1] if b[3] > 0]
        ll = round(min(lows), 2) if lows else 0
        if not (0 < ll < s1):
            skipped.append((opt, stk, exp, f"no traded low under S1 {s1} before the entry")); continue
        tg = [g(k) for k in ("P", "R1", "R2", "R3") if g(k) > s1]
        if not tg:
            skipped.append((opt, stk, exp, "no targets above S1")); continue
        while len(tg) < 5:
            tg.append(round(tg[-1] * 1.05, 2))
        t = {"Trade_ID": "", "Date": DAY, "Entry_Time": bars[fire][0].strftime("%H:%M:%S"), "Symbol": "NIFTY",
             "Exchange": "NFO", "Type": opt, "Strike": stk, "Expiry": exp, "Action": "BUY", "Entry_Price": s1,
             "SL": ll, "Initial_SL": ll, **{f"Target_{i + 1}": v for i, v in enumerate(tg[:5])},
             "Trade_High": s1, "Trade_Low": s1, "Target_Hit": 0, "Timeframe": olds[0].get("Timeframe", "15M Intraday")}
        walk = dict(t)
        res = app.replay_trade_bars(walk, bars[fire:], eod=app.eod_square_off_time("NFO"))
        plans.append((olds, t, res, bars[-1][4], tok, piv))
    print(f"NIFTY BUY trades on {DAY}: {len(rows)} rows, {len(contracts)} contracts\n")
    for olds, t, res, last, _, _ in plans:
        o = olds[0]
        print(f"{t['Type']} {t['Strike']} {t['Expiry']}")
        print(f"   was: entry {o['Entry_Price']} at {o['Entry_Time']}, SL {o['SL']}, exit {o.get('Exit_Price') or '-'} "
              f"{o.get('Exit_Reason') or o.get('Status')}  ({len(olds)} row(s))")
        if res:
            print(f"   now: entry S1 {t['Entry_Price']} at {t['Entry_Time']}, SL LL {t['SL']}, T1 {t['Target_1']} -> "
                  f"{res['Exit_Reason']} {res['Exit_Price']} at {res['Exit_Time']}, {res['PnL_Pts']:+.2f} pts")
        else:
            print(f"   now: entry S1 {t['Entry_Price']} at {t['Entry_Time']}, SL LL {t['SL']}, T1 {t['Target_1']} -> "
                  f"still OPEN (now {last}, {last - t['Entry_Price']:+.2f} pts)")
    for opt, stk, exp, why in skipped:
        print(f"{opt} {stk} {exp}: left as it is — {why}")
    if not APPLY:
        print("\nPreview only. Stop the app, then run with --apply to write it.")
        return
    import subprocess
    running = subprocess.run(["pgrep", "-f", "glass_server.py|Options-angel_live-ok.py|run_glass_dashboard"],
                             capture_output=True, text=True).stdout.split()
    running = [p for p in running if p != str(os.getpid())]
    if running:
        print("The app is still running (it would write its old trades back over this). Close every dashboard")
        print("window first, or run:  pkill -f run_glass_dashboard.command; pkill -f glass_server.py")
        print("Nothing was changed.")
        return
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    snap = os.path.splitext(FT)[0] + "_open.json"
    backups = {}
    for f in (FT, snap):
        if os.path.exists(f):
            backups[f] = f"{f}.before_s1_redo_{stamp}"
            shutil.copy2(f, backups[f])
    tr = app.ForwardTestTracker(FT)
    tr.paper_only = True
    # this is a correction of today's record: the live entry guards (market hours, deleted strikes,
    # no re-entry after a close) do not apply to it
    app.is_live_market_open = lambda *a, **k: True
    app.eod_square_off_time = lambda *a, **k: app.dt_time(23, 59)
    sys.modules.pop("deleted_strikes", None)
    sys.modules["deleted_strikes"] = type(sys)("deleted_strikes")
    sys.modules["deleted_strikes"].is_deleted = lambda *a, **k: False
    failed = []
    for olds, t, res, last, tok, piv in plans:
        ids = {o["Trade_ID"] for o in olds}
        for k in [k for k, v in tr.active_trades.items() if v.get("Trade_ID") in ids
                  or (v.get("Type") == t["Type"] and int(app._safe_float(v.get("Strike", 0))) == t["Strike"]
                      and (v.get("Expiry", "") or "") == t["Expiry"])]:
            tr.active_trades.pop(k, None)
        tr.drop_trade_rows(ids, t["Type"], t["Strike"], DAY)
        tr._closed_keys_today = {k for k in tr._closed_keys_today
                                 if not (t["Type"] in k and t["Strike"] in k and "BUY" in k)}
        new = tr.log_entry("NIFTY", t["Type"], t["Strike"], "BUY", t["Entry_Price"], t["SL"],
                           *[t[f"Target_{i}"] for i in range(1, 6)], opt_piv=piv, timeframe=t["Timeframe"],
                           token=str(tok or ""), exchange="NFO", expiry=t["Expiry"], place_order=False)
        if not new:
            failed.append(f"{t['Type']} {t['Strike']}")
            print(f"   {t['Type']} {t['Strike']}: could not record (see the message above)"); continue
        new["Entry_Time"] = t["Entry_Time"]
        new["Order_ID"] = "REDONE FROM S1 (22 Dec), no broker order"
        if res:
            new.update({k: res[k] for k in ("Trade_High", "Trade_Low", "Max_Pts", "Target_Hit", "SL", "Exit_Price",
                                            "Exit_Time", "Exit_Reason", "PnL_Pts", "Live_PnL", "Status") if k in res})
            tr.close_replayed(new)
        else:
            new["Current_Price"] = round(last, 2)
            new["Live_PnL"] = new["PnL_Pts"] = round(last - new["Entry_Price"], 2)
            tr._update_trade_in_file(new)
        tr._save_snapshot()
    if failed:
        for f, b in backups.items():
            shutil.copy2(b, f)
        print(f"\n{', '.join(failed)} could not be recorded: the files were put back as they were. Nothing changed.")
        return
    print("\nToday's NIFTY BUY rows in the trade file now:")
    for r in csv.DictReader(open(FT, newline="")):
        if r.get("Date") == DAY and r.get("Symbol") == "NIFTY" and r.get("Action") == "BUY":
            print(f"   {r['Type']} {r['Strike']} entry {r['Entry_Price']} at {r['Entry_Time']} SL {r['SL']} "
                  f"{r['Status']} {r.get('Exit_Reason', '')} {r.get('Exit_Price', '')}")
    print(f"\nWritten. Backups: *.before_s1_redo_{stamp}. Start the app again.")


if __name__ == "__main__":
    main()
