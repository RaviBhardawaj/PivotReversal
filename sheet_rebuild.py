"""Check the trade files and rewrite the history tabs of the Google Sheet from them.
Read-only for the trade files; it only writes the sheet tabs Daily PnL, BUY Trades, SELL Trades
(and the same tabs ending in CRUDE from instances/CRUDEOIL). Places no orders.
Run from the app folder:  python3 sheet_rebuild.py        (add --check to only count, no sheet writes)"""
if __name__ == "__main__":     # python3 in Terminal may lack the app's packages: use the app's Python
    import app_python; app_python.use_app_python()
import csv, os, sys, importlib.util, collections
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
CHECK_ONLY = "--check" in sys.argv


def load_app():
    spec = importlib.util.spec_from_file_location("pivot_app", os.path.join(HERE, "Options-angel_live-ok.py"))
    app = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(app)
    return app


def read_rows(path):
    if not os.path.exists(path):
        return None
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def summary(label, rows):
    if rows is None:
        print(f"{label}: file not found")
        return
    by = collections.Counter((r.get("Symbol", "?"), r.get("Status", "?")) for r in rows)
    days = sorted({r.get("Date", "") for r in rows if r.get("Date")})
    print(f"{label}: {len(rows)} trades, {len(days)} days ({days[0] if days else '-'} .. {days[-1] if days else '-'})")
    for (sym, st), n in sorted(by.items()):
        print(f"    {sym:10s} {st:10s} {n}")


def write_tabs(app, ss, rows, suffix):
    def tab(name):
        return f"{name} {suffix}" if suffix else name
    def ws_for(title, cols):
        ws = next((x for x in ss.worksheets() if x.title == title), None)
        return ws or ss.add_worksheet(title=title, rows=600, cols=cols)
    closed = [r for r in rows if str(r.get("Status", "")).strip() == "CLOSED"]
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    grid = ([[f"📅 DATE-WISE PnL (POINTS) — BUY vs SELL — closed forward-test trades — Updated: {now}"]
             + [""] * (len(app.DAILY_PNL_HEADERS) - 1), app.DAILY_PNL_HEADERS] + app.daily_pnl_table(closed))
    ws = ws_for(tab("Daily PnL"), len(app.DAILY_PNL_HEADERS))
    if ws.row_count < len(grid) + 10:
        ws.add_rows(len(grid) + 10 - ws.row_count)
    ws.clear(); ws.update(values=grid, range_name="A1")
    print(f"  wrote {tab('Daily PnL')}: {len(grid) - 2} rows")
    for side in ("BUY", "SELL"):
        t = app.side_trades_table(closed, side)
        pts = app.compute_points_summary([{"PnL_Pts": r[14]} for r in t], [])
        g = ([[app.format_points_bar(f"{'🟢' if side == 'BUY' else '🔴'} {side} TRADES — ALL DAYS", pts)
               + f"  |  Updated: {now}"] + [""] * (len(app.SIDE_SHEET_HEADERS) - 1), app.SIDE_SHEET_HEADERS] + t)
        ws = ws_for(tab(f"{side} Trades"), len(app.SIDE_SHEET_HEADERS))
        if ws.row_count < len(g) + 10:
            ws.add_rows(len(g) + 10 - ws.row_count)
        ws.clear(); ws.update(values=g, range_name="A1")
        print(f"  wrote {tab(side + ' Trades')}: {len(t)} trades")


def main():
    nifty = read_rows(os.path.join(HERE, "forward_test_trades.csv"))
    crude = read_rows(os.path.join(HERE, "instances", "CRUDEOIL", "forward_test_trades.csv"))
    summary("NIFTY engine file  (forward_test_trades.csv)", nifty)
    summary("Crude engine file  (instances/CRUDEOIL/forward_test_trades.csv)", crude)
    backups = sorted(f for f in os.listdir(HERE) if f.startswith("_backup_"))
    print(f"Backup folders: {len(backups)}" + (f" (latest {backups[-1]})" if backups else ""))
    if CHECK_ONLY:
        return
    app = load_app()
    try:
        ss = app.get_gspread_client().open_by_key(app.SPREADSHEET_ID)
    except Exception as e:
        print(f"Google Sheet login failed: {e}")
        print("Check credentials.json / token.pickle are in this folder.")
        return
    print(f"Sheet: {ss.title}  https://docs.google.com/spreadsheets/d/{app.SPREADSHEET_ID}/edit")
    if nifty:
        write_tabs(app, ss, nifty, "")
    if crude:
        write_tabs(app, ss, crude, "CRUDE")
    print("Done.")


if __name__ == "__main__":
    main()
