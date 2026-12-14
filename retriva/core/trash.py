"""Windows Recycle Bin and freedesktop (Linux) Trash readers."""
from __future__ import annotations

import datetime as _dt
import os
import struct
import sys
from pathlib import Path
from urllib.parse import unquote

from .models import FoundFile, ORIGIN_TRASH, Q_EXCELLENT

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
                                     quality=Q_EXCELLENT, note="In Recycle Bin / Trash"))
    elif local.is_file():
        st = local.stat()
        out.append(FoundFile(id=next_id(), name=orig_name, path="/" + orig_folder.strip("/"),
                             size=st.st_size, origin=ORIGIN_TRASH, local_path=str(local),
                             mtime=st.st_mtime, deleted_time=deleted, quality=Q_EXCELLENT,
                             note="In Recycle Bin / Trash"))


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
                    b = info.read_bytes()
                    ver = struct.unpack_from("<Q", b, 0)[0]
                    deleted = _ft(struct.unpack_from("<Q", b, 16)[0])
                    if ver == 2:
                        n = struct.unpack_from("<I", b, 24)[0]
                        orig = b[28:28 + n * 2].decode("utf-16-le", "ignore").rstrip("\0")
                    else:
                        orig = b[24:24 + 520].decode("utf-16-le", "ignore").split("\0")[0]
                except Exception:
                    continue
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
    if user:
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


def scan_trash(next_id, mounts: list[str] | None = None, only_under: str | None = None):
    if IS_WIN:
        roots = mounts or [f"{d}:\\" for d in "CDEFGHIJKLMNOPQRSTUVWXYZ" if os.path.exists(f"{d}:\\")]
        res = windows_recycle_bin(roots, next_id)
        if only_under:
            ou = only_under.replace("\\", "/").rstrip("/").lower()
            res = [f for f in res if (f.path.lower().lstrip("/") + "/").startswith(ou.lstrip("/") + "/")]
        return res
    return linux_trash(mounts or ["/"], next_id, only_under)
