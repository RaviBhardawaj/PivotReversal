"""app_python.py: a user script started with a Python that lacks the app's packages restarts itself
with the Python that has them (same arguments, same input), and never loops.
Real processes: a pretend "app Python" (a wrapper around this Python that can see a package the
plain one can't) and a script that needs that package, run the way the person runs it.
Run: python3 tests/test_app_python.py"""
import os, subprocess, sys, tempfile
HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, HERE)
import app_python

fails = []
def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        fails.append(what)

# 1. This Python has the packages: nothing happens.
calls = []
check(app_python.use_app_python(needed=("os",), _exec=lambda *a: calls.append(a)) is None and not calls,
      "packages present: the script just runs")

# 2. Missing here, present in another Python: it restarts with that one, same arguments, flag set.
d = tempfile.mkdtemp()
pkg = os.path.join(d, "site"); os.makedirs(os.path.join(pkg, "pivot_fake_pkg"))
open(os.path.join(pkg, "pivot_fake_pkg", "__init__.py"), "w").write("WHO = 'app python'\n")
app_py = os.path.join(d, "app_python3")
open(app_py, "w").write(f'#!/bin/bash\nPYTHONPATH="{pkg}" exec "{sys.executable}" "$@"\n')
os.chmod(app_py, 0o755)
app_python.candidates = lambda: ["/no/such/python", app_py]
seen = []
app_python.use_app_python(needed=("pivot_fake_pkg",), _exec=lambda py, argv, env: seen.append((py, argv, env)))
check(len(seen) == 1 and seen[0][0] == app_py, "missing package: restarts with the Python that has it")
check(bool(seen) and seen[0][1][1:] == sys.argv and seen[0][2].get("PIVOT_APP_PYTHON") == "1",
      "same script and arguments, and the no-loop flag is set")

# 3. Flag already set (the restarted script): never restarts again.
os.environ["PIVOT_APP_PYTHON"] = "1"
seen.clear()
app_python.use_app_python(needed=("pivot_fake_pkg",), _exec=lambda *a: seen.append(a))
check(not seen, "restarted script does not restart again")
del os.environ["PIVOT_APP_PYTHON"]

# 4. No Python has it: carries on and says how to fix it.
app_python.candidates = lambda: ["/no/such/python"]
seen.clear()
app_python.use_app_python(needed=("pivot_fake_pkg",), _exec=lambda *a: seen.append(a))
check(not seen, "no Python has the packages: carries on (usual error shows)")

# 5. End to end, as the person runs it: `python3 tool.py --x 1` with the plain Python.
if os.name == "posix":
    tool = os.path.join(d, "tool.py")
    open(tool, "w").write(
        '"""tool"""\n'
        'if __name__ == "__main__":\n'
        f'    import sys; sys.path.insert(0, {HERE!r})\n'
        '    import app_python; app_python.candidates = lambda: [%r]\n'
        '    app_python.use_app_python(needed=("pivot_fake_pkg",))\n'
        'import sys, pivot_fake_pkg\n'
        'print("ran with", pivot_fake_pkg.WHO, sys.argv[1:], input())\n' % app_py)
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PIVOT_APP_PYTHON")}
    r = subprocess.run([sys.executable, tool, "--x", "1"], input="DELETE\n", capture_output=True, text=True, env=env, timeout=60)
    out = r.stdout + r.stderr
    check(r.returncode == 0 and "ran with app python ['--x', '1'] DELETE" in out, "end to end: runs with the app's Python, keeps arguments and typed input")
    check("using the app's Python" in out, "says which Python it used")

# 6. Every user script calls it before its first import, and only when run as a script.
for f in ("prune_history.py", "compare_exits.py", "catch_up_check.py", "sheet_rebuild.py", "check_levels.py",
          "live_order_check.py", "dhan_api_check.py", "test_connections.py", "diagnose_strikes.py", "check_sl.py"):
    src = open(os.path.join(HERE, f)).read()
    i = src.find("app_python.use_app_python()")
    first = min(x for x in (src.find("\nimport "), src.find("\nfrom ")) if x >= 0)
    check(0 < i < first and 'if __name__ == "__main__":' in src[:i], f"{f} uses the app's Python")

print(f"\n{'ALL PASS' if not fails else str(len(fails)) + ' FAILED'}")
sys.exit(1 if fails else 0)
