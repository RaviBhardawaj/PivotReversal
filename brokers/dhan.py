"""Dhan (DhanHQ v2 REST) adapter. Uses plain `requests`; no extra package needed."""

import os
import csv
from datetime import datetime, timedelta, timezone

import requests

from .base import (BrokerAdapter, BrokerError, OrderStatus, FILLED, PENDING, REJECTED,
                   CANCELLED, tick_round, inst_tick, to_float)

API = "https://api.dhan.co/v2"
AUTH_URL = "https://auth.dhan.co/app/generateAccessToken"   # PIN + TOTP login (same call as dhan_login.py)
SCRIP_URL = "https://images.dhan.co/api-data/api-scrip-master.csv"
ORDER_WS_URL = "wss://api-order-update.dhan.co"     # live order updates (same as dhanhq's OrderUpdate)

_TYPE = {"MARKET": "MARKET", "LIMIT": "LIMIT", "SL": "STOP_LOSS", "SL-M": "STOP_LOSS_MARKET"}
_PRODUCT = {"INTRADAY": "INTRADAY", "CARRY": "MARGIN"}
_SEG = {"NFO": "NSE_FNO", "BFO": "BSE_FNO", "MCX": "MCX_COMM"}


def dhan_tick(v) -> float:
    """Price tick from Dhan's instrument list (SEM_TICK_SIZE). The list gives it in paise
    (5.0 = 0.05, 10.0 = 0.10); a value under 1 is read as rupees already. 0 when blank."""
    try:
        t = float(str(v).strip() or 0)
    except (TypeError, ValueError):
        return 0.0
    if t <= 0:
        return 0.0
    return round(t / 100.0 if t >= 1 else t, 4)


def _col(header, *names):
    """Index of the first matching column name (case-insensitive), or -1."""
    up = [h.strip().upper() for h in header]
    for n in names:
        if n.upper() in up:
            return up.index(n.upper())
    return -1


# ── one Dhan login, any computer (AJ, 29 Dec: "anyone can generate orders, not depend on the Mac") ──
# Dhan keeps only the newest token of an account. When the app runs on two computers, each one's
# login cancels the other's, and both logging in again in turn got the account blocked. Now the
# computer where START, Generate or Take over is pressed holds the login ("claim"); the other one
# notices that its token was cancelled by a login elsewhere and steps aside ("aside"): it stops
# logging in, says so on screen, and offers Take over. Both are small files in the shared token
# folder, so every engine on one computer acts together.
CLAIM_FRESH_S = 600            # a cancel this soon after this computer's own claim: log in again once
TOKEN_LIFE_S = 20 * 3600       # a refused token younger than this was cancelled, not expired


def _state_path(token_dir, name):
    return os.path.join(token_dir or ".", name)


def _read_time(path) -> float:
    try:
        with open(path) as f:
            return float((f.read() or "0").split()[0])
    except (OSError, ValueError, IndexError):
        return 0.0


def claim_dhan_login(token_dir, why="START") -> None:
    """This computer takes the Dhan login (START, Generate or Take over pressed here): a refused token
    is replaced by a new login again, and the 'stepped aside' state ends."""
    import time
    try:
        with open(_state_path(token_dir, ".dhan_claim"), "w") as f:
            f.write(f"{time.time()} {why}")
    except OSError:
        pass
    try:
        os.remove(_state_path(token_dir, ".dhan_aside"))
    except OSError:
        pass


def dhan_login_state(token_dir) -> dict:
    """{"aside": bool, "since": ts, "claim": ts}: whether this computer stepped aside for a login elsewhere."""
    aside = _read_time(_state_path(token_dir, ".dhan_aside"))
    claim = _read_time(_state_path(token_dir, ".dhan_claim"))
    return {"aside": bool(aside) and aside >= claim, "since": aside, "claim": claim}


def step_aside(token_dir) -> None:
    import time
    try:
        with open(_state_path(token_dir, ".dhan_aside"), "w") as f:
            f.write(str(time.time()))
    except OSError:
        pass


