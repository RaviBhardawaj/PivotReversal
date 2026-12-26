"""Web dashboard sync (cloud_sync.py): packing, trade rows, change detection and the button rules.
No network: Supabase is a fake session."""
import json
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import cloud_sync  # noqa: E402


class FakeResp:
    def __init__(self, body=None, status=200):
        self.status_code, self._b = status, body
        self.text = "" if body is None else json.dumps(body)

    def json(self):
        return self._b


class FakeHTTP:
    def __init__(self):
        self.headers, self.calls, self.commands = {}, [], []

    def post(self, url, data=None, timeout=None):
        fn = url.rsplit("/", 1)[-1]
        args = json.loads(data)
        self.calls.append((fn, args))
        if fn == "engine_take_commands":
            out, self.commands = self.commands, []
            return FakeResp(out)
        return FakeResp(None if fn == "engine_push" else 1)


class FakeDash:
    def __init__(self):
        self.state = {"ready": True, "now": "10:00:00", "feed_running": True,
                      "orders": {"test_mode": True, "positions": [
                          {"id": "T1", "contract": "NIFTY 26000 CE", "symbol": "NIFTY", "strike": 26000, "type": "CE",
                           "side": "BUY", "qty": 75, "entry": 100, "exit": 0, "pnl": 150, "state": "Filled"}]}}

    def live_state(self):
        return dict(self.state, now=time.strftime("%H:%M:%S"))

    def recent_orders(self):
        return {"ok": True, "orders": []}

    def ai_state(self):
        return {"ok": True}

    def mapped_strikes_get(self):
        return {"ok": True}

    def next_day_plan(self):
        return {"ok": True}


def make():
    http = FakeHTTP()
    return cloud_sync.CloudSync(FakeDash(), 8780, market="NIFTY", url="https://x.supabase.co", key="k",
                                token="tok", session=http), http


class CloudSyncTests(unittest.TestCase):
    def test_pack_round_trip(self):
        obj = {"a": [1, 2, 3], "t": "₹ ok"}
        self.assertEqual(cloud_sync.unpack(cloud_sync.pack(obj)), obj)

    def test_push_only_when_changed(self):
        s, http = make()
        self.assertTrue(s.push("state", {"x": 1, "now": "1"}))
        self.assertFalse(s.push("state", {"x": 1, "now": "2"}))      # only the clock changed
        self.assertTrue(s.push("state", {"x": 2}))
        self.assertTrue(s.push("state", {"x": 2}, force=True))
        pushed = [a for f, a in http.calls if f == "engine_push"]
        self.assertEqual(len(pushed), 3)
        self.assertEqual(pushed[0]["p_token"], "tok")
        self.assertEqual(cloud_sync.unpack(pushed[0]["p_data"])["data"]["x"], 1)

    def test_trade_rows_keep_mode(self):
        rows = cloud_sync.trade_rows("NIFTY", FakeDash().state["orders"], "2026-12-26")
        self.assertEqual(rows[0]["mode"], "TEST")
        self.assertEqual(rows[0]["trade_id"], "T1")
        self.assertEqual(rows[0]["opt_type"], "CE")
        live = cloud_sync.trade_rows("CRUDEOIL", {"test_mode": False, "positions": [{"id": "L1"}]}, "2026-12-26")
        self.assertEqual((live[0]["mode"], live[0]["market"]), ("LIVE", "CRUDEOIL"))

    def test_trades_sent_once_until_they_change(self):
        s, http = make()
        orders = FakeDash().state["orders"]
        self.assertEqual(s.push_trades(orders), 1)
        self.assertEqual(s.push_trades(orders), 0)
        orders["positions"][0]["pnl"] = 300
        self.assertEqual(s.push_trades(orders), 1)

    def test_blocked_and_old_commands_not_run(self):
        s, _ = make()
        now = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
        old = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() - 300))
        self.assertIn("computer", s.run_command({"path": "/api/settings/keys", "created_at": now})["error"])
        self.assertIn("Too old", s.run_command({"path": "/api/start", "created_at": old})["error"])
        r = s.run_command({"path": "/api/orders/mode", "body": {"test": False}, "created_at": now})
        self.assertIn("LIVE", r["error"])

    def test_command_runs_on_local_dashboard(self):
        s, http = make()
        seen = {}

        class R:
            status_code = 200

            def json(self):
                return {"ok": True}
        orig = cloud_sync.requests.post
        cloud_sync.requests.post = lambda url, json=None, timeout=None: seen.update(url=url, body=json) or R()
        try:
            http.commands = [{"id": 5, "path": "/api/start", "body": {},
                              "created_at": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())}]
            s.poll_commands()
        finally:
            cloud_sync.requests.post = orig
        self.assertEqual(seen["url"], "http://127.0.0.1:8780/api/start")
        done = [a for f, a in http.calls if f == "engine_command_done"]
        self.assertEqual(done[0]["p_id"], 5)
        self.assertEqual(done[0]["p_result"], {"ok": True})

    def test_off_without_token(self):
        os.environ.pop("PIVOT_ENGINE_TOKEN", None)
        self.assertIsNone(cloud_sync.start(FakeDash(), 8780))


