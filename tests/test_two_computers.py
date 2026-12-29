"""Either computer can take the Dhan login (AJ, 29 Dec: "anyone can generate orders, not depend on the
Mac"). Dhan keeps only the newest token, so two copies logging in in turn cancelled each other and got
the account blocked. Now: the computer where START, Generate or Take over is pressed holds the login;
the other one sees its token cancelled by a login elsewhere and steps aside (no new login), says so,
warns about open LIVE trades, and Take over brings Dhan back to it. An expired token (a day old) is
still renewed as always. Run: python3 tests/test_two_computers.py"""
import json, os, sys, tempfile, time, types
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
TD = tempfile.mkdtemp()
os.environ["PIVOT_TOKEN_DIR"] = TD
import brokers.dhan as bd  # noqa: E402
import glass_dashboard as gd  # noqa: E402

fails = []


def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok:
        fails.append(msg)


class Resp:
    def __init__(s, code, text): s.status_code, s.text, s.content = code, text, text.encode()
    def json(s): return json.loads(s.text)


def adapter(token_age_s=None):
    ad = bd.DhanAdapter({"DHAN_CLIENT_ID": "x", "DHAN_ACCESS_TOKEN": "tok", "DHAN_PIN": "1", "DHAN_TOTP_SECRET": "JBSWY3DPEHPK3PXP"},
                        log=lambda *a: None, cache_dir=TD)
    if token_age_s is not None:
        open(ad.token_file, "w").write("tok")
        t = time.time() - token_age_s
        os.utime(ad.token_file, (t, t))
    cur = open(ad.token_file).read() if os.path.exists(ad.token_file) else "tok"
    ad.creds["DHAN_ACCESS_TOKEN"] = cur
    ad._load_cached_token = lambda: ad.creds.update(DHAN_ACCESS_TOKEN=cur)        # no newer token on this computer
    ad._last_login_try = lambda: 0.0
    ad.new_tokens = []

    def new_token():
        ad.new_tokens.append(1)
        ad.creds["DHAN_ACCESS_TOKEN"] = "fresh"
        open(ad.token_file, "w").write("fresh")      # as _persist_token does
    ad._new_token = new_token
    ad._http = types.SimpleNamespace(request=lambda *a, **k: Resp(200, "{}"))
    return ad


refused = Resp(401, '{"errorCode":"DH-906","errorMessage":"Invalid Token"}')
for f in (".dhan_claim", ".dhan_aside", ".dhan_cancel_at"):
    try:
        os.remove(os.path.join(TD, f))
    except OSError:
        pass

# 1. token made 9 minutes ago, cancelled by a login elsewhere: the first time one new login (as before,
#    also a single computer whose token Dhan dropped); cancelled again within 30 minutes: step aside
ad = adapter(9 * 60)
ad._recover_token("GET", "/fundlimit", None, refused)
check(ad.new_tokens == [1] and not bd.dhan_login_state(TD)["aside"], "first cancel: one new login, no step aside")
time.sleep(0.05)
ad = adapter()                       # the new token made here is cancelled too
ad._recover_token("GET", "/fundlimit", None, refused)
check(not ad.new_tokens, "cancelled again within 30 minutes: no new Dhan login here (no login fight)")
check(bd.dhan_login_state(TD)["aside"], "this computer stepped aside")
check("stepped aside" in ad._token_note and "Take over" in ad._token_note, "the note says so and names Take over")
try:
    bd.DhanAdapter._new_token(ad)
    check(False, "a PIN + TOTP login while aside is refused")
except bd.BrokerError as e:
    check("stepped aside" in str(e), "a PIN + TOTP login while aside is refused")
ad2 = adapter(9 * 60)
ad2._recover_token("GET", "/fundlimit", None, refused)
check(not ad2.new_tokens, "every other engine on this computer stays aside too (shared state)")

# 2. Take over / START / Generate here: the next refused token is replaced by a new login, once
bd.claim_dhan_login(TD, "Take over")
check(not bd.dhan_login_state(TD)["aside"], "Take over ends the stepped-aside state")
ad = adapter(9 * 60)
ad._recover_token("GET", "/fundlimit", None, refused)
check(ad.new_tokens == [1], "after Take over here: a new Dhan login is made")
# the other computer takes it back later (token here newer than the claim): step aside again, no fight
time.sleep(0.05)
ad = adapter()                       # the token this computer just made (newer than the claim)
ad._recover_token("GET", "/fundlimit", None, refused)
check(not ad.new_tokens and bd.dhan_login_state(TD)["aside"], "taken back by the other computer: this one steps aside again")

# 3. a token a day old is simply expired: renewed as always
bd.claim_dhan_login(TD, "reset")
os.remove(os.path.join(TD, ".dhan_claim"))
ad = adapter(23 * 3600)
ad._recover_token("GET", "/fundlimit", None, refused)
check(ad.new_tokens == [1] and not bd.dhan_login_state(TD)["aside"], "expired token (a day old): renewed, no step aside")

# 4. the dashboard: START claims, the 09:00 start by itself does not; status and warning; Take over
for f in (".dhan_claim", ".dhan_aside", ".dhan_cancel_at"):
    try:
        os.remove(os.path.join(TD, f))
    except OSError:
        pass
gd.start_peers = lambda: None
gd.keep_peers_running = lambda d: None
dash = gd.GlassDashboard.__new__(gd.GlassDashboard)
dash._start_here = lambda: {"ok": True}
dash.user_stopped = False
dash.start({"only": True, "auto": True})
check(not bd.dhan_login_state(TD)["claim"], "the start by itself at 09:00 does not take the login")
dash.start({})
check(bd.dhan_login_state(TD)["claim"] > 0, "START pressed here takes the login")
bd.step_aside(TD)
eng = types.SimpleNamespace(test_mode=False, positions={"a": {"state": "OPEN"}, "b": {"state": "CLOSED"}})
dash.m = types.SimpleNamespace(live_order_manager=types.SimpleNamespace(engine=eng), _DHAN_DATA={"ad": object()})
stt = dash.dhan_login_status()
check(stt["aside"] and "another computer" in stt["message"] and stt.get("live_open") == 1 and "LIVE" in stt.get("warning", ""),
      "status: stepped aside, with a warning for the 1 open LIVE trade")
eng.test_mode = True
check(not dash.dhan_login_status().get("warning"), "TEST mode: no LIVE warning")
r = dash.dhan_take_over({})
check(r["ok"] and not bd.dhan_login_state(TD)["aside"] and dash.m._DHAN_DATA["ad"] is None,
      "Take over: aside ends and the market-data login is made again")
check("Take over" in gd.plain_data_reason("Dhan: Dhan login failed: ... this computer stepped aside. Press Take over"),
      "Generate's reason names Take over when this computer stands aside")

print("\nALL PASSED" if not fails else f"\n{len(fails)} FAILED")
sys.exit(1 if fails else 0)
