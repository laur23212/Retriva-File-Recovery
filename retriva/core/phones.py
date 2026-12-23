"""Phones connected with a USB cable.

A phone does not show up as a drive. It only hands over files it still has, and the
internal storage of current phones is encrypted per file: deleting a file destroys its
key. Nothing on a computer can undelete such a file, so Retriva does not pretend to.
What *is* often still there, and what this module looks for:

  * trash folders of gallery and file manager apps, and Android's hidden ".trashed-…" files
  * thumbnails: small copies of photos, often kept after the photo was deleted

Three ways in, all read-only:
  adb   Android with "USB debugging" on and the adb program installed (Windows, Linux)
  mtp   Windows' own file-transfer view of the phone (through the Windows shell)
  dir   Linux: a phone mounted by the desktop (gvfs) or by jmtpfs / simple-mtpfs
"""
from __future__ import annotations

import base64
import glob
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass

from .blockio import SourceError
from .models import FoundFile, ORIGIN_PHONE, Q_EXCELLENT, Q_GOOD, Q_POOR

IS_WIN = sys.platform == "win32"
_NOWIN = 0x08000000 if IS_WIN else 0
READY, LOCKED = "ready", "locked"


@dataclass
class Phone:
    id: str              # "adb:<serial>" | "mtp:<name>" | "dir:<path>"
    name: str
    state: str = READY
    hint: str = ""


# ------------------------------------------------------- what is a leftover ----
_TRASHED = re.compile(r"^\.(trashed|pending)-(\d{9,11})-(.+)$")
_TRASH_DIR = re.compile(r"^(\.?trash(ed|bin|es)?|\.?globaltrash|\.?recycle(\.?bin|r|d)?|\.?deleted|"
                        r"\.?recently.?deleted|\.trashbin|\$recycle\.bin|lost\.dir)$", re.I)
_THUMB_DIR = re.compile(r"^\.?(thumbnails?|thumbs|thumbcache|micro_?thumbnail.*)$", re.I)


def classify(path: str):
    """Decide whether a file on a phone is a leftover worth showing.

    Returns (group, original name, delete-by time or None, note) or None."""
    parts = [p for p in path.replace("\\", "/").split("/") if p]
    if not parts:
        return None
    name, dirs = parts[-1], parts[:-1]
    if name.lower() in (".nomedia", ".database_uuid", ".thumbdata_index"):
        return None
    m = _TRASHED.match(name)
    if m:
        if m.group(1) == "pending":
            return "Unfinished files", m.group(3), None, "Was never finished saving; may be incomplete"
        return "Trash", m.group(3), float(m.group(2)), "In the phone's trash; the phone deletes it soon"
    if any(_TRASH_DIR.match(d) for d in dirs):
        return "Trash", name, None, "In a trash folder on the phone"
    if any(_THUMB_DIR.match(d) for d in dirs):
        return "Thumbnails (small copies)", name, None, "Small preview copy, not the full-size photo"
    return None


def _found(path, size, mtime, next_id, remote="", local=None) -> FoundFile | None:
    c = classify(path)
    if c is None or size <= 0:
        return None
    group, name, _expires, note = c
    folder = "/".join(p for p in path.replace("\\", "/").split("/")[:-1] if p)
    quality = {"Trash": Q_EXCELLENT, "Unfinished files": Q_POOR}.get(group, Q_GOOD)
    return FoundFile(id=next_id(), name=name, path=f"/{group}/{folder}".rstrip("/"), size=size,
                     origin=ORIGIN_PHONE, mtime=mtime or None, remote=remote, local_path=local,
                     quality=quality, note=note,
                     is_deleted=group == "Trash")


# --------------------------------------------------------------------- adb ----
def adb_path() -> str | None:
    p = os.environ.get("RETRIVA_ADB") or shutil.which("adb")
    if p:
        return p
    cands = [os.path.join(os.path.dirname(sys.executable), "adb.exe")]
    if IS_WIN:
        cands.append(os.path.join(os.environ.get("LOCALAPPDATA", ""), "Android", "Sdk",
                                  "platform-tools", "adb.exe"))
    return next((c for c in cands if os.path.isfile(c)), None)


def _adb(args, timeout=30) -> bytes:
    try:
        return subprocess.run([adb_path(), *args], capture_output=True, timeout=timeout,
                              creationflags=_NOWIN).stdout
    except (OSError, subprocess.TimeoutExpired, TypeError):
        return b""


def _adb_phones() -> list[Phone]:
    if not adb_path():
        return []
    out = []
    for line in _adb(["devices", "-l"], 15).decode("utf-8", "replace").splitlines()[1:]:
        f = line.split()
        if len(f) < 2:
            continue
        model = next((x[6:].replace("_", " ") for x in f if x.startswith("model:")), f[0])
        if f[1] == "device":
            out.append(Phone("adb:" + f[0], model, READY, "USB debugging"))
        elif f[1] == "unauthorized":
            out.append(Phone("adb:" + f[0], model, LOCKED,
                             "Unlock the phone and tap Allow on the USB debugging question"))
    return out


