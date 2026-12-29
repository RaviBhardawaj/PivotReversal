#!/usr/bin/env python3
"""Run every automated test (tests/test_*.py), each in its own Python process.
No login, no orders, no market data: the tests use made-up prices and temporary files.
Run from the app folder:  python3 run_tests.py            (all tests)
                          python3 run_tests.py engine sl  (only tests whose name contains a word)
Exit code 0 when every test passed."""
import glob
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TIMEOUT = 300


def main(words):
    files = sorted(glob.glob(os.path.join(HERE, "tests", "test_*.py")))
    if words:
        files = [f for f in files if any(w in os.path.basename(f) for w in words)]
    # the trailing SL switch the app uses (trail_sl_switch.json) never reaches the tests: they start with it off
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", GLASS_NO_BROWSER="1",
               PIVOT_TRAIL_FILE=os.path.join(HERE, "tests", ".trail_sl_switch_test.json"),
               PIVOT_SWITCH_FILE=os.path.join(HERE, "tests", ".trading_switches_test.json"),
               ANGEL_SHARED_LOGIN="0")   # made-up logins in tests never touch the app's shared Angel login
    failed = []
    for f in files:
        name = os.path.relpath(f, HERE)
        t0 = time.time()
        try:
            r = subprocess.run([sys.executable, f], cwd=HERE, env=env, capture_output=True, text=True,
                               timeout=TIMEOUT)
            ok, out = r.returncode == 0, (r.stdout or "") + (r.stderr or "")
        except subprocess.TimeoutExpired as e:
            ok, out = False, f"timed out after {TIMEOUT}s\n{e.stdout or ''}"
        print(f"{'PASS' if ok else 'FAIL'}  {name}  ({time.time() - t0:.1f}s)", flush=True)
        if not ok:
            failed.append(name)
            print("\n".join("      " + line for line in str(out).strip().splitlines()[-40:]))
    print(f"\n{len(files) - len(failed)} of {len(files)} test files passed.")
    if failed:
        print("Failed: " + ", ".join(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
