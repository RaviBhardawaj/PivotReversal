"""Top boxes (Today's P&L, Trades today, Open orders): TEST mode with no simulated order shows today's
forward-test trades; TEST orders or LIVE mode keep the order engine's own figures."""
import csv
import os
import shutil
import sys
import tempfile
import threading
import types
import unittest
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import deleted_strikes  # noqa: E402
import glass_dashboard as gd  # noqa: E402
from test_glass_current_expiry import make_app  # noqa: E402

TODAY = datetime.now().strftime("%Y-%m-%d")
FIELDS = ["Trade_ID", "Date", "Entry_Time", "Timeframe", "Symbol", "Type", "Strike", "Action", "Entry_Price", "SL",
          "Exit_Price", "Exit_Time", "Exit_Reason", "PnL_Pts", "Status", "Order_ID"]


def write_trades(folder, rows):
    with open(os.path.join(folder, "forward_test_trades.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in FIELDS})


def make_module(folder, summary, active=()):
    feed = types.SimpleNamespace(lock=threading.Lock(), spot_price={}, spot_zone={}, mtf_pivots={}, market_direction={},
                                 h1_bias={}, focus_15m={}, focus_1h={}, daily_focus={}, running=True,
                                 forward_tracker=types.SimpleNamespace(get_active_trades=lambda: list(active)))
    eng = types.SimpleNamespace(summary=lambda: dict(summary), settings={"max_trades": 6, "lots": 2},
                                positions_view=lambda: [], _lots_for=lambda tf: 2)
    return types.SimpleNamespace(feed=feed, live_order_manager=types.SimpleNamespace(engine=eng),
                                 is_live_market_open=lambda: True, SPREADSHEET_ID="x", LEVEL_SOURCES={},
                                 DASH_FILTER_GROUPS=[], EXCHANGE_CONFIG={}, DATA_DIR=folder,
                                 get_symbol_lot_size=lambda s, e="NFO": 65)


class TopBoxes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._file = deleted_strikes.DELETED_FILE
        deleted_strikes.DELETED_FILE = os.path.join(self.tmp, "deleted_strikes.json")
        gd.launcher_pids = lambda: []
        write_trades(self.tmp, [
            {"Trade_ID": "A", "Date": TODAY, "Timeframe": "15M", "Symbol": "NIFTY", "Type": "CE", "Strike": "25450",
             "Action": "BUY", "Entry_Price": "40", "Exit_Price": "50", "PnL_Pts": "10", "Status": "CLOSED"},
            {"Trade_ID": "B", "Date": TODAY, "Timeframe": "1H", "Symbol": "NIFTY", "Type": "PE", "Strike": "25250",
             "Action": "BUY", "Entry_Price": "39.4", "Exit_Price": "26.7", "PnL_Pts": "-12.7", "Status": "CLOSED"},
            {"Trade_ID": "OLD", "Date": "2026-01-02", "Timeframe": "15M", "Symbol": "NIFTY", "Type": "CE",
             "Strike": "25000", "Action": "BUY", "Entry_Price": "10", "Exit_Price": "20", "PnL_Pts": "10", "Status": "CLOSED"},
        ])
        self.open_trade = {"Trade_ID": "C", "Date": TODAY, "Timeframe": "15M", "Symbol": "NIFTY", "Type": "CE",
                           "Strike": "25500", "Action": "BUY", "Entry_Price": "20", "Current_Price": "25", "Status": "ACTIVE"}

    def tearDown(self):
        deleted_strikes.DELETED_FILE = self._file
        shutil.rmtree(self.tmp, ignore_errors=True)

    def state(self, summary, active=()):
        dash = gd.GlassDashboard(make_app(), make_module(self.tmp, summary, active))
        dash.snap = dash._take_snapshot()
        return dash.live_state()

    def test_test_mode_without_orders_shows_forward_trades(self):
        o = self.state({"test_mode": True, "auto": False, "trades": 0, "open": 0, "pnl_rs": 0.0},
                       [self.open_trade])["orders"]
        self.assertEqual(o["source"], "TEST_TRADES")
        self.assertEqual(o["trades"], 3)                      # 2 closed today + 1 open; yesterday's not counted
        self.assertEqual(o["open"], 1)
        self.assertEqual(o["lot_size"], 65)
        # (10 - 12.7 + 5) pts x 65 x 2 lots
        self.assertAlmostEqual(o["pnl_rs"], round(2.3 * 65 * 2, 2))

    def test_test_mode_with_simulated_orders_keeps_engine(self):
        o = self.state({"test_mode": True, "auto": True, "trades": 2, "open": 1, "pnl_rs": 1234.0})["orders"]
        self.assertEqual(o["source"], "TEST_ORDERS")
        self.assertEqual((o["trades"], o["open"], o["pnl_rs"]), (2, 1, 1234.0))

    def test_live_mode_keeps_engine_even_with_no_orders(self):
        o = self.state({"test_mode": False, "auto": True, "trades": 0, "open": 0, "pnl_rs": 0.0})["orders"]
        self.assertEqual(o["source"], "LIVE")
        self.assertEqual((o["trades"], o["pnl_rs"]), (0, 0.0))

    def test_no_trades_today_is_zero_not_error(self):
        write_trades(self.tmp, [])
        o = self.state({"test_mode": True, "trades": 0, "open": 0, "pnl_rs": 0.0})["orders"]
        self.assertNotIn("error", o)
        self.assertEqual((o["source"], o["trades"], o["pnl_rs"]), ("TEST_TRADES", 0, 0.0))


class NoAIAnalyst(unittest.TestCase):
    def test_ai_analyst_is_gone(self):
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.assertFalse(os.path.exists(os.path.join(base, "ai_analyst.py")))
        def read(*p):
            with open(os.path.join(base, *p), encoding="utf-8") as f:
                return f.read()
        for f in ("index.html", "glass.js"):
            txt = read("glass_web", f)
            self.assertNotIn("ai-open", txt)
            self.assertNotIn("/api/ai", txt)
        self.assertNotIn("/api/ai", read("glass_dashboard.py"))


if __name__ == "__main__":
    unittest.main()
