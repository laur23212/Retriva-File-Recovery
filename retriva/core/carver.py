"""Deep scan: signature-based file carving over raw sectors.

The source is read in large chunks; numpy tests every sector start against
all signature prefixes at once, so the scan runs at close to disk speed.
Candidates are validated and sized by the resolvers in signatures.py. After
a file is carved the scan jumps past it (like PhotoRec), which both speeds
things up and avoids reporting thumbnails embedded inside other files.
The exception: inside a large file, files with an unmistakable header that start
on a cluster boundary are still reported. The large file may be half overwritten,
and then the space it claims really holds other files.
"""
from __future__ import annotations

import numpy as np

from .models import FoundFile, ORIGIN_CARVED, Q_GOOD, Q_POOR, category_for
from .signatures import SIGNATURES, Reader, Signature, keys_for

CHUNK = 16 << 20
NESTED_MIN = 1 << 20          # look inside carved files larger than this
NESTED_KEYS = {"jpg", "png", "pdf", "mp4", "mkv"}


class Carver:
    def __init__(self, src, ctl, next_id, emit, *, types: list[str] | None = None,
                 known_starts: set[int] | None = None, start: int = 0,
                 sector: int = 512, media_only: bool = False, on_boot_sector=None,
                 meta=None, used=None):
        self.src, self.ctl, self.next_id, self.emit = src, ctl, next_id, emit
        sigs = [s for s in SIGNATURES if not types or s.key in types]
        if media_only:
            media = set(keys_for(("Photo", "Video", "Audio")))
            sigs = [s for s in sigs if s.key in media]
        self.sigs: list[Signature] = sigs
        self.known = known_starts or set()
        self.pos = start
        self.sector = max(512, sector)
        self.counts: dict[str, int] = {}
        self.reader = Reader(src)
        self.on_boot_sector = on_boot_sector
        self.used = used or (lambda off: False)    # does an existing file occupy this place?
        self.meta = meta                  # MetaHits: collects old file-system records
        # Every beginning a type can have. The first test is on the first byte only, which
        # leaves so few sectors that a hundred types cost little more than one.
        self.pats = []
        for si, s in enumerate(self.sigs):
            for conds in [s.conds, *s.alts]:
                c = [(o, np.frombuffer(b, dtype=np.uint8)) for o, b in conds if o + len(b) <= self.sector]
                if c:
                    self.pats.append((si, c))

    def _candidates(self, chunk: bytes, base: int):
        ss = self.sector
        n = len(chunk) // ss
        if n == 0:
            return []
        arr = np.frombuffer(chunk, dtype=np.uint8, count=n * ss).reshape(n, ss)
        hits = []
        rows_of: dict = {}                 # (column, first byte) -> sectors that have it there
        for si, conds in self.pats:
            o, p = conds[0]
            rows = rows_of.get((o, p[0]))
            if rows is None:
                rows = rows_of[(o, p[0])] = np.nonzero(arr[:, o] == p[0])[0]
            for o, p in conds:
                if not len(rows):
                    break
                rows = rows[(arr[rows, o:o + len(p)] == p).all(axis=1)]
            for row in rows:
                hits.append((base + int(row) * ss, si))
        # NTFS / FAT boot sectors -> possible lost partitions
        if self.on_boot_sector is not None:
            m = (arr[:, 3:11] == np.frombuffer(b"NTFS    ", dtype=np.uint8)).all(axis=1) & \
                (arr[:, 510] == 0x55) & (arr[:, 511] == 0xAA)
            for row in np.nonzero(m)[0]:
                self.on_boot_sector(base + int(row) * ss, "NTFS")
            sig = (arr[:, 510] == 0x55) & (arr[:, 511] == 0xAA)
            if sig.any():
                for col, pat, fs in ((3, b"EXFAT   ", "exFAT"), (82, b"FAT32", "FAT32")):
                    m = sig & (arr[:, col:col + len(pat)] == np.frombuffer(pat, dtype=np.uint8)).all(axis=1)
                    for row in np.nonzero(m)[0]:
                        self.on_boot_sector(base + int(row) * ss, fs)
        if self.meta is not None:
            self.meta.add_chunk(arr, base)
        hits.sort()
        return hits

    def run(self):
        size = self.src.size
        next_free = self.pos
        inside = (0, 0)                   # large file we are currently inside
        waiting = None                    # (start, hit) of a file that ends where the next one starts
        while self.pos < size:
            self.ctl.check()
            # Align chunk reads to the reader's block size so it can reuse them.
            base = self.pos - (self.pos % Reader.BLOCK)
            chunk = self.src.read(base, CHUNK)
            if not chunk:
                break
            self.reader.prime(base, chunk)
            for off, si in self._candidates(chunk, base):
                if off < self.pos or self.used(off):
                    continue
                s = self.sigs[si]
                nested = off < next_free
                if nested and not (inside[1] - inside[0] >= NESTED_MIN and off > inside[0]
                                   and (off - inside[0]) % 4096 == 0 and s.key in NESTED_KEYS):
                    continue
                try:
                    hit = s.resolve(self.reader, off)
                except Exception:
                    hit = None
                if not hit or hit.size <= 0 or hit.size > s.max_size:
                    continue
                if hit.back:                     # the mark is not at the start of the file
                    off -= hit.back
                    if off < next_free or self.used(off):
                        continue
                if waiting and off >= waiting[0] + waiting[1].size:
                    self._emit_open(*waiting, waiting[0] + waiting[1].size)
                    waiting = None
                if waiting and (off % 4096 == 0 or s.key in NESTED_KEYS):
                    self._emit_open(*waiting, off)
                    waiting = None
                if hit.open:
                    if off not in self.known and not nested:
                        waiting = (off, hit)
                    continue
                if off in self.known:             # already listed with its real name
                    if not nested:
                        next_free = off + hit.size
                        inside = (off, next_free)
                    continue
                if off + hit.size > size:
                    hit.size = size - off
                    hit.note = (hit.note + "; " if hit.note else "") + "file is cut off at end of device"
                if nested:
                    if hit.size < 4096:
                        continue
                    hit.note = (hit.note + "; " if hit.note else "") + "found inside the area of a larger file"
                    self._emit(off, hit)
                    continue
                self._emit(off, hit)
                next_free = off + hit.size
                inside = (off, next_free)
            # Never jump ahead: old file records and other files can lie in the gap.
            new_pos = base + len(chunk)
            if new_pos % self.sector:
                new_pos += self.sector - new_pos % self.sector
            self.pos = new_pos
            self.ctl.progress(min(self.pos, size), size)
        if waiting:
            self._emit_open(*waiting, min(size, waiting[0] + waiting[1].size))

    def _emit_open(self, off: int, hit, end: int):
        """A file without a known length: up to ``end``, without the empty space after it."""
        while end > off:
            n = min(1 << 20, end - off)
            b = self.reader.read(end - n, n).rstrip(b"\0")
            if b:
                end = end - n + len(b)
                break
            end -= n
        hit.size = end - off
        if hit.size >= 512:
            self._emit(off, hit)

    def _emit(self, off: int, hit):
        ext = hit.ext
        n = self.counts.get(ext, 0) + 1
        self.counts[ext] = n
        name = hit.name or f"{ext.upper()}_{n:06d}.{ext}"
        absoff = self.src.abs(off) if hasattr(self.src, "abs") else off
        q = Q_GOOD
        step = max(4096, hit.size // 64 // 4096 * 4096)
        if any(self.used(p) for p in range(off, off + hit.size, step)):
            q = Q_POOR
            hit.note = (hit.note + "; " if hit.note else "") + "partly overwritten by newer files"
        f = FoundFile(id=self.next_id(), name=name,
                      path=f"/Lost Files (deep scan)/{category_for('x.' + ext)}/{ext.upper()}",
                      size=hit.size, origin=ORIGIN_CARVED, extents=[(absoff, hit.size)],
                      captured=hit.captured, camera=hit.camera, quality=q, note=hit.note,
                      mtime=hit.captured)
        self.emit(f)