def _scan_adb(serial, ctl, next_id):
    cmd = ("for r in /sdcard/ /storage/[0-9A-F]*-[0-9A-F]*/; do [ -d \"$r\" ] && "
           "find \"$r\" -type f -exec stat -c '%s|%Y|%n' {} + 2>/dev/null; done")
    p = subprocess.Popen([adb_path(), "-s", serial, "exec-out", cmd], stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, creationflags=_NOWIN)
    seen = 0
    try:
        for raw in p.stdout:
            seen += 1
            if seen % 200 == 0:
                ctl.check()
                ctl.status = f"Looking through the phone ({seen:,} files checked)"
            f = raw.decode("utf-8", "replace").rstrip("\r\n").split("|", 2)
            if len(f) != 3 or not f[0].isdigit():
                continue
            ff = _found(f[2], int(f[0]), float(f[1]) if f[1].isdigit() else None, next_id,
                        remote=f"adb:{serial}|{f[2]}")
            if ff:
                yield ff
    finally:
        p.kill()
        p.wait()
    if not seen:
        raise SourceError("The phone did not answer. Unlock it, keep the screen on and scan again.")


def _read_adb(serial, path, limit, chunk):
    p = subprocess.Popen([adb_path(), "-s", serial, "exec-out", "cat " + shlex.quote(path)],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=_NOWIN)
    try:
        left = limit
        while left > 0:
            b = p.stdout.read(min(chunk, left))
            if not b:
                raise OSError("The phone was disconnected or locked before the file was complete")
            left -= len(b)
            yield b
    finally:
        p.stdout.close()
        p.kill()
        p.wait()


# -------------------------------------------------- Linux: mounted by desktop ----
def _dir_phones() -> list[Phone]:
    if IS_WIN:
        return []
    out = []
    for p in glob.glob("/run/user/*/gvfs/mtp:*") + glob.glob("/run/user/*/gvfs/gphoto2:*"):
        m = re.search(r"host=([^/]+)$", p)
        name = re.sub(r"%[0-9A-F]{2}", " ", m.group(1)) if m else "Phone"
        out.append(Phone("dir:" + p, name.replace("_", " "), READY, "File transfer"))
    try:
        with open("/proc/mounts", encoding="utf-8") as fh:
            for line in fh:
                dev, mnt, fs = line.split()[:3]
                if fs in ("fuse.jmtpfs", "fuse.simple-mtpfs", "fuse.go-mtpfs"):
                    mnt = mnt.replace("\\040", " ")
                    out.append(Phone("dir:" + mnt, os.path.basename(mnt), READY, "File transfer"))
    except OSError:
        pass
    return out


def _scan_dir(root, ctl, next_id):
    def fail(e):
        if e.filename == root:
            raise SourceError("The phone's files are not readable. Unlock it and choose File transfer. "
                          "If Retriva runs with sudo, start it without sudo for phones.") from e
    n = 0
    for base, _dirs, files in os.walk(root, onerror=fail):
        ctl.check()
        for fn in files:
            n += 1
            if n % 200 == 0:
                ctl.check()
                ctl.status = f"Looking through the phone ({n:,} files checked)"
            p = os.path.join(base, fn)
            rel = os.path.relpath(p, root)
            if classify(rel) is None:
                continue
            try:
                st = os.stat(p)
            except OSError:
                continue
            f = _found(rel, st.st_size, st.st_mtime, next_id, local=p)
            if f:
                yield f


# ------------------------------------------------------- Windows: shell (MTP) ----
_PS_HEAD = r"""
$ErrorActionPreference='SilentlyContinue'
[Console]::OutputEncoding=New-Object System.Text.UTF8Encoding $false
$sh=New-Object -ComObject Shell.Application
"""
_PS_LIST = _PS_HEAD + r"""
foreach($i in $sh.NameSpace(17).Items()){
  if($i.IsFolder -and -not $i.IsFileSystem -and $i.Path -match 'usb#|wpd|\\\\\?\\'){
    $n=@($i.GetFolder.Items()).Count
    [Console]::Out.WriteLine((@{name=$i.Name;roots=$n}|ConvertTo-Json -Compress)) } }
"""
_PS_SCAN = _PS_HEAD + r"""
$dev=$sh.NameSpace(17).Items()|?{$_.Name -eq $name -and -not $_.IsFileSystem}|select -First 1
function Walk($f,$p,$d){
  if($d -gt 14){return}
  foreach($i in $f.Items()){
    $q="$p/$($i.Name)"
    if($i.IsFolder){ Walk $i.GetFolder $q ($d+1) }
    else{
      $s=$i.ExtendedProperty('System.Size'); if($s -eq $null){$s=$i.Size}
      $n=$i.ExtendedProperty('System.FileName'); if($n){$q="$p/$n"}
      $m=0; try{$m=[int64](([datetime]$i.ExtendedProperty('System.DateModified')).ToUniversalTime()-[datetime]'1970-01-01').TotalSeconds}catch{}
      [Console]::Out.WriteLine((@{p=$q;s=[int64]$s;m=$m;i=$i.Name}|ConvertTo-Json -Compress)) } } }
if($dev){ Walk $dev.GetFolder '' 0 }
"""
_PS_COPY = _PS_HEAD + r"""
$it=$sh.NameSpace(17).Items()|?{$_.Name -eq $name -and -not $_.IsFileSystem}|select -First 1
foreach($part in $parts){ if($it){ $it=$it.GetFolder.Items()|?{$_.Name -eq $part}|select -First 1 } }
if($it){
  $sh.NameSpace($dest).CopyHere($it,0x614)
  $last=-1; $same=0
  for($k=0;$k -lt 7200 -and $same -lt 4;$k++){
    Start-Sleep -Milliseconds 250
    $f=Get-ChildItem -LiteralPath $dest -Force|select -First 1
    if($f){ if($f.Length -eq $last -and ($f.Length -ge $size -or $k -gt 240)){$same++}else{$same=0}; $last=$f.Length }
    elseif($k -gt 120){break} } }
"""


