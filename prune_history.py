#!/usr/bin/env python3
"""Keep only recent history: delete trade, order and alert records dated before a cut-off day
(default 2026-12-01, so all of December stays) from every engine's files, then rewrite the
Google Sheet's history tabs from the files that are left.

Run from the app folder:  python3 prune_history.py                 (keep from 2026-12-01)
                          python3 prune_history.py --keep-from 2026-12-15
                          python3 prune_history.py --files-only   (sheet unreachable: files only)

1. Backup first: every file it may change, plus every tab of the Google Sheet as CSV, go to
   _backup_prune_<date>_<time>/. It checks the copies (same rows) and stops if anything is off.
2. Preview: per file, how many rows it deletes and keeps, and any row whose date it can't read.
3. Deletes only after you type DELETE. Trades the app is still watching (its open-trades file) are always kept, and so is any
   row whose date can't be read (they are listed). Rows are judged by the file's own date column.
4. Sheet: Daily PnL, BUY Trades, SELL Trades and Orders Log (and the CRUDE ones) are rewritten
   from the trimmed files. The running app rewrites Forward Test, Daily PnL and BUY / SELL from the
   same files within a minute, so it can't put the old rows back. Other tabs are not touched.
Places no orders and needs no broker login.
"""
import csv
import glob
import os
import re
import json
import shutil
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
FILES = {  # file name -> how to read a row's day
    "forward_test_trades.csv": lambda r: r.get("Date", ""),
    "live_orders_log.csv": lambda r: str(r.get("Timestamp", ""))[:10],
    "alerts_history.csv": lambda r: r.get("Date") or str(r.get("Timestamp", ""))[:10],
}
DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def data_dirs(base=HERE):
    out = [("", base)]
    for d in sorted(glob.glob(os.path.join(base, "instances", "*")) + glob.glob(os.path.join(base, "paper_lab", "*"))):
        if os.path.isdir(d):
            out.append((os.path.relpath(d, base), d))
    return out


def read(path):
    with open(path, newline="", encoding="utf-8", errors="replace") as f:
        rows = list(csv.reader(f))
    return (rows[0], rows[1:]) if rows else ([], [])


def plan(base=HERE, keep_from="2026-12-01"):
    """[(path, header, keep_rows, drop_rows, unreadable_rows)] for every file that has rows."""
    out = []
    for rel, d in data_dirs(base):
        try:
            with open(os.path.join(d, "forward_test_trades_open.json")) as f:
                open_ids = {t.get("Trade_ID") for t in json.load(f).get("active", [])}
        except Exception:
            open_ids = set()
        for name, day_of in FILES.items():
            path = os.path.join(d, name)
            if not os.path.isfile(path):
                continue
            head, rows = read(path)
            if not head:
                continue
            keep, drop, bad = [], [], []
            for row in rows:
                if not any(c.strip() for c in row):
                    continue
                r = dict(zip(head, row))
                day = str(day_of(r) or "").strip()
                if r.get("Trade_ID") and r.get("Trade_ID") in open_ids:
                    keep.append(row)                  # a trade the app is watching stays, whatever its date
                elif not DAY.match(day):
                    bad.append(row); keep.append(row)
                elif day < keep_from:
                    drop.append(row)
                else:
                    keep.append(row)
            out.append((path, head, keep, drop, bad))
    return out


def backup_files(items, base, folder):
    for path, head, keep, drop, bad in items:
        dst = os.path.join(folder, "files", os.path.relpath(path, base))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(path, dst)
        h2, r2 = read(dst)
        if h2 != head or len([x for x in r2 if any(c.strip() for c in x)]) != len(keep) + len(drop) - 0:
            raise RuntimeError(f"backup check failed for {dst}")
    for extra in ("forward_test_trades_open.json", "replaced_exits.csv"):
        for _, d in data_dirs(base):
            p = os.path.join(d, extra)
            if os.path.isfile(p):
                dst = os.path.join(folder, "files", os.path.relpath(p, base))
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(p, dst)


def write(path, head, keep, before_mtime):
    """Atomic rewrite; refuses if the app changed the file since it was read (run again)."""
    if os.path.getmtime(path) != before_mtime:
        return False
    tmp = path + ".prune.tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(head)
        w.writerows(keep)
    if os.path.getmtime(path) != before_mtime:
        os.remove(tmp)
        return False
    os.replace(tmp, path)
    return True


def prune(base=HERE, keep_from="2026-12-01", tries=5):
    """Delete the old rows. Returns {path: (kept, deleted)}. Retries a file the app just wrote."""
    done = {}
    for _ in range(tries):
        items = plan(base, keep_from)
        todo = [(p, h, k, d) for p, h, k, d, _ in items if d and p not in done]
        if not todo:
            break
        for p, h, k, d in todo:
            m = os.path.getmtime(p)
            h2, rows = read(p)
            if len([x for x in rows if any(c.strip() for c in x)]) != len(k) + len(d):
                continue                              # changed while planning: next round
            if write(p, h, k, m):
                done[p] = (len(k), len(d))
    return done


