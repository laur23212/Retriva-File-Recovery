"""Enumerate disks, partitions and volumes on Windows and Linux."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"


@dataclass
class Device:
    id: str
    name: str                 # display name, e.g. "Windows (C:)" or "sdb1"
    raw_path: str             # path to open for raw reads
    size: int = 0
    used: int | None = None
    fs: str = ""
    label: str = ""
    mount: str = ""           # mount point / drive root, if mounted
    kind: str = "volume"      # "volume" | "disk"
    removable: bool = False
    model: str = ""
    children: list["Device"] = field(default_factory=list)

    @property
    def title(self) -> str:
        if IS_WIN and self.mount:
            letter = self.mount.rstrip("\\")
            return f"{self.label or 'Local Disk'} ({letter})"
        if self.label:
            return f"{self.label} ({self.name})"
        return self.name


def _run(cmd: list[str], timeout=15) -> str:
    flags = 0x08000000 if IS_WIN else 0   # CREATE_NO_WINDOW
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                              creationflags=flags).stdout
    except Exception:
        return ""


# ---------------------------------------------------------------- Linux ----
def _linux_devices() -> list[Device]:
    out = _run(["lsblk", "-J", "-b", "-o",
                "NAME,PATH,SIZE,TYPE,FSTYPE,LABEL,MOUNTPOINT,MODEL,RM,HOTPLUG,TRAN"])
    devices: list[Device] = []
    try:
        tree = json.loads(out)["blockdevices"]
    except Exception:
        tree = []

    def mk(n: dict, kind: str) -> Device:
        mount = n.get("mountpoint") or ""
        used = None
        if mount:
            try:
                du = shutil.disk_usage(mount)
                used = du.used
            except Exception:
                pass
        rm = str(n.get("rm")) in ("1", "True", "true") or str(n.get("hotplug")) in ("1", "True", "true")
        return Device(id=n.get("path") or "/dev/" + n["name"], name=n["name"],
                      raw_path=n.get("path") or "/dev/" + n["name"],
                      size=int(n.get("size") or 0), used=used, fs=n.get("fstype") or "",
                      label=n.get("label") or "", mount=mount, kind=kind,
                      removable=rm or (n.get("tran") == "usb"),
                      model=(n.get("model") or "").strip())

    for d in tree:
        if d.get("type") not in ("disk",) or d["name"].startswith(("loop", "zram", "ram")):
            if d.get("type") == "loop" and d.get("children") is None and d.get("fstype"):
                pass
            else:
                continue
        disk = mk(d, "disk")
        for c in d.get("children") or []:
            if c.get("type") in ("part", "crypt", "lvm"):
                v = mk(c, "volume")
                v.removable = v.removable or disk.removable
                disk.children.append(v)
            for cc in c.get("children") or []:          # LUKS / LVM nesting
                v = mk(cc, "volume")
                v.removable = disk.removable
                disk.children.append(v)
        if not disk.children and disk.fs:              # unpartitioned device
            v = mk(d, "volume")
            v.removable = disk.removable
            disk.children.append(v)
        devices.append(disk)
    if not devices:      # fallback without lsblk
        for line in Path("/proc/partitions").read_text().splitlines()[2:]:
            parts = line.split()
            if len(parts) == 4 and not parts[3].startswith(("loop", "ram")):
                devices.append(Device(id="/dev/" + parts[3], name=parts[3],
                                      raw_path="/dev/" + parts[3],
                                      size=int(parts[2]) * 1024, kind="disk"))
    return devices


# -------------------------------------------------------------- Windows ----
def _windows_devices() -> list[Device]:
    import ctypes
    k32 = ctypes.windll.kernel32
    volumes: list[Device] = []
    buf = ctypes.create_unicode_buffer(512)
    k32.GetLogicalDriveStringsW(512, buf)
    roots = [r for r in buf[:].split("\0") if r]
    for root in roots:
        dtype = k32.GetDriveTypeW(root)
        if dtype not in (2, 3):          # removable, fixed
            continue
        label = ctypes.create_unicode_buffer(261)
        fsname = ctypes.create_unicode_buffer(261)
        k32.GetVolumeInformationW(root, label, 261, None, None, None, fsname, 261)
        free, total, tfree = (ctypes.c_ulonglong(), ctypes.c_ulonglong(), ctypes.c_ulonglong())
        size = used = 0
        if k32.GetDiskFreeSpaceExW(root, ctypes.byref(free), ctypes.byref(total), ctypes.byref(tfree)):
            size, used = total.value, total.value - tfree.value
        letter = root[:2]
        volumes.append(Device(id=letter, name=letter, raw_path="\\\\.\\" + letter, size=size,
                              used=used, fs=fsname.value, label=label.value, mount=root,
                              kind="volume", removable=(dtype == 2)))
    # Physical disks (for lost partitions / unallocated space / deep scan of whole disk)
    disks: list[Device] = []
    ps = _run(["powershell", "-NoProfile", "-Command",
               "Get-Disk | Select-Object Number,FriendlyName,Size,BusType | ConvertTo-Json -Compress;"
               "'|||';Get-Partition | Where-Object DriveLetter | "
               "Select-Object DiskNumber,DriveLetter | ConvertTo-Json -Compress"], timeout=25)
    try:
        a, b = ps.split("|||")
        dl = json.loads(a.strip()) if a.strip() else []
        pl = json.loads(b.strip()) if b.strip() else []
        dl = dl if isinstance(dl, list) else [dl]
        pl = pl if isinstance(pl, list) else [pl]
        for d in dl:
            n = d["Number"]
            disk = Device(id=f"PhysicalDrive{n}", name=f"Disk {n}",
                          raw_path=f"\\\\.\\PhysicalDrive{n}", size=int(d.get("Size") or 0),
                          kind="disk", model=d.get("FriendlyName") or "",
                          removable=str(d.get("BusType")) in ("USB", "7", "SD", "12", "MMC", "13"))
            for p in pl:
                if p.get("DiskNumber") == n:
                    for v in volumes:
                        if v.name[0].upper() == str(p.get("DriveLetter"))[:1].upper():
                            v.removable = v.removable or disk.removable
                            disk.children.append(v)
            disks.append(disk)
    except Exception:
        pass
    attached = {id(v) for d in disks for v in d.children}
    orphan = [v for v in volumes if id(v) not in attached]
    if orphan:
        disks.append(Device(id="volumes", name="Volumes", raw_path="", kind="group",
                            children=orphan))
    return disks


# ---------------------------------------------------------------- macOS ----
def _mac_devices() -> list[Device]:
    import plistlib

    def du(*args) -> dict:
        out = subprocess.run(["diskutil", *args], capture_output=True, timeout=30).stdout
        try:
            return plistlib.loads(out)
        except Exception:
            return {}

    def mk(dev_id: str, kind: str) -> Device | None:
        i = du("info", "-plist", dev_id)
        if not i:
            return None
        mount, used = i.get("MountPoint") or "", None
        if mount:
            try:
                used = shutil.disk_usage(mount).used
            except OSError:
                pass
        fs = {"exfat": "exFAT", "msdos": "FAT", "ntfs": "NTFS", "apfs": "APFS",
              "hfs": "HFS+"}.get(i.get("FilesystemType") or "", "")
        return Device(id=dev_id, name=dev_id, raw_path="/dev/r" + dev_id,
                      size=int(i.get("TotalSize") or i.get("Size") or 0), used=used, fs=fs,
                      label=i.get("VolumeName") or "", mount=mount, kind=kind,
                      removable=bool(i.get("RemovableMediaOrExternalDevice")
                                     or i.get("Internal") is False),
                      model=i.get("MediaName") or "")
    disks = []
    for d in du("list", "-plist", "physical").get("AllDisksAndPartitions", []) or \
            du("list", "-plist").get("AllDisksAndPartitions", []):
        disk = mk(d["DeviceIdentifier"], "disk")
        if disk is None:
            continue
        for p in d.get("Partitions", []):
            v = mk(p["DeviceIdentifier"], "volume")
            if v is not None and p.get("Content") not in ("EFI", "Apple_APFS_ISC", "Apple_APFS_Recovery"):
                v.removable = v.removable or disk.removable
                disk.children.append(v)
        if not disk.children and disk.fs:
            disk.children.append(mk(d["DeviceIdentifier"], "volume"))
        disks.append(disk)
    # Mounted disk images are not "physical" but can be scanned as well.
    seen = {d.id for d in disks}
    for d in du("list", "-plist", "virtual").get("AllDisksAndPartitions", []):
        if d["DeviceIdentifier"] in seen or "APFSVolumes" in d:
            continue
        disk = mk(d["DeviceIdentifier"], "disk")
        if disk is not None:
            disk.children = [v for v in (mk(p["DeviceIdentifier"], "volume")
                                         for p in d.get("Partitions", [])) if v is not None]
            if not disk.children and disk.fs:
                disk.children.append(mk(d["DeviceIdentifier"], "volume"))
            disks.append(disk)
    return disks


def list_devices() -> list[Device]:
    """Return physical disks with their volumes as children."""
    try:
        if IS_MAC:
            return _mac_devices()
        if not IS_WIN:
            from . import udisks
            if udisks.FLATPAK:
                return udisks.list_devices()
        return _windows_devices() if IS_WIN else _linux_devices()
    except Exception:
        return []


def all_volumes(disks: list[Device]) -> list[Device]:
    return [v for d in disks for v in d.children]


def device_for_path(path: str) -> Device | None:
    """Find the volume that contains ``path`` (for folder scans)."""
    path = os.path.abspath(path)
    best = None
    for v in all_volumes(list_devices()):
        m = v.mount
        if m and (path == m.rstrip("\\/") or path.lower().startswith(m.lower().rstrip("\\/") + os.sep)
                  or m in ("/",) or path.upper().startswith(m.upper())):
            if best is None or len(m) > len(best.mount):
                best = v
    return best


def same_device(path_a: str, raw_device: Device | None) -> bool:
    """True if ``path_a`` lives on the volume being recovered from."""
    if raw_device is None or not raw_device.mount:
        return False
    a = os.path.abspath(path_a)
    m = raw_device.mount
    if IS_WIN:
        return a[:2].upper() == m[:2].upper()
    try:
        return os.stat(a).st_dev == os.stat(m).st_dev
    except OSError:
        return False


def desktop_folder() -> str:
    """The user's real Desktop folder (on Windows often redirected to OneDrive)."""
    if IS_WIN:
        try:
            import ctypes
            import uuid
            guid = uuid.UUID("{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}")   # FOLDERID_Desktop
            buf = ctypes.c_wchar_p()
            g = (ctypes.c_byte * 16).from_buffer_copy(guid.bytes_le)
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None,
                                                         ctypes.byref(buf)) == 0:
                path = buf.value
                ctypes.windll.ole32.CoTaskMemFree(buf)
                if path and os.path.isdir(path):
                    return path
        except Exception:
            pass
        for cand in (os.path.join(os.environ.get("OneDrive", ""), "Desktop"),
                     os.path.join(os.path.expanduser("~"), "Desktop")):
            if os.path.isdir(cand):
                return cand
    else:
        try:
            out = subprocess.run(["xdg-user-dir", "DESKTOP"], capture_output=True, text=True,
                                 timeout=3).stdout.strip()
            if out and os.path.isdir(out):
                return out
        except Exception:
            pass
    p = os.path.join(os.path.expanduser("~"), "Desktop")
    return p if os.path.isdir(p) else os.path.expanduser("~")


