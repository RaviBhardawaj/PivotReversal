"""The person's update command (mac_install/install.sh, a folder made by that installer, no git, no
Auto Mode) installs this release over today's version, and rollback_release.py goes back the same
way. Runs both installers for real on a copy, with the Mac-only commands (open, pip, pgrep, pkill,
curl) replaced by stand-ins that record what they were asked. Run: python3 tests/test_mac_install_release.py"""
import filecmp, json, os, shutil, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.join(HERE, "..")
OLD = "f97c5db"
fails = []
def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok: fails.append(msg)
def have(rev):
    ok = lambda: subprocess.run(["git", "-C", ROOT, "cat-file", "-e", rev + "^{commit}"], capture_output=True).returncode == 0
    if not ok():
        subprocess.run(["git", "-C", ROOT, "fetch", "-q", "--unshallow"], capture_output=True)
    return ok()
if not have(OLD):
    print(f"skip: this copy of the repository has no {OLD} (needs the full history)"); sys.exit(0)

W = tempfile.mkdtemp()
def tree(rev, dest):
    os.makedirs(dest)
    arc = subprocess.run(["git", "-C", ROOT, "archive", rev], capture_output=True, check=True).stdout
    subprocess.run(["tar", "-x", "-C", dest], input=arc, check=True)
    return dest
old, new = tree(OLD, os.path.join(W, "old")), os.path.join(W, "new")
# this version: the working tree's tracked files (what main has after the merge)
files = subprocess.run(["git", "-C", ROOT, "ls-files"], capture_output=True, text=True, check=True).stdout.split("\n")
for f in filter(None, files):
    if os.path.isfile(os.path.join(ROOT, f)):
        os.makedirs(os.path.dirname(os.path.join(new, f)), exist_ok=True); shutil.copy2(os.path.join(ROOT, f), os.path.join(new, f))

# the person's folder: today's version as the installer left it, with today's data
APP = os.path.join(W, "Pivot Reversal Strategy")
shutil.copytree(old, APP)
for p in (".git",):
    shutil.rmtree(os.path.join(APP, p), ignore_errors=True)
open(os.path.join(APP, ".env"), "w").write("DHAN_CLIENT_ID=x\n")
json.dump({"test_mode": False, "max_loss_rs": 5000, "lots": 2}, open(os.path.join(APP, "order_settings.json"), "w"))
os.makedirs(os.path.join(APP, "instances", "CRUDEOIL"))
TRADES = "Trade_ID,Status\nCRUDEOIL_CE_5800_16JAN2027_20261228_142000,ACTIVE\n"
open(os.path.join(APP, "instances", "CRUDEOIL", "forward_test_trades.csv"), "w").write(TRADES)
open(os.path.join(APP, "instances", "CRUDEOIL", "forward_test_trades_open.json"), "w").write('{"open": 1}')
json.dump({"test_mode": True, "max_loss_rs": 5000}, open(os.path.join(APP, "instances", "CRUDEOIL", "order_settings.json"), "w"))
open(os.path.join(APP, "forward_test_trades.csv"), "w").write("Trade_ID,Status\nNIFTY_x,ACTIVE\n")

# stand-ins for the Mac commands
BIN = os.path.join(W, "bin"); os.makedirs(BIN); LOG = os.path.join(W, "calls.log")
def stub(name, body):
    p = os.path.join(BIN, name); open(p, "w").write("#!/bin/bash\n" + body + "\n"); os.chmod(p, 0o755)
stub("pgrep", f'echo "pgrep $*" >> {LOG}; case "$*" in *glass_server*) exit 0;; esac; exit 1')
stub("pkill", f'echo "pkill $*" >> {LOG}; exit 0')
stub("open", f'echo "open $*" >> {LOG}')
stub("curl", f'echo "curl $*" >> {LOG}; exit 0')
stub("sleep", 'exit 0')
stub("python3", f'if [ "$1" = "-m" ] && [ "$2" = "pip" ]; then echo "pip $*" >> {LOG}; exit 0; fi; exec {sys.executable} "$@"')
env = dict(os.environ, PATH=BIN + os.pathsep + os.environ["PATH"], APP=APP)

def same(a, b): return filecmp.cmp(a, b, shallow=False)
def calls(): return open(LOG).read() if os.path.exists(LOG) else ""

# ── install this release with the person's command (SRC: the download, already unpacked) ──
r = subprocess.run(["bash", os.path.join(new, "mac_install", "install.sh")], env=dict(env, SRC=new, START_TODAY_WAIT="0.05"), capture_output=True, text=True)
print("\n".join("   | " + l for l in r.stdout.strip().splitlines()[-6:]))
check(r.returncode == 0, f"install command finished ({r.returncode}) {r.stderr[-300:]}")
for f in ("platform_symbols.py", "glass_web/platform.js", "glass_web/fold.js", "rollback_release.py", "prune_history.py",
          "compare_exits.py", "Options-angel_live-ok.py", "glass_server.py", "glass_dashboard.py", "brokers/engine.py",
          "glass_web/index.html", "glass_web/glass.css", "trade_report.py"):
    check(os.path.isfile(os.path.join(APP, f)) and same(os.path.join(APP, f), os.path.join(new, f)), f"installed: {f}")
