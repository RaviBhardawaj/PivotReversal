"""NSE option chain as the live price source, Angel WebSocket as the backup, NSE as a levels source.
No network: NSE's answers are replayed from recorded-shape payloads.
Run: python3 tests/test_nse_feed.py"""
import sys, os, types, importlib.util, tempfile, time, threading, json
from datetime import datetime, date

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
tk = types.ModuleType("tkinter")
class _W:
    def __init__(s, *a, **k): pass
    def __getattr__(s, n): return lambda *a, **k: None
for n in ["Tk","Label","Frame","Button","StringVar","BooleanVar","IntVar","Radiobutton","Checkbutton","Toplevel","Entry","Canvas","Scrollbar","Text","Menu","OptionMenu","Spinbox","PhotoImage","Listbox"]:
    setattr(tk, n, _W)
ttk = types.ModuleType("tkinter.ttk"); ttk.Combobox=_W; ttk.Treeview=_W; ttk.Style=_W; ttk.Scrollbar=_W; ttk.Notebook=_W; ttk.Progressbar=_W
mb = types.ModuleType("tkinter.messagebox"); tk.ttk = ttk; tk.messagebox = mb
sys.modules.update({"tkinter": tk, "tkinter.ttk": ttk, "tkinter.messagebox": mb})

import nse_feed as N

EXP = date(2026, 12, 8)
TS = "04-Dec-2026 15:30:00"

# Recorded shapes of the three NSE option chain endpoints (values trimmed to a few strikes)
V3 = {"records": {"timestamp": TS, "underlyingValue": 26012.35, "expiryDates": ["08-Dec-2026", "15-Dec-2026"],
                  "data": [
    {"strikePrice": 26000, "expiryDates": "08-Dec-2026",
     "CE": {"strikePrice": 26000, "expiryDate": "08-Dec-2026", "underlying": "NIFTY", "openInterest": 152340,
            "changeinOpenInterest": 1200, "totalTradedVolume": 912345, "impliedVolatility": 11.2,
            "lastPrice": 98.45, "change": -12.3, "buyPrice1": 98.4, "buyQuantity1": 750,
            "sellPrice1": 98.5, "sellQuantity1": 1125, "underlyingValue": 26012.35},
     "PE": {"strikePrice": 26000, "expiryDate": "08-Dec-2026", "openInterest": 140000, "totalTradedVolume": 800000,
            "lastPrice": 81.1, "change": 5.6, "buyPrice1": 81.05, "sellPrice1": 81.2}},
    {"strikePrice": 26100, "expiryDates": "08-Dec-2026",
     "CE": {"strikePrice": 26100, "expiryDate": "08-Dec-2026", "lastPrice": 52.0, "change": -9.0,
            "totalTradedVolume": 0, "buyPrice1": 0, "sellPrice1": 0}}]},
      "filtered": {"data": []}}
LEGACY = {"records": {"timestamp": TS, "underlyingValue": 26012.35, "expiryDates": ["08-Dec-2026"],
                      "data": [{"strikePrice": 26000, "expiryDate": "08-Dec-2026",
                                "CE": {"strikePrice": 26000, "expiryDate": "08-Dec-2026", "lastPrice": 98.45,
                                       "change": -12.3, "bidprice": 98.4, "bidQty": 75, "askPrice": 98.5,
                                       "askQty": 150, "totalTradedVolume": 9123, "openInterest": 1523}}]}}
QUOTE = {"timestamp": TS, "data": [
    {"strikePrice": "26000.00", "expiryDate": "08-Dec-2026", "optionType": "Call", "lastPrice": 98.45,
     "prevClose": 110.75, "openPrice": 120.0, "highPrice": 131.5, "lowPrice": 85.2, "totalTradedVolume": 9123,
     "openInterest": 1523, "underlyingValue": 26012.35},
    {"strikePrice": "26000.00", "expiryDate": "08-Dec-2026", "optionType": "Put", "lastPrice": 81.1,
     "change": 5.6, "totalTradedVolume": 100},
    {"strikePrice": "26000.00", "expiryDate": "15-Dec-2026", "optionType": "Call", "lastPrice": 160.0},
    {"strikePrice": "0", "expiryDate": "08-Dec-2026", "optionType": "XX"}]}
