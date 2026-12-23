"""Files that Windows no longer shows at all: after a quick format, a format to another
file system, a deleted partition or a damaged ("RAW") boot sector.

Run:  sudo python tests/test_format.py
(Linux; needs dosfstools mtools ntfs-3g exfatprogs ffmpeg. exFAT images are written by
tests/exfat_image.py because CI machines often cannot mount exFAT.)
"""
import os
import random
import shutil
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import test_engine as t  # noqa
from tests.exfat_image import write_exfat_tree  # noqa

W, FILES, SAMPLES, sh = t.W, t.FILES, t.SAMPLES, t.sh
ENV = dict(os.environ, MTOOLS_SKIP_CHECK="1")
DATA = {f: open(os.path.join(SAMPLES, f), "rb").read() for f in FILES}


def new_image(name, size):
    p = os.path.join(W, name)
    if os.path.exists(p):
        os.remove(p)
    sh("truncate", "-s", size, p)
    return p


def fat_with_files(name, spc="8", size="400M", fmt="32"):
    img = new_image(name, size)
    sh("mkfs.vfat", "-F", fmt, "-s", spc, img)
    sh("mmd", "-i", img, "::DCIM", "::DCIM/100CANON", env=ENV)
    for f in FILES:
        sh("mcopy", "-i", img, os.path.join(SAMPLES, f), "::DCIM/100CANON/" + f, env=ENV)
    return img


def ntfs_mount(img):
    mnt = os.path.join(W, "mnt-fmt")
    os.makedirs(mnt, exist_ok=True)
    sh("ntfs-3g", img, mnt)
    return mnt


def ntfs_with_files(name):
    img = new_image(name, "120M")
    sh("mkntfs", "-F", "-q", "-f", img)
    mnt = ntfs_mount(img)
    os.makedirs(f"{mnt}/Users/Ana/Pictures")
    for i in range(400):          # a new format overwrites the first records of the old table
        open(f"{mnt}/pad{i}.txt", "w").write("x" * 3000)
    for f in FILES:
        shutil.copy(os.path.join(SAMPLES, f), f"{mnt}/Users/Ana/Pictures")
    sh("fusermount", "-u", mnt)
    return img


def fat_reused(name):
    """Half of the files sit at the start of the drive, their folder after them. Formatting
    and copying a new file then overwrites files, but not the folder that lists them."""
    img = new_image(name, "400M")
    sh("mkfs.vfat", "-F", "32", "-s", "8", img)
    for f in FILES[:8]:
        sh("mcopy", "-i", img, os.path.join(SAMPLES, f), "::" + f, env=ENV)
    sh("mmd", "-i", img, "::DCIM", "::DCIM/100CANON", env=ENV)
    for f in FILES[8:]:
        sh("mcopy", "-i", img, os.path.join(SAMPLES, f), "::DCIM/100CANON/" + f, env=ENV)
    sh("mmove", "-i", img, *["::" + f for f in FILES[:8]], "::DCIM/100CANON", env=ENV)
    sh("mkfs.vfat", "-F", "32", "-s", "8", img)
    new = os.path.join(W, "new.bin")
    open(new, "wb").write(random.Random(5).randbytes(300_000))
    sh("mcopy", "-i", img, new, "::new.bin", env=ENV)
    return img


def check(name, img, folder, files=FILES, kind="image", need_folder=True):
    s = t.scan(img, kind=kind)
    ok = t.report(name, files, t.recovered_hashes(s, img))
    names = [f.name for f in s.found]
    missing = [f for f in files if f not in names]
    in_folder = [f for f in s.found if f.name in files and folder in f.path]
    carved_twice = [f.name for f in s.found if f.origin == "carved"
                    and f.first_offset in {x.first_offset for x in s.found if x.origin != "carved"}]
    print(f"   names: {len(files) - len(missing)}/{len(files)}, in their folder: {len(in_folder)}, "
          f"listed twice: {len(carved_twice)}, total listed: {len(s.found)}")
    ok = ok and not missing and not carved_twice
    if need_folder:
        ok = ok and len(in_folder) >= len(files)
    if not ok:
        print("   FAILED", missing, [(f.path, f.name, f.origin, f.quality) for f in s.found][:30])
    return ok, s


