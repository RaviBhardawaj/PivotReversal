"""Way back to the version from before the one-platform release (main f97c5db, 28 Dec 2026).
Stop the app first. Then: python3 rollback_release.py
It puts the old loss limit back where this release cleared it (the old version reads a limit of 0
as "stop at the first rupee lost", so it would block every order), and switches the code to
f97c5db. Trades, the Sheet, instances/ and your settings stay as they are; the new files
(platform_symbols.json, instances/SENSEX …) are simply not used by the old version.
Back to the new version later: git checkout main && git pull"""
import glob, json, os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
OLD = "f97c5db"


def fix_settings(base=HERE):
    changed = []
    for p in [os.path.join(base, "order_settings.json")] + glob.glob(os.path.join(base, "instances", "*", "order_settings.json")):
        try:
            s = json.load(open(p))
        except Exception:
            continue
        if not float(s.get("max_loss_rs") or 0):
            s["max_loss_rs"] = 5000
            json.dump(s, open(p, "w"), indent=2)
            changed.append(os.path.relpath(p, base))
    return changed


def main():
    if subprocess.run(["git", "cat-file", "-e", OLD + "^{commit}"], cwd=HERE, capture_output=True).returncode:
        subprocess.run(["git", "fetch", "origin", "main"], cwd=HERE)        # a copy without that version yet
    r = subprocess.run(["git", "checkout", "--detach", OLD], cwd=HERE)
    if r.returncode:
        print("git could not switch (see above). Nothing was changed.")
        sys.exit(1)
    ch = fix_settings()
    print("Loss limit back to Rs 5000 in: " + (", ".join(ch) if ch else "nothing needed"))
    print(f"Now on the version from before the release ({OLD}). Start the app again as usual.")


if __name__ == "__main__":
    main()