class ForwardAndAutopilotTests(unittest.TestCase):
    def test_forward_rows_points_to_rupees_one_lot(self):
        rows = cloud_sync.forward_rows("NIFTY", [
            {"Trade_ID": "NIFTY_CE_26000_20261224_093000", "Date": "2026-12-24", "Timeframe": "15M Intraday",
             "Type": "CE", "Strike": "26000", "Action": "BUY", "Entry_Price": "120", "Exit_Price": "140",
             "Exit_Reason": "T1 Hit", "PnL_Pts": "20", "Status": "CLOSED"},
            {"Trade_ID": "x", "Date": "24/12/2026", "Type": "PE", "Strike": "25900.0", "Action": "SELL",
             "Entry_Price": "90", "PnL_Pts": "0", "Status": "ACTIVE"},
            {"Trade_ID": "bad", "Date": "— No closed trades —"},
        ])
        assert len(rows) == 2
        a, b = rows
        assert a["trade_id"] == "FT-NIFTY_CE_26000_20261224_093000" and a["mode"] == "TEST"
        assert a["pnl"] == 1300 and a["qty"] == 65 and a["state"] == "Closed" and a["contract"] == "NIFTY 26000 CE"
        assert b["day"] == "2026-12-24" and b["pnl"] is None and b["state"] == "Open"
        assert cloud_sync.forward_rows("CRUDEOIL", [dict(rows and {"Trade_ID": "c", "Date": "2026-12-24",
                                                     "PnL_Pts": "-5", "Status": "CLOSED"})])[0]["pnl"] == -500


    def test_import_sheet_reads_side_tabs(self):
        import importlib.util, os
        spec = importlib.util.spec_from_file_location(
            "import_sheet", os.path.join(os.path.dirname(__file__), "..", "cloud", "import_sheet.py"))
        mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
        vals = [["🟢 BUY TRADES — ALL DAYS"], mod_hdr := ['Date', 'Entry_Time', 'Timeframe', 'Symbol', 'Type', 'Strike',
                'Entry', 'SL', 'T1', 'Risk (Pts)', 'Best Move For Us (Pts)', 'Exit / 3PM LTP', 'Exit_Time',
                'Exit Reason', 'PnL (Pts)', 'Status'],
                ['2026-12-24', '09:30:00', '15M Intraday', 'NIFTY', 'CE', '26000', '120', '100', '140', '20', '25',
                 '140', '10:05:00', 'T1 Hit', '20', 'CLOSED'],
                ['2026-12-24', '11:00:00', '15M Intraday', 'NIFTY', 'PE', '25900', '80', '60', '100', '20', '5',
                 '85', '', 'OPEN (live)', '5', 'ACTIVE']]
        out = mod.sheet_rows(vals, "BUY")
        assert len(out) == 1 and out[0]["Exit_Price"] == "140" and out[0]["Action"] == "BUY"
        assert mod.trade_key(out[0]) == mod.trade_key({"Date": "2026-12-24", "Entry_Time": "09:30:12", "Type": "CE",
                                                       "Strike": "26000.0", "Action": "BUY"})


    def test_autopilot_off_pauses_new_trades(self):
        import tempfile, importlib
        os.environ["PIVOT_ENGINE_TOKEN"] = "t"
        import auto_runner
        d = tempfile.mkdtemp()
        auto_runner.PAUSE_FILE = os.path.join(d, ".autopilot_off")
        orig = cloud_sync.engine_setting
        try:
            cloud_sync.engine_setting = lambda key, **k: {"on": False}
            auto_runner._autopilot.update(on=True, at=0.0)
            self.assertFalse(auto_runner.autopilot_on())
            self.assertTrue(os.path.exists(auto_runner.PAUSE_FILE))
            cloud_sync.engine_setting = lambda key, **k: (_ for _ in ()).throw(RuntimeError("offline"))
            auto_runner._autopilot["at"] = 0.0
            self.assertFalse(auto_runner.autopilot_on())      # unreadable: keeps the last value
            cloud_sync.engine_setting = lambda key, **k: {"on": True}
            auto_runner._autopilot["at"] = 0.0
            self.assertTrue(auto_runner.autopilot_on())
            self.assertFalse(os.path.exists(auto_runner.PAUSE_FILE))
        finally:
            cloud_sync.engine_setting = orig


if __name__ == "__main__":
    unittest.main()
