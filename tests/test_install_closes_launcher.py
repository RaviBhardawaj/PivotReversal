"""The update command closes the old Python launcher AND its restart loop (run.sh), so it does not
come back and the Glass dashboard does not say "The Python launcher is running" (AJ, 28 Dec).
Real processes: a run.sh loop restarting a pretend Options-angel_live-ok.py. Only open, curl and pip
are stand-ins. Run: python3 tests/test_install_closes_launcher.py"""
import os, shutil, subprocess, sys, tempfile, time
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.join(HERE, "..")
if sys.platform == "win32" or not shutil.which("pkill"):
    print("skip: needs pgrep / pkill"); sys.exit(0)
fails = []
def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok: fails.append(msg)
W = tempfile.mkdtemp()
new = os.path.join(W, "new")
for f in filter(None, subprocess.run(["git", "-C", ROOT, "ls-files"], capture_output=True, text=True, check=True).stdout.split("\n")):
    if os.path.isfile(os.path.join(ROOT, f)):
        os.makedirs(os.path.dirname(os.path.join(new, f)), exist_ok=True); shutil.copy2(os.path.join(ROOT, f), os.path.join(new, f))
APP = os.path.join(W, "Pivot Reversal Strategy"); os.makedirs(APP)
open(os.path.join(APP, ".env"), "w").write("X=1\n")
# the old way of running: run.sh restarting the launcher whenever it exits (a pretend launcher here)
OLDDIR = os.path.join(W, "old_launcher"); os.makedirs(OLDDIR)
open(os.path.join(OLDDIR, "Options-angel_live-ok.py"), "w").write("import time\nwhile True: time.sleep(1)\n")
open(os.path.join(OLDDIR, "run.sh"), "w").write(f'#!/bin/bash\ncd "$(dirname "$0")"\nwhile true; do\n  {sys.executable} "Options-angel_live-ok.py"\n'
                                              '  [ $? -eq 0 ] && break\n  sleep 1\ndone\n')
loop = subprocess.Popen(["bash", "run.sh"], cwd=OLDDIR, start_new_session=True)
pg = lambda pat: subprocess.run(["pgrep", "-f", pat], capture_output=True, text=True).stdout.split()
time.sleep(1.5)
check(bool(pg("[Pp]ython.*Options-angel_live-ok.py")), "old launcher running (with its run.sh loop)")
BIN = os.path.join(W, "bin"); os.makedirs(BIN); LOG = os.path.join(W, "calls.log")
def stub(name, body):
    p = os.path.join(BIN, name); open(p, "w").write("#!/bin/bash\n" + body + "\n"); os.chmod(p, 0o755)
stub("open", f'echo "open $*" >> {LOG}')
stub("curl", f'echo "curl $*" >> {LOG}; exit 0')
stub("python3", f'if [ "$1" = "-m" ] && [ "$2" = "pip" ]; then exit 0; fi; exec {sys.executable} "$@"')
r = subprocess.run(["bash", os.path.join(new, "mac_install", "install.sh")], capture_output=True, text=True,
                   env=dict(os.environ, PATH=BIN + os.pathsep + os.environ["PATH"], APP=APP, SRC=new, START_TODAY_WAIT="0.05"))
print("\n".join("   | " + l for l in r.stdout.strip().splitlines()[-5:]))
check(r.returncode == 0, f"install command finished {r.stderr[-300:]}")
time.sleep(3)                                     # longer than the loop's restart pause
check(not pg("[Pp]ython.*Options-angel_live-ok.py"), "old launcher closed and not restarted by run.sh")
check(loop.poll() is not None, "its run.sh loop is closed")
out = r.stdout
check("run.sh" not in out.replace("restart loop", ""), "the installer no longer says to start run.sh")
check("Closed the old Python launcher" in out, "it says the launcher was closed")
calls = open(LOG).read() if os.path.exists(LOG) else ""
check("run_glass_dashboard.command" in calls, "the Glass dashboard is started instead")
try:
    os.killpg(loop.pid, 9)
except Exception:
    pass
print("\n" + ("ALL PASSED" if not fails else f"{len(fails)} FAILED"))
sys.exit(1 if fails else 0)
