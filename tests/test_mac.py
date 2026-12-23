"""Real Mac test (GitHub Actions, with sudo): photos on a virtual ExFAT / FAT32 card, card erased
in Disk Utility's way, recovered with the packaged app.   python tests/test_mac.py <app binary>"""
import hashlib
import os
import plistlib
import random
import subprocess
import sys
import tempfile

APP = sys.argv[1:] or [sys.executable, "-m", "retriva"]
W = tempfile.mkdtemp()


def sh(*a, **k):
    r = subprocess.run(a, capture_output=True, **k)
    assert r.returncode == 0, (a, r.stdout[-800:], r.stderr[-800:])
    return r.stdout


def main():
    from PIL import Image
    ok = True
    for fs in ("ExFAT", "MS-DOS FAT32"):
        img = os.path.join(W, fs.replace(" ", "") + ".dmg")
        sh("hdiutil", "create", "-size", "400m", "-fs", fs, "-volname", "CARD", "-layout", "MBRSPUD", img)
        ents = plistlib.loads(sh("hdiutil", "attach", "-plist", img))["system-entities"]
        vol = next(e for e in ents if e.get("mount-point"))
        part, mnt = vol["dev-entry"], vol["mount-point"]
        os.makedirs(mnt + "/DCIM/100TEST")
        files = {}
        for i in range(60):
            p = f"{mnt}/DCIM/100TEST/Holiday photo {i:02}.jpg"
            Image.frombytes("RGB", (200, 150), random.Random(i).randbytes(90000)).save(p, "JPEG")
            files[os.path.basename(p)] = hashlib.sha256(open(p, "rb").read()).hexdigest()
        sh("sync")
        sh("diskutil", "eraseVolume", "ExFAT" if fs == "ExFAT" else "FAT32", "EMPTY", part)
        raw = part.replace("/dev/disk", "/dev/rdisk")
        listed = subprocess.run([*APP, "list"], capture_output=True, text=True).stdout
        out = os.path.join(W, "out" + str(len(fs)))
        r = subprocess.run([*APP, "scan", raw, "--out", out], capture_output=True, text=True)
        good = named = 0
        have = {}
        for b, _, fn in os.walk(out):
            for f in fn:
                have.setdefault(hashlib.sha256(open(os.path.join(b, f), "rb").read()).hexdigest(), set()).add(f)
        for n, h in files.items():
            good += h in have
            named += n in have.get(h, ())
        print(f"{fs}: erased card -> {good}/60 photos identical, {named}/60 with their name; "
              f"listed: {raw in listed}", flush=True)
        if good < 55 or raw not in listed:
            ok = False
            print(r.stdout[-1500:], r.stderr[-1500:], listed)
        subprocess.run(["hdiutil", "detach", "-force", part], capture_output=True)
    print("ALL PASSED" if ok else "SOME FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
