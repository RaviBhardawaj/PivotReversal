"""Run a user script with the app's own Python (28 Dec).

On the Mac, `python3` in Terminal is often a different Python from the one the installer put the
app's packages into (python.org 3.12 in /Library/Frameworks), so `python3 prune_history.py` failed
with "No module named 'pyotp'". A script that starts with

    if __name__ == "__main__":
        import app_python; app_python.use_app_python()

checks that the app's packages are there; if they are not, it starts itself again with the first
Python that has them (the same places install.sh and run_glass_dashboard.command look), with the
same arguments, and says which one it used. If none has them, it carries on and the usual error
shows, with the install command to fix it.
"""
import importlib.util
import os
import subprocess
import sys

NEEDED = ("pyotp", "dotenv", "pandas")
_FLAG = "PIVOT_APP_PYTHON"           # set in the restarted script so it never loops


def candidates():
    """The Pythons to try, in the installer's order (Mac first, then Windows, then PATH)."""
    c = ["/Library/Frameworks/Python.framework/Versions/3.12/bin/python3",
         "/Library/Frameworks/Python.framework/Versions/3.11/bin/python3",
         "/usr/local/bin/python3", "/opt/homebrew/bin/python3"]
    for v in ("312", "311"):
        for base in (os.environ.get("LOCALAPPDATA", ""), os.environ.get("ProgramFiles", "")):
            if base:
                c.append(os.path.join(base, "Programs", "Python", f"Python{v}", "python.exe"))
                c.append(os.path.join(base, f"Python{v}", "python.exe"))
    return c


def _has_packages(py, needed):
    code = "import importlib.util,sys; sys.exit(0 if all(importlib.util.find_spec(m) for m in %r) else 1)" % (tuple(needed),)
    try:
        return subprocess.run([py, "-c", code], capture_output=True, timeout=30).returncode == 0
    except Exception:
        return False


def use_app_python(needed=NEEDED, _exec=None):
    """Return when this Python has the app's packages; otherwise restart the script with one that has."""
    if all(importlib.util.find_spec(m) for m in needed) or os.environ.get(_FLAG):
        return None
    here = os.path.realpath(sys.executable or "")
    for py in candidates():
        if not os.path.isfile(py) or os.path.realpath(py) == here:
            continue
        if not _has_packages(py, needed):
            continue
        print(f"(using the app's Python: {py})", flush=True)
        env = dict(os.environ, **{_FLAG: "1"})
        argv = [py] + sys.argv
        if _exec:                                   # tests
            return _exec(py, argv, env)
        if os.name == "posix":
            os.execve(py, argv, env)                # replaces this process: same window, same input
        sys.exit(subprocess.call(argv, env=env))
    missing = [m for m in needed if not importlib.util.find_spec(m)]
    print(f"Note: this Python ({sys.executable}) lacks {', '.join(missing)} and no other Python with the "
          f"app's packages was found. Fix: {sys.executable} -m pip install -r requirements.txt", flush=True)
    return None
