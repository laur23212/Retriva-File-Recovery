"""Real quick formats by real Windows (GitHub Actions, as admin): fill a virtual disk, format
it in the way Explorer does, scan it with Retriva and compare the recovered files."""
import hashlib
import os
import random
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from retriva.core import devices, phones  # noqa: E402
from retriva.core.recovery import recover_files  # noqa: E402
from retriva.core.scanner import ScanSession, ScanTarget, Scanner  # noqa: E402

TMP = tempfile.mkdtemp()
VHD = os.path.join(TMP, "fmt.vhd")
ROOT = "T:\\"


def diskpart(script):
    p = os.path.join(TMP, "dp.txt")
    open(p, "w").write(script)
    r = subprocess.run(["diskpart", "/s", p], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout


def fmt(fs):
    r = subprocess.run(["format", "T:", f"/FS:{fs}", "/Q", "/Y", "/V:TEST"], capture_output=True,
                       text=True, shell=True)
    assert r.returncode == 0, r.stdout + r.stderr


def jpeg(i):
    import io
    from PIL import Image
    b = io.BytesIO()
    Image.frombytes("RGB", (160, 120), random.Random(i).randbytes(160 * 120 * 3)).save(b, "JPEG")
    return b.getvalue()


def fill():
    files = {}
    d = ROOT + "DCIM\\100TEST"
    os.makedirs(d)
    for i in range(400):
        name, data = f"Holiday photo {i:04}.jpg", jpeg(i)
        open(os.path.join(d, name), "wb").write(data)
        files[name] = hashlib.sha256(data).hexdigest()
    return files


def scan():
    s = ScanSession(ScanTarget(kind="volume", title="R", raw_path="\\\\.\\T:", mount=ROOT))
    sc = Scanner(s, on_found=lambda b: None, on_done=lambda s: None)
    sc.run()
    assert not sc.error, sc.error
    return s


def main():
    print("phones:", phones.list_phones())
    # Like a USB stick or hard disk: no TRIM (a TRIM would erase everything at once).
    for f in ("NTFS", "ReFS"):
        subprocess.run(["fsutil", "behavior", "set", "DisableDeleteNotify", f, "1"], capture_output=True)
    diskpart(f'create vdisk file="{VHD}" maximum=600 type=fixed\nselect vdisk file="{VHD}"\n'
             "attach vdisk\ncreate partition primary\nassign letter=T\n")
    ok = True
    try:
        for before, after in (("NTFS", "NTFS"), ("FAT32", "FAT32"), ("exFAT", "exFAT"),
                              ("NTFS", "exFAT"), ("FAT32", "NTFS"), ("exFAT", "FAT32")):
            fmt(before)
            files = fill()
            subprocess.run(["powershell", "-Command", "Write-VolumeCache T"], capture_output=True)
            fmt(after)
            assert not os.path.exists(ROOT + "DCIM"), "drive should look empty"
            s = scan()
            out = os.path.join(TMP, "out")
            shutil.rmtree(out, ignore_errors=True)
            recover_files([f for f in s.found if f.quality not in ("Poor", "Erased")], "\\\\.\\T:", out)
            by_hash, named = set(), 0
            for b, _, fs in os.walk(out):
                for f in fs:
                    h = hashlib.sha256(open(os.path.join(b, f), "rb").read()).hexdigest()
                    by_hash.add(h)
                    named += files.get(f) == h
            back = sum(h in by_hash for h in files.values())
            in_folder = sum("100TEST" in f.path for f in s.found)
            print(f"{before:5} -> quick format {after:5}: {back}/400 photos identical, {named}/400 with "
                  f"their name, {in_folder} in their folder", flush=True)
            # A new NTFS file table may overwrite the first records / clusters of the old one.
            good = back >= 390 and named >= 150
            ok = ok and good
            if not good:
                print("   FAILED", [(f.full_path, f.quality, f.note) for f in s.found][:8], s.message)
        vols = [v for v in devices.all_volumes(devices.list_devices()) if v.mount == ROOT]
        print("listed as a drive:", bool(vols))
    finally:
        diskpart(f'select vdisk file="{VHD}"\ndetach vdisk\n')
    print("ALL PASSED" if ok else "SOME FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
