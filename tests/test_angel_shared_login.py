"""One Angel One login for every engine on the computer (29 Dec): the first engine logs in and saves
the session; the others (each its own process, so each its own Session) use it instead of logging in
again. A refused session logs in again once and saves the new one; an engine whose session was
refused picks up a newer one another engine already made. Made-up SmartConnect, no network.
Run: python3 tests/test_angel_shared_login.py"""
import sys, os, types, importlib.util, json, stat, tempfile, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import headless_tk
headless_tk.install()
os.environ["ANGEL_SHARED_LOGIN"] = "1"      # run_tests.py switches it off for every other test
_src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "Options-angel_live-ok.py")


def engine():
    """A fresh engine process: its own copy of the app module (own Session)."""
    spec = importlib.util.spec_from_file_location(f"app_{time.time_ns()}", _src)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


LOG = {"logins": 0, "profiles": 0}
VALID = set()


REFUSE = {"on": False}


class FakeSmart:
    def __init__(self, api_key=None):
        self.api_key, self.jwt = api_key, None

    def generateSession(self, client, mpin, totp):
        LOG["logins"] += 1
        if REFUSE["on"]:
            return {"status": False, "errorcode": "AG8004", "message": "Invalid API Key", "data": None}
        jwt = f"jwt{LOG['logins']}"
        VALID.add(jwt)
        self.jwt = jwt
        return {"status": True, "data": {"jwtToken": "Bearer " + jwt, "refreshToken": "r" + jwt, "feedToken": "f" + jwt}}

    def getfeedToken(self):
        return "f" + self.jwt

    def setAccessToken(self, t): self.jwt = t
    def setRefreshToken(self, t): pass
    def setFeedToken(self, t): pass
    def setUserId(self, t): pass

    def getProfile(self, refresh):
        LOG["profiles"] += 1
        return {"status": self.jwt in VALID, "data": {}}


fails = []
def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        fails.append(what)


d = tempfile.mkdtemp()
SHARED = os.path.join(d, ".angel_session.json")
REFUSED = os.path.join(d, ".angel_refused.json")


def prep(m):
    m.SmartConnect = FakeSmart
    m.CLIENT_ID, m.API_KEY, m.MPIN, m.TOTP_SECRET = "C1", "KEY1234", "0000", "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
    m.Session.SHARED_FILE = SHARED
    m.Session.REFUSED_FILE = REFUSED
    return m


nifty, crude, sensex = prep(engine()), prep(engine()), prep(engine())

nifty.Session.login()
check(LOG["logins"] == 1 and nifty.Session.auth_token == "Bearer jwt1", "first engine logs in")
check(os.path.isfile(SHARED) and json.load(open(SHARED))["jwt"] == "jwt1", "its session is saved for the others")
if os.name == "posix":
    check(stat.S_IMODE(os.stat(SHARED).st_mode) == 0o600, "saved session readable by this user only")

crude.Session.login(); sensex.Session.login()
check(LOG["logins"] == 1, "Crude and SENSEX use that login: no second or third Angel login")
check(crude.Session.auth_token == "Bearer jwt1" and crude.Session.feed_token == "fjwt1"
      and crude.Session.obj.jwt == "jwt1", "same token, feed token and session in the other engines")

# Angel refuses the session (overnight, or logged out): the first engine to notice logs in again
VALID.discard("jwt1")
crude.Session.login()
check(LOG["logins"] == 2 and crude.Session.auth_token == "Bearer jwt2", "refused session: one fresh login")
check(json.load(open(SHARED))["jwt"] == "jwt2", "the new session is saved")
sensex.Session.login()             # SENSEX notices too: Crude already logged in again
check(LOG["logins"] == 2 and sensex.Session.auth_token == "Bearer jwt2", "the next engine uses the new one, no extra login")
nifty.Session.login()
check(LOG["logins"] == 2 and nifty.Session.auth_token == "Bearer jwt2", "and so does NIFTY")

# the saved session is the one just refused (nobody made a newer one): log in, don't loop on it
VALID.discard("jwt2")
nifty.Session.login()
check(LOG["logins"] == 3 and nifty.Session.auth_token == "Bearer jwt3", "own refused session: logs in again")