check(open(os.path.join(APP, "instances", "CRUDEOIL", "forward_test_trades.csv")).read() == TRADES, "Crude's open trades file kept")
check(open(os.path.join(APP, "instances", "CRUDEOIL", "forward_test_trades_open.json")).read() == '{"open": 1}', "Crude's open-trade snapshot kept")
check("NIFTY_x" in open(os.path.join(APP, "forward_test_trades.csv")).read(), "NIFTY's trades file kept")
check(json.load(open(os.path.join(APP, "order_settings.json")))["test_mode"] is False, "NIFTY's settings kept (LIVE stays LIVE)")
check(open(os.path.join(APP, ".env")).read() == "DHAN_CLIENT_ID=x\n", ".env kept")
check(not os.path.exists(os.path.join(APP, "platform_symbols.json")), "no symbol list yet: only Crude starts next to NIFTY")
check("pkill -f run_glass_dashboard[.]command" in calls() and "pkill -INT -f glass_server[.]py" in calls()
      and "run_glass_dashboard.command" in calls().split("pkill -INT -f glass_server[.]py")[-1],
      "the running dashboard is restarted from the new run_glass_dashboard.command (START by itself)")
bk = [d for d in os.listdir(APP) if d.startswith("_backup_")]
check(bk and os.path.isfile(os.path.join(APP, bk[0], "Options-angel_live-ok.py")), f"today's files backed up first ({bk})")
# production clean-up: the old window's launchers and finished one-off scripts go to the backup,
# main.py (old cloud server placeholder) is not installed, the user-script helper is
check(os.path.isfile(os.path.join(APP, "app_python.py")), "installed: app_python.py")
check(not os.path.exists(os.path.join(APP, "main.py")), "main.py (old cloud server) not installed")
for f in ("run.sh", "run_option_chain.command", "redo_today_s1.py", "backfill_missed_entries.py"):
    if os.path.exists(os.path.join(old, f)):
        check(not os.path.exists(os.path.join(APP, f)) and os.path.isfile(os.path.join(APP, bk[0], f)), f"moved to the backup: {f}")

# the new version cleared the loss limit (as it does on first start)
for p in (os.path.join(APP, "order_settings.json"), os.path.join(APP, "instances", "CRUDEOIL", "order_settings.json")):
    s = json.load(open(p)); s["max_loss_rs"] = 0; json.dump(s, open(p, "w"))
os.makedirs(os.path.join(APP, "instances", "SENSEX")); open(os.path.join(APP, "instances", "SENSEX", "forward_test_trades.csv"), "w").write("x\n")
open(LOG, "w").close()

# ── the way back, in the same folder (no git): python3 rollback_release.py ──
r = subprocess.run([sys.executable, os.path.join(APP, "rollback_release.py")], cwd=APP, env=dict(env, ROLLBACK_SRC=old),
                   capture_output=True, text=True)
print("\n".join("   | " + l for l in r.stdout.strip().splitlines()[-5:]))
check(r.returncode == 0, f"rollback finished ({r.returncode}) {r.stderr[-300:]}")
for f in ("Options-angel_live-ok.py", "glass_server.py", "glass_dashboard.py", "brokers/engine.py", "glass_web/index.html", "glass_web/glass.js"):
    check(same(os.path.join(APP, f), os.path.join(old, f)), f"back to today's version: {f}")
check(json.load(open(os.path.join(APP, "order_settings.json")))["max_loss_rs"] == 5000
      and json.load(open(os.path.join(APP, "instances", "CRUDEOIL", "order_settings.json")))["max_loss_rs"] == 5000,
      "loss limit back to Rs 5000 (the old version blocks every order at 0)")
check(json.load(open(os.path.join(APP, "order_settings.json")))["test_mode"] is False, "other settings kept")
check(open(os.path.join(APP, "instances", "CRUDEOIL", "forward_test_trades.csv")).read() == TRADES, "Crude's open trades kept on the way back")
check(os.path.isfile(os.path.join(APP, "instances", "SENSEX", "forward_test_trades.csv")), "new symbols' history kept")
check("pkill -f glass_server.py" in calls(), "the dashboard is restarted on the old version")

# a failed download changes nothing
s0 = open(os.path.join(APP, "order_settings.json")).read()
p = json.load(open(os.path.join(APP, "order_settings.json"))); p["max_loss_rs"] = 0; json.dump(p, open(os.path.join(APP, "order_settings.json"), "w"))
s0 = open(os.path.join(APP, "order_settings.json")).read()
r = subprocess.run([sys.executable, os.path.join(new, "rollback_release.py")], cwd=APP, env=dict(env, ROLLBACK_SRC=os.path.join(W, "missing")),
                   capture_output=True, text=True)
check(r.returncode != 0 and open(os.path.join(APP, "order_settings.json")).read() == s0, "a failed download changes nothing")

print("\n" + ("ALL PASSED" if not fails else f"{len(fails)} FAILED"))
sys.exit(1 if fails else 0)