ALL_IDX = {"data": [{"index": "NIFTY 50", "last": 26012.35, "open": 26100.1, "high": 26150.0, "low": 25980.5,
                     "previousClose": 26080.0},
                    {"index": "NIFTY BANK", "last": 59000.0}]}
HIST = {"data": [
    {"FH_TIMESTAMP": "04-Dec-2026", "FH_OPENING_PRICE": 120, "FH_TRADE_HIGH_PRICE": 131.5,
     "FH_TRADE_LOW_PRICE": 85.2, "FH_CLOSING_PRICE": 98.45, "FH_LAST_TRADED_PRICE": 98.4},
    {"FH_TIMESTAMP": "03-Dec-2026", "FH_OPENING_PRICE": 100, "FH_TRADE_HIGH_PRICE": 140,
     "FH_TRADE_LOW_PRICE": 95, "FH_CLOSING_PRICE": 0, "FH_LAST_TRADED_PRICE": 110.75},
    {"FH_TIMESTAMP": "02-Dec-2026", "FH_OPENING_PRICE": 0, "FH_TRADE_HIGH_PRICE": 0,
     "FH_TRADE_LOW_PRICE": 0, "FH_CLOSING_PRICE": 0}]}

# 1. Every chain shape -> the same legs
for name, payload, exp in (("v3", V3, EXP), ("legacy", LEGACY, None), ("quote", QUOTE, None)):
    ch = N.parse_chain(payload, default_expiry=exp)
    ce = ch["legs"][("CE", 26000, EXP)]
    assert ce["ltp"] == 98.45 and ch["underlying"] == 26012.35, (name, ce, ch["underlying"])
    assert ch["timestamp"] == datetime(2026, 12, 4, 15, 30).timestamp()
    assert ce["prev_close"] == 110.75, (name, ce["prev_close"])
assert N.parse_chain(LEGACY)["legs"][("CE", 26000, EXP)]["bid"] == 98.4
assert N.parse_chain(QUOTE)["legs"][("CE", 26000, EXP)]["high"] == 131.5
assert ("CE", 26000, date(2026, 12, 15)) in N.parse_chain(QUOTE)["legs"]
assert N.parse_chain(V3, EXP)["expiries"] == [EXP, date(2026, 12, 15)]
for bad in ({}, {"records": {}}, "html"):
    try:
        N.parse_chain(bad); raise AssertionError("accepted a bad answer")
    except N.NSEError:
        pass
assert N.parse_expiry("08DEC2026") == N.parse_expiry("08-12-2026") == N.parse_expiry("2026-12-08") == EXP
print("NSE chain shapes (v3, GetQuoteApi, old API): OK")

# 2. A leg becomes an Angel-shaped tick (paise; a trade time only when it traded)
ch = N.parse_chain(V3, EXP)
t = N.leg_to_tick("45001", ch["legs"][("CE", 26000, EXP)], ch["timestamp"])
assert t["last_traded_price"] == 9845 and t["closed_price"] == 11075 and t["open_interest"] == 152340
assert t["best_5_buy_data"][0]["price"] == 9840 and t["best_5_sell_data"][0]["price"] == 9850
assert t["last_traded_timestamp"] == int(ch["timestamp"])
t2 = N.leg_to_tick("45003", ch["legs"][("CE", 26100, EXP)], ch["timestamp"])
assert t2["last_traded_timestamp"] == 0 and "best_5_buy_data" not in t2   # no trades, no quotes
print("NSE leg -> Angel tick: OK")

