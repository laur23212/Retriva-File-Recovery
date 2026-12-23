"""Windows Recycle Bin and freedesktop (Linux) Trash readers."""
from __future__ import annotations

import datetime as _dt
import os
import struct
import sys
from pathlib import Path
from urllib.parse import unquote

from .models import FoundFile, ORIGIN_EMPTIED, ORIGIN_TRASH, Q_EXCELLENT

IS_WIN = sys.platform == "win32"


def _ft(ft):
    return (ft - 116444736000000000) / 1e7 if ft else None


def _add_tree(local: Path, orig_folder: str, orig_name: str, deleted, next_id, out):
    """A trashed item may be a whole folder: list every file inside it."""
    if local.is_dir():
        for root, _dirs, files in os.walk(local):
            rel = Path(root).relative_to(local)
            for fn in files:
                p = Path(root) / fn
                try:
                    st = p.stat()
                except OSError:
                    continue
                folder = "/".join(x for x in (orig_folder.rstrip("/"), orig_name, *rel.parts) if x)
                out.append(FoundFile(id=next_id(), name=fn, path="/" + folder.lstrip("/"),
                                     size=st.st_size, origin=ORIGIN_TRASH, local_path=str(p),
                                     mtime=st.st_mtime, deleted_time=deleted,
                                     quality=Q_EXCELLENT, note="Still in the Recycle Bin / Trash"))
    elif local.is_file():
        st = local.stat()
        out.append(FoundFile(id=next_id(), name=orig_name, path="/" + orig_folder.strip("/"),
                             size=st.st_size, origin=ORIGIN_TRASH, local_path=str(local),
                             mtime=st.st_mtime, deleted_time=deleted, quality=Q_EXCELLENT,
                             note="Still in the Recycle Bin / Trash"))


def parse_i_file(b: bytes):
    """Parse a Windows Recycle Bin $I metadata file -> (original path, size, deleted time)."""
    if len(b) < 24:
        return None
    ver, size, ft = struct.unpack_from("<QQQ", b, 0)
    if ver == 2 and len(b) >= 28:
        n = struct.unpack_from("<I", b, 24)[0]
        orig = b[28:28 + n * 2].decode("utf-16-le", "ignore").rstrip("\0")
    elif ver == 1:
        orig = b[24:24 + 520].decode("utf-16-le", "ignore").split("\0")[0]
    else:
        return None
    if len(orig) < 3 or orig[1] != ":":
        return None
    return orig, size, _ft(ft)


def remap_recycle_bin(found: list[FoundFile], read) -> list[FoundFile]:
    """Turn NTFS records found under /$Recycle.Bin ($R data + $I metadata files)
    into files with their original names and folders. ``read(offset, n)`` reads
    the raw source. Returned paths look like "/C:/Users/Ana/Desktop"."""
    meta: dict[str, tuple] = {}
    for f in found:
        if f.name.upper().startswith("$I"):
            data = f.resident
            if data is None and f.extents and 0 < f.size < 65536:
                try:
                    data = read(f.extents[0][0], f.size)
                except Exception:
                    data = None
            info = parse_i_file(data or b"")
            if info:
                meta[f.name[2:].upper()] = info
    out: list[FoundFile] = []
    for f in found:
        parts = [p for p in f.path.split("/") if p]
        # parts: ["$Recycle.Bin", "<SID>", ("$Rxxxx", sub, folders...)]
        if f.name.upper().startswith("$I") and len(parts) <= 2:
            continue                                   # metadata, not user data
        key = None
        rest: list[str] = []
        name = f.name
        if len(parts) <= 2 and f.name.upper().startswith("$R"):
            key = f.name[2:].upper()
        elif len(parts) > 2 and parts[2].upper().startswith("$R"):
            key, rest = parts[2][2:].upper(), parts[3:]
        info = meta.get(key) if key else None
        if info:
            orig, _, deleted = info
            drive, tail = orig[:2].upper(), orig[2:].replace("\\", "/")
            folder, oname = tail.rsplit("/", 1) if "/" in tail else ("", tail)
            if len(parts) > 2:                          # file inside a deleted folder
                f.path = "/" + "/".join([drive + folder.rstrip("/"), oname, *rest]).lstrip("/")
            else:
                f.path = "/" + (drive + folder).strip("/")
                name = oname
            f.deleted_time = deleted
            f.note = "Emptied from the Recycle Bin"
        else:
            f.path = "/Recycle Bin - original location unknown"
            f.note = "Emptied from the Recycle Bin (original name not found)"
        f.name = name
        f.origin = ORIGIN_EMPTIED
        out.append(f)
    return out


