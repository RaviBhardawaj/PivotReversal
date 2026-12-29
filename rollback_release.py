"""Way back to the version from before the one-platform release (main f97c5db, 28 Dec 2026).
In the app folder:  python3 rollback_release.py
- Folder installed by mac_install/install.sh (no git): downloads that version from GitHub and installs
  it with that version's own installer, which backs up every file it replaces and restarts the
  running dashboard. Open trades are kept: trade files, instances/, reports/ and settings are not touched.
- Git folder: switches the code to f97c5db (restart the app yourself).
Before it installs, it puts the old loss limit back where this release cleared it: the old version
reads a limit of 0 as "stop at the first rupee lost", so it would block every order.
Nothing is changed if the download fails. Back to the new version: run the usual install command."""
import glob, json, os, subprocess, sys, tarfile, tempfile, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
OLD = "f97c5db"
URL = f"https://codeload.github.com/RaviBhardawaj/PivotReversal/tar.gz/{OLD}"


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


def fetch_old():
    """That version, unpacked in a new temp folder (ROLLBACK_SRC: an unpacked copy, for tests)."""
    if os.getenv("ROLLBACK_SRC"):
        return os.environ["ROLLBACK_SRC"]
    d = tempfile.mkdtemp(prefix="pivot_old_")
    arc = os.path.join(d, "old.tar.gz")
    try:
        urllib.request.urlretrieve(URL, arc)
    except Exception:
        # private repository: the GitHub login of the GitHub CLI (gh auth login, kept in the Keychain)
        tok = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True).stdout.strip()
        if not tok:
            raise
        req = urllib.request.Request(f"https://api.github.com/repos/RaviBhardawaj/PivotReversal/tarball/{OLD}",
                                     headers={"Authorization": f"Bearer {tok}"})
        with urllib.request.urlopen(req) as r, open(arc, "wb") as f:
            f.write(r.read())
    src = os.path.join(d, "src")
    with tarfile.open(arc) as t:
        top = t.getmembers()[0].name.split("/")[0]
        t.extractall(d, filter="data") if sys.version_info >= (3, 12) else t.extractall(d)
    os.rename(os.path.join(d, top), src)
    return src


def main():
    if os.path.isdir(os.path.join(HERE, ".git")):
        if subprocess.run(["git", "cat-file", "-e", OLD + "^{commit}"], cwd=HERE, capture_output=True).returncode:
            subprocess.run(["git", "fetch", "origin", "main"], cwd=HERE)        # a copy without that version yet
        if subprocess.run(["git", "checkout", "--detach", OLD], cwd=HERE).returncode:
            print("git could not switch (see above). Nothing was changed.")
            sys.exit(1)
        ch = fix_settings()
        print("Loss limit back to Rs 5000 in: " + (", ".join(ch) if ch else "nothing needed"))
        print(f"Now on the version from before the release ({OLD}). Restart the app.")
        return
    print(f"Downloading the version from before the release ({OLD})...")
    try:
        src = fetch_old()
    except Exception as e:
        print(f"Download failed ({e}). Nothing was changed.")
        sys.exit(1)
    if not os.path.isfile(os.path.join(src, "mac_install", "install.sh")) or not os.path.isfile(os.path.join(src, "Options-angel_live-ok.py")):
        print("Download looks incomplete. Nothing was changed.")
        sys.exit(1)
    ch = fix_settings()
    print("Loss limit back to Rs 5000 in: " + (", ".join(ch) if ch else "nothing needed"))
    r = subprocess.run(["bash", os.path.join(src, "mac_install", "install.sh")],
                       env=dict(os.environ, SRC=src, APP=HERE))
    sys.exit(r.returncode)


if __name__ == "__main__":
    main()