class DhanAdapter(BrokerAdapter):
    name = "DHAN"
    env_keys = ["DHAN_CLIENT_ID", "DHAN_PIN", "DHAN_TOTP_SECRET", "DHAN_ACCESS_TOKEN"]
    secret_keys = ["DHAN_PIN", "DHAN_TOTP_SECRET", "DHAN_ACCESS_TOKEN"]
    # A new PIN+TOTP token replaces the previous one, so every Dhan adapter in the app
    # (orders and market data) shares the newest token instead of logging each other out.
    _shared_token = ""

    def __init__(self, creds, log=print, cache_dir="."):
        super().__init__(creds, log)
        self.cache_dir = cache_dir
        self.cache_file = os.path.join(cache_dir, "dhan_scrip_cache.csv")
        # The token lives in one folder for every engine on this PC (NIFTY and Crude run as two
        # processes with different data folders). Dhan keeps only the newest token, so separate
        # files made each process log the other out (DH-906 Invalid Token). PIVOT_TOKEN_DIR is
        # set by glass_server.py to the app folder.
        self.token_dir = os.getenv("PIVOT_TOKEN_DIR") or cache_dir
        self.token_file = os.path.join(self.token_dir, ".dhan_token")
        self.token_json_file = os.path.join(self.token_dir, "dhan_token.json")
        self.config_json_file = os.path.join(cache_dir, "config.json")
        self._index = None          # {(UNDERLYING, 'YYYY-MM-DD', strike, 'CE'): (security_id, lot, tick)}
        self._http = requests.Session()
        
        # High-performance connection pooling for low latency (<50ms execution)
        try:
            adapter = requests.adapters.HTTPAdapter(pool_connections=10, pool_maxsize=20, max_retries=1)
            self._http.mount("https://", adapter)
            self._http.mount("http://", adapter)
        except Exception:
            pass

        self._load_config_json_creds()
        self._load_cached_token()

    def _load_config_json_creds(self):
        """Loads client_id, pin, totp_secret from config.json if not in self.creds."""
        if os.path.exists(self.config_json_file):
            try:
                import json
                with open(self.config_json_file, "r") as f:
                    cfg = json.load(f)
                if not self.creds.get("DHAN_CLIENT_ID") and cfg.get("client_id"):
                    self.creds["DHAN_CLIENT_ID"] = str(cfg["client_id"]).strip()
                if not self.creds.get("DHAN_PIN") and cfg.get("pin"):
                    self.creds["DHAN_PIN"] = str(cfg["pin"]).strip()
                if not self.creds.get("DHAN_TOTP_SECRET") and cfg.get("totp_secret"):
                    self.creds["DHAN_TOTP_SECRET"] = str(cfg["totp_secret"]).strip()
                if not self.creds.get("DHAN_ACCESS_TOKEN") and cfg.get("access_token"):
                    self.creds["DHAN_ACCESS_TOKEN"] = str(cfg["access_token"]).strip()
            except Exception:
                pass

    def _load_cached_token(self):
        """Loads valid token from .dhan_token or dhan_token.json or config.json."""
        tok = None
        if os.path.exists(self.token_file):
            try:
                with open(self.token_file, "r") as f:
                    tok = f.read().strip()
            except Exception:
                pass
        if not tok and os.path.exists(self.token_json_file):
            try:
                import json
                with open(self.token_json_file, "r") as f:
                    tok = json.load(f).get("accessToken")
            except Exception:
                pass
        if not tok and self.creds.get("DHAN_ACCESS_TOKEN"):
            tok = str(self.creds["DHAN_ACCESS_TOKEN"]).strip()

        if tok:
            DhanAdapter._shared_token = tok
            self.creds["DHAN_ACCESS_TOKEN"] = tok

    def _use_known_token(self) -> bool:
        """Try every token already known (saved file, the access token in .env) and keep the first
        that works, before any PIN + TOTP login (fewer logins: Dhan blocks after too many)."""
        seen, cands = set(), [self.creds.get("DHAN_ACCESS_TOKEN"), os.getenv("DHAN_ACCESS_TOKEN")]
        for tok in cands:
            tok = str(tok or "").strip()
            if not tok or tok in seen:
                continue
            seen.add(tok)
            self.creds["DHAN_ACCESS_TOKEN"] = tok
            try:
                self._req("GET", "/fundlimit")
            except Exception:
                continue
            if tok != DhanAdapter._shared_token:
                self._persist_token(tok)
            DhanAdapter._shared_token = tok
            return True
        return False

    def _persist_token(self, token: str):
        """Saves active token to .dhan_token, dhan_token.json, and updates .env so all processes share it."""
        token = (token or "").strip()
        if not token:
            return
        DhanAdapter._shared_token = token
        self.creds["DHAN_ACCESS_TOKEN"] = token
        try:
            with open(self.token_file, "w") as f:
                f.write(token)
        except Exception:
            pass
        try:
            import json
            with open(self.token_json_file, "w") as f:
                json.dump({"accessToken": token}, f, indent=2)
        except Exception:
            pass
        # Also update .env
        env_path = os.path.join(self.token_dir, ".env")
        if os.path.exists(env_path):
            try:
                with open(env_path, "r") as f:
                    content = f.read()
                import re
                if "DHAN_ACCESS_TOKEN=" in content:
                    content = re.sub(r"DHAN_ACCESS_TOKEN=.*", f"DHAN_ACCESS_TOKEN={token}", content)
                else:
                    content += f"\nDHAN_ACCESS_TOKEN={token}\n"
                with open(env_path, "w") as f:
                    f.write(content)
            except Exception:
                pass

    # ── HTTP ────────────────────────────────────────────────
    def _headers(self):
        self._load_cached_token()
        if DhanAdapter._shared_token and self.creds.get("DHAN_ACCESS_TOKEN") != DhanAdapter._shared_token:
            self.creds["DHAN_ACCESS_TOKEN"] = DhanAdapter._shared_token
        return {
            "access-token": self.creds.get("DHAN_ACCESS_TOKEN", ""),
            "client-id": self.creds.get("DHAN_CLIENT_ID", ""),
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def _req(self, method, path, body=None, retries=3):
        if body is not None:
            body = dict(body, dhanClientId=self.creds.get("DHAN_CLIENT_ID", ""))
        for attempt in range(retries):
            try:
                r = self._http.request(method, API + path, json=body, headers=self._headers(), timeout=12)
            except Exception as e:
                if attempt == retries - 1:
                    raise BrokerError(f"Dhan {method} {path} network error: {type(e).__name__}")
                import time
                time.sleep(1.0)
                continue

            # Token refused (HTTP 401, or DH-906 "Invalid Token" with another status): use the token
            # another engine on this PC just saved, else make a new one with PIN + TOTP, and retry once.
            if (r.status_code == 401 or "DH-906" in (r.text or "")[:500]) and not getattr(self, "_refreshing", False):
                r = self._recover_token(method, path, body, r)
            try:
                data = r.json() if r.content else {}
            except Exception:
                data = {}
            if 200 <= r.status_code < 300:
                return data
            msg = data.get("errorMessage") or data.get("remarks") or r.text[:200]
            code = data.get("errorCode", r.status_code)
            # Throttling handling (DH-904)
            if "DH-904" in str(code) or "DH-904" in str(msg) or "RATE LIMIT" in str(msg).upper():
                import time
                time.sleep(1.5 * (attempt + 1))
                continue
            if attempt == retries - 1:
                note = getattr(self, "_token_note", "") if ("DH-906" in str(code) or r.status_code == 401) else ""
                raise BrokerError(f"Dhan {path} error {code}: {msg}" + (f" ({note})" if note else ""))
        return {}

    # ── session ─────────────────────────────────────────────
    RELOGIN_PAUSE_S = 150      # Dhan allows one PIN + TOTP login every 2 minutes (+30 s margin)

    # One PIN + TOTP login at a time for the whole PC (AJ, 28 Dec): the NIFTY and Crude engines,
    # the order engine and the market-data session each have their own DhanAdapter, and each used
    # to log in on its own when its token was refused. Every new token cancels the others', and
    # the extra tries hit "Token can be generated once every 2 minutes". The time of the last try
    # is kept in a file in the shared token folder, so every adapter in every process waits.
    def _login_mark_file(self):
        return os.path.join(self.token_dir, ".dhan_login_at")

    def _last_login_try(self) -> float:
        try:
            with open(self._login_mark_file()) as f:
                return float(f.read().strip() or 0)
        except (OSError, ValueError):
            return 0.0

    def _claim_login(self) -> float:
        """0 when this adapter may log in now (and the try is recorded for everyone); otherwise the
        seconds until the next login is allowed."""
        import time
        lock = self._login_mark_file() + ".lock"
        try:
            if os.path.exists(lock) and time.time() - os.path.getmtime(lock) > 60:
                os.remove(lock)               # left by a process that died mid-login
        except OSError:
            pass
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except OSError:
            return 30.0                       # another engine is logging in right now
        try:
            wait = self.RELOGIN_PAUSE_S - (time.time() - self._last_login_try())
            if wait > 0:
                return wait
            tmp = self._login_mark_file() + ".tmp"
            with open(tmp, "w") as f:
                f.write(str(time.time()))
            os.replace(tmp, self._login_mark_file())
            return 0.0
        finally:
            os.close(fd)
            try:
                os.remove(lock)
            except OSError:
                pass

    def _recover_token(self, method, path, body, r):
        """A refused token (DH-906 / 401) is replaced by itself: first by the token another engine
        on this PC saved, else by a new PIN + TOTP login (at most one try every 2 minutes, so a
        refused login is not hammered). Every outcome is logged. Returns the retried response,
        or the original one when nothing better was found."""
        import time
        used = self.creds.get("DHAN_ACCESS_TOKEN", "")
        self._load_cached_token()
        if self.creds.get("DHAN_ACCESS_TOKEN", "") != used:
            self.log("[DHAN] Token refused; using the newer token another engine on this PC saved")
        elif not (self.creds.get("DHAN_PIN") and self.creds.get("DHAN_TOTP_SECRET")):
            self._token_note = ("no DHAN_PIN / DHAN_TOTP_SECRET in .env, so no new token can be made: "
                                "add them, or paste a new access token as DHAN_ACCESS_TOKEN")
            return r
        elif self._should_step_aside():
            self._token_note = ("Dhan login is in use on another computer (or web.dhan.co): this computer stepped "
                                "aside and does not log in again. Press Take over to use Dhan here")
            return r
        else:
            now = time.time()
            wait = self.RELOGIN_PAUSE_S - (now - max(getattr(self, "_relogin_at", 0), self._last_login_try()))
            if wait > 0:
                self._token_note = f"new login tried {self.RELOGIN_PAUSE_S - wait:.0f} s ago; next try in {wait:.0f} s"
                return r
            self._relogin_at = now
            try:
                age = now - os.path.getmtime(self.token_file) if os.path.exists(self.token_file) else None
            except OSError:
                age = None
            if age is not None and age < 15 * 60:
                self.log(f"[DHAN] ⚠️ The token made {age / 60:.0f} min ago was cancelled by another Dhan login: "
                         "the app on another computer with the same Dhan account, or a token generated on "
                         "web.dhan.co. Dhan keeps only the newest token; run the app on one computer only.")
            self.log("[DHAN] Token refused (DH-906 Invalid Token). Making a new one with PIN + TOTP...")
            self._refreshing = True          # _new_token checks the token with _req: no loop
            try:
                self._new_token()
            except Exception as auth_err:
                self._token_note = f"new token failed: {auth_err}; next try in {self.RELOGIN_PAUSE_S} s"
                self.log(f"[DHAN] ❌ New token failed: {auth_err}. Next try in {self.RELOGIN_PAUSE_S // 60} min.")
                return r
            finally:
                self._refreshing = False
            if self.creds.get("DHAN_ACCESS_TOKEN", "") == used:
                self._token_note = "Dhan gave back the same token"
                return r
            self.log("[DHAN] ✅ New token saved (.dhan_token and .env; every engine on this PC uses it)")
        # A token made a moment ago can be refused for a few seconds (DH-901 one second after the new
        # token, AJ 29 Dec): try it again a few times before giving up on it.
        r2 = r
        for i in range(4):
            try:
                r2 = self._http.request(method, API + path, json=body, headers=self._headers(), timeout=12)
            except Exception:
                return r
            if 200 <= r2.status_code < 300:
                self._token_note = ""
                return r2
            txt = (r2.text or "")[:500]
            if not (r2.status_code == 401 or any(k in txt for k in ("DH-901", "DH-906"))):
                return r2
            time.sleep(3)
        self._token_note = ("the new token was refused too: another Dhan login (another computer, another copy "
                            "of the app or web.dhan.co) keeps cancelling this one; Dhan keeps only the newest token")
        return r2

    def _should_step_aside(self) -> bool:
        """A token refused while no other engine on this computer made a newer one: if it is younger
        than a token's life it was cancelled by a login elsewhere. Unless this computer claimed the
        login moments ago (START / Generate / Take over here), step aside instead of logging in again."""
        import time
        st = dhan_login_state(self.token_dir)
        if st["aside"]:
            return True
        try:
            age = time.time() - os.path.getmtime(self.token_file) if os.path.exists(self.token_file) else None
        except OSError:
            age = None
        if age is None or age >= TOKEN_LIFE_S:
            return False                      # first login or an expired token: renew as always
        # The first cancel is answered with one new login, as before (one computer, or Dhan dropping a
        # token). The new token cancelled again within 30 minutes means another computer keeps logging
        # in: step aside.
        cancel_file = _state_path(self.token_dir, ".dhan_cancel_at")
        last = _read_time(cancel_file)
        try:
            with open(cancel_file, "w") as f:
                f.write(str(time.time()))
        except OSError:
            pass
        if st["claim"] and time.time() - st["claim"] < CLAIM_FRESH_S and st["claim"] > os.path.getmtime(self.token_file):
            return False                      # this computer just took the login over: log in once
        # it is a second cancel only when a new token was made after the first one and that one was
        # cancelled too; the same old token refused again (a login that failed) is not
        made_since = os.path.getmtime(self.token_file) > last if last else False
        if not last or time.time() - last > 1800 or not made_since or (st["claim"] and st["claim"] > last):
            return False
        step_aside(self.token_dir)
        self.log("[DHAN] ⚠️ The Dhan token was cancelled by a login on another computer (or web.dhan.co). This "
                 "computer steps aside: no new Dhan login here until Take over, START or Generate is pressed here.")
        return True

    def _new_token(self):
        """Fresh access token from client ID + PIN + TOTP, with file persistence and retry handling."""
        import pyotp, time
        if dhan_login_state(self.token_dir)["aside"]:
            raise BrokerError("Dhan login is in use on another computer (or web.dhan.co): this computer stepped "
                              "aside. Press Take over to use Dhan here")
        # First check if another process generated a token within the last 2 minutes
        if os.path.exists(self.token_file):
            try:
                mtime = os.path.getmtime(self.token_file)
                if time.time() - mtime < 120:
                    self._load_cached_token()
                    try:
                        self._req("GET", "/fundlimit")
                        return
                    except Exception:
                        pass
            except Exception:
                pass

        wait = self._claim_login()
        if wait > 0:
            # another part of the app logged in moments ago: use its token, never a second login
            self._load_cached_token()
            try:
                self._req("GET", "/fundlimit")
                return
            except Exception:
                pass
            raise BrokerError(f"Dhan login (PIN + TOTP) waits {wait:.0f} s: another part of the app "
                              "just logged in (Dhan allows one login every 2 minutes)")
        for attempt in range(4):
            try:
                from clock_sync import totp_now     # broker's time, even when the PC clock is off
                totp = totp_now(self.creds["DHAN_TOTP_SECRET"])
            except ImportError:
                totp = pyotp.TOTP(str(self.creds["DHAN_TOTP_SECRET"]).strip().upper().replace(" ", "")).now()
            try:
                r = requests.post(AUTH_URL, params={"dhanClientId": self.creds["DHAN_CLIENT_ID"],
                                                    "pin": self.creds["DHAN_PIN"], "totp": totp},
                                  headers={"Accept": "application/json"}, timeout=20)
                d = r.json()
            except Exception as e:
                if attempt == 3:
                    raise BrokerError(f"Dhan login (PIN + TOTP) failed: {type(e).__name__}")
                time.sleep(2)
                continue

            tok = d.get("accessToken") or (d.get("data") or {}).get("accessToken")
            if tok:
                self._persist_token(tok)
                return
            msg = d.get("message") or d.get("errorMessage") or str(r.status_code)
            if "once every 2 minutes" in str(msg):
                # a token was made in the last 2 minutes (another engine, another computer or
                # web.dhan.co): use the saved one if it works; asking again now only fails again
                time.sleep(3)
                self._load_cached_token()
                try:
                    self._req("GET", "/fundlimit")
                    return
                except Exception:
                    pass
                raise BrokerError(f"Dhan login (PIN + TOTP) failed: {msg}")
            if attempt == 3 or "too many" in str(msg).lower() or "try again after" in str(msg).lower():
                # Dhan's login limit: asking again only keeps the block on (28 Dec)
                raise BrokerError(f"Dhan login (PIN + TOTP) failed: {msg}")

    def login(self):
        if not self.creds.get("DHAN_CLIENT_ID"):
            raise BrokerError("Dhan client ID missing")
        self._load_cached_token()
        can_generate = bool(self.creds.get("DHAN_PIN") and self.creds.get("DHAN_TOTP_SECRET"))
        if self._use_known_token():
            self.connected = True
            self.account = str(self.creds.get("DHAN_CLIENT_ID"))
            return self.account
        if not self.creds.get("DHAN_ACCESS_TOKEN") and not can_generate:
            raise BrokerError("Dhan needs either PIN + TOTP secret, or an access token")
        try:
            if not self.creds.get("DHAN_ACCESS_TOKEN"):
                raise BrokerError("no token yet")
            self._req("GET", "/fundlimit")      # cheapest call that proves the token works
        except BrokerError:
            if not can_generate:
                raise
            self._new_token()                   # saved token missing or expired → log in again
            self._req("GET", "/fundlimit")
        self.connected = True
        self.account = str(self.creds.get("DHAN_CLIENT_ID"))
        return self.account

    # ── speed: warm-up, keep-alive and live order updates ───
    def warm(self):
        """Load the contract list now (not on the first order) and open the HTTPS connection."""
        self._load_index()
        return True

    def keepalive(self):
        """Cheap call that keeps the pooled HTTPS connection to Dhan open (no TLS handshake on the
        next order) and proves the token still works. Returns available funds (or None)."""
        return self.funds()

    def order_stream(self, on_update, stop, log=None):
        """Blocking: listen to Dhan's order-update WebSocket and call on_update(data) for every
        order alert. Reconnects until stop (a threading.Event) is set. Order state is always read
        back from the REST order book; this only says "something changed, look now"."""
        import json
        import time
        log = log or self.log
        try:
            import websocket
        except Exception:
            log("[ORDERS] Live order updates off (websocket-client not installed); polling only")
            return
        sslopt = None
        try:
            import certifi, ssl
            sslopt = {"cert_reqs": ssl.CERT_REQUIRED, "ca_certs": certifi.where()}
        except Exception:
            pass
        wait = 1.0
        while not stop.is_set():
            def on_open(ws):
                log("[ORDERS] Dhan live order updates: CONNECTED (fills are seen at once)")
                self._headers()                  # picks up a refreshed token
                ws.send(json.dumps({"LoginReq": {"MsgCode": 42,
                                                 "ClientId": str(self.creds.get("DHAN_CLIENT_ID", "")),
                                                 "Token": str(self.creds.get("DHAN_ACCESS_TOKEN", ""))},
                                    "UserType": "SELF"}))

            def on_message(ws, msg):
                try:
                    d = json.loads(msg)
                except Exception:
                    return
                if isinstance(d, dict) and d.get("Type") == "order_alert":
                    try:
                        on_update(d.get("Data") or {})
                    except Exception as e:
                        log(f"[ORDERS] order update handler: {e}")

            started = time.time()
            try:
                app = websocket.WebSocketApp(ORDER_WS_URL, on_open=on_open, on_message=on_message)
                self._order_ws = app
                app.run_forever(ping_interval=20, ping_timeout=10, sslopt=sslopt)
            except Exception as e:
                log(f"[ORDERS] order update feed: {type(e).__name__}: {e}")
            if stop.is_set():
                break
            log("[ORDERS] Dhan live order updates: DISCONNECTED, using the 0.5 s order check; reconnecting")
            wait = 1.0 if time.time() - started > 60 else min(wait * 2, 30.0)
            stop.wait(wait)

    def funds(self):
        d = self._req("GET", "/fundlimit")
        # Dhan spells it 'availabelBalance'; accept the correct spelling too
        return to_float(d.get("availabelBalance", d.get("availableBalance")), None)

    # ── market data ─────────────────────────────────────────
    def daily_candles(self, security_id, segment="NSE_FNO", instrument="OPTIDX", days=20, now=None):
        """Daily candles [(YYYY-MM-DD, open, high, low, close), ...] from Dhan's historical API
        (the exchange's official daily OHLC). Raises BrokerError with Dhan's message on failure."""
        now = now or datetime.now()
        body = {"securityId": str(security_id), "exchangeSegment": segment, "instrument": instrument,
                "expiryCode": 0, "oi": False,
                "fromDate": (now - timedelta(days=days)).strftime("%Y-%m-%d"),
                "toDate": (now + timedelta(days=1)).strftime("%Y-%m-%d")}     # toDate is exclusive
        import time
        for attempt in range(3):
            try:
                r = self._http.post(API + "/charts/historical", json=body, headers=self._headers(), timeout=15)
            except Exception as e:
                if attempt == 2:
                    raise BrokerError(f"Dhan historical network error: {type(e).__name__}")
                time.sleep(1.0)
                continue
            try:
                d = r.json() if r.content else {}
            except Exception:
                d = {}
            if not (200 <= r.status_code < 300):
                msg = d.get("errorMessage") or d.get("remarks") or r.text[:200]
                code = d.get("errorCode", r.status_code)
                if "DH-904" in str(code) or "DH-904" in str(msg):
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise BrokerError(f"Dhan historical error {code}: {msg}")
            ts, o, h, l, c = (d.get(k) or [] for k in ("timestamp", "open", "high", "low", "close"))
            ist = timezone(timedelta(hours=5, minutes=30))
            out = []
            for i in range(min(len(ts), len(o), len(h), len(l), len(c))):
                try:
                    day = datetime.fromtimestamp(float(ts[i]), ist).strftime("%Y-%m-%d")
                    out.append((day, float(o[i]), float(h[i]), float(l[i]), float(c[i])))
                except Exception:
                    continue
            return out
        return []

    def intraday_bars(self, security_id, day, segment="NSE_FNO", instrument="OPTIDX"):
        """One session's 1-minute candles [(datetime IST, open, high, low, close), ...],
        09:15-15:30 IST trades inclusive, oldest first. Raises BrokerError with Dhan's message on failure."""
        import time
        # fromDate must be 09:00:00 because Dhan historical/intraday treats fromDate as exclusive (> fromDate)
        # using 09:15:00 would drop the crucial 09:15:00 opening candle!
        mcx = segment == "MCX_COMM"          # MCX (Crude Oil) trades 09:00 to 23:30/23:55
        t_from, t_to = ("09:00", "23:59") if mcx else ("09:15", "15:30")
        body = {"securityId": str(security_id), "exchangeSegment": segment, "instrument": instrument,
                "interval": "1", "oi": False,
                "fromDate": f"{day} {'08:59' if mcx else '09:00'}:00", "toDate": f"{day} {'23:59' if mcx else '15:35'}:00"}
        for attempt in range(3):
            try:
                r = self._http.post(API + "/charts/intraday", json=body, headers=self._headers(), timeout=20)
            except Exception as e:
                if attempt == 2:
                    raise BrokerError(f"Dhan intraday network error: {type(e).__name__}")
                time.sleep(1.0)
                continue
            try:
                d = r.json() if r.content else {}
            except Exception:
                d = {}
            if not (200 <= r.status_code < 300):
                msg = d.get("errorMessage") or d.get("remarks") or r.text[:200]
                code = d.get("errorCode", r.status_code)
                if "DH-904" in str(code) or "DH-904" in str(msg):
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise BrokerError(f"Dhan intraday error {code}: {msg}")
            ts, o, h, l, c = (d.get(k) or [] for k in ("timestamp", "open", "high", "low", "close"))
            ist = timezone(timedelta(hours=5, minutes=30))
            bars = []
            for i in range(min(len(ts), len(o), len(h), len(l), len(c))):
                try:
                    t = datetime.fromtimestamp(float(ts[i]), ist)
                except Exception:
                    continue
                # Include full trading session 09:15:00 through 15:30:00
                if t.strftime("%Y-%m-%d") == day and t_from <= t.strftime("%H:%M") <= t_to:
                    bars.append((t, float(o[i]), float(h[i]), float(l[i]), float(c[i])))
            bars.sort()
            return bars
        return []

    def intraday_day_ohlc(self, security_id, day, segment="NSE_FNO", instrument="OPTIDX"):
        """One session's OHLC rebuilt from Dhan's 1-minute candles (09:15-15:30 IST trades only):
        (open, high, low, close, last_bar_time) or None when there is no data."""
        bars = self.intraday_bars(security_id, day, segment, instrument)
        if not bars:
            return None
        return (bars[0][1], max(b[2] for b in bars), min(b[3] for b in bars), bars[-1][4],
                bars[-1][0].strftime("%H:%M"))

    # ── instruments ─────────────────────────────────────────
    def _load_index(self):
        if self._index is not None:
            return
        fresh = False
        try:
            st = os.stat(self.cache_file)
            fresh = datetime.fromtimestamp(st.st_mtime).date() == datetime.now().date() and st.st_size > 1000
        except OSError:
            pass
        if not fresh:
            try:
                tmp = self.cache_file + ".tmp"
                with requests.get(SCRIP_URL, timeout=60, stream=True) as r:     # streamed: low memory
                    r.raise_for_status()
                    with open(tmp, "wb") as f:
                        for chunk in r.iter_content(1 << 16):
                            f.write(chunk)
                os.replace(tmp, self.cache_file)
            except Exception as e:
                if not os.path.exists(self.cache_file):
                    self.log(f"[DHAN] Instrument list download failed ({type(e).__name__}); using exchange tokens")
                    self._index = {}
                    return
                self.log("[DHAN] Instrument list download failed; using yesterday's copy")
        idx = {}
        keep = {x.strip().upper() for x in (os.getenv("PIVOT_KEEP_SYMBOLS", "") or "").split(",") if x.strip()}
        try:
            with open(self.cache_file, newline="", encoding="utf-8", errors="ignore") as f:
                rd = csv.reader(f)
                h = next(rd)
                c_inst = _col(h, "SEM_INSTRUMENT_NAME", "INSTRUMENT")
                c_id   = _col(h, "SEM_SMST_SECURITY_ID", "SECURITY_ID")
                c_sym  = _col(h, "SEM_TRADING_SYMBOL", "SYMBOL_NAME")
                c_und  = _col(h, "UNDERLYING_SYMBOL")
                c_exp  = _col(h, "SEM_EXPIRY_DATE", "SM_EXPIRY_DATE")
                c_stk  = _col(h, "SEM_STRIKE_PRICE", "STRIKE_PRICE")
                c_opt  = _col(h, "SEM_OPTION_TYPE", "OPTION_TYPE")
                c_lot  = _col(h, "SEM_LOT_UNITS", "LOT_SIZE")
                c_tick = _col(h, "SEM_TICK_SIZE", "TICK_SIZE")
                if min(c_inst, c_id, c_exp, c_stk, c_opt, c_lot) < 0 or (c_sym < 0 and c_und < 0):
                    raise ValueError("unexpected columns")
                for row in rd:
                    try:
                        if row[c_inst].strip() not in ("OPTIDX", "OPTFUT"):   # OPTFUT = MCX (Crude Oil) options
                            continue
                        und = (row[c_und] if c_und >= 0 else row[c_sym].split("-")[0]).strip().upper()
                        if keep and und not in keep:
                            continue
                        key = (und, row[c_exp].strip()[:10], round(float(row[c_stk]), 2), row[c_opt].strip().upper())
                        idx[key] = (row[c_id].strip(), int(float(row[c_lot])),
                                    dhan_tick(row[c_tick]) if c_tick >= 0 else 0.0)
                    except Exception:
                        continue
        except Exception as e:
            self.log(f"[DHAN] Could not read instrument list ({e}); using exchange tokens")
        self._index = idx
        self.log(f"[DHAN] Instrument list ready: {len(idx)} index / MCX options")

    def resolve(self, inst):
        self._load_index()
        out = dict(inst)
        out["segment"] = _SEG.get(inst.get("exchange", "NFO"), "NSE_FNO")
        sid = None
        try:
            exp = datetime.strptime(str(inst.get("expiry", "")).upper(), "%d%b%Y").strftime("%Y-%m-%d")
            hit = self._index.get((str(inst["symbol"]).upper(), exp, round(float(inst["strike"]), 2), inst["opt_type"]))
            if hit:
                sid, lot, tick = (tuple(hit) + (0.0,))[:3]
                if tick > 0:
                    if inst.get("tick") and abs(float(inst["tick"]) - tick) > 1e-9:
                        self.log(f"[DHAN] Price tick for {inst.get('tsym')}: Dhan {tick}, app {inst['tick']} — orders use Dhan's")
                    out["tick"] = tick       # the order price is rounded to the tick Dhan accepts
                if (inst.get("exchange") != "MCX" and inst.get("lot_size") and lot
                        and lot != int(inst["lot_size"])):
                    raise BrokerError(f"Dhan lot size {lot} differs from Angel {inst['lot_size']} for {inst.get('tsym')}")
        except BrokerError:
            raise
        except Exception:
            sid = None
        if not sid:
            # Dhan's F&O security ID is the exchange token, which the Angel instrument list already has
            if not inst.get("token"):
                raise BrokerError(f"No Dhan security ID for {inst.get('tsym')}")
            sid = str(inst["token"])
        out["inst_id"] = str(sid)
        return out

    # ── orders ──────────────────────────────────────────────
    def _body(self, inst, side, qty, order_type, price, trigger, product):
        cid = self.creds.get("DHAN_CLIENT_ID", "")
        b = {
            "transactionType": side,
            "exchangeSegment": inst["segment"],
            "productType": _PRODUCT.get(product, "INTRADAY"),
            "orderType": _TYPE[order_type],
            "validity": "DAY",
            "securityId": str(inst["inst_id"]),
            "quantity": int(qty),
            "disclosedQuantity": 0,
            "price": tick_round(price, inst_tick(inst)) if order_type not in ("MARKET", "SL-M") else 0,
            "triggerPrice": tick_round(trigger, inst_tick(inst)) if order_type in ("SL", "SL-M") else 0,
            "afterMarketOrder": False,
        }
        if cid:
            b["dhanClientId"] = str(cid)
        return b

    def place(self, inst, side, qty, order_type, price=0.0, trigger=0.0, product="INTRADAY", tag=""):
        b = self._body(inst, side, qty, order_type, price, trigger, product)
        if tag:
            b["correlationId"] = tag
        d = self._req("POST", "/orders", b)
        oid = str(d.get("orderId", ""))
        if not oid:
            raise BrokerError(f"Dhan returned no order ID: {d}")
        if str(d.get("orderStatus", "")).upper() == "REJECTED":
            raise BrokerError(f"Dhan rejected the order {oid}")
        return oid

    def modify(self, order_id, inst, side, qty, order_type, price=0.0, trigger=0.0, product="INTRADAY", tag=""):
        cid = self.creds.get("DHAN_CLIENT_ID", "")
        b = {
            "orderId": str(order_id),
            "orderType": _TYPE[order_type],
            "quantity": int(qty),
            "price": tick_round(price, inst_tick(inst)) if order_type != "MARKET" else 0,
            "triggerPrice": tick_round(trigger, inst_tick(inst)) if order_type == "SL" else 0,
            "disclosedQuantity": 0,
            "validity": "DAY",
        }
        if cid:
            b["dhanClientId"] = str(cid)
        self._req("PUT", f"/orders/{order_id}", b)

    def cancel(self, order_id, inst=None, tag=""):
        self._req("DELETE", f"/orders/{order_id}")

    def orders(self):
        d = self._req("GET", "/orders")
        rows = d if isinstance(d, list) else (d.get("data") or [])
        out = {}
        for o in rows:
            st = str(o.get("orderStatus", "")).upper()
            if st == "TRADED":
                s = FILLED
            elif st in ("REJECTED", "EXPIRED"):
                s = REJECTED
            elif st == "CANCELLED":
                s = CANCELLED
            else:
                s = PENDING
            oid = str(o.get("orderId", ""))
            out[oid] = OrderStatus(oid, s, to_float(o.get("averageTradedPrice")), o.get("filledQty", 0),
                                   o.get("omsErrorDescription", ""), o.get("correlationId", ""))
        return out

    def positions(self):
        d = self._req("GET", "/positions")
        rows = d if isinstance(d, list) else (d.get("data") or [])
        out = {}
        for p in rows:
            q = int(to_float(p.get("netQty"), 0))
            if q:
                out[str(p.get("securityId"))] = q
        return out
