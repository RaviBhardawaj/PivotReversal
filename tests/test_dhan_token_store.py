"""The cloud server keeps its Dhan session in the database: a restart reuses a working token
(saved file, cloud store or .env) before any PIN + TOTP login, and "Too many attempts" stops the
login at once (28 Dec). Run: python3 tests/test_dhan_token_store.py"""
import os, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from brokers import dhan
from brokers.dhan import DhanAdapter, BrokerError

class Store:
    def __init__(s, v): s.v, s.puts = v, []
    def get(s): return s.v
    def put(s, t): s.puts.append(t); s.v = t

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

# 1. fresh container (no file), the cloud store has a working token: no new login
DhanAdapter._shared_token = ""
DhanAdapter.token_store = Store("cloudtok")
ad = make("cloudtok")
ad.login()
assert calls["new"] == 0 and ad.creds["DHAN_ACCESS_TOKEN"] == "cloudtok", (calls, ad.creds)

# 2. the stored token expired: one PIN + TOTP login, and the new token goes to the store
for f in os.listdir(d):
    os.remove(os.path.join(d, f))
DhanAdapter._shared_token = ""
st = Store("old")
DhanAdapter.token_store = st
ad = make("fresh")
ad.login()
assert calls["new"] == 1 and st.v == "fresh", (calls, st.v)

# 3. an access token set by hand in .env works even when the store holds an old one
for f in os.listdir(d):
    os.remove(os.path.join(d, f))
DhanAdapter._shared_token = ""
DhanAdapter.token_store = Store("old")
os.environ["DHAN_ACCESS_TOKEN"] = "manual"
ad = make("manual")
ad.login()
assert calls["new"] == 1 and DhanAdapter.token_store.v == "manual", (calls, DhanAdapter.token_store.v)
os.environ.pop("DHAN_ACCESS_TOKEN", None)
DhanAdapter.token_store = None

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
print("PASS Dhan session kept through restarts; no repeated logins")
