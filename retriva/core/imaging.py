"""Sector-by-sector disk imaging with bad-sector skipping.

Imaging a failing drive first, and then scanning the image, is the safest way
to recover from it: the drive is read exactly once, sequentially.
"""
from __future__ import annotations

import hashlib
import os
import time

from .blockio import BlockSource

IMAGE_EXTS = (".img", ".dd", ".raw", ".bin", ".iso", ".vhd", ".001")


def create_image(raw_path: str, dest: str, progress=None, cancelled=None,
                 chunk: int = 8 << 20) -> dict:
    """Copy ``raw_path`` to ``dest``. Unreadable sectors are zero-filled and
    listed in ``dest + '.badsectors.txt'``. Returns a summary dict."""
    src = BlockSource(raw_path, retries=1)
    h = hashlib.sha256()
    t0 = time.time()
    pos = 0
    try:
        with open(dest, "wb") as out:
            while pos < src.size:
                if cancelled and cancelled():
                    break
                data = src.read(pos, min(chunk, src.size - pos))
                if not data:
                    break
                out.write(data)
                h.update(data)
                pos += len(data)
                if progress:
                    bad = sum(l for _, l in src.bad_ranges)
                    progress(pos, src.size, bad)
        bad = list(src.bad_ranges)
        if bad:
            with open(dest + ".badsectors.txt", "w") as fh:
                fh.write("# offset_bytes length_bytes (zero-filled in image)\n")
                for o, l in bad:
                    fh.write(f"{o} {l}\n")
        complete = pos >= src.size
        if complete:
            with open(dest + ".sha256", "w") as fh:
                fh.write(f"{h.hexdigest()}  {os.path.basename(dest)}\n")
        return {"bytes": pos, "size": src.size, "bad_bytes": sum(l for _, l in bad),
                "sha256": h.hexdigest() if complete else "", "seconds": time.time() - t0,
                "complete": complete}
    finally:
        src.close()