# 3. Daily candles and index quotes
assert N.parse_fo_history(HIST) == [("2026-12-03", 100.0, 140.0, 95.0, 110.75),
                                     ("2026-12-04", 120.0, 131.5, 85.2, 98.45)]
assert N.parse_all_indices(ALL_IDX)["NIFTY 50"]["high"] == 26150.0
print("NSE daily candles + index quote: OK")


# 4. HTTP client: warms cookies on the home page, warms again after a refusal, falls back
#    to the next endpoint, remembers the one that worked
class Resp:
    def __init__(s, code, body): s.status_code, s.body = code, body
    def json(s):
        if isinstance(s.body, str): raise ValueError("html")
        return s.body
class FakeSession:
    log = []
    routes = {}
    def get(s, url, params=None, headers=None, timeout=None):
        path = url.replace(N.BASE, "")
        FakeSession.log.append((path, dict(params or {})))
        r = FakeSession.routes.get(path)
        if callable(r): r = r()
        return r or Resp(200, "<html>home</html>")
    def close(s): pass

refused = {"n": 0}
def v3_first_refused():
    refused["n"] += 1
    return Resp(403, "denied") if refused["n"] == 1 else Resp(200, V3)
FakeSession.routes = {"/api/option-chain-v3": v3_first_refused,
                      "/api/option-chain-contract-info": Resp(200, {"expiryDates": ["15-Dec-2026", "08-Dec-2026"]})}
c = N.NSEClient(session_factory=FakeSession)
ch = c.option_chain("NIFTY", "08DEC2026")
paths = [p for p, _ in FakeSession.log]
assert paths[:2] == ["/", "/option-chain"] and paths.count("/") == 2, paths   # warmed again after the 403
v3_call = [q for p, q in FakeSession.log if p == "/api/option-chain-v3"][-1]
assert v3_call == {"type": "Indices", "symbol": "NIFTY", "expiry": "08-Dec-2026"}, v3_call
assert ch["mode"] == "v3" and ("CE", 26000, EXP) in ch["legs"]
assert c.expiries("NIFTY") == [EXP, date(2026, 12, 15)]

FakeSession.log.clear()
FakeSession.routes = {"/api/option-chain-v3": Resp(404, "gone"),
                      "/api/NextApi/apiClient/GetQuoteApi": Resp(200, QUOTE)}
c = N.NSEClient(session_factory=FakeSession)
ch = c.option_chain("NIFTY", EXP)
assert ch["mode"] == "quote" and c.chain_mode == "quote"
assert set(k[2] for k in ch["legs"]) == {EXP}           # other expiries dropped
FakeSession.log.clear()
c.option_chain("NIFTY", EXP)
assert [p for p, _ in FakeSession.log if p.startswith("/api")] == ["/api/NextApi/apiClient/GetQuoteApi"]
FakeSession.routes = {}
try:
    c.option_chain("NIFTY", EXP); raise AssertionError("no error")
except N.NSEError as e:
    assert "v3" in str(e) and "legacy" in str(e)
print("NSE client (cookie warm-up, refusal retry, endpoint fallback): OK")

# 5. The app: NSE prices reach live_data exactly like WebSocket ticks
_src = os.path.join(ROOT, "Options-angel_live-ok.py")
_spec = importlib.util.spec_from_file_location("app", _src); app = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(app)
_T = tempfile.mkdtemp()
app._DATA_SETTINGS_FILE = os.path.join(_T, "data_settings.json")
app.trigger_immediate_alert = lambda *a, **k: None
app.subprocess.run = lambda *a, **k: None
os.environ.pop("LIVE_SOURCE", None)
assert app.get_live_source() == "NSE"                     # NSE is the default
app.set_live_source("ANGEL"); assert app.get_live_source() == "ANGEL"
app.set_live_source("NSE")

class FakeClient:
    fail = False
    def option_chain(s, sym, exp):
        if FakeClient.fail: raise N.NSEError("HTTP 403")
        ch = N.parse_chain(V3, N.parse_expiry(exp)); ch["mode"] = "v3"; return ch
    def indices(s):
        if FakeClient.fail: raise N.NSEError("HTTP 403")
        return N.parse_all_indices(ALL_IDX)
