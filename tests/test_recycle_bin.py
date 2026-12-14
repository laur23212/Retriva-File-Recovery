"""Simulate a Windows Recycle Bin on a real NTFS image, empty it, and check that
Retriva restores the files with their original names and folders.

  sudo python tests/test_recycle_bin.py      (Linux, needs mkntfs + ntfs-3g)
"""
import hashlib
import itertools
import os
import shutil
import struct
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from retriva.core.recovery import recover_files  # noqa
from retriva.core.trash import emptied_recycle_bin  # noqa


def i_file(orig: str, size: int) -> bytes:
    name = orig.encode("utf-16-le") + b"\0\0"
    return struct.pack("<QQQI", 2, size, 133500000000000000, len(name) // 2) + name


class Ctl:
    def check(self):
        pass

    def progress(self, *a):
        pass


def main():
    w = tempfile.mkdtemp()
    img, mnt = f"{w}/c.img", f"{w}/m"
    os.makedirs(mnt)
    subprocess.run(["truncate", "-s", "64M", img], check=True)
    subprocess.run(["mkntfs", "-F", "-q", "-f", img], check=True, capture_output=True)
    subprocess.run(["ntfs-3g", img, mnt], check=True)
    sid = f"{mnt}/$Recycle.Bin/S-1-5-21-1000"
    os.makedirs(sid)
    files = {
        "C:\\Users\\Ana\\Documents\\Tax return 2025.pdf": os.urandom(150_000),
        "C:\\Users\\Ana\\Pictures\\Wedding\\IMG_0042.JPG": b"\xff\xd8\xff" + os.urandom(300_000),
    }
    expected = {}
    for k, (orig, data) in enumerate(files.items()):
        ext = os.path.splitext(orig)[1]
        open(f"{sid}/$IAB{k}CD{ext}", "wb").write(i_file(orig, len(data)))
        open(f"{sid}/$RAB{k}CD{ext}", "wb").write(data)
        expected[hashlib.sha256(data).hexdigest()] = orig
    # a whole deleted folder
    os.makedirs(f"{sid}/$RFOLDR1/Sub")
    open(f"{sid}/$IFOLDR1", "wb").write(i_file("C:\\Users\\Ana\\Desktop\\Project X", 0))
    for n in ("notes.txt", "Sub/plan.docx"):
        data = os.urandom(20_000)
        open(f"{sid}/$RFOLDR1/{n}", "wb").write(data)
        expected[hashlib.sha256(data).hexdigest()] = "C:\\Users\\Ana\\Desktop\\Project X\\" + n.replace("/", "\\")
    # empty the Recycle Bin
    for p in os.listdir(sid):
        fp = os.path.join(sid, p)
        shutil.rmtree(fp) if os.path.isdir(fp) else os.remove(fp)
    subprocess.run(["fusermount", "-u", mnt], check=True)

    ids = itertools.count(1)
    found = emptied_recycle_bin(img, "C:", Ctl(), lambda: next(ids))
    for f in found:
        print(f"  {f.full_path}  ({f.size} bytes, {f.quality})")
    out = f"{w}/out"
    r = recover_files(found, img, out)
    ok = 0
    for root, _, fs in os.walk(out):
        for fn in fs:
            p = os.path.join(root, fn)
            h = hashlib.sha256(open(p, "rb").read()).hexdigest()
            rel = os.path.relpath(p, out).replace(os.sep, "\\")
            if h in expected and expected[h].replace(":", "", 1).endswith(rel.split("\\", 1)[1]):
                ok += 1
    shutil.rmtree(w, ignore_errors=True)
    print(f"[Recycle Bin emptied] {ok}/{len(expected)} restored byte-identical at original path"
          + ("" if not r.failed else f"  failed: {r.failed}"))
    return ok == len(expected)


def desktop_scenario():
    """Delete a file from the Desktop, empty the Recycle Bin, scan the Desktop folder."""
    from retriva.core.scanner import ScanSession, ScanTarget, Scanner
    w = tempfile.mkdtemp()
    img, mnt = f"{w}/c.img", f"{w}/m"
    os.makedirs(mnt)
    subprocess.run(["truncate", "-s", "64M", img], check=True)
    subprocess.run(["mkntfs", "-F", "-q", "-f", img], check=True, capture_output=True)
    subprocess.run(["ntfs-3g", img, mnt], check=True)
    desk = f"{mnt}/Users/Ana/Desktop"
    os.makedirs(desk)
    os.makedirs(f"{mnt}/Users/Ana/Documents")
    sid = f"{mnt}/$Recycle.Bin/S-1-5-21-1000"
    os.makedirs(sid)
    a, b, c = os.urandom(90_000), os.urandom(40_000), os.urandom(30_000)
    # 1) deleted normally: Windows *moves* it into the Recycle Bin ...
    open(f"{desk}/Holiday plan.docx", "wb").write(a)
    os.rename(f"{desk}/Holiday plan.docx", f"{sid}/$R7Q2K1A.docx")
    open(f"{sid}/$I7Q2K1A.docx", "wb").write(i_file("C:\\Users\\Ana\\Desktop\\Holiday plan.docx", len(a)))
    open(f"{desk}/budget.xlsx", "wb").write(b)
    # 3) a file from another folder - must NOT show up in a Desktop scan
    open(f"{sid}/$RZZZ.txt", "wb").write(c)
    open(f"{sid}/$IZZZ.txt", "wb").write(i_file("C:\\Users\\Ana\\Documents\\other.txt", len(c)))
    # 2) Shift+Delete straight from the Desktop
    os.remove(f"{desk}/budget.xlsx")
    # ... and then the Recycle Bin is emptied
    for p in os.listdir(sid):
        os.remove(os.path.join(sid, p))
    subprocess.run(["fusermount", "-u", mnt], check=True)
    s = ScanSession(ScanTarget(kind="folder", title="Desktop", raw_path=img, mount="C:\\",
                               folder="C:\\Users\\Ana\\Desktop", fs="NTFS"))
    sc = Scanner(s, on_found=lambda x: None, on_done=lambda x: None)
    sc.run()
    got = {f.full_path: f for f in s.found}
    print("  Desktop scan found:", sorted(got))
    want = {"/Users/Ana/Desktop/Holiday plan.docx": a, "/Users/Ana/Desktop/budget.xlsx": b}
    out = f"{w}/out"
    recover_files(list(got.values()), img, out, keep_structure=False)
    ok = sum(1 for p, data in want.items() if p in got and
             open(os.path.join(out, os.path.basename(p)), "rb").read() == data)
    shutil.rmtree(w, ignore_errors=True)
    print(f"[Desktop scan after emptying the bin] {ok}/2 found & identical, "
          f"{len(got) - ok} unexpected")
    return ok == 2 and len(got) == 2


if __name__ == "__main__":
    sys.exit(0 if (main() and desktop_scenario()) else 1)
