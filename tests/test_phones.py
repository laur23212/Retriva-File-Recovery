"""Phone scan tests with a stand-in "adb" program and a folder that looks like a mounted
phone. They do not replace a try with a real phone.   python tests/test_phones.py"""
import os
import shutil
import stat
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from retriva.core import phones  # noqa
from retriva.core.recovery import recover_files  # noqa
from retriva.core.scanner import ScanSession, ScanTarget, Scanner  # noqa

W = tempfile.mkdtemp(prefix="retriva-phone-test-")
SD = os.path.join(W, "store")
TREE = {
    "DCIM/Camera/IMG_1.jpg": None,                                    # existing file: not listed
    "DCIM/Camera/.trashed-1767225600-IMG 2's.jpg": ("Trash", "IMG 2's.jpg"),
    "Android/.Trash/com.sec.android.gallery3d/a.mp4": ("Trash", "a.mp4"),
    "DCIM/.thumbnails/123.jpg": ("Thumbnails (small copies)", "123.jpg"),
    "Android/media/com.whatsapp/WhatsApp/Media/WhatsApp Images/w.jpg": None,
    "Android/media/com.whatsapp/WhatsApp/Databases/msgstore.db.crypt14": None,
    "Download/setup.apk": None,
    "DCIM/.thumbnails/.nomedia": None,
}
for i, p in enumerate(TREE):
    f = os.path.join(SD, p)
    os.makedirs(os.path.dirname(f), exist_ok=True)
    open(f, "wb").write(os.urandom(5000 + i) + b"\r\n\n")

FAKE = os.path.join(W, "adb")
open(FAKE, "w").write(f"""#!/bin/sh
if [ "$1" = devices ]; then
  printf 'List of devices attached\\nABC123 device usb:1 product:x model:Pixel_7 device:p\\nXYZ unauthorized usb:2\\n'; exit; fi
exec sh -c "$(printf '%s' "$4" | sed 's#/sdcard/#{SD}/#')"
""")
os.chmod(FAKE, os.stat(FAKE).st_mode | stat.S_IXUSR)
os.environ["RETRIVA_ADB"] = FAKE


def scan(pid):
    s = ScanSession(ScanTarget(kind="phone", title="p", raw_path=pid))
    sc = Scanner(s, on_found=lambda b: None, on_done=lambda s: None)
    sc.run()
    assert not sc.error and s.phase == "done", sc.error
    want = sorted(v for v in TREE.values() if v)
    assert sorted((f.path.split("/")[1], f.name) for f in s.found) == want, [f.full_path for f in s.found]
    out = os.path.join(W, "out")
    shutil.rmtree(out, ignore_errors=True)
    loaded = ScanSession.load(s.file)
    r = recover_files(loaded.found, pid, out)
    assert r.ok == len(want) and not r.failed, r.failed
    src = {open(os.path.join(SD, p), "rb").read() for p, v in TREE.items() if v}
    got = {open(os.path.join(b, f), "rb").read() for b, _, fs in os.walk(out) for f in fs}
    assert src == got
    print("OK", pid.split(":")[0], len(want), "leftovers found and copied byte-identical")


if __name__ == "__main__":
    ps = phones._adb_phones()
    assert [(p.name, p.state) for p in ps] == [("Pixel 7", "ready"), ("XYZ", "locked")], ps
    scan("adb:ABC123")
    scan("dir:" + SD)
    shutil.rmtree(W, ignore_errors=True)
    print("ALL PASSED")
