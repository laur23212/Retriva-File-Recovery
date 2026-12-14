"""End-to-end engine tests on real file-system images.

Run:  python tests/test_engine.py   (Linux, needs mkfs.vfat, mtools, mkntfs, ntfs-3g, ffmpeg)
"""
import hashlib
import os
import random
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from retriva.core.scanner import ScanSession, ScanTarget, Scanner  # noqa
from retriva.core.recovery import recover_files  # noqa
from tests.make_samples import make  # noqa

W = tempfile.mkdtemp(prefix="retriva-test-")
SAMPLES = os.path.join(W, "samples")
FILES = make(SAMPLES)
HASH = {hashlib.sha256(open(os.path.join(SAMPLES, f), "rb").read()).hexdigest(): f for f in FILES}


def sh(*a, **k):
    return subprocess.run(a, check=True, capture_output=True, **k)


def scan(image, kind="volume", deep=True):
    s = ScanSession(ScanTarget(kind=kind, title=os.path.basename(image), raw_path=image, deep=deep))
    sc = Scanner(s, on_found=lambda b: None, on_done=lambda s: None)
    sc.run()
    assert not sc.error, sc.error
    return s


def recovered_hashes(session, image, only=None):
    out = os.path.join(W, "out-" + os.path.basename(image))
    shutil.rmtree(out, ignore_errors=True)
    files = [f for f in session.found if only is None or only(f)]
    r = recover_files(files, image, out)
    assert not r.failed, r.failed
    hs = {}
    for root, _, fs in os.walk(out):
        for f in fs:
            p = os.path.join(root, f)
            hs[hashlib.sha256(open(p, "rb").read()).hexdigest()] = os.path.relpath(p, out)
    return hs


def report(name, expected, got):
    ok = [f for h, f in HASH.items() if f in expected and h in got]
    miss = sorted(set(expected) - set(ok))
    print(f"[{name}] {len(ok)}/{len(expected)} byte-identical" + (f"  MISSING: {miss}" if miss else ""))
    return not miss


def test_carving():
    img = os.path.join(W, "raw.img")
    rnd = random.Random(1)
    with open(img, "wb") as fh:
        for f in FILES:
            fh.write(os.urandom(512 * rnd.randint(1, 40)))
            fh.write(open(os.path.join(SAMPLES, f), "rb").read())
            pad = (-fh.tell()) % 512
            fh.write(os.urandom(pad))
        fh.write(os.urandom(1 << 20))
    s = scan(img, kind="image")
    got = recovered_hashes(s, img)
    exts = sorted(f.ext for f in s.found)
    print("  carved:", exts)
    return report("deep scan / carving", FILES, got)


def test_fat32():
    img = os.path.join(W, "fat32.img")
    sh("truncate", "-s", "80M", img)
    sh("mkfs.vfat", "-F", "32", "-n", "TESTUSB", img)
    env = dict(os.environ, MTOOLS_SKIP_CHECK="1")
    sh("mmd", "-i", img, "::Photos", "::Photos/Holiday 2024", "::Docs", env=env)
    for f in FILES:
        dest = "::Photos/Holiday 2024/" if f.endswith((".jpg", ".png", ".gif", ".tif")) else "::Docs/"
        sh("mcopy", "-i", img, os.path.join(SAMPLES, f), dest + f, env=env)
    deleted = FILES[::2]
    for f in deleted:
        dest = "::Photos/Holiday 2024/" if f.endswith((".jpg", ".png", ".gif", ".tif")) else "::Docs/"
        sh("mdel", "-i", img, dest + f, env=env)
    s = scan(img, deep=False)
    names = {f.name for f in s.found}
    paths = {f.full_path for f in s.found}
    print("  sample paths:", sorted(paths)[:3])
    got = recovered_hashes(s, img)
    ok = report("FAT32 quick scan (names + paths)", deleted, got)
    # 8.3 names without a long-name entry lose their first letter on FAT (by design)
    assert all(n in names or ("_" + n[1:]) in names for n in deleted), set(deleted) - names
    return ok


def test_ntfs():
    img = os.path.join(W, "ntfs.img")
    mnt = os.path.join(W, "mnt")
    os.makedirs(mnt, exist_ok=True)
    sh("truncate", "-s", "120M", img)
    sh("mkntfs", "-F", "-q", "-f", "-L", "DATA", img)
    sh("ntfs-3g", img, mnt)
    os.makedirs(f"{mnt}/Users/Ana/Documents")
    os.makedirs(f"{mnt}/Projects/old")
    for i, f in enumerate(FILES):
        d = f"{mnt}/Users/Ana/Documents" if i % 2 else f"{mnt}/Projects/old"
        shutil.copy(os.path.join(SAMPLES, f), d)
    deleted = []
    for i, f in enumerate(FILES):
        if i % 3 == 0:
            d = f"{mnt}/Users/Ana/Documents" if i % 2 else f"{mnt}/Projects/old"
            os.remove(os.path.join(d, f))
            deleted.append(f)
    shutil.rmtree(f"{mnt}/Projects")       # deleted folder: all files inside
    deleted += [f for i, f in enumerate(FILES) if i % 2 == 0 and f not in deleted]
    sh("fusermount", "-u", mnt)
    s = scan(img, deep=False)
    got = recovered_hashes(s, img)
    print("  sample paths:", sorted({f.full_path for f in s.found})[:3])
    return report("NTFS quick scan (MFT)", deleted, got)


def test_partitioned_disk():
    """Whole-disk image with MBR + FAT32 partition, then deep scan everything."""
    img = os.path.join(W, "disk.img")
    sh("truncate", "-s", "100M", img)
    import struct
    mbr = bytearray(512)
    mbr[446:462] = bytes([0, 0, 0, 0, 0x0C, 0, 0, 0]) + struct.pack("<II", 2048, 100 * 2048 - 2048)
    mbr[510:512] = b"\x55\xaa"
    with open(img, "r+b") as fh:
        fh.write(mbr)
    part = os.path.join(W, "part.img")
    sh("truncate", "-s", f"{100 * 1024 * 1024 - 2048 * 512}", part)
    sh("mkfs.vfat", "-F", "32", part)
    env = dict(os.environ, MTOOLS_SKIP_CHECK="1")
    for f in FILES:
        sh("mcopy", "-i", part, os.path.join(SAMPLES, f), "::" + f, env=env)
    for f in FILES:
        sh("mdel", "-i", part, "::" + f, env=env)
    sh("dd", f"if={part}", f"of={img}", "bs=512", "seek=2048", "conv=notrunc", "status=none")
    s = scan(img, kind="disk", deep=True)
    fs_found = [f for f in s.found if f.origin == "filesystem"]
    carved = [f for f in s.found if f.origin == "carved"]
    print(f"  file system entries: {len(fs_found)}, extra carved: {len(carved)}")
    got = recovered_hashes(s, img)
    return report("MBR disk: quick + deep", FILES, got)


if __name__ == "__main__":
    results = [test_carving(), test_fat32(), test_ntfs(), test_partitioned_disk()]
    shutil.rmtree(W, ignore_errors=True)
    print("ALL PASSED" if all(results) else "SOME FAILED")
    sys.exit(0 if all(results) else 1)
