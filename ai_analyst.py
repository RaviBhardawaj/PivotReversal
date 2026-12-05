"""
AI reversal analyst: Claude reads the live setup snapshot (index liquidity sweeps, option
LL/HH, S/P/R levels, strike highlights) and suggests reversals. It never places or blocks orders.

Runs:
  - on every index liquidity sweep or break, and on an option sweep + reclaim at S2/S1/R2
    (at most once every MIN_GAP_S seconds),
  - when "Ask AI" is pressed on the dashboard,
  - once after 15:35 for the end-of-day review written into the daily report.

Needs ANTHROPIC_API_KEY in the app's .env (saved from the dashboard) and the `anthropic`
package (pip install anthropic). AI_ANALYST=0 in .env turns the automatic runs off.
"""

import json
import os
import threading
import time
from datetime import datetime

MODEL = os.getenv("AI_MODEL", "claude-opus-5-5")
MIN_GAP_S = 180
MAX_KEEP = 30

SYSTEM = """You are the reversal analyst for an Indian index options trader (NIFTY / BANKNIFTY / SENSEX weekly options).

The trader's own system, which you advise but never override:
- Each option strike has Fibonacci pivot levels (S3, S2, S1, P, R1, R2, R3) from its previous-day candle.
- BUY setup: the option trades below S2 (or S1), recording the liquidity low LL; reclaims the level; a 5-minute candle closes green above it; a retest holds above LL; then price pushes up. Entry at the level (no chasing more than 1% above it), SL = LL, targets S1, P, R1, R2, R3.
- SELL setup is the mirror at R2 with the liquidity high HH as SL.
- Only real trades from today count. Trades close by 15:00.

Your job: find reversals driven by liquidity. Stops sit just below prior lows (LL, prior-day low, intraday swing lows) and just above prior highs (HH, prior-day high, swing highs). A sweep is price running those stops and then closing back inside; that is where reversals start. A break is price closing beyond and staying there; that is continuation, not reversal.

How to judge a setup:
- Strongest: an index sweep and an option sweep at S2/S1 pointing the same way (index LL sweep with CE at S2, index HH sweep with PE at S2), confirmed by ATM/NITM highlights (CE rising, PE rejected at P, or the mirror).
- Weak: an option-only sweep while the index keeps making higher lows (for PE buys) or lower highs (for CE buys).
- Untaken prior-day highs/lows are magnets: say what would turn them into a setup.
- Use only the numbers in the snapshot. Never invent prices. If nothing is worth doing, say so with a NO_TRADE item.
- Keep each "why" under 60 words, plain English, and say exactly what invalidates the idea.
"""

SUGGEST_SCHEMA = {
    "type": "object",
    "properties": {
        "market_read": {"type": "string"},
        "suggestions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["BUY_CE", "BUY_PE", "WATCH", "AVOID", "NO_TRADE"]},
                    "title": {"type": "string"},
                    "strike": {"type": "integer"},
                    "opt_type": {"type": "string", "enum": ["CE", "PE", ""]},
                    "level": {"type": "string"},
                    "entry": {"type": "number"},
                    "sl": {"type": "number"},
                    "targets": {"type": "array", "items": {"type": "number"}},
                    "confidence": {"type": "integer"},
                    "why": {"type": "string"},
                    "invalid_if": {"type": "string"},
                },
                "required": ["kind", "title", "strike", "opt_type", "level", "entry", "sl", "targets", "confidence", "why",
                             "invalid_if"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["market_read", "suggestions"],
    "additionalProperties": False,
}

REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "worked": {"type": "array", "items": {"type": "string"}},
        "failed": {"type": "array", "items": {"type": "string"}},
        "rules_to_test": {"type": "array", "items": {"type": "string"}},
        "next_session_watch": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["summary", "worked", "failed", "rules_to_test", "next_session_watch"],
    "additionalProperties": False,
}


def api_key():
    return (os.getenv("ANTHROPIC_API_KEY") or "").strip()


def sdk_ok():
    try:
        import anthropic  # noqa: F401
        return True
    except ImportError:
        return False


