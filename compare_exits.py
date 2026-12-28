"""Today's trades under the current exit and under the 5-lot exit, from the 1-minute candles.
Read-only (AJ, 28 Dec): changes no trade, no order, no Google Sheet, and never logs in again
(it only uses the token the running app saved).

Current exit: 1 lot, SL at the LL / HH, closes at T5, square-off 30 min before the close.
5-lot exit:   1 lot closes at each of T1-T4, the last lot's SL moves to T1 after T4 and it runs
              on past T5, square-off 5 min before the close. Points are per lot (all lots / 5).

    python3 compare_exits.py CRUDEOIL            # today
    python3 compare_exits.py NIFTY 2026-12-26"""
if __name__ == "__main__":     # python3 in Terminal may lack the app's packages: use the app's Python
    import app_python; app_python.use_app_python()
import os, sys, csv, importlib.util
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))


def load_app(symbol):
    if symbol == "CRUDEOIL":
        os.environ.update({"PIVOT_SYMBOL": "CRUDEOIL", "PIVOT_EXCHANGE": "MCX",
                           "PIVOT_DATA_DIR": os.path.join("instances", "CRUDEOIL"), "PIVOT_SHEET_SUFFIX": "CRUDE"})
    os.environ.setdefault("PIVOT_TOKEN_DIR", HERE)
    spec = importlib.util.spec_from_file_location("pivot_app", os.path.join(HERE, "Options-angel_live-ok.py"))
    app = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(app)
    return app


def compare_trade(app, row, bars):
    """(current exit result, 5-lot exit result) of one trade row from its day's candles.
    Each result: (reason, exit time, exit price, points per lot), or ("open", "", last, points) when
    the candles do not reach its exit yet."""
    out = []
    for lots in (False, True):
        t = dict(row)
        for k in ("Entry_Price", "Target_1", "Target_2", "Target_3", "Target_4", "Target_5"):
            t[k] = app._safe_float(row.get(k, 0))
        ll = app._safe_float(row.get("Initial_SL") or row.get("SL", 0))
        t.update({"SL": ll, "Initial_SL": ll, "Target_Hit": 0, "Trade_High": t["Entry_Price"], "Trade_Low": t["Entry_Price"],
                  "Order_ID": "", "Status": "ACTIVE", "Exit_Price": "", "Exit_Time": "", "Exit_Reason": ""})
        t["Exchange"] = app.get_symbol_exchange(t.get("Symbol", ""))
        keep = app.LOT_EXIT_FROM
        app.LOT_EXIT_FROM = "0000-00-00" if lots else "9999-99-99"
        try:
            res = app.replay_trade_bars(t, bars, eod=app.trade_square_off_time(t))
            if res:
                out.append((res["Exit_Reason"], res["Exit_Time"], res["Exit_Price"], res["PnL_Pts"]))
            else:
                last = bars[-1][4] if bars else t["Entry_Price"]
                out.append(("open", "", last, app.trade_pnl(t, last)))
        finally:
            app.LOT_EXIT_FROM = keep
    return out


def main():
    args = [a.upper() for a in sys.argv[1:]]
    symbol = args[0] if args else "CRUDEOIL"
    day = sys.argv[2] if len(sys.argv) > 2 else datetime.now().strftime("%Y-%m-%d")
    os.chdir(HERE)
    app = load_app(symbol)
    from brokers.dhan import DhanAdapter

    def _no_login(self, *a, **k):
        raise RuntimeError("this check never makes a new Dhan login (the app's saved token was refused)")
    DhanAdapter._new_token = _no_login
    os.environ["DHAN_PIN"] = os.environ["DHAN_TOTP_SECRET"] = ""
    ft = os.path.join(app.DATA_DIR, "forward_test_trades.csv")
    rows = [r for r in csv.DictReader(open(ft, newline=""))] if os.path.exists(ft) else []
    rows = [r for r in rows if r.get("Date") == day and str(r.get("Symbol", "")).upper() == symbol
            and r.get("Status") in ("ACTIVE", "CLOSED")]
    if not rows:
        print(f"No {symbol} trades on {day} in {ft}")
        return
    tot_a = tot_b = 0.0
    print(f"{symbol} {day}: current exit vs 5-lot exit (points per lot)\n")
    print(f"{'Trade':<34} {'Current exit':<44} {'5-lot exit':<44}")
    for r in sorted(rows, key=lambda r: r.get("Entry_Time", "")):
        exp = app.trade_expiry(r.get("Trade_ID"))
        name = f"{r.get('Action')} {r.get('Type')} {r.get('Strike')} @ {r.get('Entry_Price')} {r.get('Entry_Time', '')[:5]}"
        try:
            bars = app.option_minute_bars(symbol, exp, int(app._safe_float(r.get("Strike"))), r.get("Type"), day,
                                          exch=app.get_symbol_exchange(symbol))
        except Exception as e:
            print(f"{name:<34} candles unavailable: {str(e)[:90]}")
            continue
        bars = [b for b in bars if b[0].strftime("%Y-%m-%d") == day]
        a, b = compare_trade(app, r, bars)
        tot_a += a[3]; tot_b += b[3]
        fmt = lambda x: f"{x[0][:22]} {x[1][:5]} @ {x[2]} = {x[3]:+.2f}"
        print(f"{name:<34} {fmt(a):<44} {fmt(b):<44}")
    print(f"\n{'Total points per lot':<34} {tot_a:+.2f}{'':<38} {tot_b:+.2f}")
    print("\nNothing was changed.")


if __name__ == "__main__":
    main()
