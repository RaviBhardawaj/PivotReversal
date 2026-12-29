"""Dhan token shared by the NIFTY and Crude engines; DH-906 recovers by itself.
Run: python3 tests/test_dhan_token_share.py"""
import os, sys, tempfile, json
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from brokers.dhan import DhanAdapter


class R:
    def __init__(self, code, body):
        self.status_code, self._b = code, body
        self.text = json.dumps(body)
        self.content = self.text.encode()

    def json(self):
        return self._b


class H:
    def __init__(self, good):
        self.good, self.seen = good, []

    def request(self, method, url, json=None, headers=None, timeout=None):
        tok = headers["access-token"]
        self.seen.append(tok)
        if tok == self.good:
            return R(200, {"availabelBalance": 5})
        return R(400, {"errorCode": "DH-906", "errorMessage": "Invalid Token"})


root = tempfile.mkdtemp()
crude = os.path.join(root, "instances", "CRUDEOIL")
os.makedirs(crude)
os.environ["PIVOT_TOKEN_DIR"] = root
creds = {"DHAN_CLIENT_ID": "1", "DHAN_PIN": "1234", "DHAN_TOTP_SECRET": "JBSWY3DPEHPK3PXP", "DHAN_ACCESS_TOKEN": ""}

# A: the Crude engine's adapter keeps its token in the app folder, not instances/CRUDEOIL
a = DhanAdapter(dict(creds), log=lambda *x: None, cache_dir=crude)
assert a.token_file == os.path.join(root, ".dhan_token"), a.token_file
print("A token file shared by both engines: OK")

# B: DH-906 and another process already saved a new token -> it is used, no new login
DhanAdapter._shared_token = ""
open(os.path.join(root, ".dhan_token"), "w").write("OLD")
b = DhanAdapter(dict(creds), log=lambda *x: None, cache_dir=crude)
b._http = H("NEW")
calls = []
b._new_token = lambda: calls.append(1)
orig = b._load_cached_token
def load_then_newer():
    orig()
    if b._http.seen:      # after the refused call the other engine has written its token
        open(os.path.join(root, ".dhan_token"), "w").write("NEW")
        DhanAdapter._shared_token = ""
        orig()
b._load_cached_token = load_then_newer
assert b._req("GET", "/fundlimit") == {"availabelBalance": 5}
assert calls == [], calls
print("B DH-906: token saved by the other engine is used, no new login: OK")

# C: DH-906 and no newer token -> one new login, then the call succeeds
DhanAdapter._shared_token = ""
open(os.path.join(root, ".dhan_token"), "w").write("STALE")
c = DhanAdapter(dict(creds), log=lambda *x: None, cache_dir=crude)
c._http = H("FRESH")
c._new_token = lambda: c._persist_token("FRESH")
assert c._req("GET", "/fundlimit") == {"availabelBalance": 5}
assert open(os.path.join(root, ".dhan_token")).read() == "FRESH"
print("C DH-906: new token made once and saved for both engines: OK")

# D: login keeps failing -> error raised, no endless loop (a fresh case: no earlier cancel on record,
#    which would count as a second computer logging in and make this one step aside)
for _f in (".dhan_cancel_at", ".dhan_aside"):
    try:
        os.remove(os.path.join(root, _f))
    except OSError:
        pass
DhanAdapter._shared_token = ""
open(os.path.join(root, ".dhan_token"), "w").write("STALE")
d = DhanAdapter(dict(creds), log=lambda *x: None, cache_dir=crude)
d._http = H("NEVER")
n = []
d._new_token = lambda: n.append(1)
try:
    d._req("GET", "/fundlimit")
    raise AssertionError("should fail")
except Exception as e:
    assert "DH-906" in str(e), e
assert len(n) <= 3, n
print("D token never accepted: error, no loop: OK")

# E: refused login -> logged, error says why, and no second login inside 2 minutes
for _f in (".dhan_cancel_at", ".dhan_aside"):        # a fresh case, as in D
    try:
        os.remove(os.path.join(root, _f))
    except OSError:
        pass
DhanAdapter._shared_token = ""
open(os.path.join(root, ".dhan_token"), "w").write("STALE")
logs = []
e = DhanAdapter(dict(creds), log=logs.append, cache_dir=crude)
e._http = H("NEVER")
tries = []
def refuse():
    tries.append(1)
    raise RuntimeError("Dhan login (PIN + TOTP) failed: Invalid TOTP")
e._new_token = refuse
for _ in range(3):          # three keep-alives in a row
    try:
        e.funds()
    except Exception as ex:
        err = str(ex)
assert len(tries) == 1, tries
assert "Invalid TOTP" in " ".join(logs) and "next try" in err, (logs, err)
print("E refused login: logged, reason in the error, one try per 2 min: OK")

# F: after the pause it tries again by itself and recovers
e._relogin_at -= DhanAdapter.RELOGIN_PAUSE_S + 1
e._http = H("GOOD")
e._new_token = lambda: e._persist_token("GOOD")
assert e.funds() == 5
assert any("New token saved" in l for l in logs), logs
print("F after the pause a new token is made and the call works: OK")

# G: a token this PC made minutes ago gets cancelled -> says another login did it
for _f in (".dhan_cancel_at", ".dhan_aside"):        # a fresh case (a first cancel), as in D
    try:
        os.remove(os.path.join(root, _f))
    except OSError:
        pass
DhanAdapter._shared_token = ""
open(os.path.join(root, ".dhan_token"), "w").write("MINE")
logs2 = []
g = DhanAdapter(dict(creds), log=logs2.append, cache_dir=crude)
g._http = H("OTHER")
g._new_token = lambda: g._persist_token("OTHER")
assert g.funds() == 5
assert any("another computer" in l for l in logs2), logs2
print("G token cancelled by another login: log names the other computer: OK")
# H: one PIN + TOTP login at a time for every adapter on the PC (NIFTY, Crude, orders)
h1 = DhanAdapter(dict(creds), log=lambda *x: None, cache_dir=root)
h2 = DhanAdapter(dict(creds), log=lambda *x: None, cache_dir=crude)
assert h1._claim_login() == 0, "first login allowed"
w = h2._claim_login()
assert 0 < w <= DhanAdapter.RELOGIN_PAUSE_S, w
# and the second one's real login path uses the saved token instead of asking Dhan again
DhanAdapter._shared_token = ""
open(os.path.join(root, ".dhan_token"), "w").write("SAVED")
h2._http = H("SAVED")
import requests as _rq
_posts = []
_orig_post = _rq.post
_rq.post = lambda *a, **k: _posts.append(a) or (_ for _ in ()).throw(AssertionError("no login expected"))
try:
    h2._new_token()
finally:
    _rq.post = _orig_post
assert _posts == [], _posts
# and a refused token in another adapter waits for the same window
h3 = DhanAdapter(dict(creds), log=lambda *x: None, cache_dir=crude)
h3._http = H("NEVER")
t3 = []
h3._new_token = lambda: t3.append(1)
try:
    h3.funds()
except Exception as ex:
    assert "next try" in str(ex), ex
assert t3 == [], t3
print("H one login at a time for every engine on this PC: OK")
print("DHAN TOKEN SHARE TESTS PASSED")
