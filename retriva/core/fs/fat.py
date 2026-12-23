"""FAT12/16/32 and exFAT deleted-file recovery.

FAT marks a deleted entry by replacing the first byte of its name with 0xE5
and zeroing its cluster chain. The entry still holds the start cluster and
size, so data is rebuilt from the start cluster, assuming the clusters were
contiguous and skipping clusters that are currently in use.

exFAT clears the "in use" bit of the directory entry set; the stream entry
keeps first cluster, length and whether the file was stored contiguously
(NoFatChain), which makes exFAT recovery very reliable (SD cards, USB sticks).
"""
from __future__ import annotations

import datetime as _dt
import struct

from ..models import FoundFile, ORIGIN_FS, Q_EXCELLENT, Q_GOOD, Q_POOR


def dos_time(date: int, time: int) -> float | None:
    try:
        d = _dt.datetime(1980 + (date >> 9), (date >> 5) & 15, date & 31,
                         time >> 11, (time >> 5) & 63, (time & 31) * 2)
        return d.timestamp()
    except Exception:
        return None


COMMON_PREFIXES = {"_MG_": "I", "_SC_": "D", "_SCN": "D", "_SCF": "D", "_JI_": "D",
                   "_OPR": "G", "_X0": "G", "_MG": "I", "_MAG": "I", "_IMG": "P",
                   "_UR_": "S", "_SCI": "D", "_VID": "M", "_OV_": "M", "_ID_": "V",
                   **{f"_SC{d}": "D" for d in range(10)}, **{f"_SCN{d}": "D" for d in range(10)}}


def guess_first_letter(name: str, siblings: list[str]) -> str:
    """A deleted FAT short name lost its first letter ('_MG_0042.JPG').
    Guess it from sibling files with the same pattern, then from camera naming."""
    if not name.startswith("_") or len(name) < 3:
        return name
    import re as _re
    m = _re.match(r"_([A-Za-z_]*)", name)
    stem = m.group(1) if m else ""
    votes: dict[str, int] = {}
    for s in siblings:
        if len(s) > 1 and s[0] != "_" and s[1:1 + len(stem)].lower() == stem.lower() and \
                s.rsplit(".", 1)[-1].lower() == name.rsplit(".", 1)[-1].lower():
            votes[s[0]] = votes.get(s[0], 0) + 1
    if votes:
        return max(votes, key=votes.get) + name[1:]
    for pre, letter in COMMON_PREFIXES.items():
        if name.upper().startswith(pre):
            ch = letter if name[1:2].isupper() else letter.lower()
            return ch + name[1:]
    return name


def exfat_set_valid(data: bytes, i: int) -> bool:
    """Check the checksum of the exFAT entry set at ``i`` (deleted sets included)."""
    n = 32 * (data[i + 1] + 1)
    if data[i + 1] < 2 or data[i + 1] > 18 or i + n > len(data):
        return False
    want = data[i + 2] | data[i + 3] << 8
    s = 0
    for k in range(n):
        if k in (2, 3):
            continue
        b = data[i + k]
        if k % 32 == 0:
            b |= 0x80                 # deleting only clears the "in use" bits
        s = (((s << 15) | (s >> 1)) + b) & 0xFFFF
    return s == want


