"""Walk today's Crude trades again with the SL kept at the LL (AJ, 28 Dec: "open till target 5 hit").
Each paper trade closed by a trailed SL, and each open one, goes through today's 1-minute candles
again from its entry: it stays open, or closes at the LL, Target 5 or the square-off, whichever
came first. A trade with a real broker order is left alone. The replaced exits are kept in
instances/CRUDEOIL/replaced_exits.csv.
    python3 redo_exits_now.py            (Crude)
    python3 redo_exits_now.py NIFTY"""
import json, sys, time, urllib.request

sym = (sys.argv[1] if len(sys.argv) > 1 else "CRUDEOIL").upper()
port = 8781 if sym == "CRUDEOIL" else 8780
base = f"http://127.0.0.1:{port}"
print(f"Waiting for the {sym} scanner on {base} to run...")
for i in range(80):
    try:
        st = json.load(urllib.request.urlopen(base + "/api/state", timeout=10))
        if st.get("stop_enabled") and st.get("feed_running", True):
            break
    except Exception:
        pass
    time.sleep(10)
else:
    sys.exit(f"The {sym} scanner is not running on {base}: press START on its page, then run this again.")
time.sleep(20)
req = urllib.request.Request(base + "/api/redo-exits", data=b"{}", method="POST",
                             headers={"Content-Type": "application/json"})
res = json.load(urllib.request.urlopen(req, timeout=300))
if res.get("ok") is False:
    sys.exit(f"Not done: {res.get('error')}")
rows = res.get("results") or []
if not rows:
    print("No trade to walk again today.")
for r in rows:
    was = r.get("was")
    print(f"{r['contract']}: {r['result'].upper()}: {r['why']}" + (f"   (was {was[0]} @ {was[1]} {was[2]})" if was else ""))
