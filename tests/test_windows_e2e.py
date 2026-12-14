"""End-to-end test on real Windows (run by GitHub Actions on windows-latest, as admin).

Creates an NTFS virtual disk, deletes files the three common ways, then runs
Retriva's real scan + recovery code on \\\\.\\R: and checks the recovered bytes.
"""
import ctypes
import faulthandler
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from retriva.core import devices  # noqa: E402
from retriva.core.recovery import recover_files  # noqa: E402
from retriva.core.scanner import ScanSession, ScanTarget, Scanner  # noqa: E402

L = "R"
ROOT = f"{L}:\\"
TMP = tempfile.mkdtemp()


def diskpart(script):
    p = os.path.join(TMP, "dp.txt")
    open(p, "w").write(script)
    r = subprocess.run(["diskpart", "/s", p], capture_output=True, text=True)
    print(r.stdout[-600:])
    return r.returncode == 0


def make_disk():
    vhd = os.path.join(TMP, "retriva-test.vhd")
    ok = diskpart(f"""create vdisk file="{vhd}" maximum=256 type=fixed
select vdisk file="{vhd}"
attach vdisk
create partition primary
format fs=ntfs quick label=RTEST
assign letter={L}
""")
    assert ok and os.path.isdir(ROOT), "could not create the test NTFS disk"
    return vhd


def send_to_recycle_bin(path):
    """Delete like Explorer does (to the Recycle Bin)."""
    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", ctypes.c_void_p), ("wFunc", ctypes.c_uint),
                    ("pFrom", ctypes.c_wchar_p), ("pTo", ctypes.c_wchar_p),
                    ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", ctypes.c_bool),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", ctypes.c_wchar_p)]
    op = SHFILEOPSTRUCTW(None, 3, path + "\0", None, 0x0040 | 0x0010 | 0x0004 | 0x0400, False, None, None)
    return ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) == 0


def empty_recycle_bin():
    return ctypes.windll.shell32.SHEmptyRecycleBinW(None, ROOT, 0x7)


def sha(b):
    return hashlib.sha256(b).hexdigest()


