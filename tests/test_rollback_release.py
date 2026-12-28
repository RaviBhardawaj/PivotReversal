"""The way back (rollback_release.py) in a copy of the repository: the loss limit cleared by this
release goes back to Rs 5000 (the old version blocks every order at 0), a limit the person set stays,
and the code is switched to f97c5db. Run: python3 tests/test_rollback_release.py"""
import json, os, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.join(HERE, "..")
fails = []
def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok: fails.append(msg)

def have_old(root):
    """The version from before the release is in this copy (GitHub's test run clones only the newest)."""
    ok = lambda: subprocess.run(["git", "-C", root, "cat-file", "-e", "f97c5db^{commit}"], capture_output=True).returncode == 0
    if not ok():
        subprocess.run(["git", "-C", root, "fetch", "-q", "--unshallow"], capture_output=True)
    return ok()
if not have_old(ROOT):
    print("skip: this copy of the repository has no f97c5db (needs the full history)"); sys.exit(0)
d = tempfile.mkdtemp()
subprocess.run(["git", "clone", "-q", "--no-hardlinks", ROOT, d], check=True)
subprocess.run(["git", "-C", d, "checkout", "-q", subprocess.check_output(["git", "-C", ROOT, "rev-parse", "HEAD"], text=True).strip()], check=True)
import shutil
shutil.copy(os.path.join(ROOT, "rollback_release.py"), d)
os.makedirs(os.path.join(d, "instances", "CRUDEOIL")); os.makedirs(os.path.join(d, "instances", "SENSEX"))
json.dump({"max_loss_rs": 0, "lots": 2}, open(os.path.join(d, "order_settings.json"), "w"))
json.dump({"max_loss_rs": 0}, open(os.path.join(d, "instances", "CRUDEOIL", "order_settings.json"), "w"))
json.dump({"max_loss_rs": 3000}, open(os.path.join(d, "instances", "SENSEX", "order_settings.json"), "w"))
open(os.path.join(d, "instances", "CRUDEOIL", "forward_test_trades.csv"), "w").write("keep\n")
r = subprocess.run([sys.executable, "rollback_release.py"], cwd=d, capture_output=True, text=True)
print(r.stdout.strip())
check(r.returncode == 0, "rollback ran")
check(json.load(open(os.path.join(d, "order_settings.json"))) == {"max_loss_rs": 5000, "lots": 2}, "NIFTY loss limit back to 5000, other settings kept")
check(json.load(open(os.path.join(d, "instances", "CRUDEOIL", "order_settings.json")))["max_loss_rs"] == 5000, "Crude loss limit back to 5000")
check(json.load(open(os.path.join(d, "instances", "SENSEX", "order_settings.json")))["max_loss_rs"] == 3000, "a limit set by the person stays")
head = subprocess.check_output(["git", "-C", d, "rev-parse", "--short=7", "HEAD"], text=True).strip()
check(head == "f97c5db", f"code is the version from before the release ({head})")
check(open(os.path.join(d, "instances", "CRUDEOIL", "forward_test_trades.csv")).read() == "keep\n", "trade files untouched")
check(not os.path.exists(os.path.join(d, "platform_symbols.py")), "the platform code is gone (old version)")
print("\n" + ("ALL PASSED" if not fails else f"{len(fails)} FAILED"))
sys.exit(1 if fails else 0)
