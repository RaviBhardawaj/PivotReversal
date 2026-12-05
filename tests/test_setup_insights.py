"""Strike highlights, index liquidity sweeps, the daily report and the AI analyst wiring."""
import json
import os
import sys
import tempfile
import types
import unittest
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ai_analyst  # noqa: E402
import setup_insights as si  # noqa: E402

T0 = datetime(2026, 12, 4, 10, 0, 0).timestamp()


def feed_engine(eng, path, spot=25612.4, step=50, strike=25600, typ="CE", p=0.0):
    """path: list of (seconds from T0, price) fed as 1-second samples (held between points)."""
    out = {}
    pts = sorted(path)
    j = 0
    for s in range(0, pts[-1][0] + 1):
        while j + 1 < len(pts) and pts[j + 1][0] <= s:
            j += 1
        out = eng.update(T0 + s, spot, step, [{"strike": strike, "type": typ, "ltp": pts[j][1], "p": p}])
    return out


class Moneyness(unittest.TestCase):
    def test_atm_nitm_otm(self):
        self.assertEqual(si.moneyness(25600, "CE", 25612.4, 50), "ATM")
        self.assertEqual(si.moneyness(25550, "CE", 25612.4, 50), "NITM")
        self.assertEqual(si.moneyness(25500, "CE", 25612.4, 50), "NITM")
        self.assertEqual(si.moneyness(25450, "CE", 25612.4, 50), "ITM")
        self.assertEqual(si.moneyness(25650, "CE", 25612.4, 50), "OTM")
        self.assertEqual(si.moneyness(25650, "PE", 25612.4, 50), "NITM")
        self.assertEqual(si.moneyness(25550, "PE", 25612.4, 50), "OTM")


class Highlights(unittest.TestCase):
    def test_rising_needs_3pct_and_higher_lows(self):
        eng = si.HighlightEngine()
        # 100 -> 104 over 5 minutes, steadily (each minute a higher low)
        path = [(s, 100 + 4 * s / 300) for s in range(0, 301, 10)]
        out = feed_engine(eng, path)
        self.assertIn("25600|CE", out)
        self.assertIn("up", out["25600|CE"]["flags"])
        self.assertTrue(any(e["kind"] == "RISING" for e in eng.events))

    def test_small_rise_not_highlighted(self):
        eng = si.HighlightEngine()
        path = [(s, 100 + 2 * s / 300) for s in range(0, 301, 10)]
        self.assertEqual(feed_engine(eng, path), {})

    def test_rejected_at_p(self):
        eng = si.HighlightEngine()
        # 5-minute candle from 10:00: open 90, spikes to 94.6 (P 94.0), closes 89.2 -> rejection
        path = [(0, 90.0), (60, 92.0), (120, 94.6), (180, 91.0), (299, 89.2), (300, 89.0), (301, 89.0)]
        out = feed_engine(eng, path, typ="PE", strike=25600, p=94.0)
        self.assertIn("rej", out["25600|PE"]["flags"])
        ev = [e for e in eng.events if e["kind"] == "REJECT_P"]
        self.assertEqual(len(ev), 1)
        self.assertEqual(ev[0]["moneyness"], "ATM")

    def test_rejection_clears_when_price_crosses_p(self):
        eng = si.HighlightEngine()
        path = [(0, 90.0), (120, 94.6), (299, 89.2), (300, 89.0), (320, 95.0), (321, 95.0)]
        out = feed_engine(eng, path, typ="PE", strike=25600, p=94.0)
        self.assertNotIn("rej", (out.get("25600|PE") or {}).get("flags", []))

    def test_held_p(self):
        eng = si.HighlightEngine()
        path = [(0, 195.0), (100, 187.9), (200, 191.0), (299, 193.4), (300, 193.5), (301, 193.5)]
        out = feed_engine(eng, path, typ="CE", strike=25500, p=188.5)
        self.assertIn("hold", out["25500|CE"]["flags"])

    def test_otm_never_highlighted(self):
        eng = si.HighlightEngine()
        path = [(s, 100 + 8 * s / 300) for s in range(0, 301, 10)]
        self.assertEqual(feed_engine(eng, path, typ="CE", strike=25700), {})


class Sweeps(unittest.TestCase):
    def run_path(self, ix, path):
        evs = []
        pts = sorted(path)
        j = 0
        for s in range(0, pts[-1][0] + 1):
            while j + 1 < len(pts) and pts[j + 1][0] <= s:
                j += 1
            evs += ix.update(T0 + s, pts[j][1])
        return evs

    def test_prev_day_low_sweep_and_reclaim(self):
        ix = si.IndexSweeps()
        ix.set_prev_day(25742, 25488)
        # falls through 25488 to 25481 in the 10:00 candle, closes 25495 in the same candle
        evs = self.run_path(ix, [(0, 25520), (120, 25481), (240, 25495), (300, 25500), (301, 25500)])
        self.assertEqual([e["kind"] for e in evs], ["LL_SWEEP"])
        self.assertEqual(evs[0]["level"], "prev_day_low")
        self.assertAlmostEqual(evs[0]["extreme"], 25481)
        self.assertEqual([l["name"] for l in ix.open_levels()], ["prev_day_high"])

    def test_break_is_not_a_sweep(self):
        ix = si.IndexSweeps()
        ix.set_prev_day(25742, 25488)
        evs = self.run_path(ix, [(0, 25520), (120, 25470), (900, 25460), (901, 25460)])
        self.assertEqual([e["kind"] for e in evs], ["LL_BREAK"])

    def test_prev_day_hl_from_pivots(self):
        piv = {"P": 25606.67, "R3": 25606.67 + 254}   # H 25742, L 25488, C 25590
        h, l = si.prev_day_hl_from_pivots(piv, 25590)
        self.assertAlmostEqual(h, 25742, delta=0.05)
        self.assertAlmostEqual(l, 25488, delta=0.05)


