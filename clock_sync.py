"""TOTP codes that still work when the PC clock is off.

Angel One and Dhan refuse a TOTP made with a clock more than ~30 s off ("Invalid TOTP"). New PCs
(Windows especially) often run a minute or more off. totp_now() measures the offset once against
the broker's own server clock (the HTTP Date header) and makes the code for the server's time.
"""
import time
from email.utils import parsedate_to_datetime

import pyotp

_STATE = {"offset": 0.0, "at": 0.0}
_HOSTS = ("https://apiconnect.angelone.in", "https://api.dhan.co")


def clock_offset(max_age=600):
    """Seconds to add to this PC's clock to get the brokers' time (0 if it can't be measured)."""
    if time.time() - _STATE["at"] < max_age:
        return _STATE["offset"]
    import requests
    for url in _HOSTS:
        try:
            t0 = time.time()
            r = requests.head(url, timeout=5)
            t1 = time.time()
            server = parsedate_to_datetime(r.headers["Date"]).timestamp()
            off = server - (t0 + t1) / 2
            _STATE.update(offset=off if abs(off) > 2 else 0.0, at=time.time())   # Date has 1 s resolution
            if abs(off) > 15:
                print(f"   [CLOCK] This PC's clock is {-off:+.0f} s off the broker's; TOTP codes use the broker's time. "
                      "Turn on 'Set time automatically' in the PC's date & time settings.")
            return _STATE["offset"]
        except Exception:
            continue
    _STATE["at"] = time.time() - max_age + 60      # retry in a minute
    return _STATE["offset"]


def totp_now(secret):
    s = str(secret or "").strip().strip('"').strip("'").upper()
    for ch in (" ", "\t", "\u00a0", "\u200b", "\u200c", "\u200d", "\ufeff", "-"):   # copy/paste leftovers
        s = s.replace(ch, "")
    if not s or s.startswith("YOUR_") or any(ch not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567=" for ch in s):
        raise ValueError("the TOTP secret in .env is not a valid key (only letters A-Z and digits 2-7): "
                         "copy the TOTP key again from the broker's 'enable TOTP' page")
    return pyotp.TOTP(s).at(time.time() + clock_offset())