def sheet_backup(ss, folder):
    out = {}
    os.makedirs(os.path.join(folder, "sheet"), exist_ok=True)
    for ws in ss.worksheets():
        vals = ws.get_all_values()
        safe = re.sub(r"[^\w .-]", "_", ws.title)
        p = os.path.join(folder, "sheet", f"{safe}.csv")
        with open(p, "w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerows(vals)
        if len(read(p)[1]) + (1 if vals else 0) != len(vals):
            raise RuntimeError(f"sheet backup check failed for tab {ws.title}")
        out[ws.title] = len(vals)
    return out


def rewrite_sheet(app, ss, base):
    import sheet_rebuild
    for suffix, d in (("", base), ("CRUDE", os.path.join(base, "instances", "CRUDEOIL"))):
        p = os.path.join(d, "forward_test_trades.csv")
        if os.path.isfile(p):
            with open(p, newline="") as f:
                sheet_rebuild.write_tabs(app, ss, list(csv.DictReader(f)), suffix)
        o = os.path.join(d, "live_orders_log.csv")
        title = f"Orders Log {suffix}" if suffix else "Orders Log"
        ws = next((x for x in ss.worksheets() if x.title == title), None)
        if ws and os.path.isfile(o):
            with open(o, newline="") as f:
                rows = [r for r in csv.reader(f) if r]
            ws.clear()
            ws.update(values=rows, range_name="A1")
            print(f"  wrote {title}: {len(rows) - 1} rows")


def main(argv):
    keep_from = "2026-12-01"
    if "--keep-from" in argv:
        keep_from = argv[argv.index("--keep-from") + 1]
    if not DAY.match(keep_from):
        print("Use --keep-from YYYY-MM-DD"); return 1
    os.chdir(HERE)
    items = plan(HERE, keep_from)
    print(f"Keep records from {keep_from} on; delete older ones.\n")
    print(f"{'File':<52} {'delete':>7} {'keep':>7} {'no date':>8}")
    for p, h, k, d, bad in items:
        print(f"{os.path.relpath(p, HERE):<52} {len(d):>7} {len(k):>7} {len(bad):>8}")
    bads = [(p, b) for p, h, k, d, bad in items for b in bad]
    if bads:
        print("\nRows kept because their date can't be read:")
        for p, b in bads[:30]:
            print(f"  {os.path.relpath(p, HERE)}: {','.join(b)[:120]}")
    total = sum(len(d) for *_, d, _b in items)
    if not total:
        print("\nNothing older than the cut-off. Nothing changed."); return 0

    folder = os.path.join(HERE, f"_backup_prune_{datetime.now():%Y%m%d_%H%M%S}")
    try:
        backup_files(items, HERE, folder)
    except Exception as e:
        print(f"\n🛑 Backup failed ({e}). Nothing deleted."); return 2
    print(f"\nBackup of the files: {os.path.relpath(folder, HERE)}/files (checked)")
    app = ss = None
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("pivot_app", os.path.join(HERE, "Options-angel_live-ok.py"))
        app = importlib.util.module_from_spec(spec); spec.loader.exec_module(app)
        ss = app.get_gspread_client().open_by_key(app.SPREADSHEET_ID)
        tabs = sheet_backup(ss, folder)
        print(f"Backup of the Google Sheet ({len(tabs)} tabs): {os.path.relpath(folder, HERE)}/sheet (checked)")
        for t, n in tabs.items():
            print(f"    {t}: {n} rows")
    except Exception as e:
        if "--files-only" not in argv:
            print(f"\n🛑 Google Sheet backup failed ({e}). Nothing deleted: the running app would rewrite the\n"
                  f"   sheet from the trimmed files, so the sheet needs its backup first. Fix the login and run again,\n"
                  f"   or add --files-only to trim the files anyway (the files' backup above covers every row).")
            return 2
        print(f"⚠️  Google Sheet not reached ({e}); --files-only: trimming the files only.")
        ss = None

    ans = input(f"\nType DELETE to remove {total} old rows (anything else stops, nothing changed): ").strip()
    if ans != "DELETE":
        print("Stopped. Nothing deleted (the backup folder stays)."); return 0
    done = prune(HERE, keep_from)
    for p, (k, d) in done.items():
        print(f"  {os.path.relpath(p, HERE)}: deleted {d}, kept {k}")
    left = [p for p, h, k, d, b in plan(HERE, keep_from) if d]
    if left:
        print("⚠️  The app kept writing to: " + ", ".join(os.path.relpath(p, HERE) for p in left) + ". Run this again.")
    if ss is not None:
        print("Rewriting the Google Sheet history tabs from the trimmed files…")
        try:
            rewrite_sheet(app, ss, HERE)
        except Exception as e:
            print(f"⚠️  Sheet rewrite: {e}. The running app rewrites the trade tabs from the files within a minute.")
    print(f"\nDone. To undo, copy the files back from {os.path.relpath(folder, HERE)}/files.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
