"""Files from *before* a format, a deleted partition or a damaged file system.

A quick format only writes a new, empty file table. The old one is no longer
referenced by anything - Windows shows an empty drive - but most of it is still
on the disk until something overwrites it:

  * NTFS       FILE records of the old $MFT (name, folder, dates, cluster runs)
  * FAT12/16/32  the clusters of every sub-folder (they start with "." and "..")
  * exFAT      folder clusters (checksummed directory entry sets)

While the deep scan reads the drive, :class:`MetaHits` notes where such records
are. Afterwards :func:`recover_leftovers` works out the layout the *old* volume
had (its cluster size and start can differ from the new one) and turns the
records back into files with their original names, folders and dates.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass

import numpy as np

from ..blockio import SubSource
from ..models import FoundFile, ORIGIN_LEFTOVER, Q_EXCELLENT, Q_GOOD, Q_POOR, category_for
from .fat import ExFATScanner, FATScanner, exfat_set_valid
from .ntfs import NTFSScanner

ROOT_FOLDER = "/Before format or damage"
MAX_HITS = 2_000_000


# ------------------------------------------------------------ collecting ----
class MetaHits:
    """Compact, serialisable list of places that hold old file records."""

    def __init__(self, data: dict | None = None):
        d = data or {}
        self.ntfs = [list(x) for x in d.get("ntfs", [])]     # [start, end] runs of records
        self.fat = list(d.get("fat", []))                    # sectors where a folder starts
        self.fatmore = list(d.get("fatmore", []))            # other sectors full of FAT entries
        self.exfat = list(d.get("exfat", []))                # sectors with an entry set
        self.boot = [tuple(x) for x in d.get("boot", [])]    # (offset, fs)
        self._seen_fat, self._seen_ex = set(self.fat), set(self.exfat)
        self._seen_more = set(self.fatmore)

    def to_json(self) -> dict:
        return {"ntfs": self.ntfs, "fat": self.fat, "fatmore": self.fatmore, "exfat": self.exfat, "boot": self.boot}

    def add_chunk(self, arr: np.ndarray, base: int):
        """``arr``: uint8 array [sectors, sector size] read at ``base``."""
        ss = arr.shape[1]
        c0 = arr[:, 0]
        m = (c0 == 0x46) & (arr[:, 1] == 0x49) & (arr[:, 2] == 0x4C) & (arr[:, 3] == 0x45) & \
            (arr[:, 5] == 0) & (arr[:, 4] >= 0x2A) & (arr[:, 4] <= 0x30)
        for row in np.nonzero(m)[0]:
            off = base + int(row) * ss
            size = int.from_bytes(arr[row, 0x1C:0x20].tobytes(), "little")
            if size not in (1024, 2048, 4096):
                continue
            if self.ntfs and self.ntfs[-1][1] == off:
                self.ntfs[-1][1] = off + size
            elif not self.ntfs or off >= self.ntfs[-1][1]:
                if len(self.ntfs) < MAX_HITS:
                    self.ntfs.append([off, off + size])
        dot = np.frombuffer(b".          ", dtype=np.uint8)
        m = c0 == 0x2E
        if m.any():
            m &= (arr[:, 0:11] == dot).all(axis=1) & ((arr[:, 11] & 0x18) == 0x10) & \
                 (arr[:, 32] == 0x2E) & (arr[:, 33] == 0x2E) & (arr[:, 34] == 0x20)
            for row in np.nonzero(m)[0]:
                self._add(self.fat, self._seen_fat, base + int(row) * ss)
        # Later clusters of a big folder have no "." entry: look for two valid entries in a row.
        m = (c0 > 0) & ((arr[:, 12] & 0xE7) == 0) & ((arr[:, 44] & 0xE7) == 0) & \
            ((arr[:, 11] & 0xC0) == 0) & (arr[:, 11] != 0) & ((arr[:, 43] & 0xC0) == 0) & \
            (c0 != 0x2E)
        for row in np.nonzero(m)[0]:
            if _looks_like_fat_dir(arr[row].tobytes()):
                self._add(self.fatmore, self._seen_more, base + int(row) * ss)
        m = (c0 & 0x7F) == 0x05
        if m.any():
            m &= ((arr[:, 32] & 0x7F) == 0x40) & ((arr[:, 64] & 0x7F) == 0x41) & \
                 (arr[:, 1] >= 2) & (arr[:, 1] <= 18)
            for row in np.nonzero(m)[0]:
                self._add(self.exfat, self._seen_ex, base + int(row) * ss)

    @staticmethod
    def _add(lst, seen, off):
        if off not in seen and len(lst) < MAX_HITS:
            seen.add(off)
            lst.append(off)

    def __bool__(self):
        return bool(self.ntfs or self.fat or self.fatmore or self.exfat)


# -------------------------------------------------------------- geometry ----
_MAGIC = {
    "jpg": (0, b"\xff\xd8\xff"), "jpeg": (0, b"\xff\xd8\xff"), "png": (0, b"\x89PNG"),
    "gif": (0, b"GIF8"), "bmp": (0, b"BM"), "webp": (0, b"RIFF"), "avi": (0, b"RIFF"),
    "wav": (0, b"RIFF"), "pdf": (0, b"%PDF"), "zip": (0, b"PK"), "docx": (0, b"PK"),
    "xlsx": (0, b"PK"), "pptx": (0, b"PK"), "odt": (0, b"PK"), "apk": (0, b"PK"),
    "vpk": (0, b"PK"), "epub": (0, b"PK"), "jar": (0, b"PK"), "mp4": (4, b"ftyp"),
    "m4v": (4, b"ftyp"), "3gp": (4, b"ftyp"), "heic": (4, b"ftyp"), "m4a": (4, b"ftyp"),
    "mkv": (0, b"\x1a\x45\xdf\xa3"), "webm": (0, b"\x1a\x45\xdf\xa3"), "rar": (0, b"Rar!"),
    "7z": (0, b"7z\xbc\xaf"), "gz": (0, b"\x1f\x8b"), "doc": (0, b"\xd0\xcf\x11\xe0"),
    "xls": (0, b"\xd0\xcf\x11\xe0"), "ppt": (0, b"\xd0\xcf\x11\xe0"), "exe": (0, b"MZ"),
    "dll": (0, b"MZ"), "flv": (0, b"FLV"), "ogg": (0, b"OggS"), "rtf": (0, b"{\\rtf"),
}


def content_matches(ext: str, head: bytes) -> bool | None:
    """Does the data look like its extension? None = format has no fixed header."""
    m = _MAGIC.get(ext)
    if not m:
        return None
    return head[m[0]:m[0] + len(m[1])] == m[1]


@dataclass(frozen=True)
class Geometry:
    base: int        # absolute byte offset of cluster number 0 (may be negative on FAT/exFAT)
    cluster: int     # bytes per cluster

    def off(self, n: int) -> int:
        return self.base + n * self.cluster


def solve_geometry(refs, carved, pairs, known, read, min_cluster=512) -> Geometry | None:
    """Find the old volume's layout.

    ``refs``    [(cluster, size, ext)] taken from old file records
    ``carved``  {size: [absolute offsets]} of files the deep scan found by content
    ``pairs``   [(cluster, absolute offset)] that are certain (FAT "." entries, $MFT)
    ``known``   candidate geometries (current file system, spare boot sectors)
    A file whose exact size was also found by content ties a cluster number to a
    place on the disk; the layout that explains the most of them wins."""
    votes: dict[Geometry, set] = {}
    ties = [(c, o) for c, o in pairs[:4000]]
    n = 0
    for c, size, _ext in refs:
        offs = carved.get(size, ())
        if size > 1024 and 0 < len(offs) <= 4:
            ties += [(c, o) for o in offs]
            n += 1
            if n >= 4000:
                break
    sizes = [min_cluster << k for k in range(0, 17) if (min_cluster << k) <= 32 << 20]
    for c, o in ties:
        for cs in sizes:
            votes.setdefault(Geometry(o - c * cs, cs), set()).add(c)
    best, score = None, 0
    known = list(dict.fromkeys(known))
    for g, cl in votes.items():
        s = len(cl) * 2 + (1 if g in known else 0)
        if s > score:
            best, score = g, s
    if best is not None and score >= 3:       # two agreeing clusters, or one + a known layout
        return best
    # Not enough evidence from sizes: test the known layouts against file headers.
    sample = [r for r in refs if r[2] in _MAGIC][:300]
    top, hits = None, 0
    for g in known:
        ok = 0
        for c, _size, ext in sample:
            off = g.off(c)
            if off >= 0 and content_matches(ext, read(off, 16)):
                ok += 1
        if ok > hits:
            top, hits = g, ok
    if top:
        return top
    return known[0] if known else None


# ---------------------------------------------------- old-volume scanners ----
class Space:
    """The current volume(s): tells which areas have been reused since."""

    def __init__(self, vols):
        self.vols = vols             # [(start, length, in_use(abs offset) -> bool)]

    def used(self, off: int) -> bool:
        for start, length, fn in self.vols:
            if start <= off < start + length:
                return fn(off - start)
        return False


class _OldFATBase:
    """Cluster access through a solved geometry instead of a boot sector."""

    def _setup(self, src, ctl, next_id, emit, geo: Geometry, space: Space):
        self.src, self.ctl, self.next_id, self.emit = src, ctl, next_id, emit
        self.geo, self.space = geo, space
        self.cs = geo.cluster
        self.nclusters = max(0, (src.size - geo.off(2)) // geo.cluster)
        self.visited_dirs, self.dir_offsets, self.live_starts = set(), set(), set()
        self.dirs_done = 0
        self.fat = b""
        self.path_filter = None
        self.include_existing = False

    def abs(self, off):
        return off

    def cl_off(self, n):
        return self.geo.off(n)

    def in_use(self, n):
        return self.space.used(self.geo.off(n))

    def entry(self, n):
        return 0

    def chain(self, start, max_n=0):
        return [start]

    def guess_chain(self, start, size):
        # The old allocation table is gone: files are normally stored in one piece.
        need = max(1, -(-size // self.cs))
        if start < 2 or start >= self.nclusters + 2:
            return [], Q_POOR
        cl = [c for c in range(start, start + need) if c < self.nclusters + 2]
        used = any(self.in_use(c) for c in cl[::max(1, need // 64)])
        return cl, Q_POOR if used else Q_GOOD

    def _walk_subdirs(self, subdirs, path):
        pass                          # every old folder has its own hit


class _OldFAT(_OldFATBase, FATScanner):
    def __init__(self, *a, wide=True):
        self.kind = 32 if wide else 16
        self._setup(*a)


class _OldExFAT(_OldFATBase, ExFATScanner):
    def __init__(self, *a):
        self._setup(*a)
        self.bitmap = b""

    def clusters_for(self, start, length, nofat, deleted):
        cl, q = self.guess_chain(start, length)
        if nofat and q == Q_GOOD:
            q = Q_EXCELLENT           # exFAT recorded that the file is contiguous
        return cl, q


class _OldVolume:
    """Stand-in for NTFSVolume: only what NTFSScanner needs to rebuild files."""

    def __init__(self, geo: Geometry, space: Space, bps=512):
        self.cluster, self.bps = geo.cluster, bps
        self.geo, self.space = geo, space
        self.bitmap = b"\1"

    def cluster_in_use(self, lcn):
        return self.space.used(self.geo.off(lcn))


class _OldNTFS(NTFSScanner):
    def __init__(self, src, ctl, next_id, emit, vol):
        self.src, self.ctl, self.next_id, self.emit, self.vol = src, ctl, next_id, emit, vol
        self.include_existing = True
        self.live_starts, self.mft_ranges = set(), []


# --------------------------------------------------------------- recovery ----
def _names(raw: bytes) -> str:
    return raw.decode("latin-1").rstrip()


def _fat_subdirs(data: bytes, wide: bool):
    """(cluster, name) of each sub-folder and (cluster, size, ext) of each file."""
    dirs, files, lfn = [], [], []
    for i in range(0, len(data) - 31, 32):
        e = data[i:i + 32]
        if e[0] == 0:
            break
        if e[11] == 0x0F:
            lfn.append((e[1:11] + e[14:26] + e[28:32]).decode("utf-16-le", "ignore")
                       .split("\0")[0].replace("\uffff", ""))
            continue
        name = "".join(reversed(lfn))
        lfn = []
        if e[11] & 0x08 or e[0] == 0x2E:
            continue
        ext = _names(e[8:11])
        if not name:
            name = ("_" if e[0] == 0xE5 else _names(e[:1])) + _names(e[1:8])
            name += f".{ext}" if ext else ""
        hi = struct.unpack_from("<H", e, 20)[0] if wide else 0
        start = hi << 16 | struct.unpack_from("<H", e, 26)[0]
        if start < 2:
            continue
        if e[11] & 0x10:
            dirs.append((start, name))
        else:
            files.append((start, struct.unpack_from("<I", e, 28)[0], ext.lower()))
    return dirs, files


def _looks_like_fat_dir(data: bytes) -> bool:
    """Is this cluster the continuation of a folder (it has no "." entry)?"""
    seen = 0
    for i in range(0, min(len(data), 4096) - 31, 32):
        e = data[i:i + 32]
        if e[0] == 0:
            return seen > 0 and not any(data[i:i + 64])
        if e[11] == 0x0F:
            if e[12] != 0 or e[26:28] != b"\0\0" or not (e[0] == 0xE5 or 1 <= (e[0] & 0x3F) <= 20):
                return False
        else:
            if e[11] & 0xC0 or e[11] & 0x18 == 0x18 or e[12] & 0xE7 or e[0] in (0x20, 0x2E) \
                    or any(b < 0x20 for b in e[:11]):
                return False
            date = struct.unpack_from("<H", e, 24)[0]
            if not (e[11] & 0x08) and not (1 <= (date >> 5 & 15) <= 12 and date & 31):
                return False
        seen += 1
    return seen > 0


def _build_paths(children: dict, starts) -> dict:
    """children: {parent start: [(child start, name)]} -> {start: folder path}."""
    parent = {}
    for p, subs in children.items():
        for c, name in subs:
            if c != p:
                parent.setdefault(c, (p, name))
    out = {}
    for s in starts:
        parts, cur, guard = [], s, set()
        while cur in parent and cur not in guard:
            guard.add(cur)
            cur, name = parent[cur]
            parts.append(name)
        if cur in children or not parts:
            parts.append(f"Unnamed folder {cur}")      # the root folder's names are erased by a format
        out[s] = ROOT_FOLDER.strip("/") + "/" + "/".join(reversed(parts))
    return out


def _recover_fat(hits, more, src, ctl, next_id, emit, carved, known, space):
    first = {o: src.read(o, 512) for o in hits}
    # FAT16 has no high cluster word; on FAT32 it is non-zero for larger volumes.
    # A zero word is read the same way in both cases, so always reading it is safe.
    pairs = [((struct.unpack_from("<H", d, 20)[0] << 16) | struct.unpack_from("<H", d, 26)[0], o)
             for o, d in first.items()]
    pairs = [(c, o) for c, o in pairs if c >= 2]
    refs = []
    for d in [*list(first.values())[:4000], *(src.read(o, 512) for o in more[:4000])]:
        refs += _fat_subdirs(d, True)[1]
    geo = solve_geometry(refs, carved, pairs, known, src.read)
    if geo is None:
        return
    sc = _OldFAT(src, ctl, next_id, emit, geo, space)
    folders, children = {}, {}
    all_starts = {c for c, _ in pairs}
    for c, off in pairs:
        ctl.check()
        if geo.off(c) != off:
            continue                  # belongs to an even older, different layout
        data = src.read(off, geo.cluster)
        nxt = c + 1
        while len(data) < 8 << 20 and nxt not in all_starts and any(data[-32:]):
            follow = src.read(geo.off(nxt), geo.cluster)
            if not _looks_like_fat_dir(follow):
                break
            data += follow
            nxt += 1
        folders[c] = data
        children[c] = _fat_subdirs(data, True)[0]
        for k in range(c, nxt):
            all_starts.add(k)
    # Scattered pieces of big folders. If just one folder is missing its rest, they are its.
    pieces = sorted({(o - geo.base) // geo.cluster for o in more if o >= geo.off(2)} - all_starts)
    pieces = [c for c in pieces if _looks_like_fat_dir(src.read(geo.off(c), geo.cluster))]
    open_ = [c for c, d in folders.items() if any(d[-32:])]
    for c in pieces:
        data = src.read(geo.off(c), geo.cluster)
        if len(open_) == 1:
            folders[open_[0]] += data
            children[open_[0]] += _fat_subdirs(data, True)[0]
        else:
            folders[c] = data
            children[c] = _fat_subdirs(data, True)[0]
    paths = _build_paths(children, folders)
    for c, data in folders.items():
        sc._parse_dir(data, paths[c], True)


def _exfat_sets(data: bytes):
    i = 0
    while i + 96 <= len(data):
        if data[i] & 0x7F == 0x05 and exfat_set_valid(data, i):
            yield i
            i += 32 * (data[i + 1] + 1)
        else:
            i += 32


def _recover_exfat(hits, src, ctl, next_id, emit, carved, known, space):
    refs, subs = [], []
    for k, o in enumerate(hits):
        if k % 500 == 0:
            ctl.check()
        d = src.read(o, 1024)
        for i in _exfat_sets(d):
            attrs = struct.unpack_from("<H", d, i + 4)[0]
            clus = struct.unpack_from("<I", d, i + 52)[0]
            size = struct.unpack_from("<Q", d, i + 56)[0]
            n = d[i + 35]
            name = b"".join(d[i + 64 + 32 * j + 2:i + 96 + 32 * j]
                            for j in range(d[i + 1] - 1)).decode("utf-16-le", "ignore")[:n]
            if clus < 2:
                continue
            if attrs & 0x10:
                subs.append(clus)
            else:
                refs.append((clus, size, name.rsplit(".", 1)[-1].lower() if "." in name else ""))
    if not refs and not subs:
        return
    # A folder's first cluster is itself one of the hits: extra evidence for the layout.
    pairs = [(c, o) for c in subs[:60] for o in hits[:60]] if len(hits) > 1 else []
    geo = solve_geometry(refs, carved, pairs, known, src.read)
    if geo is None:
        return
    sc = _OldExFAT(src, ctl, next_id, emit, geo, space)
    clusters = sorted({(o - geo.base) // geo.cluster for o in hits if o >= geo.off(2)})
    folders, children = {}, {}
    for c in clusters:
        data = src.read(geo.off(c), geo.cluster)
        folders[c] = data
        children[c] = []
        for i in _exfat_sets(data):
            if struct.unpack_from("<H", data, i + 4)[0] & 0x10:
                n = data[i + 35]
                name = b"".join(data[i + 64 + 32 * j + 2:i + 96 + 32 * j]
                                for j in range(data[i + 1] - 1)).decode("utf-16-le", "ignore")[:n]
                children[c].append((struct.unpack_from("<I", data, i + 52)[0], name))
    named = {s for subs_ in children.values() for s, _ in subs_}
    # Large folders span several clusters: glue follow-ups to the folder they continue.
    owner = {}
    for c in clusters:
        prev = owner.get(c - 1)
        owner[c] = prev if (prev is not None and c not in named) else c
    merged: dict[int, list] = {}
    for c in clusters:
        merged.setdefault(owner[c], []).extend(children[c])
    paths = _build_paths(merged, merged)
    for c in clusters:
        # Parse only checksummed sets: a cluster may begin in the middle of an entry.
        data = folders[c]
        clean = b"".join(data[i:i + 32 * (data[i + 1] + 1)] for i in _exfat_sets(data))
        sc._parse_dir(clean, paths[owner[c]], True)


def _recover_ntfs(ranges, src, ctl, next_id, emit, carved, known, space):
    old = _OldVolume(Geometry(0, 4096), space)
    sc = _OldNTFS(src, ctl, next_id, emit, old)
    dirs, cands, ext = {}, [], {}
    pairs = []
    done, total = 0, sum(e - s for s, e in ranges) or 1
    for s, e in ranges:
        pos = s
        while pos < e:
            ctl.check()
            buf = src.read(pos, min(4 << 20, e - pos))
            if not buf:
                break
            p = 0
            while p + 1024 <= len(buf):
                size = struct.unpack_from("<I", buf, p + 0x1C)[0]
                if buf[p:p + 4] != b"FILE" or size not in (1024, 2048, 4096):
                    p += 512
                    continue
                if p + size > len(buf):
                    break
                rec = bytearray(buf[p:p + size])
                recno = struct.unpack_from("<I", rec, 0x2C)[0]
                sc._record(recno, bytearray(rec), dirs, cands, ext)
                p += size
            if p == 0:
                p = len(buf)
            pos += p
            done += p
            ctl.progress(done, total)
    if not cands:
        return
    refs = []
    for c in cands:
        d = c["data"]
        if d is not None and not d.resident and d.runs and d.runs[0][0]:
            name = c["name"]
            refs.append((d.runs[0][0], d.real_size,
                         name.rsplit(".", 1)[-1].lower() if "." in name else ""))
    geo = solve_geometry(refs, carved, pairs, known, src.read)
    if geo is None:
        geo = Geometry(0, 4096)
    old.geo, old.cluster = geo, geo.cluster
    if geo.base:
        sc.src = SubSource(src, geo.base, src.size)
    # The same record can exist twice (old $MFT + its mirror): keep one.
    seen, uniq = set(), []
    for c in cands:
        d = c["data"]
        key = (c["rec"], c["name"], c["size"], d.runs[0] if d is not None and d.runs else None)
        if key not in seen:
            seen.add(key)
            uniq.append(c)

    def out(f):
        f.path = ROOT_FOLDER + ("" if f.path == "/" else f.path)
        emit(f)
    sc.emit = out
    sc.resolve(dirs, uniq, ext)


def adopt(carved: FoundFile, f: FoundFile):
    """Give an unnamed deep-scan result the identity of the record that describes it."""
    for k in ("name", "path", "size", "origin", "extents", "mtime", "ctime", "quality", "note",
              "is_deleted"):
        setattr(carved, k, getattr(f, k))


def recover_leftovers(hits: MetaHits, src, ctl, next_id, found, space, known, skip) -> dict:
    """Turn collected records into files.

    ``found``  results so far. Unnamed deep-scan results that turn out to be one of
               the old files are renamed in place instead of being listed twice.
    ``known``  {"FAT"|"exFAT"|"NTFS": [Geometry]}   ``skip``: data offsets of files that
               still exist. Returns {"new": [FoundFile], "named": count}."""
    carved_by_off, carved_by_size, have = {}, {}, set()
    for f in found:
        if f.first_offset is None:
            continue
        if f.origin == "carved":
            carved_by_off[f.first_offset] = f
            carved_by_size.setdefault(f.size, []).append(f.first_offset)
        else:
            have.add((f.first_offset, f.name.lower()))
    new: list[FoundFile] = []
    named = 0

    def emit(f: FoundFile):
        nonlocal named
        off = f.first_offset
        if f.size and not f.extents and f.resident is None:
            return
        if off is not None:
            if off in skip or (off, f.name.lower()) in have:
                return
            if off < 0 and len(f.extents) == 1:
                return
        elif (f.path, f.name.lower()) in have:
            return
        have.add((off, f.name.lower()) if off is not None else (f.path, f.name.lower()))
        f.origin, f.is_deleted = ORIGIN_LEFTOVER, True
        c = carved_by_off.get(off) if off is not None else None
        if off is not None and off >= 0:
            ok = content_matches(f.ext, src.read(off, 16))
            if ok is False and not (c is not None and c.size == f.size):
                f.quality = Q_POOR
                f.note = (f.note + "; " if f.note else "") + \
                    "its data has been overwritten, at least partly"
                c = None
            elif c is not None and c.size != f.size and category_for(c.name) != f.category \
                    and ok is not True:
                f.quality = Q_POOR
                f.note = (f.note + "; " if f.note else "") + "another file is stored here now"
                c = None
        if c is not None:                       # same file: give the carved result its name back
            del carved_by_off[off]
            adopt(c, f)
            named += 1
            return
        new.append(f)

    for key, data, fn in (("NTFS", hits.ntfs, _recover_ntfs), ("exFAT", hits.exfat, _recover_exfat),
                          ("FAT", hits.fat or hits.fatmore, _recover_fat)):
        if data:
            ctl.status = f"Rebuilding old {key} folders and file names"
            args = (hits.fat, hits.fatmore) if key == "FAT" else (data,)
            fn(*args, src, ctl, next_id, emit, carved_by_size, known.get(key, []), space)
    return {"new": new, "named": named}


__all__ = ["MetaHits", "Geometry", "recover_leftovers", "content_matches", "ROOT_FOLDER", "Space",
           "adopt"]