N._CLIENT = FakeClient()

f = app.FeedEngine()
f.forward_tracker.filepath = os.path.join(_T, "ft.csv"); f.forward_tracker.state_file = os.path.join(_T, "ft_open.json")
f.exchange = "NFO"
f.token_to_meta = {"45001": {"symbol": "NIFTY", "strike": 26000, "opt_type": "CE", "expiry": "08DEC2026", "token": "45001"},
                   "45002": {"symbol": "NIFTY", "strike": 26000, "opt_type": "PE", "expiry": "08DEC2026", "token": "45002"},
                   "45009": {"symbol": "NIFTY", "strike": 27000, "opt_type": "CE", "expiry": "08DEC2026", "token": "45009"}}
f.spot_token = {"NIFTY": "99926000"}
n = f._nse_poll_once()
assert n == 3 and f.nse_missing == 1, (n, f.nse_missing)  # 2 options + the index; 27000 not in the chain
ld = f.live_data["45001"]
assert ld["ltp"] == 98.45 and ld["bid"] == 98.4 and ld["ask"] == 98.5 and ld["close"] == 110.75 and ld["oi"] == 152340
assert f.live_data["45002"]["ltp"] == 81.1
assert f.spot_price["NIFTY"] == 26012.35 and f.spot_ohlc["NIFTY"]["high"] == 26150.0
assert f.get_strike_ltp("CE", 26000, "08DEC2026") == 98.45
# day open/high/low per strike come from NSE's contract quotes (the v3 chain has none)
FakeClient.day_ohlc = lambda s, sym: {k: {"open": v["open"], "high": v["high"], "low": v["low"], "prev_close": v["prev_close"]}
                                      for k, v in N.parse_chain(QUOTE)["legs"].items() if v["high"] > 0}
f.live_data.clear(); f._nse_poll_once()
ld = f.live_data["45001"]
assert (ld["high"], ld["low"], ld["open"], ld["ltp"]) == (131.5, 85.2, 120.0, 98.45), ld
assert f.live_data["45002"]["high"] == 81.1           # no quote for this one: LTP as before
FakeSession.log.clear(); FakeSession.routes = {"/api/NextApi/apiClient/GetQuoteApi": Resp(200, QUOTE)}
cq = N.NSEClient(session_factory=FakeSession)
assert cq.day_ohlc("NIFTY")[("CE", 26000, EXP)]["high"] == 131.5
cq.day_ohlc("NIFTY")
assert sum(p == "/api/NextApi/apiClient/GetQuoteApi" for p, _ in FakeSession.log) == 1   # cached 30s
FakeSession.routes = {}
assert N.NSEClient(session_factory=FakeSession).day_ohlc("NIFTY") == {}               # missing: no crash
print("NSE prices -> app live data (options + index spot): OK")

# 6. NSE fails in market hours -> Angel WebSocket takes over; NSE answers again -> back to NSE
os.environ["FORCE_MARKET_OPEN"] = "1"
app.NSE_POLL_SECS = 0.05
app.NSE_FAILOVER_FAILS = 2
started, closed = [], []
f._start_angel_ws = lambda: started.append(time.time())
f._close_angel_ws = lambda: closed.append(time.time())
msgs = []
f.status_cb = lambda m, c=None: msgs.append(m)
f.running = True
FakeClient.fail = True
f.start_ws()
assert f.data_source == "NSE"
deadline = time.time() + 30
while not f.nse_backup_on and time.time() < deadline: time.sleep(0.05)
assert f.nse_backup_on and len(started) == 1 and "403" in f.nse_error, (f.nse_backup_on, started, f.nse_error)
assert any("Angel WebSocket backup" in m for m in msgs), msgs
FakeClient.fail = False
deadline = time.time() + 60
while f.nse_backup_on and time.time() < deadline: time.sleep(0.05)
assert not f.nse_backup_on and closed, "Angel backup not closed after NSE came back"
assert any("LIVE (NSE option chain)" in m for m in msgs)
f.stop_ws()
gen = f._nse_gen
time.sleep(0.3)
assert f._nse_gen == gen
print("NSE down -> Angel WebSocket backup -> NSE back: OK")

