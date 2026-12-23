"""Command-line interface - handy for servers, NAS boxes, rescue USB sticks and
headless Linux machines (run it over SSH).

  retriva list
  retriva scan /dev/sdb --out /mnt/usb/recovered
  retriva scan disk.img --quick --types jpg,mp4 --json results.json
  retriva image /dev/sdb /mnt/usb/sdb.img
  retriva repair broken.mp4 --sample good.mp4 --out ./fixed
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

from . import APP_NAME, __version__


def _hs(n):
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return f"{n:.1f} {u}"
        n /= 1024


def cmd_list(a):
    from .core.devices import list_devices
    for d in list_devices():
        print(f"{d.raw_path or d.name:28} {_hs(d.size):>10}  {d.model}")
        for v in d.children:
            print(f"  {v.raw_path:26} {_hs(v.size):>10}  {v.fs:7} {v.label:16} {v.mount}")
    from .core.phones import list_phones
    for p in list_phones():
        print(f"{p.id:28} {'':>10}  {p.name}  ({p.state}: {p.hint})")


def cmd_scan(a):
    from .core.recovery import recover_files
    from .core.scanner import ScanSession, ScanTarget, Scanner
    from .config import settings
    kind = "image" if os.path.isfile(a.source) else ("disk" if a.disk else "volume")
    if a.source.startswith(("adb:", "mtp:", "dir:")):
        kind = "phone"
    if a.types:
        settings().carve_types = a.types.split(",")
    s = ScanSession(ScanTarget(kind=kind, title=a.source, raw_path=a.source,
                               deep=not a.quick, media_only=a.media))
    sc = Scanner(s, on_found=lambda b: None, on_done=lambda s: None)
    sc.start()
    try:
        while sc.is_alive():
            sc.join(1)
            frac = sc.ctl.fraction
            print(f"\r{sc.ctl.phase:6} {frac * 100:5.1f}%  files: {len(s.found):,}  "
                  f"{sc.ctl.status[:60]:60}", end="", flush=True)
    except KeyboardInterrupt:
        sc.ctl.stop()
        sc.join()
        print("\nStopped. Resume later from the GUI (Saved Scans).")
    print()
    if sc.error:
        print("Error:", sc.error, file=sys.stderr)
        return 1
    files = s.found if a.damaged else [f for f in s.found if f.quality not in ("Poor", "Erased")]
    if len(files) < len(s.found):
        print(f"{len(s.found) - len(files):,} overwritten or erased files left out (--damaged includes them).")
    if a.only:
        exts = set(a.only.lower().split(","))
        files = [f for f in files if f.ext in exts]
    print(f"Found {len(files):,} files ({_hs(sum(f.size for f in files))}).")
    if a.json:
        with open(a.json, "w") as fh:
            json.dump([f.to_json() for f in files], fh, indent=1, default=str)
        print("Results written to", a.json)
    if a.out:
        r = recover_files(files, a.source, a.out,
                          progress=lambda d, t, n: print(f"\rRecovering {d * 100 // max(t, 1):3d}%",
                                                         end="", flush=True))
        print(f"\nRecovered {r.ok:,} files to {a.out}; {len(r.failed)} failed.")
    return 0


def cmd_image(a):
    from .core.imaging import create_image
    t0 = time.time()
    r = create_image(a.source, a.dest, progress=lambda d, t, b: print(
        f"\r{d * 100 / max(t, 1):5.1f}%  {_hs(d)} / {_hs(t)}  bad: {_hs(b)}", end="", flush=True))
    print(f"\nDone in {time.time() - t0:.0f}s. SHA-256 {r['sha256']}")


def cmd_repair(a):
    from .core import repair
    out = a.out or os.path.dirname(os.path.abspath(a.file))
    os.makedirs(out, exist_ok=True)
    if a.file.lower().endswith((".jpg", ".jpeg", ".png")):
        r = repair.repair_photo(a.file, out, a.sample)
    elif a.sample:
        r = repair.advanced_video_repair(a.file, a.sample, out)
    else:
        r = repair.quick_video_repair(a.file, out)
    print(("OK: " if r.ok else "FAILED: ") + r.message, r.output)
    return 0 if r.ok else 1


def main(argv=None):
    p = argparse.ArgumentParser(prog="retriva", description=f"{APP_NAME} {__version__} - data recovery")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="list drives and partitions").set_defaults(fn=cmd_list)
    s = sub.add_parser("scan", help="scan a device or image")
    s.add_argument("source", help="device (/dev/sdb, \\\\.\\PhysicalDrive1, \\\\.\\E:) or image file")
    s.add_argument("--disk", action="store_true", help="treat source as a whole disk (partitions)")
    s.add_argument("--quick", action="store_true", help="file system scan only (no deep scan)")
    s.add_argument("--media", action="store_true", help="photos & videos only (deep scan)")
    s.add_argument("--types", help="deep scan signature keys, e.g. jpg,mp4,zip")
    s.add_argument("--only", help="recover only these extensions, e.g. jpg,docx")
    s.add_argument("--damaged", action="store_true", help="include overwritten / damaged files")
    s.add_argument("--out", help="recover found files into this folder")
    s.add_argument("--json", help="write results list to a JSON file")
    s.set_defaults(fn=cmd_scan)
    i = sub.add_parser("image", help="create a disk image")
    i.add_argument("source")
    i.add_argument("dest")
    i.set_defaults(fn=cmd_image)
    r = sub.add_parser("repair", help="repair a video or photo")
    r.add_argument("file")
    r.add_argument("--sample", help="working file from the same device")
    r.add_argument("--out")
    r.set_defaults(fn=cmd_repair)
    a = p.parse_args(argv)
    return a.fn(a) or 0


if __name__ == "__main__":
    sys.exit(main())