def main():
    import time
    faulthandler.dump_traceback_later(240, repeat=True)   # show where we are if slow
    t0 = time.time()

    def step(msg):
        print(f"[{time.time() - t0:6.1f}s] {msg}", flush=True)
    print("admin:", devices.is_admin())
    # Hard drives, USB sticks and SD cards don't erase deleted data; simulate that by
    # turning TRIM off (restored at the end). SSD behaviour is checked separately.
    subprocess.run(["fsutil", "behavior", "set", "DisableDeleteNotify", "NTFS", "1"])
    step("creating virtual NTFS disk")
    make_disk()
    step("disk ready")
    desk = os.path.join(ROOT, "Users", "Ana", "Desktop")
    docs = os.path.join(ROOT, "Users", "Ana", "Documents", "Taxes")
    os.makedirs(desk)
    os.makedirs(docs)
    from PIL import Image
    data = {}

    def put(path, b):
        with open(path, "wb") as fh:
            fh.write(b)
            fh.flush()
            os.fsync(fh.fileno())      # real files are on disk long before they're deleted
        data[path] = b

    im = Image.effect_mandelbrot((800, 600), (-2, -1.2, 1, 1.2), 80).convert("RGB")
    import io
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=90)
    put(os.path.join(desk, "Holiday photo.jpg"), buf.getvalue())
    xb = io.BytesIO()
    with zipfile.ZipFile(xb, "w", zipfile.ZIP_DEFLATED) as z:   # a real .xlsx (ZIP) file
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("xl/workbook.xml", "<workbook/>")
        z.writestr("xl/worksheets/sheet1.xml", os.urandom(40_000).hex())
    put(os.path.join(desk, "budget 2026.xlsx"), xb.getvalue())
    put(os.path.join(docs, "tax return.pdf"), b"%PDF-1.4\n" + os.urandom(120_000) + b"\n%%EOF\n")
    zb = io.BytesIO()
    with zipfile.ZipFile(zb, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", "x" * 50_000)
    put(os.path.join(docs, "letter.docx"), zb.getvalue())
    keep = os.path.join(ROOT, "keep.txt")
    put(keep, b"still here")
    subprocess.run(["fsutil", "behavior", "query", "DisableDeleteNotify"])

    time.sleep(2)
    step("files written")
    # 2) Delete to Recycle Bin, then empty the Recycle Bin
    rb_ok = send_to_recycle_bin(os.path.join(desk, "Holiday photo.jpg"))
    # 3) Delete a whole folder to the Recycle Bin
    rb_ok &= send_to_recycle_bin(docs)
    step(f"recycle bin delete: {rb_ok}")
    print("empty:", empty_recycle_bin(), flush=True)
    step("recycle bin emptied")
    # 1) Shift+Delete
    os.remove(os.path.join(desk, "budget 2026.xlsx"))
    subprocess.run(["cmd", "/c", f"dir /a /s {ROOT}$Recycle.Bin"], capture_output=False)

    print("\n--- retriva list ---")
    for d in devices.list_devices():
        print(d.name, d.raw_path, d.size, [(v.name, v.fs, v.mount) for v in d.children])

    from retriva.core.blockio import BlockSource
    with BlockSource(f"\\\\.\\{L}:") as b:
        step(f"raw volume: size={b.size:,} sector={b.sector_size}")
        for off, n in ((0, 16 << 20), (1 << 20, 4096), (b.size - (1 << 20), 1 << 20)):
            t = time.time()
            d = b.read(off, n)
            step(f"  read {n:>9,} @ {off:>12,}: got {len(d):,} in {time.time() - t:.3f}s")
        step(f"  read errors: {b.errors[:5]}  bad ranges: {b.bad_ranges[:5]}")

    expected = {k: v for k, v in data.items() if k != keep}
    results = {}
    for kind, target in (
        ("drive R:", ScanTarget(kind="volume", title="R:", raw_path=f"\\\\.\\{L}:", mount=ROOT,
                                fs="NTFS", deep=True)),
        ("Desktop folder", ScanTarget(kind="folder", title="Desktop", raw_path=f"\\\\.\\{L}:",
                                      mount=ROOT, folder=desk, fs="NTFS")),
        ("Recycle Bin", ScanTarget(kind="trash", title="Recycle Bin", deep=False)),
    ):
        step(f"scanning {kind}")
        s = ScanSession(target)
        sc = Scanner(s, on_found=lambda b: None, on_done=lambda x: None)
        sc.run()
        step(f"scan of {kind} finished; read errors: {sc.read_errors[:3]}")
        print(f"\n--- {kind}: {len(s.found)} found, error={sc.error!r}")
        with BlockSource(f"\\\\.\\{L}:") as dbg:
            for f in s.found[:40]:
                head = dbg.read(f.extents[0][0], 8).hex() if f.extents else "-"
                print(f"   {f.origin:15} {f.quality:9} {f.size:>8}  {f.full_path}  "
                      f"src={f.src or '-'} ext={f.extents[:2]} head={head}")
        out = os.path.join(TMP, "out-" + kind.split()[0])
        r = recover_files([f for f in s.found if f.origin != "carved" or kind == "drive R:"],
                          target.raw_path, out)
        got = {}
        for rt, _, fs in os.walk(out):
            for fn in fs:
                got[sha(open(os.path.join(rt, fn), "rb").read())] = os.path.join(rt, fn)
        want = {k: v for k, v in expected.items()
                if (kind != "Desktop folder" or k.startswith(desk))
                and (kind != "Recycle Bin" or "budget" not in k)}   # Shift+Delete skips the bin
        wrong = [f.full_path for f in s.found if f.quality == "Erased"]
        if wrong:
            print("   WRONGLY MARKED ERASED:", wrong)
        ok = [k for k, v in want.items() if sha(v) in got]
        results[kind] = (len(ok), len(want), sc.error or ("erased-flag" if wrong else ""))
        print(f"   recovered byte-identical: {len(ok)}/{len(want)}; failed writes: {r.failed[:3]}")
        names = {f.name for f in s.found}
        print("   original names found:", sorted(n for n in names if not n.startswith(("JPG_", "PDF_", "ZIP_", "DOCX_")))[:20])

    # ---- restore points: a file deleted after a snapshot comes back intact
    step("restore point test")
    rp_dir = os.path.join(ROOT, "Users", "Ana", "Pictures")
    os.makedirs(rp_dir)
    rp_data = os.urandom(80_000)
    with open(os.path.join(rp_dir, "family.jpg"), "wb") as fh:
        fh.write(b"\xff\xd8\xff" + rp_data)
    r = subprocess.run(["powershell", "-NoProfile", "-Command",
                        f"(Get-WmiObject -List Win32_ShadowCopy).Create('{ROOT}','ClientAccessible').ReturnValue"],
                       capture_output=True, text=True)
    step(f"shadow copy created: {r.stdout.strip()} {r.stderr.strip()[:200]}")
    os.remove(os.path.join(rp_dir, "family.jpg"))
    from retriva.core.shadow import list_shadows
    step(f"shadows: {list_shadows()}")
    s = ScanSession(ScanTarget(kind="folder", title="Pictures", raw_path=f"\\\\.\\{L}:",
                               mount=ROOT, folder=rp_dir, fs="NTFS"))
    sc = Scanner(s, on_found=lambda b: None, on_done=lambda x: None)
    sc.run()
    rp = [f for f in s.found if f.origin == "restore-point"]
    for f in s.found:
        print(f"   {f.origin:15} {f.quality:9} {f.size:>8}  {f.full_path}  {f.note}")
    out = os.path.join(TMP, "out-rp")
    recover_files(rp, "", out)
    ok_rp = any(open(os.path.join(rt, fn), "rb").read() == b"\xff\xd8\xff" + rp_data
                for rt, _, fs in os.walk(out) for fn in fs)
    results["restore point"] = (int(ok_rp), 1, sc.error)
    print("   restore point copy identical:", ok_rp)

    subprocess.run(["fsutil", "behavior", "set", "DisableDeleteNotify", "NTFS", "0"])
    diskpart(f'select vdisk file="{os.path.join(TMP, "retriva-test.vhd")}"\ndetach vdisk\n')
    print("\nSUMMARY", json.dumps(results))
    bad = [k for k, (a, b, e) in results.items() if a < b or e]
    if bad:
        print("FAILED:", bad)
        sys.exit(1)
    print("ALL WINDOWS CHECKS PASSED")


if __name__ == "__main__":
    main()
