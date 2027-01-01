"""Every open trade's contract gets live prices (AJ, 30 Dec: BANKNIFTY 25JAN2027 61600 PE stayed open
with a frozen price: its strike was not among the scanner's subscribed focus strikes).
Run: python3 tests/test_open_trade_subscribe.py"""
import os, sys, types, importlib.util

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

fails = []
def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok:
        fails.append(msg)

fe = app.FeedEngine()
fe._prep_args = ("NFO", "BANKNIFTY", ["25JAN2027"], 5)
fe.exchange = "NFO"
fe.token_to_meta = {"50001": {"symbol": "BANKNIFTY", "strike": 62000, "opt_type": "PE", "expiry": "25JAN2027", "token": "50001"}}
fe.token_list = [{"exchangeType": 2, "tokens": ["50001"]}, {"exchangeType": 1, "tokens": ["99926009"]}]
open_t = {"Token": "61600", "Symbol": "BANKNIFTY", "Exchange": "NFO", "Strike": 61600, "Type": "PE",
          "Expiry": "25JAN2027", "Action": "BUY"}
other = {"Token": "7450", "Symbol": "CRUDEOIL", "Exchange": "MCX", "Strike": 7450, "Type": "PE", "Expiry": "15JAN2027"}
fe.forward_tracker.get_active_trades = lambda: [open_t, other]
app.live_order_manager.engine.positions = {
    "m1": {"state": "OPEN", "inst": {"token": "61700", "symbol": "BANKNIFTY", "exchange": "NFO", "strike": 61700,
                                     "opt_type": "CE", "expiry": "25JAN2027"}},
    "m2": {"state": "CLOSED", "inst": {"token": "61800", "symbol": "BANKNIFTY", "exchange": "NFO", "strike": 61800,
                                       "opt_type": "CE", "expiry": "25JAN2027"}}}
c = fe.open_trade_contracts()
check(set(c) == {"61600", "61700"}, f"this symbol's open trade and open broker position, not Crude's or a closed one: {sorted(c)}")
check(c["61600"]["strike"] == 61600 and c["61600"]["opt_type"] == "PE" and c["61600"]["expiry"] == "25JAN2027", "meta from the trade")

subs = []
class Sock:
    def subscribe(s, cid, mode, lst): subs.append((mode, lst))
fe.sws, fe._is_connected, fe.data_source = Sock(), True, "DHAN"
added = fe._ensure_open_trades_subscribed()
check(sorted(added) == ["61600", "61700"], f"the unsubscribed contracts are added: {added}")
check(subs == [(3, [{"exchangeType": 2, "tokens": added}])], f"and subscribed on the running socket: {subs}")
check(set(fe.token_list[0]["tokens"]) == {"50001", "61600", "61700"}, "kept in the token list for every reconnect")
check("61600" in fe.token_to_meta, "and in the strike loop (its SL / targets run on its ticks)")
check(fe._ensure_open_trades_subscribed() == [] and len(subs) == 1, "nothing twice")

# Angel socket: translated codes
fe2 = app.FeedEngine()
fe2._prep_args = ("BFO", "SENSEX", ["31DEC2026"], 5); fe2.exchange = "BFO"
fe2.token_to_meta = {}; fe2.token_list = [{"exchangeType": 3, "tokens": ["1"]}]
fe2.forward_tracker.get_active_trades = lambda: [{"Token": "1132093", "Symbol": "SENSEX", "Exchange": "BFO",
                                                 "Strike": 82100, "Type": "PE", "Expiry": "31DEC2026"}]
app.live_order_manager.engine.positions = {}
subs2 = []
class Sock2:
    def subscribe(s, cid, mode, lst): subs2.append(lst)
fe2.sws, fe2._is_connected, fe2.data_source = Sock2(), True, "ANGEL"
fe2._ensure_open_trades_subscribed()
check(subs2 == [[{"exchangeType": 4, "tokens": ["1132093"]}]] and fe2.token_list[0]["exchangeType"] == 7,
      f"on Angel the SENSEX contract goes out as bse_fo; the app keeps 7 ({subs2})")

src = open(os.path.join(ROOT, "Options-angel_live-ok.py"), encoding="utf-8").read()
check("for tok, meta in self.open_trade_contracts(symbol, exchange).items():" in src
      and "closed_np = self.forward_tracker.update_tick(" in src,
      "prepare() subscribes open trades; an open trade without levels still exits at SL / targets")

print("\n" + ("PASS" if not fails else f"FAIL: {len(fails)}"))
sys.exit(1 if fails else 0)
