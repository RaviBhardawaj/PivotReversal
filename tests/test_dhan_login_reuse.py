"""Dhan login reuses a working token (saved file or .env) before any PIN + TOTP login, and
"Too many attempts" stops the login at once (28 Dec). Run: python3 tests/test_dhan_login_reuse.py"""
import os, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from brokers import dhan
from brokers.dhan import DhanAdapter, BrokerError

d = tempfile.mkdtemp()
os.environ["PIVOT_TOKEN_DIR"] = d
os.environ.pop("DHAN_ACCESS_TOKEN", None)
calls = {"new": 0}
def make(good):
    ad = DhanAdapter({"DHAN_CLIENT_ID": "1", "DHAN_PIN": "1234", "DHAN_TOTP_SECRET": "JBSWY3DPEHPK3PXP"}, log=lambda *a: None, cache_dir=d)
    def req(method, path, body=None, retries=3):
        if ad.creds.get("DHAN_ACCESS_TOKEN") != good:
            raise BrokerError("bad token")
        return {}
    ad._req = req
    def new():
        calls["new"] += 1
        ad._persist_token(good)
    ad._new_token = new
    return ad

# 1. a saved token that still works: no new login
DhanAdapter._shared_token = ""
with open(os.path.join(d, ".dhan_token"), "w") as f:
    f.write("savedtok")
ad = make("savedtok")
ad.login()
assert calls["new"] == 0 and ad.creds["DHAN_ACCESS_TOKEN"] == "savedtok", (calls, ad.creds)

# 2. the saved token expired, an access token set by hand in .env works: still no new login
DhanAdapter._shared_token = ""
os.environ["DHAN_ACCESS_TOKEN"] = "manual"
ad = make("manual")
ad.login()
assert calls["new"] == 0 and ad.creds["DHAN_ACCESS_TOKEN"] == "manual", (calls, ad.creds)
os.environ.pop("DHAN_ACCESS_TOKEN", None)

# 3. nothing works: one PIN + TOTP login
for f in os.listdir(d):
    os.remove(os.path.join(d, f))
DhanAdapter._shared_token = ""
ad = make("fresh")
ad.login()
assert calls["new"] == 1 and ad.creds["DHAN_ACCESS_TOKEN"] == "fresh", (calls, ad.creds)

# 4. "Too many attempts": one request, then stop
class R:
    status_code = 200
    def json(s): return {"message": "Too many attempts. Please try again after sometime."}
n = {"post": 0}
orig = dhan.requests.post
def fake_post(url, *a, **k):
    if url == dhan.AUTH_URL:
        n["post"] += 1
        return R()
    return orig(url, *a, **k)
dhan.requests.post = fake_post
os.environ["PIVOT_TOKEN_DIR"] = tempfile.mkdtemp()      # no fresh token file: straight to the login
ad = DhanAdapter({"DHAN_CLIENT_ID": "1", "DHAN_PIN": "1234", "DHAN_TOTP_SECRET": "JBSWY3DPEHPK3PXP"}, log=lambda *a: None, cache_dir=os.environ["PIVOT_TOKEN_DIR"])
def no_net(*a, **k):
    raise BrokerError("no network in this test")
ad._req = no_net
try:
    ad._new_token()
    raise SystemExit("expected a login error")
except BrokerError as e:
    assert "Too many" in str(e) and n["post"] == 1, (str(e), n)
finally:
    dhan.requests.post = orig
print("PASS Dhan login reuses a working token; no repeated logins")