def call_claude(prompt, schema, effort="medium", client=None):
    """One structured call. Returns (dict, model_used). Raises RuntimeError with a plain message."""
    if client is None:
        try:
            import anthropic
        except ImportError:
            raise RuntimeError("The anthropic package is not installed. Run: python3 -m pip install anthropic")
        if not api_key():
            raise RuntimeError("No Anthropic API key. Add it under AI analyst on the dashboard.")
        client = anthropic.Anthropic(api_key=api_key())
    resp = client.beta.messages.create(
        model=MODEL,
        max_tokens=8000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        system=[{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": prompt}],
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
    )
    if resp.stop_reason == "refusal":
        raise RuntimeError("Claude declined this request.")
    if resp.stop_reason == "max_tokens":
        raise RuntimeError("The answer was cut off (max tokens).")
    text = next((b.text for b in resp.content if getattr(b, "type", "") == "text"), "")
    return json.loads(text), getattr(resp, "model", MODEL)


def suggest_prompt(snapshot, trigger):
    return ("Trigger: " + trigger + "\n\nLive snapshot (JSON):\n" + json.dumps(snapshot, default=str) +
            "\n\nGive 1 to 3 suggestions, most important first. Prices must come from the snapshot.")


def review_prompt(report, history):
    return ("Today's daily report (JSON):\n" + json.dumps(report, default=str) +
            "\n\nEarlier sessions (summaries, newest first):\n" + json.dumps(history, default=str) +
            "\n\nWrite the end-of-day review: what worked, what failed and why, at most 3 rule changes worth "
            "back-testing (never switched on automatically), and what to watch next session (untaken highs/lows).")


class Analyst:
    """Runs Claude in a background thread and keeps the latest suggestions for the dashboard."""

    def __init__(self, notify=None):
        self.lock = threading.Lock()
        self.items = []            # newest first
        self.busy = False
        self.last_run = 0.0
        self.last_error = ""
        self.review = None
        self.review_day = None
        self.market_read = ""
        self.market_read_at = ""
        self.notify = notify       # fn(text) for a dashboard note

    def enabled(self):
        return os.getenv("AI_ANALYST", "1") != "0" and bool(api_key())

    def status(self):
        with self.lock:
            return {"enabled": self.enabled(), "has_key": bool(api_key()), "sdk": sdk_ok(), "model": MODEL,
                    "busy": self.busy, "error": self.last_error, "items": list(self.items[:12]),
                    "review": self.review, "review_day": self.review_day,
                    "market_read": self.market_read, "market_read_at": self.market_read_at, "auto": os.getenv("AI_ANALYST", "1") != "0"}

    def _run(self, fn):
        with self.lock:
            if self.busy:
                return False
            self.busy = True

        def go():
            try:
                fn()
                with self.lock:
                    self.last_error = ""
            except Exception as e:
                with self.lock:
                    self.last_error = str(e)[:300]
            finally:
                with self.lock:
                    self.busy = False
        threading.Thread(target=go, name="ai-analyst", daemon=True).start()
        return True

    def ask(self, snapshot_fn, trigger, auto=False):
        """Ask for suggestions. snapshot_fn() builds the snapshot when the thread runs."""
        if auto and (not self.enabled() or time.time() - self.last_run < MIN_GAP_S):
            return False
        self.last_run = time.time()

        def work():
            data, model = call_claude(suggest_prompt(snapshot_fn(), trigger), SUGGEST_SCHEMA, "medium")
            now = datetime.now().strftime("%H:%M")
            batch = [{**s, "time": now, "trigger": trigger, "model": model} for s in data.get("suggestions", [])]
            with self.lock:
                self.items = batch + self.items
                del self.items[MAX_KEEP:]
                self.market_read = data.get("market_read", "")
                self.market_read_at = now
            if self.notify and batch:
                top = batch[0]
                self.notify(f"AI: {top['title']} ({top['confidence']}%)")
        return self._run(work)

    def eod_review(self, report, history, on_done=None):
        def work():
            data, model = call_claude(review_prompt(report, history), REVIEW_SCHEMA, "high")
            data["model"] = model
            with self.lock:
                self.review, self.review_day = data, report.get("date")
            if on_done:
                on_done(data)
        return self._run(work)
