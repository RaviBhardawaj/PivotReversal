"""Dhan + Angel only data: Dhan feed packets, index token mapping, Dhan-first / Angel-backup
index pivots, live feed failover, and the 4 BUY strikes (2 CE + 2 PE) per timeframe.
Run: python3 tests/test_dhan_data.py"""
import os, sys, struct, types, tempfile, importlib.util
from datetime import datetime, timedelta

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

import dhan_data as D

# 1. full packet (option): prices to paise, OI, depth, previous close from packet 6
st = {}
hdr = lambda code, seg, sid, ln: struct.pack("<BHBI", code, ln, seg, sid)
assert D.parse_packet(hdr(6, 2, 58664, 16) + struct.pack("<fi", 120.5, 1000), st) is None
body = struct.pack("<fhifiiiiiiffff", 101.25, 75, 1766050000, 100.0, 5000, 300, 400, 123456, 0, 0, 99.0, 0.0, 110.0, 95.5)
depth = b"".join(struct.pack("<iihhff", 10 + k, 20 + k, 1, 2, 101.0 - k, 101.5 + k) for k in range(5))
t = D.parse_packet(hdr(8, 2, 58664, 162) + body + depth, st)
assert t["token"] == "58664" and abs(t["last_traded_price"] - 10125) < 1e-6
assert t["open_interest"] == 123456 and t["volume_trade_for_the_day"] == 5000
assert abs(t["open_price_of_the_day"] - 9900) < 1e-3 and abs(t["high_price_of_the_day"] - 11000) < 1e-3
assert abs(t["low_price_of_the_day"] - 9550) < 1e-3 and abs(t["closed_price"] - 12050) < 1e-3
assert abs(t["best_5_buy_data"][0]["price"] - 10100) < 1e-3 and abs(t["best_5_sell_data"][0]["price"] - 10150) < 1e-3
# IST-shifted trade time becomes a real epoch; a real epoch stays
now = int(datetime.now().timestamp())
assert D._epoch(now + 19800) == now and D._epoch(now) == now
print("1 full packet -> app tick (paise, OI, depth, prev close): OK")

# 2. quote packet of an index comes back under the app's spot token
feed = D.DhanFeed("1100", "tok")
inst = feed.instruments([{"exchangeType": 2, "tokens": ["58664"]}, {"exchangeType": 1, "tokens": ["99926000"]}])
assert inst == [(21, {"ExchangeSegment": "NSE_FNO", "SecurityId": "58664"}),
                (17, {"ExchangeSegment": "IDX_I", "SecurityId": "13"})], inst
got = []; feed.on_data = lambda ws, tick: got.append(tick)
q = hdr(4, 0, 13, 50) + struct.pack("<fhifiiiffff", 25750.5, 0, now, 0.0, 0, 0, 0, 25700.0, 25600.0, 25800.0, 25650.0)
feed._msg(None, q + hdr(2, 2, 58664, 16) + struct.pack("<fi", 101.0, now))      # two packets in one frame
assert [x["token"] for x in got] == ["99926000", "58664"], got
assert abs(got[0]["last_traded_price"] - 2575050) < 1 and abs(got[0]["high_price_of_the_day"] - 2580000) < 1
errs = []; feed.on_error = lambda ws, e: errs.append(e)
feed._msg(None, hdr(50, 0, 0, 10) + struct.pack("<h", 806))
assert feed.disconnect_code == 806 and "806" in errs[0] and D.is_plan_error(errs[0])
print("2 index ticks mapped to the app's spot token, frames split, disconnect code read: OK")

# ── the app ──
os.environ["ANGEL_BACKUP"] = "1"     # these cases cover the Angel backup (off by default since 29 Dec)
_spec = importlib.util.spec_from_file_location("app", os.path.join(ROOT, "Options-angel_live-ok.py"))
app = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(app)
W = tempfile.mkdtemp(); app.BASE_DIR = W; app.DATA_DIR = W; app._DATA_SETTINGS_FILE = os.path.join(W, "data_settings.json")
app.time.sleep = lambda s: None

