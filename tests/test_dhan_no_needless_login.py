"""A Dhan call refused while the same token still works for the account (a data-plan or permission
refusal) must not make a new PIN + TOTP login: that would cancel the good token for every engine on
the Mac (AJ, 29 Dec). A token that is really refused still gets one new login.
Run: python3 tests/test_dhan_no_needless_login.py"""
import os, sys, tempfile, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
TD = tempfile.mkdtemp()
os.environ["PIVOT_TOKEN_DIR"] = TD
import brokers.dhan as bd  # noqa: E402

fails = []


def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok:
        fails.append(msg)


class R:
    def __init__(s, code, text=""): s.status_code, s.text, s.content = code, text, text.encode()
    def json(s): return {}


def adapter(fund_ok):
    ad = bd.DhanAdapter({"DHAN_CLIENT_ID": "1", "DHAN_ACCESS_TOKEN": "tok", "DHAN_PIN": "1", "DHAN_TOTP_SECRET": "JBSWY3DPEHPK3PXP"},
                        log=lambda *a: None, cache_dir=TD)
    open(ad.token_file, "w").write("tok")
    t = time.time() - 3600
    os.utime(ad.token_file, (t, t))
    for f in (".dhan_login_at", ".dhan_cancel_at", ".dhan_aside", ".dhan_claim"):
        try:
            os.remove(os.path.join(TD, f))
        except OSError:
            pass
    ad.logins = []
    ad._new_token = lambda: (ad.logins.append(1), ad._persist_token("tok2"))

    class H:
        def request(s, m, url, **k):
            if url.endswith("/fundlimit"):
                return R(200, "{}") if fund_ok else R(401, '{"errorCode":"DH-906"}')
            return R(401, '{"errorCode":"DH-906"}')
    ad._http = H()
    return ad


ad = adapter(fund_ok=True)
ad._recover_token("POST", "/charts/intraday", {}, R(401, '{"errorCode":"DH-906"}'))
check(not ad.logins, "charts refused but the token works on /fundlimit: no new login")
check("not a login problem" in ad._token_note, "the note says it is not a login problem")
ad = adapter(fund_ok=False)
ad._recover_token("POST", "/charts/intraday", {}, R(401, '{"errorCode":"DH-906"}'))
check(ad.logins == [1], "token refused everywhere: one new login")
print("\nALL PASSED" if not fails else f"\n{len(fails)} FAILED")
sys.exit(1 if fails else 0)
