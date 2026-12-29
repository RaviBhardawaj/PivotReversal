"""Keep keys and tokens out of the logs (AJ, 29 Dec: the SmartAPI library printed the Angel API key in
its error lines, "Headers: {... 'X-PrivateKey': '<key>' ...}").

    import log_redact; log_redact.install()

Adds a filter to the SmartAPI library's logger (logzero) and the root logger that replaces the API
key, the JWT / access tokens and the values of the secret keys in .env with "***" before a line is
printed or written to a log file. print() output of the app itself is not changed (it never prints them).
"""
import logging
import os
import re

SECRET_ENV = ("ANGEL_API_KEY", "ANGEL_PIN", "ANGEL_PASSWORD", "ANGEL_TOTP_SECRET", "ANGEL_TOTP", "ANGEL_MPIN",
              "DHAN_ACCESS_TOKEN", "DHAN_PIN", "DHAN_TOTP_SECRET", "XTS_API_KEY", "XTS_API_SECRET", "XTS_SECRET")
_PATTERNS = [
    re.compile(r"""(['"]?(?:X-PrivateKey|x-privatekey|api_key|apikey|access-token|accessToken|jwtToken|"""
               r"""refreshToken|feedToken|password|totp|pin)['"]?\s*[:=]\s*['"]?)([^'",}\s]+)""", re.I),
    re.compile(r"(Bearer\s+)([A-Za-z0-9._\-]+)"),
]


def redact(text: str) -> str:
    s = str(text)
    for p in _PATTERNS:
        s = p.sub(lambda m: m.group(1) + "***", s)
    for k in SECRET_ENV:
        v = (os.getenv(k) or "").strip()
        if len(v) >= 4 and v in s:
            s = s.replace(v, "***")
    return s


class RedactFilter(logging.Filter):
    def filter(self, record):
        try:
            msg = record.getMessage()
            clean = redact(msg)
            if clean != msg:
                record.msg, record.args = clean, ()
        except Exception:
            pass
        return True


_ON = {"done": False}


def install():
    if _ON["done"]:
        return
    _ON["done"] = True
    f = RedactFilter()
    for name in ("logzero_default", ""):
        lg = logging.getLogger(name)
        lg.addFilter(f)
        for h in lg.handlers:
            h.addFilter(f)
    try:
        import logzero
        logzero.logger.addFilter(f)
        for h in logzero.logger.handlers:
            h.addFilter(f)
    except Exception:
        pass
