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


if __name__ == "__main__":
    unittest.main()
