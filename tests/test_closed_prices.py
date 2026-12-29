"""Market closed: the last prices come from one Dhan quote request and fill the watchlist,
without counting as today's trading. Run: python3 tests/test_closed_prices.py"""
import sys, os, types, importlib.util
from datetime import datetime, timedelta
tk=types.ModuleType("tkinter")
class _W:
    def __init__(s,*a,**k): pass
    def __getattr__(s,n): return lambda *a,**k: None
for n in ["Tk","Label","Frame","Button","StringVar","BooleanVar","IntVar","Radiobutton","Checkbutton","Toplevel","Entry","Canvas","Scrollbar","Text","Menu","OptionMenu","Spinbox","PhotoImage","Listbox"]:
    setattr(tk,n,_W)
ttk=types.ModuleType("tkinter.ttk"); ttk.Combobox=_W; ttk.Treeview=_W; ttk.Style=_W; ttk.Scrollbar=_W; ttk.Notebook=_W; ttk.Progressbar=_W
mb=types.ModuleType("tkinter.messagebox"); tk.ttk=ttk; tk.messagebox=mb
sys.modules.update({"tkinter":tk,"tkinter.ttk":ttk,"tkinter.messagebox":mb})
_src=os.path.join(os.path.dirname(os.path.abspath(__file__)),"..","Options-angel_live-ok.py")
_spec=importlib.util.spec_from_file_location("app",_src); app=importlib.util.module_from_spec(_spec); _spec.loader.exec_module(app)

class R:
    def __init__(s, d): s.d = d
    def json(s): return s.d
class HTTP:
    def __init__(s): s.calls = []
    def post(s, url, json=None, headers=None, timeout=None):
        s.calls.append((url, json))
        seg = list(json)[0]
        data = {seg: {str(i): {"last_price": 100.5 + k, "ohlc": {"open": 90, "close": 95, "high": 110, "low": 80}, "oi": 1000, "volume": 5}
                      for k, i in enumerate(json[seg])}}
        return R({"status": "success", "data": data})
class AD:
    _http = HTTP()
    def _headers(s): return {}
app._dhan_data_login = lambda: AD()
app.time.sleep = lambda s: None
app.is_live_market_open = lambda *a, **k: False
got = []
fake = types.SimpleNamespace(token_list=[{"exchangeType": 2, "tokens": ["49081", "49082"]}, {"exchangeType": 1, "tokens": ["99926000"]}],
                             _on_data_impl=lambda ws, t: got.append(t), status_cb=None)
app.FeedEngine.seed_closed_prices(fake)
assert len(got) == 3, got
assert {t["token"] for t in got} == {"49081", "49082", "99926000"}, got
assert AD._http.calls[0][0].endswith("/marketfeed/quote") and AD._http.calls[1][1] == {"IDX_I": [13]}, AD._http.calls
t = got[0]
assert t["last_traded_price"] == 10050 and t["closed_price"] == 9500 and t["last_traded_timestamp"] == 0
assert app.traded_today_tick(t, 100.5) is False        # never counts as today's trading
print("PASS closed-market prices")

# quote service down (HTTP 502 on weekends): the last daily candles are used
class R502:
    status_code, text = 502, "<html>502 Bad Gateway</html>"
    def json(s): raise ValueError("not json")
class HTTP502:
    def post(s, *a, **k): return R502()
class AD2:
    _http = HTTP502()
    def _headers(s): return {}
    def daily_candles(s, sid, segment, instrument, days):
        return [("2026-12-23", 90, 110, 80, 95.0), ("2026-12-24", 96, 120, 94, 118.5)]
app._dhan_data_login = lambda: AD2()
got.clear()
app.FeedEngine.seed_closed_prices(types.SimpleNamespace(token_list=fake.token_list, status_cb=None,
    _on_data_impl=lambda ws, t: got.append(t), _closed_from_candles=lambda ad, seg, ids: app.FeedEngine._closed_from_candles(None, ad, seg, ids)))
assert len(got) == 3 and got[0]["last_traded_price"] == 11850 and got[0]["closed_price"] == 9500, got
print("PASS closed-market prices from daily candles")

# Crude's MCX future has no OPTFUT candles: the FUTCOM ones are used
class AD3:
    seen = []
    def daily_candles(s, sid, segment, instrument, days):
        AD3.seen.append(instrument)
        return [("2026-12-24", 1, 2, 1, 6000.0)] if instrument == "FUTCOM" else []
out = app.FeedEngine._closed_from_candles(None, AD3(), "MCX_COMM", [472789])
assert out["472789"]["last_price"] == 6000.0 and AD3.seen == ["OPTFUT", "FUTCOM"], (out, AD3.seen)
print("PASS Crude future price from FUTCOM candles")

# Dhan keeps failing on the cloud server (no route to Angel One): stay on Dhan and retry
os.environ["PIVOT_SERVER"] = "1"; os.environ.pop("ANGEL_BACKUP", None)
assert app.angel_backup_allowed() is False
f2 = types.SimpleNamespace(data_source="DHAN", status_cb=None, _ws_fail_count=5, _dhan_drops=4)
app.FeedEngine._dhan_failed(f2, "connect refused")
assert f2.data_source == "DHAN" and f2._ws_fail_count == 0 and f2._dhan_drops == 0, vars(f2)
os.environ["PIVOT_SERVER"] = "0"
assert app.angel_backup_allowed() is False      # since 29 Dec: Dhan only on the Mac too (AJ)
os.environ["ANGEL_BACKUP"] = "1"                # the Angel backup only when asked for
assert app.angel_backup_allowed() is True
f3 = types.SimpleNamespace(data_source="DHAN", status_cb=None, _ws_fail_count=5)
app.FeedEngine._dhan_failed(f3, "connect refused")
assert f3.data_source == "ANGEL" and f3.dhan_backup_on, vars(f3)

# web wake on a feed that was already running with the index price at 0: load the last prices
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import glass_server
calls = []
feed = types.SimpleNamespace(token_list=[1], closed_note="", spot_price={"NIFTY": 0.0}, seed_closed_prices=lambda: calls.append(1))
dash = types.SimpleNamespace(m=types.SimpleNamespace(feed=feed, is_live_market_open=lambda: False))
glass_server.seed_closed_once(dash, "NIFTY", wait=0); assert calls == [1]
feed.closed_note, feed.spot_price = "last prices loaded for 5 of 5 contracts", {"NIFTY": 25280.4}
glass_server.seed_closed_once(dash, "NIFTY", wait=0); assert calls == [1]
feed.spot_price = {"NIFTY": 0.0}
glass_server.seed_closed_once(dash, "NIFTY", wait=0); assert calls == [1, 1]
dash.m.is_live_market_open = lambda: True
glass_server.seed_closed_once(dash, "NIFTY", wait=0); assert calls == [1, 1]
print("server feed rules OK")