def main():
    res = []

    def run(*a, **k):
        ok, s = check(*a, **k)
        res.append(ok)
        return s

    for spc in ("1", "8"):
        img = fat_with_files("fat.img", spc, "80M" if spc == "1" else "400M")
        sh("mkfs.vfat", "-F", "32", "-s", spc, img)
        run(f"FAT32 -> quick format (cluster {int(spc) * 512})", img, "100CANON")
    img = fat_with_files("fat2.img", "8")
    sh("mkfs.vfat", "-F", "32", "-s", "16", img)
    run("FAT32 -> quick format with another cluster size", img, "100CANON")
    img = fat_with_files("fat16.img", "8", "100M", "16")
    sh("mkfs.vfat", "-F", "16", "-s", "8", img)
    run("FAT16 -> quick format", img, "100CANON")
    img = fat_with_files("fat3.img", "8")
    sh("mkntfs", "-F", "-q", "-f", img)
    run("FAT32 -> formatted as NTFS", img, "100CANON")

    img = ntfs_with_files("n1.img")
    sh("mkntfs", "-F", "-q", "-f", img)
    s = run("NTFS -> quick format", img, "Users/Ana/Pictures", need_folder=False)
    img = ntfs_with_files("n2.img")
    sh("mkfs.vfat", "-F", "32", "-s", "8", img)
    run("NTFS -> formatted as FAT32", img, "Pictures", need_folder=False)

    for label, reformat in (("quick format", lambda p: sh("mkfs.exfat", "-c", "32K", p)),
                            ("formatted as FAT32", lambda p: sh("mkfs.vfat", "-F", "32", p)),
                            ("quick format, other cluster size", lambda p: sh("mkfs.exfat", "-c", "128K", p))):
        img = new_image("ex.img", "300M")
        sh("mkfs.exfat", "-c", "32K", img)
        write_exfat_tree(img, "picture/CAMERA", DATA, skip=40)
        reformat(img)
        run("exFAT -> " + label, img, "CAMERA")

    # exFAT card as used by cameras and the PS Vita: files simply deleted
    img = new_image("vita.img", "300M")
    sh("mkfs.exfat", "-c", "32K", img)
    write_exfat_tree(img, "picture/CAMERA", DATA, deleted=True)
    run("exFAT card: deleted files", img, "picture/CAMERA", kind="volume")

    # Damaged boot sector: Windows says "you need to format the disk"
    img = fat_with_files("raw1.img")
    with open(img, "r+b") as fh:
        fh.write(b"\0" * 512)
    run("FAT32 with a destroyed boot sector (RAW)", img, "DCIM/100CANON")
    img = ntfs_with_files("raw2.img")
    with open(img, "r+b") as fh:
        fh.write(b"\0" * 512)
    run("NTFS with a destroyed boot sector (RAW)", img, "Users/Ana/Pictures")
    img = new_image("raw3.img", "300M")
    sh("mkfs.exfat", "-c", "32K", img)
    write_exfat_tree(img, "picture/CAMERA", DATA)
    with open(img, "r+b") as fh:
        fh.write(b"\0" * 512)
    run("exFAT with a destroyed boot sector (RAW)", img, "picture/CAMERA")

    # Partition deleted in Disk Management: the disk looks empty
    part = fat_with_files("part.img")
    img = new_image("disk2.img", "420M")
    sh("dd", f"if={part}", f"of={img}", "bs=1M", "seek=1", "conv=notrunc", "status=none")
    run("deleted FAT32 partition", img, "DCIM/100CANON", kind="disk")

    # New files copied after the format: only what they overwrote may be lost, nothing that
    # was overwritten may be called recoverable.
    img = fat_reused("reuse.img")
    s = t.scan(img, kind="volume")
    good = [f for f in s.found if f.quality in ("Excellent", "Good") and f.name in FILES]
    got = t.recovered_hashes(s, img, only=lambda f: f in good)
    wrong = [f.name for f in good if t.hashlib.sha256(DATA[f.name]).hexdigest() not in got]
    lost = [f.name for f in s.found if f.quality == "Poor"]
    print(f"[format, then new files copied] still good: {len(good)}, overwritten: {lost}, wrongly good: {wrong}")
    res.append(len(good) >= 15 and bool(lost) and not wrong and "new.bin" not in [f.name for f in s.found])

    # An ordinary, healthy drive must not list its existing files as lost.
    for label, img in (("FAT32", fat_with_files("ok.img", "1", "80M")), ("NTFS", ntfs_with_files("ok2.img"))):
        s = t.scan(img, kind="volume")
        bad = [f.full_path for f in s.found if f.origin == "leftover"]
        print(f"[healthy {label}] false finds: {len(s.found)} {bad[:3]}")
        res.append(not s.found)
    img = new_image("ok3.img", "300M")
    sh("mkfs.exfat", "-c", "32K", img)
    write_exfat_tree(img, "picture/CAMERA", DATA)
    s = t.scan(img, kind="volume")
    print(f"[healthy exFAT] false finds: {len(s.found)}")
    res.append(not s.found)

    # Stop in the middle, save, load, resume: same result
    from retriva.core.scanner import ScanSession, ScanTarget, Scanner
    img = fat_with_files("resume.img", "1", "80M")
    sh("mkfs.vfat", "-F", "32", "-s", "1", img)
    ses = ScanSession(ScanTarget(kind="volume", title="r", raw_path=img))
    sc = Scanner(ses, on_found=lambda b: None, on_done=lambda s: None)
    orig = sc.hits.add_chunk

    def stop_later(arr, base):
        orig(arr, base)
        if base >= 16 << 20:
            sc.ctl.stop()
    sc.hits.add_chunk = stop_later
    sc.run()
    loaded = ScanSession.load(ses.file)
    assert loaded.phase == "deep" and any(x["id"] == ses.id for x in ScanSession.list_saved())
    Scanner(loaded, on_found=lambda b: None, on_done=lambda s: None).run()
    n = len({f.name for f in loaded.found} & set(FILES))
    print(f"[stop + resume] names: {n}/{len(FILES)}")
    res.append(n == len(FILES))
    return all(res)


if __name__ == "__main__":
    ok = main()
    shutil.rmtree(W, ignore_errors=True)
    print("ALL PASSED" if ok else "SOME FAILED")
    sys.exit(0 if ok else 1)
