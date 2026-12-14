"""Read-only raw access to disks, partitions, volumes and image files.

Retriva never writes to the device being scanned. All reads go through
:class:`BlockSource`, which
  * keeps reads sector-aligned (required by Windows raw handles),
  * retries and then skips unreadable (bad) sectors, zero-filling them,
  * waits for and re-opens a device that was briefly disconnected.
"""
from __future__ import annotations

import errno
import os
import sys
import threading
import time

IS_WIN = sys.platform == "win32"


class SourceError(Exception):
    pass


def _win_device_size(fd: int) -> tuple[int, int]:
    import ctypes
    import msvcrt
    from ctypes import wintypes

    handle = msvcrt.get_osfhandle(fd)
    k32 = ctypes.windll.kernel32
    k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID,
                                    wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                    ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
    IOCTL_DISK_GET_LENGTH_INFO = 0x0007405C
    IOCTL_DISK_GET_DRIVE_GEOMETRY = 0x00070000
    length = ctypes.c_longlong(0)
    ret = wintypes.DWORD(0)
    size = 0
    if k32.DeviceIoControl(handle, IOCTL_DISK_GET_LENGTH_INFO, None, 0,
                           ctypes.byref(length), 8, ctypes.byref(ret), None):
        size = length.value
    geo = (ctypes.c_byte * 24)()
    sector = 512
    if k32.DeviceIoControl(handle, IOCTL_DISK_GET_DRIVE_GEOMETRY, None, 0,
                           geo, 24, ctypes.byref(ret), None):
        sector = int.from_bytes(bytes(geo)[20:24], "little") or 512
    return size, sector


class BlockSource:
    """A read-only byte-addressable view of a device or image file."""

    def __init__(self, path: str, retries: int = 2, on_wait=None):
        self.path = path
        self.retries = retries
        self.on_wait = on_wait            # callback(message) while waiting for a device
        self.bad_ranges: list[tuple[int, int]] = []
        self._lock = threading.Lock()
        self._fd = None
        self.is_device = False
        self._open()

    # -- opening -------------------------------------------------------------
    def _open(self):
        p = self.path
        try:
            flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
            self._fd = os.open(p, flags)
        except PermissionError as e:
            raise SourceError(
                "Permission denied. Raw disk access needs administrator rights "
                "(Windows: run as administrator; Linux: run as root).") from e
        except OSError as e:
            raise SourceError(f"Cannot open {p}: {e}") from e

        self.sector_size = 512
        if IS_WIN and p.startswith("\\\\.\\"):
            self.is_device = True
            self.size, self.sector_size = _win_device_size(self._fd)
        else:
            try:
                import stat
                st = os.fstat(self._fd)
                self.is_device = stat.S_ISBLK(st.st_mode)
            except Exception:
                pass
            self.size = os.lseek(self._fd, 0, os.SEEK_END)
            if self.is_device and not IS_WIN:
                try:
                    import fcntl
                    import struct
                    buf = fcntl.ioctl(self._fd, 0x1268, b"\0" * 4)   # BLKSSZGET
                    self.sector_size = struct.unpack("I", buf)[0] or 512
                except Exception:
                    pass
        if self.size <= 0:
            raise SourceError(f"{p} reports a size of zero")

    def close(self):
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    # -- reading -------------------------------------------------------------
    def _raw(self, off: int, n: int) -> bytes:
        if not IS_WIN and hasattr(os, "pread"):
            return os.pread(self._fd, n, off)
        with self._lock:
            os.lseek(self._fd, off, os.SEEK_SET)
            return os.read(self._fd, n)

    def _is_disconnect(self, e: OSError) -> bool:
        if getattr(e, "winerror", None) in (21, 1167, 55, 6):
            return True
        return e.errno in (errno.ENODEV, errno.ENXIO, errno.EBADF, errno.ENOMEDIUM
                           if hasattr(errno, "ENOMEDIUM") else -1)

    def _reconnect(self) -> bool:
        """Wait up to ~60 s for a removed device to come back."""
        for i in range(30):
            if self.on_wait:
                self.on_wait("Device disconnected - waiting for it to reconnect...")
            time.sleep(2)
            try:
                self.close()
                self._open()
                if self.on_wait:
                    self.on_wait("")
                return True
            except SourceError:
                continue
        return False

    def _read_aligned(self, off: int, n: int) -> bytes:
        try:
            return self._raw(off, n)
        except OSError as e:
            if self._is_disconnect(e) and self._reconnect():
                return self._read_aligned(off, n)
        # Fall back to sector-by-sector reading, zero-filling bad sectors.
        ss = self.sector_size
        out = bytearray()
        pos = off
        while pos < off + n:
            got = None
            for _ in range(self.retries + 1):
                try:
                    got = self._raw(pos, ss)
                    break
                except OSError:
                    continue
            if got is None:
                got = b"\0" * ss
                if self.bad_ranges and self.bad_ranges[-1][0] + self.bad_ranges[-1][1] == pos:
                    s, l = self.bad_ranges[-1]
                    self.bad_ranges[-1] = (s, l + ss)
                else:
                    self.bad_ranges.append((pos, ss))
            if not got:
                break
            out += got
            pos += ss
        return bytes(out)

    def read(self, off: int, n: int) -> bytes:
        """Read ``n`` bytes at absolute offset ``off`` (short at end of source)."""
        if off >= self.size or n <= 0:
            return b""
        n = min(n, self.size - off)
        ss = self.sector_size
        a_off = off - (off % ss)
        a_end = off + n
        if a_end % ss:
            a_end += ss - (a_end % ss)
        a_end = min(a_end, self.size) if not self.is_device else a_end
        data = self._read_aligned(a_off, a_end - a_off)
        return data[off - a_off: off - a_off + n]


class SubSource:
    """A window (partition) inside another source. Offsets are relative;
    ``abs()`` converts to an absolute offset in the underlying source."""

    def __init__(self, base, offset: int, length: int):
        self.base = base
        self.offset = offset
        self.size = max(0, min(length, base.size - offset))
        self.sector_size = getattr(base, "sector_size", 512)

    def read(self, off: int, n: int) -> bytes:
        if off >= self.size:
            return b""
        n = min(n, self.size - off)
        return self.base.read(self.offset + off, n)

    def abs(self, off: int) -> int:
        return self.offset + off


class BytesSource:
    """In-memory source, handy for tests."""

    def __init__(self, data: bytes):
        self.data = data
        self.size = len(data)
        self.sector_size = 512
        self.bad_ranges = []
        self.path = "<memory>"

    def read(self, off, n):
        return self.data[off:off + n]

    def close(self):
        pass
