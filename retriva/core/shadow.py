"""Deleted files from Windows restore points (Volume Shadow Copies).

SSDs erase deleted data almost immediately (TRIM), so raw recovery often finds
only empty files there. Windows, however, keeps snapshots of the drive
("restore points" / "Previous versions"). A file that is gone now but existed
when a snapshot was taken can be copied back from it, intact.

This module only reads snapshots that already exist; it never creates,
changes or deletes them.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import subprocess
import sys

from .models import FoundFile, Q_EXCELLENT

IS_WIN = sys.platform == "win32"
ORIGIN_SHADOW = "restore-point"


def _ps(cmd: str, timeout=40) -> str:
    try:
        return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
                              capture_output=True, text=True, timeout=timeout,
                              creationflags=0x08000000).stdout
    except Exception:
        return ""


def _wmi_time(v) -> float | None:
    """CIM datetime -> unix time. PowerShell may give '/Date(ms)/' or a string."""
    if isinstance(v, dict) and "value" in v:
        v = v["value"]
    if isinstance(v, str):
        if v.startswith("/Date("):
            try:
                return int(v[6:].split(")")[0].split("+")[0].split("-")[0]) / 1000
            except ValueError:
                return None
        try:
            return _dt.datetime.fromisoformat(v[:19]).timestamp()
        except ValueError:
            return None
    return None


def list_shadows() -> list[dict]:
    """[{device, created, letter}] for every shadow copy, newest first."""
    if not IS_WIN:
        return []
    out = _ps("$v=@{}; Get-CimInstance Win32_Volume | ForEach-Object { $v[$_.DeviceID]=$_.DriveLetter };"
              "Get-CimInstance Win32_ShadowCopy | ForEach-Object { [pscustomobject]@{"
              "device=$_.DeviceObject; created=$_.InstallDate.ToString('s'); "
              "letter=$v[$_.VolumeName] } } | ConvertTo-Json -Compress")
    try:
        data = json.loads(out) if out.strip() else []
    except json.JSONDecodeError:
        return []
    data = data if isinstance(data, list) else [data]
    res = []
    for d in data:
        if d.get("device") and d.get("letter"):
            res.append({"device": d["device"], "letter": str(d["letter"]).upper()[:2],
                        "created": _wmi_time(d.get("created"))})
    res.sort(key=lambda d: d["created"] or 0, reverse=True)
    return res


def deleted_from_shadows(folder: str, ctl=None, next_id=None, max_files=300_000) -> list[FoundFile]:
    """Files under ``folder`` (e.g. C:\\Users\\Ana\\Desktop) that exist in a restore
    point but not on the drive any more. Paths are returned volume-relative
    ("/Users/Ana/Desktop"), the newest snapshot copy wins."""
    folder = os.path.abspath(folder)
    letter = folder[:2].upper()
    rel = folder[2:].strip("\\/")
    found: dict[str, FoundFile] = {}
    seen = 0
    for sh in list_shadows():
        if sh["letter"] != letter:
            continue
        base = sh["device"].rstrip("\\") + "\\" + rel
        if not os.path.isdir(base + "\\"):
            continue
        when = _dt.datetime.fromtimestamp(sh["created"]).strftime("%Y-%m-%d %H:%M") \
            if sh["created"] else "unknown date"
        for root, dirs, files in os.walk(base + "\\"):
            if ctl is not None:
                ctl.check()
            sub = root[len(base):].strip("\\")
            for fn in files:
                seen += 1
                if seen > max_files:
                    return list(found.values())
                inner = os.path.join(sub, fn) if sub else fn
                live = os.path.join(folder, inner)
                key = inner.lower()
                if key in found or os.path.exists(live):
                    continue
                p = os.path.join(root, fn)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                vpath = "/" + "/".join(x for x in (rel.replace("\\", "/"), sub.replace("\\", "/")) if x)
                found[key] = FoundFile(id=next_id() if next_id else 0, name=fn, path=vpath,
                                       size=st.st_size, origin=ORIGIN_SHADOW, local_path=p,
                                       mtime=st.st_mtime, quality=Q_EXCELLENT,
                                       note=f"Copied from Windows restore point of {when}")
    return list(found.values())
