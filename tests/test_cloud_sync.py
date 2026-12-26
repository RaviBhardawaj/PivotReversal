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


if __name__ == "__main__":
    unittest.main()