# 3. strike zones: default 15M CALL@S2 / PUT@R2, 1H CALL@S1 / PUT@R1; any zones can be ticked
app.STRIKE_ZONES_FILE = os.path.join(W, "strike_zones.json"); app._strike_zones = None
piv15 = {"P": 25700, "R1": 25780, "R2": 25830, "R3": 25910, "S1": 25620, "S2": 25570, "S3": 25490}
piv1h = {"P": 25500, "R1": 25700, "R2": 25900, "R3": 26100, "S1": 25300, "S2": 25100, "S3": 24900}
f = app.select_focus_strikes_from_pivots(piv15, 50, "15-Min")
assert f["buy_pairs"] == [("CE", 25550), ("PE", 25850)] and f["all_4"] == [25550, 25850], f["buy_pairs"]
assert f["zone_strikes"] == {"S3": 25500, "S2": 25550, "S1": 25600, "P": 25700, "R1": 25800, "R2": 25850, "R3": 25900}
assert app.strike_levels(25550, f) == {"S2"} and app.strike_levels(25850, f) == {"R2"} and app.strike_levels(25700, f) == set()
f1 = app.select_focus_strikes_from_pivots(piv1h, 50, "1-Hour")
assert f1["buy_pairs"] == [("CE", 25300), ("PE", 25700)], f1["buy_pairs"]
fo = app.select_daily_4_focus_strikes({"15-Min": piv15, "1-Hour": piv1h}, 50)
assert fo["focus_pairs"] == [("CE", 25300), ("CE", 25550), ("PE", 25700), ("PE", 25850)], fo["focus_pairs"]
sig0 = app.strike_zones_sig()
# tick more zones on 15M, none on 1H PUT; saved, read back, signature changes
app.set_strike_zones({"15M": {"CE": ["S1", "S2", "X9"], "PE": ["R1", "R2"]}, "1H": {"PE": []}})
app._strike_zones = None
z = app.get_strike_zones()
assert z == {"15M": {"CE": ["S2", "S1"], "PE": ["R1", "R2"]}, "1H": {"CE": ["S1"], "PE": []}}, z
assert app.strike_zones_sig() != sig0
fo = app.select_daily_4_focus_strikes({"15-Min": piv15, "1-Hour": piv1h}, 50)
assert fo["focus_pairs"] == [("CE", 25300), ("CE", 25550), ("CE", 25600), ("PE", 25800), ("PE", 25850)], fo["focus_pairs"]
assert app.strike_levels(25600, fo["15M"]) == {"S1"}
app.set_strike_zones(app.STRIKE_ZONES_DEFAULT)
print("3 strike zones: default 4 strikes, ticked zones add / remove strikes: OK")

# 4. sources: Dhan and Angel only, Dhan first
assert set(app.LEVEL_SOURCES) == {"DHAN", "ANGEL"} and set(app.LIVE_SOURCES) == {"DHAN", "ANGEL"}
assert app.get_live_source() == "DHAN" and app.get_level_source() == "DHAN"
app.write_json_file(app._DATA_SETTINGS_FILE, {"live_source": "ANGEL"})       # saved before Dhan + Angel only
assert app.get_live_source() == "DHAN"
app.set_live_source("ANGEL"); assert app.get_live_source() == "ANGEL"
app.set_live_source("DHAN")
assert not os.path.exists(os.path.join(ROOT, "nse_feed.py"))
src = open(os.path.join(ROOT, "Options-angel_live-ok.py")).read()
assert "yahoo" not in src.lower() and "nse_feed" not in src
print("4 Dhan + Angel only (NSE and Yahoo removed): OK")

# 5. index pivots: Dhan candles first; with no Dhan plan, Angel's candles
app.get_symbol_exchange = lambda s: "NFO"
day = datetime(2026, 12, 18)
bars15 = [(day.replace(hour=9, minute=15) + timedelta(minutes=15 * i), 0, 25700 + i, 25600 - i, 25650 + i) for i in range(25)]
class FakeDhan:
    calls = []
    def daily_candles(s, sid, seg, inst, days=20, now=None):
        s.calls.append(("D", sid, seg, inst)); return [("2026-12-18", 1, 25800, 25500, 25700)]
fd = FakeDhan(); app._DHAN_DATA["ad"] = fd
app.dhan_intraday_candles = lambda ad, sid, seg, inst, iv, a, b: (fd.calls.append((iv, sid, seg, inst)), bars15)[1]
bars, used = app.underlying_bars("NIFTY", "15", now=datetime(2026, 12, 20, 10, 0))
assert used == "Dhan" and fd.calls[-1] == ("15", "13", "IDX_I", "INDEX") and len(bars) == 25
def no_plan(*a, **k): raise RuntimeError("Dhan intraday HTTP 401: DH-902 This API requires a Data APIs Plan")
app.dhan_intraday_candles = no_plan
angel = []
app._angel_candle_rows = lambda p: (angel.append(p), [("2026-12-18T09:15:00+05:30", 1.0, 25790.0, 25510.0, 25700.0)])[1]
bars, used = app.underlying_bars("NIFTY", "60", now=datetime(2026, 12, 20, 10, 0))
assert used == "Angel" and angel[-1]["symboltoken"] == "99926000" and angel[-1]["interval"] == "ONE_HOUR"
assert app._SRC_WHY["Dhan"] == "no data plan"
app._SRC_DOWN.update(Dhan=0.0, Angel=0.0)
print("5 index candles: Dhan first, Angel when Dhan has no data plan: OK")