# 7. Angel selected, or a non-NSE exchange -> the Angel WebSocket, no NSE thread
started.clear()
f.running = True
app.set_live_source("ANGEL"); f.start_ws()
assert f.data_source == "ANGEL" and len(started) == 1
app.set_live_source("NSE"); f.exchange = "MCX"; f.start_ws()
assert f.data_source == "ANGEL" and len(started) == 2
f.stop_ws(); f.exchange = "NFO"
print("Angel selected / MCX -> Angel WebSocket: OK")

# 8. Strike levels: NSE daily candles as the backup when Dhan and Angel both fail, or first when chosen
calls = []
app.dhan_daily_candles = lambda *a, **k: (calls.append("Dhan"), (_ for _ in ()).throw(RuntimeError("DH-905 error")))[1]
app.angel_daily_candles = lambda *a, **k: (calls.append("Angel"), (_ for _ in ()).throw(RuntimeError("AB1004 something")))[1]
app.nse_daily_candles = lambda *a, **k: (calls.append("NSE"), N.parse_fo_history(HIST))[1]
for k in app._SRC_DOWN: app._SRC_DOWN[k] = 0.0
rows, src = app.strike_daily_candles("NFO", "45001")
assert src == "NSE" and calls == ["Dhan", "Angel", "NSE"] and rows[-1][4] == 98.45, (src, calls)
calls.clear(); app.set_level_source("NSE")
rows, src = app.strike_daily_candles("NFO", "45001")
assert src == "NSE" and calls == ["NSE"]
app.set_level_source("DHAN")
print("Levels: NSE daily candles as source / backup: OK")

# 9. nse_daily_candles finds the contract in the instrument list and asks NSE for it
import pandas as pd
_spec2 = importlib.util.spec_from_file_location("app2", _src); app2 = importlib.util.module_from_spec(_spec2); _spec2.loader.exec_module(app2)
app2.Session.scrip_df = pd.DataFrame([{"token": "45001", "name": "NIFTY", "symbol": "NIFTY08DEC2626000CE",
                                       "expiry": "08DEC2026", "strike": "2600000.000000", "optiontype": "", "exch_seg": "NFO"}])
asked = {}
class HistClient:
    def daily_candles(s, sym, exp, strike, ot, now=None):
        asked.update(sym=sym, exp=exp, strike=strike, ot=ot); return N.parse_fo_history(HIST)
N._CLIENT = HistClient()
rows = app2.nse_daily_candles("NFO", "45001")
assert asked == {"sym": "NIFTY", "exp": "08DEC2026", "strike": 26000.0, "ot": "CE"} and len(rows) == 2, asked
FakeSession.log.clear(); FakeSession.routes = {"/api/historicalOR/fo/derivatives": Resp(200, HIST)}
r = N.NSEClient(session_factory=FakeSession).daily_candles("NIFTY", "08DEC2026", 26000, "CE", now=datetime(2026, 12, 5))
q = [q for p, q in FakeSession.log if p == "/api/historicalOR/fo/derivatives"][0]
assert q == {"from": "15-11-2026", "to": "05-12-2026", "optionType": "CE", "strikePrice": "26000.00",
             "expiryDate": "08-Dec-2026", "instrumentType": "OPTIDX", "symbol": "NIFTY"}, q
try:
    app2.nse_daily_candles("MCX", "1"); raise AssertionError("MCX accepted")
except RuntimeError:
    pass
print("NSE daily candles for a strike token: OK")

print("\nNSE FEED TESTS PASSED")
