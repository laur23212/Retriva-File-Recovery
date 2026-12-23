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


def new_disk(n):
    """A fresh, zeroed disk for every round, so older rounds leave nothing behind."""
    global VHD
    if n:
        detach()
        os.remove(VHD)
    VHD = os.path.join(TMP, f"fmt{n}.vhd")
    diskpart(f'create vdisk file="{VHD}" maximum=400 type=fixed\nselect vdisk file="{VHD}"\n'
             "attach vdisk\ncreate partition primary\nassign letter=T\n")


def detach():
    try:
        diskpart(f'select vdisk file="{VHD}"\ndetach vdisk\n')
    except AssertionError as e:
        print("detach:", str(e)[-120:])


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


def still_there(files):
    """The truth to compare with: photos whose bytes are physically still on the drive."""
    from retriva.core.blockio import BlockSource
    with BlockSource("\\\\.\\T:") as src:
        raw = b"".join(src.read(o, 16 << 20) for o in range(0, src.size, 16 << 20))
    return {n for n, d in files.items() if raw.find(d) >= 0}


def fill(seed):
    files = {}
    d = ROOT + "DCIM\\100TEST"
    os.makedirs(d)
    for i in range(400):
        name, data = f"Holiday photo {i:04}.jpg", jpeg(seed * 1000 + i)
        open(os.path.join(d, name), "wb").write(data)
        files[name] = data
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
    ok = True
    try:
        for n, (before, after) in enumerate((("NTFS", "NTFS"), ("FAT32", "FAT32"), ("exFAT", "exFAT"),
                                             ("NTFS", "exFAT"), ("FAT32", "NTFS"), ("exFAT", "FAT32"))):
            new_disk(n)
            fmt(before)
            files = fill(n)
            subprocess.run(["powershell", "-Command", "Write-VolumeCache T"], capture_output=True)
            fmt(after)
            assert not os.path.exists(ROOT + "DCIM"), "drive should look empty"
            left = still_there(files)
            s = scan()
            out = os.path.join(TMP, "out")
            shutil.rmtree(out, ignore_errors=True)
            recover_files([f for f in s.found if f.quality not in ("Poor", "Erased")], "\\\\.\\T:", out)
            want = {hashlib.sha256(d).hexdigest(): name for name, d in files.items()}
            back, named, junk = set(), set(), 0
            for b, _, fs in os.walk(out):
                for f in fs:
                    h = hashlib.sha256(open(os.path.join(b, f), "rb").read()).hexdigest()
                    if h not in want:
                        junk += f.lower().endswith(".jpg")
                        continue
                    back.add(want[h])
                    if f == want[h]:
                        named.add(f)
            in_folder = sum("100TEST" in f.path and f.name in files for f in s.found)
            print(f"{before:5} -> quick format {after:5}: {len(left)}/400 photos physically left, "
                  f"recovered {len(back)}, with their name {len(named)}, in their folder {in_folder}, "
                  f"wrongly shown as good {junk}", flush=True)
            good = back >= left and len(named) >= len(left) // 3 and junk <= 4
            ok = ok and good
            if not good:
                print("   missing", sorted(left - back)[:5], [
                    (f.full_path, f.size, f.quality, f.note) for f in s.found if f.quality == "Poor"][:4])
        vols = [v for v in devices.all_volumes(devices.list_devices()) if v.mount == ROOT]
        print("listed as a drive:", bool(vols))
    finally:
        detach()
    print("ALL PASSED" if ok else "SOME FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
