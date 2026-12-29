"""SENSEX on the Angel One socket and silent open-trade contracts (AJ, 29 Dec: SENSEX option prices
froze for hours while every other symbol moved).
The app keeps BFO options as exchange type 7 (Dhan's BSE_FNO); on Angel's socket 7 is ncx_fo and
bse_fo is 4, and the SENSEX spot is 99919000, not "1". Also: an open trade whose contract has no
price while the feed ticks is reported and resubscribed.
Run: python3 tests/test_bse_angel_feed.py"""
import os, sys, types, importlib.util, time

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
tk = types.ModuleType("tkinter")
class _W:
    def __init__(s, *a, **k): pass
    def __getattr__(s, n): return lambda *a, **k: None
for n in ["Tk", "Label", "Frame", "Button", "StringVar", "BooleanVar", "IntVar", "Radiobutton", "Checkbutton", "Toplevel",
          "Entry", "Canvas", "Scrollbar", "Text", "Menu", "OptionMenu", "Spinbox", "PhotoImage", "Listbox"]:
    setattr(tk, n, _W)
ttk = types.ModuleType("tkinter.ttk"); ttk.Combobox = ttk.Treeview = ttk.Style = ttk.Scrollbar = ttk.Notebook = ttk.Progressbar = _W
mb = types.ModuleType("tkinter.messagebox"); tk.ttk = ttk; tk.messagebox = mb
sys.modules.update({"tkinter": tk, "tkinter.ttk": ttk, "tkinter.messagebox": mb})
_spec = importlib.util.spec_from_file_location("app", os.path.join(ROOT, "Options-angel_live-ok.py"))
app = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(app)
import dhan_data as D
import feed_hub

fails = []
def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok:
        fails.append(msg)

cfg = app.EXCHANGE_CONFIG["BFO"]
SENSEX = [{"exchangeType": cfg["exchange_type"], "tokens": ["1132093", "1132094"]},
          {"exchangeType": cfg["spot_exchange"], "tokens": [cfg["spot_tokens"]["SENSEX"]]}]
NIFTY = [{"exchangeType": 2, "tokens": ["40001"]}, {"exchangeType": 1, "tokens": ["99926000"]}]

# 1. subscriptions as Angel's socket wants them
a = app.angel_token_list(SENSEX)
check(a[0] == {"exchangeType": 4, "tokens": ["1132093", "1132094"]}, f"SENSEX options go out as bse_fo (4): {a[0]}")
check(a[1] == {"exchangeType": 3, "tokens": ["99919000"]}, f"SENSEX spot goes out as Angel's 99919000: {a[1]}")
check(app.angel_token_list(NIFTY) == NIFTY, "NSE (NIFTY / BANKNIFTY) and MCX lists are unchanged")
check(app.angel_token_list([{"exchangeType": 3, "tokens": ["500112"]}])[0]["tokens"] == ["99919012"], "BANKEX spot too")

fe = app.FeedEngine()
subs = []
class Sock:
    def subscribe(s, cid, mode, lst): subs.append((mode, lst))
fe.sws, fe.token_list, fe.status_cb = Sock(), SENSEX, None
app.is_live_market_open = lambda *a, **k: True
fe.data_source = "ANGEL"; fe.on_open(None)
check([x for _, l in subs for x in l] == a, f"on the Angel socket the engine subscribes the translated lists {subs}")
subs.clear(); fe.data_source = "DHAN"; fe.on_open(None)
check([x for _, l in subs for x in l] == SENSEX, "on Dhan it subscribes the app's own lists (Dhan maps 7 -> BSE_FNO)")
ins = D.DhanFeed("1", "t").instruments(SENSEX)
check(("BSE_FNO", "1132093") in {(i["ExchangeSegment"], i["SecurityId"]) for _, i in ins}
      and ("IDX_I", "51") in {(i["ExchangeSegment"], i["SecurityId"]) for _, i in ins}, "Dhan: BSE_FNO options, SENSEX index 51")
ins = D.DhanFeed("1", "t").instruments([{"exchangeType": 3, "tokens": ["500112"]}])
check([(i["ExchangeSegment"], i["SecurityId"]) for _, i in ins] == [("IDX_I", "69")], "Dhan: BANKEX spot is the index (69), not BSE share 500112")
check(("IDX_I", "500112") in feed_hub.tick_keys([{"exchangeType": 3, "tokens": ["500112"]}]), "and the Dhan hub routes it")

# 2. ticks from Angel come back under the app's tokens; the Angel hub routes them to SENSEX
keys = feed_hub.angel_tick_keys(a)
check((4, "1132093") in keys and (3, "99919000") in keys, "Angel hub routes bse_fo and the SENSEX spot to the engine")
fe.data_source = "ANGEL"
fe.spot_token = {"SENSEX": "1"}
fe._on_data_impl(None, {"token": "99919000", "exchange_type": 3, "last_traded_price": 8200843, "closed_price": 8190000})
check(fe.spot_price.get("SENSEX") == 82008.43, f"SENSEX spot from Angel lands on the app's token: {fe.spot_price}")
fe._on_data_impl(None, {"token": "1132093", "exchange_type": 4, "last_traded_price": 22110, "closed_price": 20000})
check(fe.live_data["1132093"]["ltp"] == 221.10 and fe.live_data["1132093"]["ts"] > 0, "SENSEX option price lands and is stamped")

# 3. an open trade's contract goes silent while the feed ticks
fe._ws_session_open = lambda dt=None: True
fe.forward_tracker.get_active_trades = lambda: [{"Token": "1132093", "Symbol": "SENSEX", "Strike": 82100, "Type": "PE"},
                                                {"Token": "1132094", "Symbol": "SENSEX", "Strike": 82000, "Type": "PE"}]
fe._feed_started = time.time()
fe.live_data["1132094"] = dict(fe.live_data["1132093"], ts=time.time())
check(fe.stale_open_contracts() == [], "both contracts ticked just now: nothing stale")
now = time.time()
fe.live_data["1132093"]["ts"] = now - app.CONTRACT_STALE_S - 60
fe._last_real_tick = now                         # the feed itself still ticks (spot)
st = fe.stale_open_contracts(now)
check([t for t, _, _ in st] == ["1132093"] and "82100 PE" in st[0][1], f"the silent contract is found: {st}")
msgs, resub = [], []
fe.status_cb = lambda m, c=None: msgs.append(m)
fe._schedule_reconnect = lambda reason="", gen=None: resub.append(reason)
fe._check_open_contracts(); fe._check_open_contracts()
check(any("No live price for open trade" in m and "82100 PE" in m for m in msgs), f"the page is told: {msgs}")
check(len(resub) == 1, f"resubscribed once, not every 5 s ({len(resub)})")
fe._last_real_tick = now - app.FEED_STALE_S - 5
check(fe.stale_open_contracts(now) == [], "whole feed down: left to the feed-wide pause, not reported per contract")
fe._last_real_tick = time.time()
fe.live_data["1132093"]["ts"] = time.time()
fe._check_open_contracts()
check(fe._stale_key == () and "ticking" in msgs[-1], "ticking again: cleared and said so")

print("\n" + ("PASS" if not fails else f"FAIL: {len(fails)}"))
sys.exit(1 if fails else 0)
