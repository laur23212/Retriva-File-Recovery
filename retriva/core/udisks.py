"""Linux: list and open drives through UDisks2, the desktop's own disk service.

Lets Retriva read a drive without running as root: the system shows its usual password
prompt and hands over a read-only file descriptor. This is also the only way to reach
drives from inside a Flatpak, where /dev is hidden.
"""
from __future__ import annotations

import os
import shutil
import sys
import threading

FLATPAK = bool(os.environ.get("FLATPAK_ID"))
_BUS, _ROOT = "org.freedesktop.UDisks2", "/org/freedesktop/UDisks2"
_lock = threading.Lock()
_fds: dict[str, int] = {}        # device -> descriptor, so the password is asked once


def _call(path, iface, method, sig="", args=(), timeout=20):
    from jeepney import DBusAddress, MessageType, new_method_call
    from jeepney.io.blocking import open_dbus_connection
    con = open_dbus_connection(bus="SYSTEM", enable_fds=True)
    try:
        msg = new_method_call(DBusAddress(path, bus_name=_BUS, interface=iface), method, sig, args)
        r = con.send_and_get_reply(msg, timeout=timeout)
        if r.header.message_type == MessageType.error:
            raise OSError(str(r.body[0] if r.body else "UDisks2 error"))
        return r.body
    finally:
        con.close()


def _objects() -> dict:
    return _call(_ROOT, "org.freedesktop.DBus.ObjectManager", "GetManagedObjects")[0]


def available() -> bool:
    if sys.platform != "linux":
        return False
    try:
        return bool(_objects())
    except Exception:
        return False


def _text(b) -> str:
    return bytes(b).rstrip(b"\0").decode("utf-8", "replace")


def open_device(dev: str) -> int:
    """A read-only descriptor for ``dev`` ("/dev/sdb1"). Raises OSError if refused."""
    with _lock:
        if dev not in _fds:
            want = os.path.realpath(dev) if os.path.exists(dev) else dev
            for path, ifs in _objects().items():
                b = ifs.get(_BUS + ".Block")
                if b and _text(b["Device"][1]) in (dev, want):
                    break
            else:
                raise OSError(f"{dev} is not connected")
            body = _call(path, _BUS + ".Block", "OpenDevice", "sa{sv}", ("r", {}), timeout=300)
            _fds[dev] = body[0].to_raw_fd()
        return os.dup(_fds[dev])


def forget(dev: str):
    """The device was unplugged: its descriptor is dead."""
    with _lock:
        fd = _fds.pop(dev, None)
    if fd is not None:
        os.close(fd)


def list_devices():
    from .devices import Device
    objs = _objects()
    disks, parts = {}, []
    for path, ifs in objs.items():
        b = ifs.get(_BUS + ".Block")
        if not b:
            continue
        v = {k: x[1] for k, x in b.items()}
        dev, size = _text(v["Device"]), v.get("Size", 0)
        name = os.path.basename(dev)
        if not size or name.startswith(("zram", "ram")):
            continue
        drive = {k: x[1] for k, x in objs.get(v.get("Drive", "/"), {}).get(_BUS + ".Drive", {}).items()}
        part = ifs.get(_BUS + ".Partition")
        loop = ifs.get(_BUS + ".Loop")
        if loop and _text(loop["BackingFile"][1]).endswith((".snap", ".squashfs")):
            continue
        fsys = ifs.get(_BUS + ".Filesystem")
        mounts = [_text(m) for m in fsys["MountPoints"][1]] if fsys else []
        mount, used = (mounts[0] if mounts else ""), None
        if mount:
            try:
                used = shutil.disk_usage(mount).used
            except OSError:
                pass
        d = Device(id=dev, name=name, raw_path=dev, size=size, used=used,
                   fs=v.get("IdType", "") if v.get("IdUsage") == "filesystem" else "",
                   label=v.get("IdLabel", ""), mount=mount,
                   removable=bool(drive.get("Removable") or drive.get("ConnectionBus") in ("usb", "sdio")),
                   model=f"{drive.get('Vendor', '')} {drive.get('Model', '')}".strip())
        if part:
            parts.append((part["Table"][1], d))
        elif v.get("CryptoBackingDevice", "/") != "/" or name.startswith("dm-"):
            parts.append((v.get("CryptoBackingDevice"), d))
        else:
            d.kind = "disk"
            disks[path] = d
            if d.fs:
                vol = Device(**{**d.__dict__, "kind": "volume", "children": []})
                d.children.append(vol)
    for table, d in sorted(parts, key=lambda x: x[1].name):
        owner = disks.get(table)
        if owner is None:                       # e.g. an unlocked encrypted volume
            owner = disks.setdefault(table, Device(id=str(table), name="Volumes", raw_path="", kind="group"))
        d.removable = d.removable or owner.removable
        owner.children.append(d)
    return sorted(disks.values(), key=lambda d: d.name)
