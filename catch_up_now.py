"""Ask the running app to catch up contracts it missed today (AJ, 28 Dec).
The app replays today's 1-minute candles through its rules and records any trade they took
(paper only, marked CAUGHT UP; no broker order), or says why there is none.
    python3 catch_up_now.py CRUDEOIL CE 7550:261.70:239.73:226.16 CE 7900:131.67:117.34:108.49 --expiry 15JAN2027
Each contract: TYPE STRIKE[:P:S1:S2] (the levels only matter when the app has none for it)."""
import json, sys, time, urllib.request

args = sys.argv[1:]
sym = args.pop(0).upper() if args and not args[0].upper() in ("CE", "PE") else "CRUDEOIL"
exp = ""
if "--expiry" in args:
    i = args.index("--expiry"); exp = args[i + 1].upper(); del args[i:i + 2]
port = 8781 if sym == "CRUDEOIL" else 8780
base = f"http://127.0.0.1:{port}"
contracts = []
for typ, spec in zip(args[0::2], args[1::2]):
    parts = spec.split(":")
    c = {"type": typ.upper(), "strike": int(parts[0]), "expiry": exp}
    if len(parts) >= 3:
        c["levels"] = dict(zip(("P", "S1", "S2"), (float(x) for x in parts[1:4])))
    contracts.append(c)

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
time.sleep(20)          # its levels and candles load first
req = urllib.request.Request(base + "/api/catch-up", data=json.dumps({"contracts": contracts}).encode(),
                             method="POST", headers={"Content-Type": "application/json"})
res = json.load(urllib.request.urlopen(req, timeout=180))
for r in res.get("results", []):
    t = r.get("trade") or {}
    if r.get("result") == "added":
        print(f"{r['contract']}: ADDED to live trades (paper, CAUGHT UP): entry {t.get('Entry_Price')} at "
              f"{t.get('Entry_Time')}, SL {t.get('SL')}, T1 {t.get('Target_1')}")
    elif r.get("result") == "closed":
        print(f"{r['contract']}: the rule took it at {t.get('Entry_Price')} ({t.get('Entry_Time')}), already "
              f"closed: {t.get('Exit_Reason')} @ {t.get('Exit_Price')} {t.get('Exit_Time')} | PnL {t.get('PnL_Pts')}")
    elif r.get("result") == "none":
        print(f"{r['contract']}: NO TRADE by the rule: {r.get('why')}")
    else:
        print(f"{r['contract']}: not done: {r.get('why')}")
    for s in r.get("steps") or []:
        print(f"      {s}")