class _Base:
    def __init__(self, src, ctl, next_id, emit):
        self.src, self.ctl, self.next_id, self.emit = src, ctl, next_id, emit
        self.visited_dirs: set[int] = set()
        self.dirs_done = 0
        self.live_starts: set[int] = set()   # data offsets of existing files (deep scan skips them)
        self.dir_offsets: set[int] = set()   # clusters already read as folders
        self.include_existing = False        # damaged volume: list the existing files too

    def _note_dirs(self, clusters):
        self.dir_offsets.update(self.abs(self.cl_off(c)) for c in clusters)

    def abs(self, off):
        return self.src.abs(off) if hasattr(self.src, "abs") else off

    def cl_off(self, n: int) -> int:
        raise NotImplementedError

    def extents_for(self, clusters: list[int], size: int):
        out = []
        left = size
        for c in clusters:
            if left <= 0:
                break
            n = min(self.cs, left)
            off = self.abs(self.cl_off(c))
            if out and out[-1][0] + out[-1][1] == off:
                out[-1] = (out[-1][0], out[-1][1] + n)
            else:
                out.append((off, n))
            left -= n
        return out

    def guess_chain(self, start: int, size: int) -> tuple[list[int], str]:
        """Contiguous clusters from ``start`` skipping ones in use now."""
        need = max(1, -(-size // self.cs))
        if start < 2 or start >= self.nclusters + 2:
            return [], Q_POOR
        if self.in_use(start):
            return [start + i for i in range(need) if start + i < self.nclusters + 2], Q_POOR
        out = []
        c = start
        skipped = False
        while len(out) < need and c < self.nclusters + 2:
            if self.in_use(c):
                skipped = True
            else:
                out.append(c)
            c += 1
        return out, (Q_GOOD if skipped else Q_EXCELLENT)

    def _progress(self):
        self.dirs_done += 1
        self.ctl.check()
        self.ctl.progress(min(self.dirs_done, 999), 1000)


# ======================================================================= FAT
class FATScanner(_Base):
    def __init__(self, src, ctl, next_id, emit):
        super().__init__(src, ctl, next_id, emit)
        b = src.read(0, 512)
        self.bps = struct.unpack_from("<H", b, 11)[0]
        self.spc = b[13]
        rsvd = struct.unpack_from("<H", b, 14)[0]
        nfats = b[16]
        rootent = struct.unpack_from("<H", b, 17)[0]
        tot = struct.unpack_from("<H", b, 19)[0] or struct.unpack_from("<I", b, 32)[0]
        fatsz = struct.unpack_from("<H", b, 22)[0] or struct.unpack_from("<I", b, 36)[0]
        if not (self.bps and self.spc and nfats and fatsz):
            raise ValueError("invalid FAT boot sector")
        rds = (rootent * 32 + self.bps - 1) // self.bps
        self.first_data = rsvd + nfats * fatsz + rds
        self.nclusters = (tot - self.first_data) // self.spc
        self.cs = self.bps * self.spc
        self.kind = 12 if self.nclusters < 4085 else 16 if self.nclusters < 65525 else 32
        self.root_off = (rsvd + nfats * fatsz) * self.bps
        self.root_len = rds * self.bps
        self.root_cluster = struct.unpack_from("<I", b, 44)[0] if self.kind == 32 else 0
        self.fat = src.read(rsvd * self.bps, fatsz * self.bps)

    def cl_off(self, n):
        return (self.first_data + (n - 2) * self.spc) * self.bps

    def entry(self, n):
        if self.kind == 32:
            o = n * 4
            return struct.unpack_from("<I", self.fat, o)[0] & 0x0FFFFFFF if o + 4 <= len(self.fat) else 0
        if self.kind == 16:
            o = n * 2
            return struct.unpack_from("<H", self.fat, o)[0] if o + 2 <= len(self.fat) else 0
        o = n + n // 2
        if o + 2 > len(self.fat):
            return 0
        v = struct.unpack_from("<H", self.fat, o)[0]
        return v >> 4 if n & 1 else v & 0xFFF

    def in_use(self, n):
        return self.entry(n) != 0

    def eoc(self, v):
        return v >= {12: 0xFF8, 16: 0xFFF8, 32: 0x0FFFFFF8}[self.kind] or v < 2

    def chain(self, start):
        out, c, seen = [], start, set()
        while 2 <= c < self.nclusters + 2 and c not in seen and len(out) < 4_000_000:
            seen.add(c)
            out.append(c)
            nxt = self.entry(c)
            if self.eoc(nxt):
                break
            c = nxt
        return out

    def run(self, path_filter=None):
        self.path_filter = path_filter
        if self.kind == 32:
            self._dir(self.chain(self.root_cluster), "", False)
        else:
            self._parse_dir(self.src.read(self.root_off, self.root_len), "", False)

    def _read_clusters(self, clusters, limit=None):
        out = bytearray()
        for c in clusters[:limit]:
            out += self.src.read(self.cl_off(c), self.cs)
        return bytes(out)

    def _dir(self, clusters, path, deleted):
        if not clusters or clusters[0] in self.visited_dirs:
            return
        self.visited_dirs.add(clusters[0])
        self._note_dirs(clusters)
        self._parse_dir(self._read_clusters(clusters, 4096), path, deleted)

    def _parse_dir(self, data, path, parent_deleted):
        self._progress()
        lfn: list[tuple[int, str]] = []
        subdirs = []
        names_here: list[str] = []
        pending: list[FoundFile] = []
        for i in range(0, len(data) - 31, 32):
            e = data[i:i + 32]
            first, attr = e[0], e[11]
            if first == 0x00:
                break
            if attr == 0x0F:
                part = (e[1:11] + e[14:26] + e[28:32]).decode("utf-16-le", "ignore")
                part = part.split("\0")[0].replace("￿", "")
                lfn.append((e[13], part))
                continue
            if attr & 0x08 or first == 0x2E:
                lfn = []
                continue
            deleted = first == 0xE5
            base = e[0:8]
            if deleted:
                base = b"_" + base[1:]
            nm = base.decode("latin-1").rstrip()
            ext = e[8:11].decode("latin-1").rstrip()
            if e[12] & 0x08:
                nm = nm.lower()
            if e[12] & 0x10:
                ext = ext.lower()
            name = f"{nm}.{ext}" if ext else nm
            has_lfn = False
            if lfn:
                sums = {c for c, _ in lfn}
                if len(sums) == 1:
                    name = "".join(p for _, p in reversed(lfn)) or name
                    has_lfn = True
            lfn = []
            if not deleted or has_lfn:
                names_here.append(name)
            if not name.strip("_ ."):
                continue
            hi = struct.unpack_from("<H", e, 20)[0] if self.kind == 32 else 0
            start = (hi << 16) | struct.unpack_from("<H", e, 26)[0]
            size = struct.unpack_from("<I", e, 28)[0]
            mtime = dos_time(struct.unpack_from("<H", e, 24)[0], struct.unpack_from("<H", e, 22)[0])
            is_del = deleted or parent_deleted
            if attr & 0x10:
                if start >= 2:
                    subdirs.append((start, name, is_del, deleted))
                continue
            if not is_del and not self.include_existing:
                if start >= 2:
                    self.live_starts.add(self.abs(self.cl_off(start)))
                continue
            folder = "/" + path
            if self.path_filter and not (folder.rstrip("/") + "/").lower().startswith(
                    self.path_filter.lower().rstrip("/") + "/"):
                continue
            f = FoundFile(id=self.next_id(), name=name, path=folder, size=size,
                          origin=ORIGIN_FS, mtime=mtime, is_deleted=is_del)
            if deleted and not has_lfn:
                f.note = "first letter of the name guessed (FAT 8.3 name)"
            if size:
                if deleted:
                    clusters, f.quality = self.guess_chain(start, size)
                else:   # live entry inside a deleted folder
                    clusters, f.quality = self.chain(start), Q_GOOD
                    if len(clusters) * self.cs < size and is_del:    # its chain was erased
                        clusters, f.quality = self.guess_chain(start, size)
                f.extents = self.extents_for(clusters, size)
                if not f.extents:
                    continue
            else:
                f.quality = Q_GOOD
            pending.append(f)
        for f in pending:
            if f.note.startswith("first letter"):
                f.name = guess_first_letter(f.name, names_here)
                if not f.name.startswith("_"):
                    pass
                else:
                    f.note = "first letter of the name is unknown (FAT 8.3 name)"
            self.emit(f)
        self._walk_subdirs(subdirs, path)

    def _walk_subdirs(self, subdirs, path):
        for start, name, is_del, own_deleted in subdirs:
            sub = f"{path}/{name}" if path else name
            if own_deleted:
                # Chain is gone; read the start cluster plus a few following ones.
                cl = [start + k for k in range(8) if start + k < self.nclusters + 2]
                data = self._read_clusters(cl)
                # cut at first unused entry
                self.visited_dirs.add(start)
                self._note_dirs([start])
                self._parse_dir(data, sub, True)
            else:
                self._dir(self.chain(start), sub, is_del)


# ===================================================================== exFAT
class ExFATScanner(_Base):
    def __init__(self, src, ctl, next_id, emit):
        super().__init__(src, ctl, next_id, emit)
        b = src.read(0, 512)
        if b[3:11] != b"EXFAT   ":
            raise ValueError("not exFAT")
        fat_off, fat_len, self.heap, self.nclusters, self.root = struct.unpack_from("<IIIII", b, 80)
        self.bps = 1 << b[108]
        self.spc = 1 << b[109]
        self.cs = self.bps * self.spc
        self.fat = src.read(fat_off * self.bps, fat_len * self.bps)
        self.bitmap = b""

    def cl_off(self, n):
        return (self.heap + (n - 2) * self.spc) * self.bps

    def in_use(self, n):
        i = n - 2
        if not self.bitmap or i < 0 or (i >> 3) >= len(self.bitmap):
            return False
        return bool(self.bitmap[i >> 3] & (1 << (i & 7)))

    def chain(self, start, max_n=4_000_000):
        out, c, seen = [], start, set()
        while 2 <= c < self.nclusters + 2 and c not in seen and len(out) < max_n:
            seen.add(c)
            out.append(c)
            o = c * 4
            if o + 4 > len(self.fat):
                break
            c = struct.unpack_from("<I", self.fat, o)[0]
        return out

    def clusters_for(self, start, length, nofat, deleted):
        need = max(1, -(-length // self.cs))
        if nofat:
            cl = [start + i for i in range(need)]
            if deleted:
                bad = sum(1 for c in cl[:: max(1, need // 64)] if self.in_use(c))
                return cl, Q_EXCELLENT if bad == 0 else Q_POOR
            return cl, Q_EXCELLENT
        ch = self.chain(start, need + 1)
        if len(ch) == need:
            return ch, Q_EXCELLENT if not deleted or not any(self.in_use(c) for c in ch[:64]) else Q_POOR
        return self.guess_chain(start, length)

    def run(self, path_filter=None):
        self.path_filter = path_filter
        root = self._read(self.chain(self.root))
        for i in range(0, len(root) - 31, 32):          # allocation bitmap entry
            if root[i] == 0x81:
                fc, ln = struct.unpack_from("<IQ", root, i + 20)
                self.bitmap = self._read(self.chain(fc))[:ln]
                break
        self.visited_dirs.add(self.root)
        self._note_dirs(self.chain(self.root))
        self._parse_dir(root, "", False)

    def _read(self, clusters):
        return b"".join(self.src.read(self.cl_off(c), self.cs) for c in clusters[:65536])

    def _parse_dir(self, data, path, parent_deleted):
        self._progress()
        i = 0
        n = len(data)
        subdirs = []
        while i + 32 <= n:
            t = data[i]
            if t == 0x00:
                break
            if t not in (0x85, 0x05):
                i += 32
                continue
            deleted = t == 0x05
            sec = data[i + 1]
            attrs = struct.unpack_from("<H", data, i + 4)[0]
            mod = struct.unpack_from("<I", data, i + 12)[0]
            if i + 32 * (sec + 1) > n or sec < 2:
                i += 32
                continue
            st = data[i + 32:i + 64]
            if (st[0] & 0x7F) != 0x40:
                i += 32
                continue
            flags, name_len = st[1], st[3]
            length = struct.unpack_from("<Q", st, 24)[0]
            first = struct.unpack_from("<I", st, 20)[0]
            name = ""
            for k in range(2, sec + 1):
                ne = data[i + 32 * k:i + 32 * k + 32]
                if (ne[0] & 0x7F) != 0x41:
                    break
                name += ne[2:32].decode("utf-16-le", "ignore")
            name = name[:name_len] or f"FILE{first:08X}"
            mtime = dos_time(mod >> 16, mod & 0xFFFF)
            i += 32 * (sec + 1)
            is_del = deleted or parent_deleted
            nofat = bool(flags & 0x02)
            if attrs & 0x10:
                if first >= 2:
                    subdirs.append((first, length, nofat, name, is_del, deleted))
                continue
            if not is_del and not self.include_existing:
                if first >= 2:
                    self.live_starts.add(self.abs(self.cl_off(first)))
                continue
            folder = "/" + path
            if self.path_filter and not (folder.rstrip("/") + "/").lower().startswith(
                    self.path_filter.lower().rstrip("/") + "/"):
                continue
            f = FoundFile(id=self.next_id(), name=name, path=folder, size=length,
                          origin=ORIGIN_FS, mtime=mtime, is_deleted=is_del)
            if length:
                if first < 2:
                    continue
                cl, f.quality = self.clusters_for(first, length, nofat, is_del)
                f.extents = self.extents_for(cl, length)
            else:
                f.quality = Q_GOOD
            self.emit(f)
        self._walk_subdirs(subdirs, path)

    def _walk_subdirs(self, subdirs, path):
        for first, length, nofat, name, is_del, own_del in subdirs:
            if first in self.visited_dirs:
                continue
            self.visited_dirs.add(first)
            cl, _ = self.clusters_for(first, max(length, self.cs), nofat, own_del)
            self._note_dirs(cl[:4096])
            sub = f"{path}/{name}" if path else name
            self._parse_dir(self._read(cl[:4096]), sub, is_del)