# 6. live feed: Dhan WebSocket first; Angel takes over when Dhan cannot be used
fe = app.FeedEngine(); fe.running = True
made = []
import threading
class Sock:
    def __init__(s, src): s.src = src; s.on_open = s.on_data = s.on_error = s.on_close = None; s.ev = threading.Event()
    def connect(s): s.ev.wait(5)          # a socket runs until it is closed
    def close_connection(s): s.ev.set()
fe._make_socket = lambda src: (made.append(src), Sock(src))[1] if src == "ANGEL" or fe._dhan_ok else (_ for _ in ()).throw(RuntimeError("DH-902 no data plan"))
fe._dhan_ok = True; fe.start_ws()
assert fe.data_source == "DHAN" and made == ["DHAN"]
fe._dhan_ok = False; made.clear(); fe.start_ws()
assert fe.data_source == "ANGEL" and fe.dhan_backup_on and made == ["ANGEL"] and "DH-902" in fe.dhan_error
fe._dhan_ok = True; made.clear(); fe.start_ws(); fe._ws_fail_count = 0
fe._reconnect_ws("error: Dhan feed disconnected (code 806)")      # plan error: straight to Angel
assert fe.data_source == "ANGEL" and made[-1] == "ANGEL"
# Dhan accepts the socket and drops it (no Data APIs plan): Angel after 3 drops with no price,
# even though every connect resets the reconnect counter
fe._dhan_ok = True; made.clear(); fe.start_ws()
for i in range(3):
    if fe.data_source != "DHAN": break
    fe._ws_fail_count = 0                                          # each connect succeeded
    fe._reconnect_ws("error: Connection to remote host was lost.")
assert fe.data_source == "ANGEL" and made[-1] == "ANGEL", (fe.data_source, made)
# a Dhan price resets the drop count
fe._dhan_ok = True; made.clear(); fe.start_ws(); fe._dhan_drops = 2
fe._on_data_impl(None, {"token": "", "source": "DHAN"})
assert fe._dhan_drops == 0 and fe._dhan_got_tick
# REST pre-check: a plan error sends the feed to Angel before any socket opens
class PlanR: status_code = 401; text = '{"data": {"806": "Data APIs not Subscribed"}, "status": "failed"}'
class PlanAd:
    class _http:
        @staticmethod
        def post(*a, **k): return PlanR()
    def _headers(s): return {}
app._DHAN_DATA["ad"] = PlanAd(); made.clear(); fe.start_ws()
assert fe.data_source == "ANGEL" and made == ["ANGEL"], made
fe.running = False; fe._close_ws()
print("6 live feed: Dhan first, Angel takes over when Dhan fails: OK")

# 7. index pivots as TradingView "Pivots Auto": 15M = previous session (daily), 1H = previous
#    completed calendar week (weekly) — not a rolling 5 days
import json as _json
days = [datetime(2026, 12, d) for d in (14, 15, 16, 17, 18, 21, 22, 23)]
HLC = {14: (100, 90, 95), 15: (110, 92, 105), 16: (108, 96, 100), 17: (104, 85, 90), 18: (99, 88, 97),
       21: (120, 98, 118), 22: (125, 115, 121), 23: (130, 119, 128)}
app.underlying_bars = lambda sym, iv, days=10, now=None: ([(d, 0, *HLC[d.day]) for d in days_list], "Dhan") if iv == "D" else ([], "Dhan")
days_list = days
app.BASE_DIR = W; app.DATA_DIR = W
for fdt in (datetime(2026, 12, 23, 10, 0),):
    FakeDT2 = type("FakeDT2", (datetime,), {"now": classmethod(lambda cls, tz=None: fdt)})
    app.datetime = FakeDT2
    r = app.get_tv_multi_timeframe_pivots("NIFTY", force_refresh=True)
    app.datetime = datetime
exp15 = app.calc_fib_pivots(125, 115, 121)              # Tue 22 Dec (today 23 Dec is excluded in session)
exp1h = app.calc_fib_pivots(110, 85, 97)                 # week 14-18 Dec: H 110, L 85, C (Fri) 97
for k in ("P", "R1", "R2", "S1", "S2"):
    assert abs(r["15-Min"][k] - exp15[k]) < 0.011, (k, r["15-Min"], exp15)
    assert abs(r["1-Hour"][k] - exp1h[k]) < 0.011, (k, r["1-Hour"], exp1h)
print("7 index pivots: 15M = previous session, 1H = previous calendar week (TradingView Auto): OK")
print("DHAN DATA TESTS PASSED")