# not used: another account, another API key, yesterday's, or switched off
for what, change in (("another client ID", {"client_id": "C2"}), ("another API key", {"api_key_tail": "9999"}),
                     ("yesterday's session", {"saved_at": time.time() - 86400}), ("older than 8 hours", {"saved_at": time.time() - 9 * 3600})):
    s = json.load(open(SHARED)); s.update(change); s["jwt"] = "jwt3"; json.dump(s, open(SHARED, "w"))
    e = prep(engine()); n0 = LOG["logins"]
    e.Session.login()
    check(LOG["logins"] == n0 + 1, f"{what}: logs in itself")
os.environ["ANGEL_SHARED_LOGIN"] = "0"
e = prep(engine()); n0 = LOG["logins"]
e.Session.login()
check(LOG["logins"] == n0 + 1, "ANGEL_SHARED_LOGIN=0: every engine logs in itself (as before)")
os.environ["ANGEL_SHARED_LOGIN"] = "1"

# a broken or missing file never stops the login
open(SHARED, "w").write("{not json")
e = prep(engine()); n0 = LOG["logins"]
e.Session.login()
check(LOG["logins"] == n0 + 1 and e.Session.auth_token, "unreadable file: normal login")

# Angel refuses the login itself (AG8004, as on 29 Dec): asked once, then every engine waits 5 min
os.remove(SHARED)
REFUSE["on"] = True
engines = [prep(engine()) for _ in range(4)]
n0 = LOG["logins"]
errs = []
for e in engines:
    for _ in range(3):                        # each engine retrying (feed reconnect, strike mapper)
        try:
            e.Session.login()
        except Exception as ex:
            errs.append(str(ex))
check(LOG["logins"] == n0 + 1, f"refused login: Angel asked once for 4 engines x 3 tries ({LOG['logins'] - n0})")
check(len(errs) == 12 and "Dhan carries on" in errs[-1], "every try fails fast with the reason (callers go on with Dhan)")
s = json.load(open(REFUSED)); s["at"] = time.time() - 301; json.dump(s, open(REFUSED, "w"))
try:
    engines[0].Session.login()
except Exception:
    pass
check(LOG["logins"] == n0 + 2, "after 5 minutes: one new try")
e = prep(engine()); e.API_KEY = "NEWKEY99"
try:
    e.Session.login()
except Exception:
    pass
check(LOG["logins"] == n0 + 3, "a new API key in .env is tried at once")
REFUSE["on"] = False
s = json.load(open(REFUSED)); s["at"] = time.time() - 301; json.dump(s, open(REFUSED, "w"))
engines[1].Session.login()
check(engines[1].Session.auth_token and not os.path.exists(REFUSED), "a login that works clears the pause")

# a refused login leaves no session behind (AJ, 1 Jan: a tokenless SmartConnect stayed in Session.obj,
# so every candle call got AG8003 "Token missing" and no new login was ever tried)
REFUSE["on"] = True
s = json.load(open(REFUSED)) if os.path.exists(REFUSED) else None
if os.path.exists(REFUSED): os.remove(REFUSED)
if os.path.exists(SHARED): os.remove(SHARED)
e = prep(engine())
try:
    e.Session.login()
except Exception:
    pass
check(e.Session.obj is None, "refused login: Session.obj stays empty, so the next call logs in again")
REFUSE["on"] = False
os.remove(REFUSED)
e.Session.login()
check(e.Session.obj is not None and e.Session.obj.jwt and e.Session.auth_token, "the next login fills it")

# the dashboard starts with Angel refused: glass_server's angel_login reports it and keeps going
import glass_server
REFUSE["on"] = True
os.remove(SHARED) if os.path.exists(SHARED) else None
e = prep(engine())
import threading as _th
_orig = _th.Thread.start
_th.Thread.start = lambda self: None          # don't leave the 60 s retry thread running
try:
    ok = glass_server.angel_login(e)
finally:
    _th.Thread.start = _orig
check(ok is False, "dashboard start with Angel refused: no crash, Dhan-only from there")
REFUSE["on"] = False

print(f"\n{'ALL PASS' if not fails else str(len(fails)) + ' FAILED'}")
sys.exit(1 if fails else 0)
