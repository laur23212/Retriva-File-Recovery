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
IS_MAC = sys.platform == "darwin"


class SourceError(Exception):
    pass


class _WinDevice:
    """Raw read-only access to a Windows disk or volume (\\\\.\\C:,
    \\\\.\\PhysicalDrive0) through the Win32 API. Opened with full sharing so the
    volume can stay mounted and in use while it is scanned."""

    def __init__(self, path: str):
        import ctypes
        from ctypes import wintypes
        self.ct, self.wt = ctypes, wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateFileW.restype = wintypes.HANDLE
        k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                  wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        k.ReadFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                               ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
        k.SetFilePointerEx.argtypes = [wintypes.HANDLE, ctypes.c_longlong,
                                       ctypes.POINTER(ctypes.c_longlong), wintypes.DWORD]
        k.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID,
                                      wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                      ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        self.k = k
        GENERIC_READ, SHARE_ALL, OPEN_EXISTING = 0x80000000, 0x7, 3
        h = k.CreateFileW(path, GENERIC_READ, SHARE_ALL, None, OPEN_EXISTING, 0, None)
        if h in (None, wintypes.HANDLE(-1).value) or h == -1:
            err = ctypes.get_last_error()
            if err == 5:
                raise PermissionError(err, "Access denied", path)
            raise OSError(None, ctypes.FormatError(err).strip(), path, err)
        self.h = h
        # Let a volume handle read the whole partition, including the sectors after
        # the end of the file system (needed for raw access to mounted volumes).
        self._ioctl(0x00090083, 0)                     # FSCTL_ALLOW_EXTENDED_DASD_IO
        self.size, self.sector_size = self._geometry()

    def _ioctl(self, code, out_size):
        out = (self.ct.c_byte * max(out_size, 1))()
        ret = self.wt.DWORD(0)
        if self.k.DeviceIoControl(self.h, code, None, 0, out, out_size, self.ct.byref(ret), None):
            return bytes(out)[:ret.value]
        return None

    def _geometry(self):
        size, sector = 0, 512
        b = self._ioctl(0x0007405C, 8)                 # IOCTL_DISK_GET_LENGTH_INFO
        if b and len(b) >= 8:
            size = int.from_bytes(b[:8], "little")
        g = self._ioctl(0x00070000, 24)                # IOCTL_DISK_GET_DRIVE_GEOMETRY
        if g and len(g) >= 24:
            sector = int.from_bytes(g[20:24], "little") or 512
        if not size:                                  # e.g. some USB card readers
            v = self._ioctl(0x00090064, 96)            # FSCTL_GET_NTFS_VOLUME_DATA
            if v and len(v) >= 48:
                size = int.from_bytes(v[16:24], "little") * int.from_bytes(v[40:44], "little")
        return size, sector

    MAX_IO = 4 << 20      # large single ReadFile calls on raw devices can fail (error 1450)

    def read(self, off: int, n: int) -> bytes:
        if n > self.MAX_IO:
            out = []
            pos = off
            while pos < off + n:
                b = self._read_once(pos, min(self.MAX_IO, off + n - pos))
                if not b:
                    break
                out.append(b)
                pos += len(b)
            return b"".join(out)
        return self._read_once(off, n)

    def _read_once(self, off: int, n: int) -> bytes:
        newpos = self.ct.c_longlong(0)
        if not self.k.SetFilePointerEx(self.h, off, self.ct.byref(newpos), 0):
            err = self.ct.get_last_error()
            raise OSError(None, "seek failed", None, err)
        buf = self.ct.create_string_buffer(n)
        got = self.wt.DWORD(0)
        if not self.k.ReadFile(self.h, buf, n, self.ct.byref(got), None):
            err = self.ct.get_last_error()
            if err == 38:                              # ERROR_HANDLE_EOF
                return b""
            raise OSError(None, self.ct.FormatError(err).strip(), None, err)
        return buf.raw[:got.value]

    def close(self):
        if self.h:
            self.k.CloseHandle(self.h)
            self.h = None


class BlockSource:
    """A read-only byte-addressable view of a device or image file."""

    def __init__(self, path: str, retries: int = 2, on_wait=None):
        self.path = path
        self.retries = retries
        self.on_wait = on_wait            # callback(message) while waiting for a device
        self.bad_ranges: list[tuple[int, int]] = []
        self.errors: list[tuple] = []       # first read errors (offset, size, code, message)
        self._lock = threading.Lock()
        self._fd = None
        self.is_device = False
        self._open()

    # -- opening -------------------------------------------------------------
    def _open(self):
        p = self.path
        self._win = None
        try:
            if IS_WIN and p.startswith("\\\\.\\"):
                self._win = _WinDevice(p)
                self._fd = -1
            else:
                flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
                try:
                    self._fd = os.open(p, flags)
                except OSError:
                    if sys.platform != "linux" or not p.startswith("/dev/"):
                        raise
                    # Not root, or inside a Flatpak: ask the desktop's disk service.
                    from . import udisks
                    try:
                        self._fd = udisks.open_device(p)
                    except Exception as e:
                        raise PermissionError(errno.EACCES, str(e), p) from e
        except PermissionError as e:
            raise SourceError(
                "Permission denied. Raw disk access needs administrator rights "
                "(Windows: run as administrator; Linux: run as root)."
                + (" On a Mac, also allow Retriva under System Settings > Privacy & Security > "
                   "Full Disk Access." if IS_MAC else "")) from e
        except OSError as e:
            raise SourceError(f"Cannot open {p}: {e}") from e

        self.sector_size = 512
        if self._win is not None:
            self.is_device = True
            self.size, self.sector_size = self._win.size, self._win.sector_size
        else:
            try:
                import stat
                st = os.fstat(self._fd)
                self.is_device = stat.S_ISBLK(st.st_mode) or (IS_MAC and stat.S_ISCHR(st.st_mode))
            except Exception:
                pass
            if self.is_device and IS_MAC:          # seeking to the end of a Mac disk gives 0
                import fcntl
                import struct
                b = fcntl.ioctl(self._fd, 0x40046418, b"\0" * 4)       # DKIOCGETBLOCKSIZE
                n = fcntl.ioctl(self._fd, 0x40086419, b"\0" * 8)       # DKIOCGETBLOCKCOUNT
                self.sector_size = struct.unpack("I", b)[0] or 512
                self.size = struct.unpack("Q", n)[0] * self.sector_size
            else:
                self.size = os.lseek(self._fd, 0, os.SEEK_END)
            if self.is_device and not IS_WIN and not IS_MAC:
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
        if getattr(self, "_win", None) is not None:
            self._win.close()
            self._win = None
            self._fd = None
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
        if self._win is not None:
            with self._lock:
                return self._win.read(off, n)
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
                if sys.platform == "linux":
                    from . import udisks
                    udisks.forget(self.path)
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
            if len(self.errors) < 50:
                self.errors.append((off, n, getattr(e, "winerror", None) or e.errno, str(e)))
            if self._is_disconnect(e) and self._reconnect():
                return self._read_aligned(off, n)
        # Narrow down the failing area: split into smaller reads first (fast when a
        # drive has a few bad sectors), and only read single sectors where needed.
        for piece in (1 << 20, 64 << 10):
            if n > piece:
                out = bytearray()
                pos = off
                while pos < off + n:
                    b = self._read_aligned(pos, min(piece, off + n - pos))
                    if not b:
                        break
                    out += b
                    pos += len(b)
                return bytes(out)
        # Sector by sector, zero-filling sectors that cannot be read.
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
