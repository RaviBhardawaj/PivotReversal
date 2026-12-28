"""The "Python launcher is running" banner (AJ, 28 Dec: it came back after the update). Every symbol's
engine checks for the launcher; with pgrep -f, one engine's check saw another's pgrep command line and
showed the banner (and blocked START / AUTO-TRADE). Now only a Python process whose script is
Options-angel_live-ok.py counts. Several engines check at the same time here, without and with a
pretend launcher running. Run: python3 tests/test_launcher_check.py"""
import os, subprocess, sys, tempfile, time
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.join(HERE, "..")
sys.path.insert(0, ROOT)
fails = []
def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok: fails.append(msg)

import glass_dashboard as g
cases = {
    "/Library/Frameworks/Python.framework/Versions/3.12/bin/python3 Options-angel_live-ok.py": True,
    "/Library/Frameworks/Python.framework/Versions/3.12/Resources/Python.app/Contents/MacOS/Python Options-angel_live-ok.py": True,
    "python3 -X utf8 /Users/a/Downloads/Pivot Reversal Strategy/Options-angel_live-ok.py": True,
    '"C:\\Python312\\python.exe" "C:\\Pivot\\Options-angel_live-ok.py"': True,
    "pgrep -f Options-angel_live-ok.py": False,
    "caffeinate -dimsu python3 Options-angel_live-ok.py": False,      # its python child is the launcher
    "/usr/bin/python3 glass_server.py": False,
    "python3 -X utf8 glass_server.py": False,
    "grep Options-angel_live-ok.py": False,
    "vim Options-angel_live-ok.py": False,
    "python3 tests/test_engine.py Options-angel_live-ok.py": False,
    "python3 -c print('Options-angel_live-ok.py')": False,
    "python3 Options-angel_live-ok.py.bak": False,
}
for c, want in cases.items():
    check(g._is_launcher(c) == want, f"{'launcher' if want else 'not the launcher'}: {c}")

# several engines checking at once (each its own process, like each symbol's engine)
CHECKER = os.path.join(tempfile.mkdtemp(), "checker.py")
open(CHECKER, "w").write(f'''import sys, time
sys.path.insert(0, {ROOT!r})
import glass_dashboard as g
hits = 0
for _ in range(int(sys.argv[1])):
    g._LAUNCHER["at"] = 0
    hits += bool(g.launcher_pids())
print(hits)
''')
def run_checkers(n=4, rounds=60):
    ps = [subprocess.Popen([sys.executable, CHECKER, str(rounds)], cwd=ROOT, stdout=subprocess.PIPE, text=True) for _ in range(n)]
    return [int(p.communicate()[0].strip() or -1) for p in ps]

hits = run_checkers()
check(hits == [0] * 4, f"4 engines checking at once, no launcher: no false banner (hits {hits} of 60 each)")

d = tempfile.mkdtemp()
fake = os.path.join(d, "Options-angel_live-ok.py")
open(fake, "w").write("import time\ntime.sleep(60)\n")
launcher = subprocess.Popen([sys.executable, fake])
time.sleep(0.5)
try:
    g._LAUNCHER["at"] = 0
    check(launcher.pid in g.launcher_pids(), "a real launcher is still found")
    hits = run_checkers(rounds=20)
    check(hits == [20] * 4, f"with a launcher running, every engine sees it every time ({hits})")
finally:
    launcher.kill()
print("\n" + ("ALL PASSED" if not fails else f"{len(fails)} FAILED"))
sys.exit(1 if fails else 0)
