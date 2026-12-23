"""Write recovered files to a destination folder."""
from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass, field

from .blockio import BlockSource
from .models import FoundFile, iter_file_data

_BAD = re.compile(r'[<>:"|?*\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
             *(f"LPT{i}" for i in range(1, 10))}


def safe_name(name: str) -> str:
    name = _BAD.sub("_", name.replace("/", "_").replace("\\", "_")).strip(" .") or "unnamed"
    if name.split(".")[0].upper() in _RESERVED:
        name = "_" + name
    return name[:240]


def unique_path(path: str) -> str:
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    i = 2
    while os.path.exists(f"{base} ({i}){ext}"):
        i += 1
    return f"{base} ({i}){ext}"


@dataclass
class RecoveryResult:
    ok: int = 0
    failed: list[tuple[str, str]] = field(default_factory=list)
    bytes: int = 0
    cancelled: bool = False
    saved: list[tuple[FoundFile, str]] = field(default_factory=list)   # (file, where it is now)


def recover_files(files: list[FoundFile], raw_path: str | None, dest: str,
                  keep_structure: bool = True, progress=None, cancelled=None) -> RecoveryResult:
    """Copy each file's data to ``dest``. ``progress(done_bytes, total_bytes, name)``."""
    res = RecoveryResult()
    total = sum(f.size for f in files) or 1
    sources: dict[str, BlockSource] = {}

    def source_for(f):
        path = f.src or raw_path
        if not f.extents or not path:
            return None
        if path not in sources:
            sources[path] = BlockSource(path)
        return sources[path]
    try:
        done = 0
        for f in files:
            if cancelled and cancelled():
                res.cancelled = True
                break
            folder = dest
            if keep_structure:
                parts = [safe_name(p) for p in f.path.replace("\\", "/").split("/") if p]
                folder = os.path.join(dest, *parts)
            try:
                os.makedirs(folder, exist_ok=True)
                out = unique_path(os.path.join(folder, safe_name(f.name)))
                written = 0
                with open(out, "wb") as fh:
                    for chunk in iter_file_data(f, source_for(f)):
                        fh.write(chunk)
                        written += len(chunk)
                        done += len(chunk)
                        if progress:
                            progress(done, total, f.name)
                        if cancelled and cancelled():
                            res.cancelled = True
                            break
                if res.cancelled:                 # don't leave a half-written file behind
                    os.remove(out)
                    break
                if written < f.size:
                    res.failed.append((f.full_path, "only part of the file could be read"))
                    continue
                if f.mtime:
                    try:
                        os.utime(out, (f.mtime, f.mtime))
                    except (OSError, OverflowError, ValueError):
                        pass
                res.ok += 1
                res.saved.append((f, out))
                res.bytes += written
            except Exception as e:
                res.failed.append((f.full_path, str(e)))
    finally:
        for s in sources.values():
            s.close()
    return res


def open_folder(path: str):
    import subprocess
    if sys.platform == "win32":
        os.startfile(path)  # noqa
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", path])
