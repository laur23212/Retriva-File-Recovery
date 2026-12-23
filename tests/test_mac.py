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


def still_there(raw, files):
    """The truth to compare with: photos whose bytes are physically still on the card."""
    data = bytearray()
    fd = os.open(raw, os.O_RDONLY)
    while True:
        b = os.read(fd, 4 << 20)
        if not b:
            break
        data += b
    os.close(fd)
    return {n for n, d in files.items() if data.find(d) >= 0}


def main():
    from PIL import Image
    ok, total = True, 0
    for n, (fs, how) in enumerate((("ExFAT", "delete"), ("MS-DOS FAT32", "delete"),
                                   ("ExFAT", "newfs"), ("MS-DOS FAT32", "newfs"),
                                   ("ExFAT", "erase"), ("MS-DOS FAT32", "erase"))):
        img = os.path.join(W, f"card{n}.img")
        with open(img, "wb") as fh:                       # a plain image, like a real card
            for _ in range(300):
                fh.write(b"\0" * (1 << 20))
        dev = sh("hdiutil", "attach", "-imagekey", "diskimage-class=CRawDiskImage", "-nomount",
                 img).split()[0].decode()
        sh("diskutil", "eraseDisk", "ExFAT" if fs == "ExFAT" else "FAT32", "CARD", "MBR", dev)
        part = dev + "s1"
        mnt = plistlib.loads(sh("diskutil", "info", "-plist", part))["MountPoint"]
        os.makedirs(mnt + "/DCIM/100TEST")
        files = {}
        for i in range(60):
            p = f"{mnt}/DCIM/100TEST/Holiday photo {i:02}.jpg"
            Image.frombytes("RGB", (200, 150), random.Random(n * 100 + i).randbytes(90000)).save(p, "JPEG")
            files[os.path.basename(p)] = open(p, "rb").read()
        sh("sync")
        if how == "delete":
            for f in files:
                os.remove(f"{mnt}/DCIM/100TEST/{f}")
            sh("diskutil", "unmount", "force", part)
        elif how == "newfs":
            sh("diskutil", "unmount", "force", part)
            sh(*(["newfs_exfat"] if fs == "ExFAT" else ["newfs_msdos", "-F", "32"]), part)
        else:
            sh("diskutil", "eraseVolume", "ExFAT" if fs == "ExFAT" else "FAT32", "EMPTY", part)
        raw = part.replace("/dev/disk", "/dev/rdisk")
        left = still_there(raw, files)
        listed = raw in subprocess.run([*APP, "list"], capture_output=True, text=True).stdout
        out = os.path.join(W, f"out{n}")
        r = subprocess.run([*APP, "scan", raw, "--out", out], capture_output=True, text=True)
        want = {hashlib.sha256(d).hexdigest(): name for name, d in files.items()}
        back, named = set(), set()
        for b, _, fn in os.walk(out):
            for f in fn:
                h = hashlib.sha256(open(os.path.join(b, f), "rb").read()).hexdigest()
                if h in want:
                    back.add(want[h])
                    if f == want[h]:
                        named.add(f)
        total += len(left)
        print(f"{fs} card, {how}: {len(left)}/60 photos physically left, recovered {len(back)}, "
              f"with their name {len(named)}; drive listed: {listed}", flush=True)
        if not back >= left or not listed:
            ok = False
            print(r.stdout[-700:], r.stderr[-1500:])
        subprocess.run(["hdiutil", "detach", "-force", dev], capture_output=True)
    ok = ok and total >= 120                              # the test must have tested something
    print("ALL PASSED" if ok else "SOME FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
