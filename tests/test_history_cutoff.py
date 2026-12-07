"""After 16:00 IST the glass dashboard leaves today's trades off the page (nothing is deleted)."""
import os
import sys
import unittest
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import glass_dashboard as gd  # noqa: E402


def ist(y, mo, d, h, mi):
    return datetime(y, mo, d, h, mi, tzinfo=gd.IST)


class HistoryCutoff(unittest.TestCase):
    def test_window(self):
        # Monday 7 Dec 2026
        self.assertFalse(gd.history_hidden(ist(2026, 12, 7, 9, 0)))
        self.assertFalse(gd.history_hidden(ist(2026, 12, 7, 15, 59)))
        self.assertTrue(gd.history_hidden(ist(2026, 12, 7, 16, 0)))
        self.assertTrue(gd.history_hidden(ist(2026, 12, 7, 23, 30)))
        self.assertTrue(gd.history_hidden(ist(2026, 12, 8, 8, 59)))    # next morning, before 09:00
        self.assertTrue(gd.history_hidden(ist(2026, 12, 12, 11, 0)))   # Saturday
        self.assertTrue(gd.history_hidden(ist(2026, 12, 13, 11, 0)))   # Sunday

    def test_other_timezone_is_converted(self):
        from datetime import timezone
        # 10:35 UTC = 16:05 IST
        self.assertTrue(gd.history_hidden(datetime(2026, 12, 7, 10, 35, tzinfo=timezone.utc)))
        self.assertFalse(gd.history_hidden(datetime(2026, 12, 7, 10, 25, tzinfo=timezone.utc)))

    def test_trade_rows_lose_status_but_keep_levels(self):
        r = {"v": {"Strike": "25600", "Side": "BUY", "Entry": "120.00", "SL": "110.00", "T1": "130.00",
                   "Status": "🎯 T1 Hit", "Order": "1234"}, "tag": "target"}
        c = gd._clean_row(r)
        self.assertEqual(c["tag"], "buy_row")
        self.assertEqual(c["v"]["Status"], "-")
        self.assertEqual(c["v"]["Order"], "-")
        self.assertEqual(c["v"]["Entry"], "120.00")
        self.assertEqual(r["v"]["Status"], "🎯 T1 Hit")     # the original is untouched
        live = gd._clean_row({"v": {"Side": "SELL", "Status": "🟢 LIVE TRADE"}, "tag": "active_sell"})
        self.assertEqual(live["tag"], "sell_row")
        ready = {"v": {"Side": "BUY", "Status": "⚪ Pending"}, "tag": "ready_buy"}
        self.assertIs(gd._clean_row(ready), ready)

    def test_closed_status_on_plain_row_is_cleared(self):
        r = {"v": {"Side": "🟢 BUY", "Status": "EOD 3PM Square-off @ CMP Closed", "Order": "123"}, "tag": "buy_row"}
        c = gd._clean_row(r)
        self.assertEqual((c["v"]["Status"], c["v"]["Order"], c["tag"]), ("-", "-", "buy_row"))

    def test_plan_row_uses_next_session_levels(self):
        sd = {"S3": 40, "S2": 60, "S1": 75, "P": 100, "R1": 125, "R2": 140, "R3": 165}
        cols = ("Expiry", "Type", "Strike", "Side", "LTP", "SL", "Entry", "T1", "T2", "T3", "T4", "T5", "Status",
                "Trading Zone", "S3", "S2", "S1", "P", "R1", "R2", "R3", "5M State", "LL", "HH", "Signal", "Order")
        v = {c: "x" for c in cols}
        v.update({"Type": "CE", "Strike": "🔷25800", "Side": "🟢 BUY", "Status": "EOD 3PM Square-off @ CMP Closed",
                  "Trading Zone": "[🔷P] [⭐15M & ⏳1H] Buy Zone Above S1 (77.3)"})
        r = {"v": v, "tag": "p_ready_buy"}
        # CE entry at S1: SL S2, targets P, R1, R2, R3, R3 x 1.05
        c = gd.plan_row(r, sd, {"CE": "S1"}, "08 Dec")["v"]
        self.assertEqual((c["Entry"], c["SL"], c["T1"], c["T2"], c["T5"]), ("75.00", "60.00", "100.00", "125.00", "173.25"))
        self.assertEqual(c["Status"], "📋 Plan 08 Dec")
        self.assertEqual(c["Order"], "-")
        self.assertEqual(c["S1"], "75.00")
        self.assertEqual(c["Trading Zone"], "[🔷P] [⭐15M & ⏳1H] Buy Zone Above S1 (75.0)")
        self.assertEqual(gd.plan_row(r, sd, {"CE": "S1"})["tag"], "p_buy_row")
        # PE entry at S2: SL S3, targets S1, P, R1, R2, R3
        v2 = dict(v, Type="PE")
        c2 = gd.plan_row({"v": v2, "tag": "target"}, sd, {"PE": "S2"})["v"]
        self.assertEqual((c2["Entry"], c2["SL"], c2["T1"], c2["T5"]), ("60.00", "40.00", "75.00", "165.00"))
        # SELL at R2: SL R3, targets R1, P, S1, S2, S3
        v3 = dict(v, Side="🔴 SELL")
        c3 = gd.plan_row({"v": v3, "tag": "sell_row"}, sd, {"SELL": "R2"})["v"]
        self.assertEqual((c3["Entry"], c3["SL"], c3["T1"], c3["T5"]), ("140.00", "165.00", "125.00", "40.00"))


if __name__ == "__main__":
    unittest.main()