class Report(unittest.TestCase):
    def trades(self):
        base = {"Date": "2026-12-04", "Timeframe": "15M Intraday", "Status": "CLOSED"}
        return [
            {**base, "Entry_Time": "10:25:00", "Type": "CE", "Strike": "25600", "Action": "BUY", "Entry_Price": "61.8", "SL": "57.4",
             "Target_1": "72", "Exit_Price": "96", "Exit_Time": "12:10:00", "Exit_Reason": "Target 2 Hit", "PnL_Pts": "34.2"},
            {**base, "Entry_Time": "14:20:00", "Type": "PE", "Strike": "25600", "Action": "BUY", "Entry_Price": "71.3", "SL": "61.5",
             "Exit_Price": "61.5", "Exit_Time": "14:41:00", "Exit_Reason": "SL Hit", "PnL_Pts": "-9.8"},
            {**base, "Date": "2026-12-03", "Entry_Time": "10:00:00", "Type": "CE", "Strike": "25500", "Action": "BUY",
             "Entry_Price": "50", "SL": "45", "PnL_Pts": "5"},
        ]

    def build(self):
        sweeps = [{"time": "10:05", "kind": "LL_SWEEP", "level": "prev_day_low", "level_price": 25488, "extreme": 25481.1,
                   "reclaimed_at": "10:15", "bias": "bullish"}]
        hl = [{"time": "11:40", "strike": 25600, "type": "PE", "kind": "REJECT_P", "moneyness": "ATM", "p": 94, "high": 94.6,
               "low": 88, "close_5m": 89.2},
              {"time": "12:05", "strike": 25600, "type": "PE", "kind": "REJECT_P", "moneyness": "ATM", "p": 94, "high": 94.2,
               "low": 88, "close_5m": 90.1}]
        return si.build_report("2026-12-04", "NIFTY", "08DEC2026", self.trades(), [{"Date": "2026-12-04"}],
                               {"open": 25655, "high": 25705, "low": 25481, "close": 25669},
                               {"high": 25742, "low": 25488}, {"P": 25606.7}, sweeps, hl,
                               [{"name": "prev_day_high", "side": "high", "price": 25742}])

    def test_summary_and_context(self):
        r = self.build()
        self.assertEqual(r["summary"]["closed"], 2)
        self.assertEqual(r["summary"]["wins"], 1)
        self.assertAlmostEqual(r["summary"]["net_pts"], 24.4)
        ce = r["trades"][0]
        self.assertTrue(ce["with_index_sweep"])
        self.assertIn("index LL_SWEEP of prev_day_low at 10:05", ce["context"])
        self.assertFalse(r["trades"][1]["with_index_sweep"])
        self.assertEqual(r["with_index_sweep"], {"trades": 1, "wins": 1, "net_pts": 34.2})
        obs = " ".join(r["observations"])
        self.assertIn("25600 PE was rejected at its P 2 times", obs)
        self.assertIn("Prior-day high 25742.00 was not taken", obs)

    def test_write_and_read_back(self):
        r = self.build()
        with tempfile.TemporaryDirectory() as d:
            path = si.write_report(r, {"summary": "ok", "worked": ["a"], "failed": [], "rules_to_test": [], "next_session_watch": []}, d)
            with open(path) as f:
                back = json.load(f)
            self.assertEqual(back["ai_review"]["summary"], "ok")
            md = open(path[:-5] + ".md").read()
            self.assertIn("# Daily report: NIFTY 2026-12-04", md)
            self.assertIn("## AI review (Claude)", md)
            self.assertEqual(si.recent_reports(5, d)[0]["date"], "2026-12-04")


class FakeClient:
    def __init__(self, payload, stop="end_turn"):
        self.calls = []
        payload_text = json.dumps(payload)

        def create(**kw):
            self.calls.append(kw)
            return types.SimpleNamespace(stop_reason=stop, model=kw["model"],
                                         content=[types.SimpleNamespace(type="text", text=payload_text)])
        self.beta = types.SimpleNamespace(messages=types.SimpleNamespace(create=create))


class Analyst(unittest.TestCase):
    def test_call_uses_opus_structured_output_and_fallbacks(self):
        c = FakeClient({"market_read": "x", "suggestions": []})
        data, model = ai_analyst.call_claude("hi", ai_analyst.SUGGEST_SCHEMA, client=c)
        kw = c.calls[0]
        self.assertEqual(model, "claude-opus-5-5")
        self.assertEqual(kw["output_config"]["format"]["type"], "json_schema")
        self.assertEqual(kw["fallbacks"], "default")
        self.assertNotIn("thinking", kw)
        self.assertEqual(data["market_read"], "x")

    def test_refusal_raises(self):
        c = FakeClient({}, stop="refusal")
        with self.assertRaises(RuntimeError):
            ai_analyst.call_claude("hi", ai_analyst.SUGGEST_SCHEMA, client=c)

    def test_auto_needs_key_and_respects_gap(self):
        a = ai_analyst.Analyst()
        old = os.environ.pop("ANTHROPIC_API_KEY", None)
        try:
            self.assertFalse(a.ask(lambda: {}, "t", auto=True))
        finally:
            if old is not None:
                os.environ["ANTHROPIC_API_KEY"] = old


if __name__ == "__main__":
    unittest.main()
