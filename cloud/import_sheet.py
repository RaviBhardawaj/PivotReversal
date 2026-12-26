"""
Copies the forward-test trades you already have into the web report (Supabase), for NIFTY and
Crude Oil. Run on the Mac, from the app folder:

    python3 cloud/import_sheet.py

Reads the Google Sheet tabs "BUY Trades" / "SELL Trades" (all days; "... CRUDE" for Crude Oil) with
the same Google login the app uses, and this folder's forward_test_trades.csv files; the CSV wins
when both have a trade.
Nothing on the sheet is changed. Running it again updates the same trades, never duplicates them.
Each trade shows as TEST, 1 lot (P&L ₹ = points × lot size: NIFTY 65, Crude Oil 100).
"""

import os
import pickle
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.abspath(os.getenv("PIVOT_APP") or os.path.join(HERE, ".."))   # the folder with .env
sys.path[:0] = [HERE, os.path.join(HERE, "..")]   # cloud_sync.py next to this file, or one folder up
import cloud_sync  # noqa: E402

SPREADSHEET_ID = "1TNuwFBf1xtTq7xyu_d32MPoWhSp7HzMdacNSnFV6i2U"
MARKETS = {"NIFTY": ("", os.path.join(APP, "forward_test_trades.csv")),
           "CRUDEOIL": (" CRUDE", os.path.join(APP, "instances", "CRUDEOIL", "forward_test_trades.csv"))}


def load_env():
    try:
        for line in open(os.path.join(APP, ".env"), encoding="utf-8", errors="ignore"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                k, v = k.replace("export ", "").strip(), v.strip().strip("'\"")
                os.environ.setdefault(k, v)
    except FileNotFoundError:
        pass


def sheet_client():
    import gspread
    scopes = ["https://www.googleapis.com/auth/spreadsheets.readonly"]
    sa = (os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE") or "").strip() or "service_account.json"
    sa = sa if os.path.isabs(sa) else os.path.join(APP, sa)
    if os.path.exists(sa):
        from google.oauth2.service_account import Credentials
        return gspread.authorize(Credentials.from_service_account_file(sa, scopes=scopes))
    tok = os.path.join(APP, "token.pickle")
    if os.path.exists(tok):
        from google.auth.transport.requests import Request
        creds = pickle.load(open(tok, "rb"))
        if not creds.valid and creds.refresh_token:
            creds.refresh(Request())
        return gspread.authorize(creds)
    raise RuntimeError("no Google login (service_account.json or token.pickle) in this folder")


def sheet_rows(values, side):
    """Closed rows of a "BUY Trades" / "SELL Trades" tab, shaped like forward_test_trades.csv rows."""
    out, head = [], None
    for row in values:
        cells = [str(c).strip() for c in row]
        if "Date" in cells and "PnL (Pts)" in cells:
            head = cells
            continue
        if not head or not any(cells):
            continue
        r = dict(zip(head, cells))
        if r.get("Status", "").upper() != "CLOSED" or len(r.get("Date", "")) < 10:
            continue
        out.append({"Date": r["Date"], "Entry_Time": r.get("Entry_Time", ""), "Timeframe": r.get("Timeframe", ""),
                    "Symbol": r.get("Symbol", ""), "Type": r.get("Type", ""), "Strike": r.get("Strike", ""),
                    "Action": side, "Entry_Price": r.get("Entry", ""), "Exit_Price": r.get("Exit / 3PM LTP", ""),
                    "Exit_Time": r.get("Exit_Time", ""), "Exit_Reason": r.get("Exit Reason", ""),
                    "PnL_Pts": r.get("PnL (Pts)", ""), "Status": "CLOSED"})
    return out


def trade_key(r):
    """Same trade on the sheet and in the CSV: date, entry time, CE/PE, strike, BUY/SELL."""
    try:
        strike = str(int(float(str(r.get("Strike", "")).replace(",", ""))))
    except ValueError:
        strike = str(r.get("Strike", ""))
    return (str(r.get("Date", ""))[:10], str(r.get("Entry_Time", ""))[:5], str(r.get("Type", "")).upper(),
            strike, str(r.get("Action", "")).upper())


def main():
    load_env()
    token = os.getenv("PIVOT_ENGINE_TOKEN", "").strip()
    if not token:
        print("❌ PIVOT_ENGINE_TOKEN is not in .env"); return 1
    sync = cloud_sync.CloudSync(dash=None, port=0, token=token)
    try:
        book = sheet_client().open_by_key(SPREADSHEET_ID)
        tabs = {ws.title: ws for ws in book.worksheets()}
    except Exception as e:
        print(f"   Google Sheet not read ({str(e)[:100]}); using the CSV files only")
        tabs = {}
    total = 0
    for market, (tab, csv_path) in MARKETS.items():
        by_id = {}
        n_sheet = n_csv = 0
        for side in ("BUY", "SELL"):
            ws = tabs.get(f"{side} Trades{tab}")
            if not ws:
                continue
            try:
                for r in sheet_rows(ws.get_all_values(), side):
                    k = trade_key(r)
                    r["Trade_ID"] = "S" + "-".join(k).replace(":", "").replace(" ", "")
                    by_id[k] = r; n_sheet += 1
            except Exception as e:
                print(f"   {side} Trades{tab}: not read ({str(e)[:100]})")
        for r in cloud_sync.read_forward_csv(csv_path):
            if r.get("Trade_ID"):
                by_id[trade_key(r)] = r; n_csv += 1
        rows = cloud_sync.forward_rows(market, list(by_id.values()))
        for i in range(0, len(rows), 200):
            sync.rpc("engine_trades", p_token=token, p_rows=rows[i:i + 200])
        closed = [r for r in rows if r["state"] == "Closed"]
        pnl = sum(r["pnl"] or 0 for r in closed)
        print(f"   {market}: {len(rows)} trades sent (sheet {n_sheet}, CSV {n_csv}); "
              f"{len(closed)} closed, P&L ₹{pnl:,.0f} at 1 lot")
        total += len(rows)
    print(f"✅ {total} forward-test trades are on the report: https://pivotreversal.pages.dev/report")
    return 0


if __name__ == "__main__":
    sys.exit(main())
