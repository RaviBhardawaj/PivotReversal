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

# D: login keeps failing -> error raised, no endless loop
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
print("DHAN TOKEN SHARE TESTS PASSED")