def _ps_text(s: str) -> str:
    """A PowerShell expression for any text; names from the phone never become code."""
    b = base64.b64encode(s.encode("utf-8")).decode()
    return f"[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{b}'))"


def _ps_cmd(script: str, **values) -> list[str]:
    head = ""
    for k, v in values.items():
        if isinstance(v, int):
            head += f"${k}={v}\n"
        elif isinstance(v, list):
            head += f"${k}=@({','.join(_ps_text(x) for x in v)})\n"
        else:
            head += f"${k}={_ps_text(v)}\n"
    enc = base64.b64encode((head + script).encode("utf-16-le")).decode()
    return ["powershell", "-NoProfile", "-STA", "-NonInteractive", "-EncodedCommand", enc]


def _mtp_phones() -> list[Phone]:
    if not IS_WIN:
        return []
    try:
        out = subprocess.run(_ps_cmd(_PS_LIST), capture_output=True, timeout=25,
                             creationflags=_NOWIN).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.TimeoutExpired):
        return []
    res = []
    for line in out.splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        ok = d.get("roots", 0) > 0
        res.append(Phone("mtp:" + d["name"], d["name"], READY if ok else LOCKED, "File transfer" if ok
                         else "Unlock it and choose File transfer in its USB notification"))
    return res


def _scan_mtp(name, ctl, next_id):
    p = subprocess.Popen(_ps_cmd(_PS_SCAN, name=name), stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, creationflags=_NOWIN)
    n = 0
    try:
        for raw in p.stdout:
            n += 1
            if n % 50 == 0:
                ctl.check()
                ctl.status = f"Looking through the phone ({n:,} files checked)"
            try:
                d = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            shown = d["p"].strip("/").split("/")[:-1] + [d["i"]]
            f = _found(d["p"], int(d["s"] or 0), d["m"], next_id,
                       remote=f"mtp:{name}|" + "/".join(shown))
            if f:
                yield f
    finally:
        p.kill()
        p.wait()
    if not n:
        raise SourceError("The phone shows no files. Unlock it and choose File transfer (MTP), then scan again.")


def _read_mtp(name, path, limit, chunk, size):
    d = tempfile.mkdtemp(prefix="retriva-phone-")
    try:
        subprocess.run(_ps_cmd(_PS_COPY, name=name, parts=path.split("/"), dest=d, size=size),
                       capture_output=True, timeout=1900, creationflags=_NOWIN)
        got = os.listdir(d)
        if not got:
            raise OSError("The phone did not hand over this file. Unlock it and try again.")
        with open(os.path.join(d, got[0]), "rb") as fh:
            left = limit
            while left > 0:
                b = fh.read(min(chunk, left))
                if not b:
                    raise OSError("The phone sent only part of this file")
                left -= len(b)
                yield b
    finally:
        shutil.rmtree(d, ignore_errors=True)


# -------------------------------------------------------------- public API ----
def list_phones() -> list[Phone]:
    out: list[Phone] = []
    for fn in (_adb_phones, _mtp_phones, _dir_phones):
        try:
            out += fn()
        except Exception:
            continue
    return out


def scan_phone(phone_id: str, ctl, next_id):
    kind, _, ref = phone_id.partition(":")
    ctl.status = "Looking through the phone's trash and thumbnail folders"
    yield from {"adb": _scan_adb, "mtp": _scan_mtp, "dir": _scan_dir}[kind](ref, ctl, next_id)


def read_remote(remote: str, limit: int, chunk: int):
    kind, _, rest = remote.partition(":")
    dev, _, path = rest.partition("|")
    if kind == "adb":
        yield from _read_adb(dev, path, limit, chunk)
    else:
        yield from _read_mtp(dev, path, limit, chunk, limit)
