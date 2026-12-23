"""NTFS deleted-file recovery by walking the Master File Table ($MFT).

When NTFS deletes a file it only clears the "in use" flag of the file's MFT
record and frees its clusters in $Bitmap. The record still holds the name,
parent folder, timestamps, size and the data runs (cluster list), so as long
as the record and clusters have not been reused, the file can be rebuilt
exactly - including its original folder path.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field

from ..models import (FoundFile, ORIGIN_FS, Q_EXCELLENT, Q_GOOD, Q_POOR, Q_UNKNOWN)

ATTR_STD_INFO, ATTR_ATTR_LIST, ATTR_FILE_NAME, ATTR_DATA = 0x10, 0x20, 0x30, 0x80
ROOT_RECORD = 5


def filetime_to_unix(ft: int) -> float | None:
    if not ft:
        return None
    t = (ft - 116444736000000000) / 1e7
    return t if 0 < t < 4.1e9 else None


def decode_runlist(data: bytes, pos: int) -> list[tuple[int | None, int]]:
    """Decode an NTFS data-run list into [(lcn or None for sparse, clusters)]."""
    runs = []
    lcn = 0
    n = len(data)
    while pos < n:
        h = data[pos]
        if h == 0:
            break
        ls, os_ = h & 0x0F, h >> 4
        pos += 1
        if ls == 0 or pos + ls + os_ > n:
            break
        length = int.from_bytes(data[pos:pos + ls], "little")
        pos += ls
        if os_:
            delta = int.from_bytes(data[pos:pos + os_], "little", signed=True)
            pos += os_
            lcn += delta
            runs.append((lcn, length))
        else:
            runs.append((None, length))
    return runs


def apply_fixup(rec: bytearray, sector: int) -> bool:
    usa_off, usa_cnt = struct.unpack_from("<HH", rec, 4)
    if usa_off + usa_cnt * 2 > len(rec) or usa_cnt < 2:
        return False
    usn = rec[usa_off:usa_off + 2]
    stride = len(rec) // (usa_cnt - 1)        # 512 bytes, also on 4K-sector drives
    for i in range(1, usa_cnt):
        end = i * stride
        if end > len(rec):
            break
        if rec[end - 2:end] != usn:
            return False
        rec[end - 2:end] = rec[usa_off + i * 2:usa_off + i * 2 + 2]
    return True


@dataclass
class Attr:
    type: int
    name: str
    resident: bool
    value: bytes = b""
    runs: list = field(default_factory=list)
    start_vcn: int = 0
    real_size: int = 0
    flags: int = 0


def parse_attrs(rec: bytes) -> list[Attr]:
    out = []
    pos = struct.unpack_from("<H", rec, 0x14)[0]
    while pos + 16 <= len(rec):
        atype, alen = struct.unpack_from("<II", rec, pos)
        if atype == 0xFFFFFFFF or alen < 16 or pos + alen > len(rec):
            break
        nonres, nlen = rec[pos + 8], rec[pos + 9]
        noff, aflags = struct.unpack_from("<HH", rec, pos + 10)
        name = rec[pos + noff:pos + noff + nlen * 2].decode("utf-16-le", "ignore") if nlen else ""
        if not nonres:
            vlen, voff = struct.unpack_from("<IH", rec, pos + 16)
            out.append(Attr(atype, name, True, bytes(rec[pos + voff:pos + voff + vlen]),
                            real_size=vlen, flags=aflags))
        else:
            svcn = struct.unpack_from("<Q", rec, pos + 16)[0]
            roff = struct.unpack_from("<H", rec, pos + 32)[0]
            real = struct.unpack_from("<Q", rec, pos + 48)[0]
            runs = decode_runlist(rec[pos:pos + alen], roff)
            out.append(Attr(atype, name, False, runs=runs, start_vcn=svcn,
                            real_size=real, flags=aflags))
        pos += alen
    return out


def _first_data_lcn(rec) -> int:
    """First cluster of the unnamed, non-resident $DATA attribute (0 if none)."""
    pos = rec[0x14] | (rec[0x15] << 8)
    n = len(rec)
    while pos + 16 <= n:
        atype = int.from_bytes(rec[pos:pos + 4], "little")
        alen = int.from_bytes(rec[pos + 4:pos + 8], "little")
        if atype == 0xFFFFFFFF or alen < 16 or pos + alen > n:
            return 0
        if atype == ATTR_DATA and rec[pos + 8] and rec[pos + 9] == 0 and pos + 34 <= n:
            if int.from_bytes(rec[pos + 16:pos + 24], "little") == 0:
                r = pos + (rec[pos + 32] | (rec[pos + 33] << 8))
                if r >= n:
                    return 0
                h = rec[r]
                ls, os_ = h & 15, h >> 4
                if not os_:
                    return 0
                return int.from_bytes(rec[r + 1 + ls:r + 1 + ls + os_], "little", signed=True)
        if atype > ATTR_DATA:
            return 0
        pos += alen
    return 0


def parse_filename(v: bytes):
    if len(v) < 66:
        return None
    parent = struct.unpack_from("<Q", v, 0)[0]
    ctime, mtime = struct.unpack_from("<QQ", v, 8)
    size = struct.unpack_from("<Q", v, 48)[0]
    nlen, ns = v[64], v[65]
    name = v[66:66 + nlen * 2].decode("utf-16-le", "replace")
    return parent & 0xFFFFFFFFFFFF, parent >> 48, name, ns, filetime_to_unix(ctime), \
        filetime_to_unix(mtime), size


class NTFSVolume:
    def __init__(self, src):
        self.src = src
        bs = src.read(0, 512)
        if bs[3:11] != b"NTFS    ":
            raise ValueError("not an NTFS volume")
        self.bps = struct.unpack_from("<H", bs, 11)[0] or 512
        spc = bs[13]
        self.spc = (1 << (256 - spc)) if spc > 0x80 else spc
        self.cluster = self.bps * self.spc
        self.total_sectors = struct.unpack_from("<Q", bs, 0x28)[0]
        self.mft_lcn = struct.unpack_from("<Q", bs, 0x30)[0]
        mirr_lcn = struct.unpack_from("<Q", bs, 0x38)[0]
        cpr = struct.unpack_from("<b", bs, 0x40)[0]
        self.rec_size = (1 << -cpr) if cpr < 0 else cpr * self.cluster
        self.mft_runs = self._load_mft_runs(self.mft_lcn) or self._load_mft_runs(mirr_lcn)
        if not self.mft_runs:
            raise ValueError("cannot read $MFT")
        self.bitmap = self._load_bitmap()

    def read_record_at(self, off: int) -> bytearray | None:
        rec = bytearray(self.src.read(off, self.rec_size))
        if rec[:4] != b"FILE" or not apply_fixup(rec, self.bps):
            return None
        return rec

    def _load_mft_runs(self, lcn):
        rec = self.read_record_at(lcn * self.cluster)
        if rec is None:
            return None
        runs = []
        for a in parse_attrs(rec):
            if a.type == ATTR_DATA and not a.name and not a.resident:
                runs = a.runs
        if not runs:
            return None
        # Big MFTs may continue in extension records via $ATTRIBUTE_LIST.
        for a in parse_attrs(rec):
            if a.type == ATTR_ATTR_LIST:
                data = a.value if a.resident else self._read_runs(a.runs, a.real_size)
                p = 0
                while p + 26 <= len(data):
                    t, ln = struct.unpack_from("<IH", data, p)
                    if ln == 0:
                        break
                    svcn = struct.unpack_from("<Q", data, p + 8)[0]
                    ref = struct.unpack_from("<Q", data, p + 16)[0] & 0xFFFFFFFFFFFF
                    if t == ATTR_DATA and svcn > 0:
                        off = self._mft_offset(ref, runs)
                        er = self.read_record_at(off) if off is not None else None
                        if er:
                            for ea in parse_attrs(er):
                                if ea.type == ATTR_DATA and not ea.resident:
                                    runs = runs + ea.runs
                    p += ln
        return runs

    def _mft_offset(self, recno: int, runs=None) -> int | None:
        runs = runs or self.mft_runs
        byte = recno * self.rec_size
        for lcn, cnt in runs:
            n = cnt * self.cluster
            if byte < n:
                return None if lcn is None else lcn * self.cluster + byte
            byte -= n
        return None

    def _read_runs(self, runs, size) -> bytes:
        out = bytearray()
        for lcn, cnt in runs:
            if len(out) >= size:
                break
            n = cnt * self.cluster
            out += b"\0" * n if lcn is None else self.src.read(lcn * self.cluster, n)
        return bytes(out[:size])

    def _load_bitmap(self):
        off = self._mft_offset(6)
        rec = self.read_record_at(off) if off is not None else None
        if rec is None:
            return None
        for a in parse_attrs(rec):
            if a.type == ATTR_DATA and not a.name:
                return a.value if a.resident else self._read_runs(a.runs, a.real_size)
        return None

    def cluster_in_use(self, lcn: int) -> bool:
        if self.bitmap is None:
            return False
        b = lcn >> 3
        return b < len(self.bitmap) and bool(self.bitmap[b] & (1 << (lcn & 7)))

    def mft_record_count(self) -> int:
        return sum(c for _, c in self.mft_runs) * self.cluster // self.rec_size


class NTFSScanner:
    """Finds deleted files. ``emit(FoundFile)`` is called for each result;
    ``ctl`` provides ``check()`` (pause/stop) and ``progress(done, total)``."""

    def __init__(self, src, ctl, next_id, emit, include_existing=False):
        self.src, self.ctl, self.next_id, self.emit = src, ctl, next_id, emit
        self.vol = NTFSVolume(src)
        self.include_existing = include_existing
        self.live_starts: set[int] = set()
        self.mft_ranges: list[tuple[int, int]] = []    # absolute (start, end) of this $MFT

    def run(self, path_filter: str | list | None = None):
        """``path_filter``: folder path(s) inside the volume ("/Users/Ana/Desktop");
        only deleted files under them are reported."""
        filters = [path_filter] if isinstance(path_filter, str) else (path_filter or [])
        prefixes = [p.lower().rstrip("/") + "/" for p in filters]
        vol = self.vol
        rs = vol.rec_size
        dirs: dict[int, tuple] = {}   # rec -> (name, parent, seq, in_use, parent_seq)
        candidates = []
        ext_data: dict[int, list[Attr]] = {}
        total = vol.mft_record_count()
        recno = 0
        chunk_recs = max(1, (1 << 20) // rs)
        for lcn, cnt in vol.mft_runs:
            if lcn is None:
                recno += cnt * vol.cluster // rs
                continue
            run_off = lcn * vol.cluster
            a = self.src.abs(run_off) if hasattr(self.src, "abs") else run_off
            self.mft_ranges.append((a, a + cnt * vol.cluster))
            run_recs = cnt * vol.cluster // rs
            i = 0
            while i < run_recs:
                self.ctl.check()
                n = min(chunk_recs, run_recs - i)
                buf = vol.src.read(run_off + i * rs, n * rs)
                for j in range(n):
                    rec = bytearray(buf[j * rs:(j + 1) * rs])
                    self._record(recno + i + j, rec, dirs, candidates, ext_data)
                i += n
                self.ctl.progress(recno + i, total)
            recno += run_recs

        self.resolve(dirs, candidates, ext_data, prefixes)

    def resolve(self, dirs, candidates, ext_data, prefixes=()):
        """Build folder paths and data locations for every candidate record."""
        cache: dict[int, str] = {ROOT_RECORD: ""}

        def path_of(rec: int, ref_seq: int, depth=0) -> str:
            if rec == ROOT_RECORD:
                return ""
            if depth > 64 or rec not in dirs:
                return "$Lost Files"
            name, parent, seq, in_use, pseq = dirs[rec]
            if in_use and seq != ref_seq:
                return "$Lost Files"
            if not in_use and seq not in (ref_seq, (ref_seq + 1) & 0xFFFF):
                return "$Lost Files"
            key = rec
            if key in cache:
                return cache[key]
            p = path_of(parent, pseq, depth + 1)
            full = f"{p}/{name}" if p else name
            cache[key] = full
            return full

        for c in candidates:
            folder = "/" + path_of(c["parent"], c["pseq"])
            if folder.startswith("/$Lost Files"):
                folder = "/$Lost Files"
            if prefixes and not any((folder.rstrip("/") + "/").lower().startswith(p)
                                    for p in prefixes):
                continue
            data: Attr | None = c["data"]
            extra = ext_data.get(c["rec"], [])
            f = FoundFile(id=self.next_id(), name=c["name"], path=folder, size=c["size"],
                          origin=ORIGIN_FS, mtime=c["mtime"], ctime=c["ctime"],
                          is_deleted=c["deleted"])
            if data is None and extra:
                data = min(extra, key=lambda a: a.start_vcn)
                extra = [a for a in extra if a is not data]
            if data is None:
                if c["size"] == 0:
                    f.quality = Q_GOOD
                    self.emit(f)
                continue
            if data.resident:
                f.resident = data.value
                f.size = len(data.value)
                f.quality = Q_EXCELLENT
            else:
                runs = list(data.runs)
                for a in sorted(extra, key=lambda a: a.start_vcn):
                    if not a.resident and a.start_vcn > 0:
                        runs += a.runs
                size = data.real_size or c["size"]
                f.size = size
                f.extents = self._extents(runs, size)
                f.quality = self._quality(runs) if c["deleted"] else Q_EXCELLENT
                if data.flags & 0x0001:
                    f.note = "NTFS-compressed file; recovered data may be compressed"
                    f.quality = Q_POOR
                elif data.flags & 0x4000:
                    f.note = "EFS-encrypted file"
                    f.quality = Q_POOR
            self.emit(f)

    def _extents(self, runs, size):
        out = []
        left = size
        cl = self.vol.cluster
        for lcn, cnt in runs:
            if left <= 0:
                break
            n = min(cnt * cl, left)
            off = -1 if lcn is None else self.src.abs(lcn * cl) if hasattr(self.src, "abs") else lcn * cl
            if out and off >= 0 and out[-1][0] >= 0 and out[-1][0] + out[-1][1] == off:
                out[-1] = (out[-1][0], out[-1][1] + n)
            else:
                out.append((off, n))
            left -= n
        return out

    def _quality(self, runs) -> str:
        if self.vol.bitmap is None:
            return Q_UNKNOWN
        used = total = 0
        for lcn, cnt in runs:
            if lcn is None:
                continue
            step = max(1, cnt // 64)          # sample long runs
            for k in range(0, cnt, step):
                total += 1
                used += self.vol.cluster_in_use(lcn + k)
        if total == 0:
            return Q_GOOD
        r = used / total
        return Q_EXCELLENT if r == 0 else Q_GOOD if r < 0.1 else Q_POOR

    def _record(self, recno, rec, dirs, candidates, ext_data):
        if rec[:4] != b"FILE" or not apply_fixup(rec, self.vol.bps):
            return
        flags = struct.unpack_from("<H", rec, 0x16)[0]
        seq = struct.unpack_from("<H", rec, 0x10)[0]
        base = struct.unpack_from("<Q", rec, 0x20)[0] & 0xFFFFFFFFFFFF
        in_use = bool(flags & 1)
        is_dir = bool(flags & 2)
        if in_use and (base or (not is_dir and not self.include_existing)):
            # Existing file (most records on a system drive): only note where its data
            # starts, so the deep scan doesn't report it again. Fast path, no full parse.
            if not base:
                lcn = _first_data_lcn(rec)
                if lcn:
                    off = lcn * self.vol.cluster
                    self.live_starts.add(self.src.abs(off) if hasattr(self.src, "abs") else off)
            return
        try:
            attrs = parse_attrs(rec)
        except Exception:
            return
        if base:
            if not in_use:
                for a in attrs:
                    if a.type == ATTR_DATA and not a.name:
                        ext_data.setdefault(base, []).append(a)
            return
        best = None
        for a in attrs:
            if a.type == ATTR_FILE_NAME and a.resident:
                fn = parse_filename(a.value)
                if fn and (best is None or (best[3] == 2 and fn[3] != 2)):
                    best = fn
        if best is None:
            return
        parent, pseq, name, ns, ctime, mtime, fsize = best
        if is_dir:
            dirs[recno] = (name, parent, seq, in_use, pseq)
            return
        if in_use and not self.include_existing:
            for a in attrs:
                if a.type == ATTR_DATA and not a.name and not a.resident and a.start_vcn == 0 \
                        and a.runs and a.runs[0][0] is not None:
                    off = a.runs[0][0] * self.vol.cluster
                    self.live_starts.add(self.src.abs(off) if hasattr(self.src, "abs") else off)
            return
        if recno < 24:   # system metafiles
            return
        data = None
        for a in attrs:
            if a.type == ATTR_STD_INFO and a.resident and len(a.value) >= 16:
                c2, m2 = struct.unpack_from("<QQ", a.value, 0)
                ctime = filetime_to_unix(c2) or ctime
                mtime = filetime_to_unix(m2) or mtime
            elif a.type == ATTR_DATA and not a.name and (a.resident or a.start_vcn == 0):
                data = a
        candidates.append(dict(rec=recno, name=name, parent=parent, pseq=pseq, size=fsize,
                               ctime=ctime, mtime=mtime, data=data, deleted=not in_use))