def emptied_recycle_bin(raw_path: str, letter: str, ctl, next_id) -> list[FoundFile]:
    """Files deleted *from* the Recycle Bin (bin emptied, or items deleted inside
    it) on one NTFS volume, with original names and folders."""
    from .blockio import BlockSource
    from .fs.ntfs import NTFSScanner
    found: list[FoundFile] = []
    with BlockSource(raw_path) as src:
        NTFSScanner(src, ctl, next_id, found.append).run("/$Recycle.Bin")
        out = remap_recycle_bin(found, src.read)
    for f in out:
        f.src = raw_path
    return out


def windows_recycle_bin(roots: list[str], next_id) -> list[FoundFile]:
    out: list[FoundFile] = []
    for root in roots:
        rb = Path(root) / "$Recycle.Bin"
        try:
            sids = [p for p in rb.iterdir() if p.is_dir()]
        except OSError:
            continue
        for sid in sids:
            try:
                infos = list(sid.glob("$I*"))
            except OSError:
                continue
            for info in infos:
                try:
                    parsed = parse_i_file(info.read_bytes())
                except Exception:
                    parsed = None
                if not parsed:
                    continue
                orig, _, deleted = parsed
                data = info.with_name("$R" + info.name[2:])
                if not data.exists():
                    continue
                drive, rest = orig[:2], orig[2:].replace("\\", "/")
                folder, name = rest.rsplit("/", 1) if "/" in rest else ("", rest)
                _add_tree(data, f"{drive}{folder}" if drive else folder, name, deleted, next_id, out)
    return out


def _linux_trash_dirs(mounts: list[str]) -> list[Path]:
    home = Path.home()
    user = os.environ.get("SUDO_USER")
    uid = os.getuid()
    if user and os.geteuid() == 0:
        import pwd
        pw = pwd.getpwnam(user)
        home, uid = Path(pw.pw_dir), pw.pw_uid
    data_home = Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share")
    if user or os.environ.get("FLATPAK_ID"):
        data_home = home / ".local/share"
    dirs = [data_home / "Trash"]
    for m in mounts:
        dirs += [Path(m) / f".Trash-{uid}", Path(m) / ".Trash" / str(uid)]
    return [d for d in dirs if (d / "info").is_dir()]


def linux_trash(mounts: list[str], next_id, only_under: str | None = None) -> list[FoundFile]:
    out: list[FoundFile] = []
    for t in _linux_trash_dirs(mounts):
        top = t.parent if t.name.startswith(".Trash-") else t.parent.parent
        for info in (t / "info").glob("*.trashinfo"):
            try:
                txt = info.read_text(errors="ignore")
            except OSError:
                continue
            orig = deleted = None
            for line in txt.splitlines():
                if line.startswith("Path="):
                    orig = unquote(line[5:])
                elif line.startswith("DeletionDate="):
                    try:
                        deleted = _dt.datetime.fromisoformat(line[13:].strip()).timestamp()
                    except ValueError:
                        pass
            if not orig:
                continue
            if not orig.startswith("/"):
                orig = str(top / orig)
            if only_under and not orig.startswith(only_under.rstrip("/") + "/"):
                continue
            folder, name = orig.rsplit("/", 1)
            _add_tree(t / "files" / info.name[:-10], folder, name, deleted, next_id, out)
    return out


def mac_trash(mounts: list[str], next_id, only_under=None) -> list[FoundFile]:
    """macOS keeps no readable record of the original folder: list the files as they are."""
    out: list[FoundFile] = []
    if only_under:
        return out
    home, uid = Path.home(), os.getuid()
    user = os.environ.get("SUDO_USER")
    if user and os.geteuid() == 0:
        import pwd
        home, uid = Path(pwd.getpwnam(user).pw_dir), pwd.getpwnam(user).pw_uid
    dirs = [home / ".Trash"] if mounts in ([], ["/"]) else []
    for t in dirs + [Path(m) / ".Trashes" / str(uid) for m in mounts]:
        try:
            items = [p for p in t.iterdir() if p.name != ".DS_Store"]
        except OSError:
            continue
        for p in items:
            _add_tree(p, "", p.name, None, next_id, out)
    return out


def scan_trash(next_id, mounts: list[str] | None = None, only_under: str | None = None):
    if IS_WIN:
        roots = mounts or [f"{d}:\\" for d in "CDEFGHIJKLMNOPQRSTUVWXYZ" if os.path.exists(f"{d}:\\")]
        res = windows_recycle_bin(roots, next_id)
        if only_under:
            ou = only_under.replace("\\", "/").rstrip("/").lower()
            res = [f for f in res if (f.path.lower().lstrip("/") + "/").startswith(ou.lstrip("/") + "/")]
        return res
    if sys.platform == "darwin":
        return mac_trash(mounts or ["/"], next_id, only_under)
    return linux_trash(mounts or ["/"], next_id, only_under)