def can_read_drives() -> bool:
    """Drives can be opened: as administrator/root, or through the desktop's disk service."""
    if is_admin():
        return True
    if sys.platform == "linux":
        from . import udisks
        return udisks.available()
    return False


def is_admin() -> bool:
    if IS_WIN:
        try:
            import ctypes
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False
    return os.geteuid() == 0


def relaunch_elevated() -> bool:
    """Restart Retriva with administrator/root rights. Returns True if launched."""
    args = [sys.executable] + ([] if getattr(sys, "frozen", False) else ["-m", "retriva"])
    if IS_WIN:
        import ctypes
        params = " ".join(f'"{a}"' for a in args[1:])
        r = ctypes.windll.shell32.ShellExecuteW(None, "runas", args[0], params, None, 1)
        return r > 32
    if IS_MAC:
        import shlex
        cmd = " ".join(shlex.quote(a) for a in
                       ["env", f"SUDO_USER={os.environ.get('USER', '')}",
                        f"PYTHONPATH={os.environ.get('PYTHONPATH', '')}", *args])
        script = f"cd {shlex.quote(os.getcwd())} && {cmd} >/dev/null 2>&1 &"
        script = script.replace("\\", "\\\\").replace('"', '\\"')
        r = subprocess.run(["osascript", "-e",
                            f'do shell script "{script}" with administrator privileges'])
        return r.returncode == 0
    exe = os.environ.get("APPIMAGE") or args[0]
    if os.environ.get("APPIMAGE"):
        args = [exe]
    env_keep = [f"{k}={os.environ[k]}" for k in
                ("DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR",
                 "QT_QPA_PLATFORM", "HOME", "PYTHONPATH") if k in os.environ]
    cwd = os.getcwd()
    for tool in ("pkexec", "kdesu", "gksudo"):
        if shutil.which(tool):
            cmd = [tool, "env", f"--chdir={cwd}", *env_keep, *args] if tool == "pkexec" else [tool, "--", *args]
            try:
                subprocess.Popen(cmd, start_new_session=True)
                return True
            except Exception:
                continue
    return False
