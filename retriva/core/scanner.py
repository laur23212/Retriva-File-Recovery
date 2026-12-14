"""Scan orchestration: Recycle Bin -> quick (file system) -> deep (carving)
-> lost partitions, with pause/resume, stop and resumable sessions."""
from __future__ import annotations

import gzip
import itertools
import json
import os
import struct
import threading
import time
import uuid
from dataclasses import dataclass, field

from .. import __version__
from ..config import sessions_dir, settings
from .blockio import BlockSource, SourceError, SubSource
from .carver import Carver
from .fs.detect import detect_fs, parse_partitions
from .fs.fat import ExFATScanner, FATScanner
from .fs.ntfs import NTFSScanner
from .models import FoundFile, ORIGIN_FS, ORIGIN_LOST_PART
from .trash import scan_trash


class StopScan(Exception):
    pass


@dataclass
class ScanTarget:
    kind: str               # volume | disk | image | folder | trash
    title: str
    raw_path: str = ""      # device or image to read
    mount: str = ""         # mount point / drive root, if any
    folder: str = ""        # for folder scans: absolute folder path
    fs: str = ""
    media_only: bool = False   # Enhanced (photo/video) recovery
    deep: bool = True

    def to_json(self):
        return self.__dict__.copy()


@dataclass
class ScanSession:
    target: ScanTarget
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    created: float = field(default_factory=time.time)
    phase: str = "pending"          # pending | trash | quick | deep | lost | done | stopped
    carve_pos: int = 0
    found: list[FoundFile] = field(default_factory=list)
    bad_bytes: int = 0
    elapsed: float = 0.0
    message: str = ""

    @property
    def file(self):
        return sessions_dir() / f"{self.id}.json.gz"

    def save(self):
        data = {"version": __version__, "id": self.id, "created": self.created,
                "phase": self.phase, "carve_pos": self.carve_pos, "elapsed": self.elapsed,
                "bad_bytes": self.bad_bytes, "target": self.target.to_json(),
                "found": [f.to_json() for f in list(self.found)]}
        tmp = self.file.with_suffix(".tmp")
        with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=3) as fh:
            json.dump(data, fh, separators=(",", ":"))
        os.replace(tmp, self.file)
        from ..config import _give_to_invoking_user
        _give_to_invoking_user(self.file)

    @classmethod
    def load(cls, path) -> "ScanSession":
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            d = json.load(fh)
        s = cls(target=ScanTarget(**d["target"]), id=d["id"], created=d["created"],
                phase=d["phase"], carve_pos=d["carve_pos"], bad_bytes=d.get("bad_bytes", 0),
                elapsed=d.get("elapsed", 0.0))
        s.found = [FoundFile.from_json(x) for x in d["found"]]
        return s

    @staticmethod
    def list_saved() -> list[dict]:
        out = []
        for p in sorted(sessions_dir().glob("*.json.gz"), key=os.path.getmtime, reverse=True):
            try:
                with gzip.open(p, "rt", encoding="utf-8") as fh:
                    head = fh.read(4096)
                # cheap header peek without loading all results
                t = json.loads(head[:head.index(',"found":')] + "}") if ',"found":' in head else None
                if t:
                    out.append({"path": str(p), "id": t["id"], "created": t["created"],
                                "phase": t["phase"], "title": t["target"]["title"],
                                "kind": t["target"]["kind"]})
            except Exception:
                continue
        return out


class Controller:
    """Shared between UI and scan thread: pause/stop, progress, messages."""

    PHASE_WEIGHTS = {"trash": 0.02, "quick": 0.18, "deep": 0.78, "lost": 0.02}

    def __init__(self):
        self._run = threading.Event()
        self._run.set()
        self.stopped = False
        self.phase = "pending"
        self.phase_done = 0.0
        self.weights = dict(self.PHASE_WEIGHTS)
        self.completed_phases: set[str] = set()
        self.status = ""

    # --- called from UI
    def pause(self):
        self._run.clear()

    def resume(self):
        self._run.set()

    @property
    def paused(self):
        return not self._run.is_set()

    def stop(self):
        self.stopped = True
        self._run.set()

    # --- called from scan thread
    def check(self):
        if self.stopped:
            raise StopScan()
        if not self._run.is_set():
            self._run.wait()
            if self.stopped:
                raise StopScan()

    def progress(self, done, total):
        self.phase_done = (done / total) if total else 0.0

    def set_phase(self, phase):
        if self.phase in self.weights:
            self.completed_phases.add(self.phase)
        self.phase = phase
        self.phase_done = 0.0

    @property
    def fraction(self) -> float:
        tot = sum(self.weights.values()) or 1
        done = sum(self.weights[p] for p in self.completed_phases if p in self.weights)
        done += self.weights.get(self.phase, 0) * min(1.0, self.phase_done)
        return min(1.0, done / tot)


class Scanner(threading.Thread):
    """Runs a scan in a background thread.

    ``on_found(list[FoundFile])`` is called in batches from the scan thread;
    ``on_done(session)`` when finished, stopped or failed."""

    def __init__(self, session: ScanSession, on_found, on_done, on_error=None):
        super().__init__(daemon=True)
        self.s = session
        self.ctl = Controller()
        self.on_found, self.on_done, self.on_error = on_found, on_done, on_error
        start = max((f.id for f in session.found), default=0) + 1
        self._ids = itertools.count(start)
        self._batch: list[FoundFile] = []
        self._last_flush = time.time()
        self._last_save = time.time()
        self.lost_parts: list[tuple[int, str]] = []
        self.live_starts: set[int] = set()
        self.erased = 0
        self.read_errors: list = []
        self.src = None
        self.error = ""
        t = session.target
        if not t.deep or t.kind in ("trash", "folder"):
            self.ctl.weights = {"trash": 0.1, "quick": 0.9}
        if t.kind == "trash":
            self.ctl.weights = {"trash": 0.05, "quick": 0.95}

    def next_id(self):
        return next(self._ids)

    def emit(self, f: FoundFile):
        self.s.found.append(f)
        self._batch.append(f)
        now = time.time()
        if now - self._last_flush > 0.4 or len(self._batch) > 2000:
            self.flush()
        if now - self._last_save > 60 and self.s.phase in ("deep",):
            self._checkpoint()

    def flush(self):
        if self._batch:
            b, self._batch = self._batch, []
            self.on_found(b)
        self._last_flush = time.time()

    def _checkpoint(self):
        self._last_save = time.time()
        try:
            self.s.save()
        except Exception:
            pass

    def _set_phase(self, p):
        self.s.phase = p
        self.ctl.set_phase(p)

    # ------------------------------------------------------------------ run
    def run(self):
        t0 = time.time()
        t = self.s.target
        resumed = self.s.phase in ("deep", "lost") and self.s.found is not None
        try:
            if not resumed:
                self._phase_trash()
                if t.kind == "trash":
                    self._phase_emptied_bin()
                if t.kind != "trash":
                    self._open()
                    self._phase_quick()
            else:
                self._open()
                if self.s.found:
                    self.on_found(list(self.s.found))
            if t.kind not in ("trash", "folder") and t.deep:
                if self.s.phase != "lost":
                    self._phase_deep()
                self._phase_lost()
            self._set_phase("done")
        except StopScan:
            self.s.phase = "stopped" if self.s.phase != "deep" else "deep"
            self.s.message = "Scan stopped"
        except SourceError as e:
            self.error = str(e)
            self.s.message = str(e)
            if self.on_error:
                self.on_error(str(e))
        except Exception as e:      # never crash the UI because of a bad disk
            import traceback
            traceback.print_exc()
            self.error = f"{type(e).__name__}: {e}"
            self.s.message = self.error
            if self.on_error:
                self.on_error(self.error)
        finally:
            self.flush()
            self.s.elapsed += time.time() - t0
            if self.src is not None:
                self.s.bad_bytes = sum(l for _, l in getattr(self.src, "bad_ranges", []))
                self.read_errors = list(getattr(self.src, "errors", []))
            try:
                self.s.save()
            except Exception:
                pass
            if self.src is not None:
                self.src.close()
            self.on_done(self.s)

    def _open(self):
        t = self.s.target
        self.src = BlockSource(t.raw_path, retries=settings().read_retries,
                               on_wait=lambda m: setattr(self.ctl, "status", m))

    # ---------------------------------------------------------------- phases
    def _phase_trash(self):
        t = self.s.target
        if t.kind not in ("trash", "volume", "folder") or t.media_only:
            return
        self._set_phase("trash")
        self.ctl.status = "Checking the Recycle Bin"
        mounts = [t.mount] if t.mount else None
        under = t.folder or None
        for f in scan_trash(self.next_id, mounts, under):
            self.emit(f)
        self.flush()

    def _phase_emptied_bin(self):
        """Files deleted from the Recycle Bin: read the MFT of each NTFS drive."""
        import sys
        if sys.platform != "win32":
            return
        from . import devices
        from .trash import emptied_recycle_bin
        self._set_phase("quick")
        vols = [v for v in devices.all_volumes(devices.list_devices())
                if v.fs.upper() == "NTFS" and v.mount]
        denied = False
        for i, v in enumerate(vols):
            letter = v.mount[:2].upper()
            self.ctl.status = f"Searching emptied Recycle Bin on {letter}"
            try:
                from .blockio import BlockSource
                found = emptied_recycle_bin(v.raw_path, letter, self.ctl, self.next_id)
                prev_src = self.src
                try:
                    with BlockSource(v.raw_path) as self.src:
                        self._check_erased(found)        # only this drive's files
                finally:
                    self.src = prev_src
                for f in found:
                    self.emit(f)
            except StopScan:
                raise
            except SourceError:
                denied = True
            except Exception as e:
                self.ctl.status = f"{letter}: {e}"
            self.flush()
        if denied:
            self.s.message = ("Administrator rights are needed to find files emptied from the "
                              "Recycle Bin. Restart Retriva as administrator.")
            self.error = self.s.message

    def _volumes(self):
        """Yield (SubSource, fs) for each volume in the source."""
        t = self.s.target
        src = self.src
        head = src.read(0, 4096)
        fs = detect_fs(head)
        if fs and t.kind != "disk":
            yield SubSource(src, 0, src.size), fs
            return
        parts = parse_partitions(src)
        self.known_part_starts = {p.offset for p in parts}
        for p in parts:
            if p.fs:
                yield SubSource(src, p.offset, p.length), p.fs
        if not parts and fs:
            yield SubSource(src, 0, src.size), fs

    def _fs_path_filter(self):
        t = self.s.target
        if t.kind != "folder" or not t.folder:
            return None
        import re
        rel = t.folder if re.match(r"^[A-Za-z]:[\\/]", t.folder) else os.path.abspath(t.folder)
        m = t.mount or ""
        if m and rel.lower().startswith(m.lower().rstrip("\\/")):
            rel = rel[len(m.rstrip("\\/")):]
        rel = rel.replace("\\", "/")
        return "/" + rel.strip("/")

    def _run_fs(self, sub, fs, path_filter=None):
        cls = {"NTFS": NTFSScanner, "FAT32": FATScanner, "FAT16": FATScanner,
               "FAT12": FATScanner, "exFAT": ExFATScanner}.get(fs)
        if not cls:
            return False
        try:
            if fs == "NTFS":
                return self._run_ntfs(sub, path_filter)
            sc = cls(sub, self.ctl, self.next_id, self.emit)
            sc.live_starts = self.live_starts
            sc.run(path_filter)
            return True
        except StopScan:
            raise
        except Exception as e:
            self.ctl.status = f"{fs} metadata damaged ({e}); deep scan will continue"
            return False

    def _run_ntfs(self, sub, path_filter):
        """NTFS scan that also understands the Recycle Bin: a file deleted from
        the Desktop is first *moved* to C:\\$Recycle.Bin, so after emptying the
        bin its record lives there. Those records are mapped back to the
        original folder (from the deleted $I record) and reported there."""
        from .trash import remap_recycle_bin
        buf: list[FoundFile] = []
        sc = NTFSScanner(sub, self.ctl, self.next_id, buf.append)
        sc.live_starts = self.live_starts
        sc.run([path_filter, "/$Recycle.Bin"] if path_filter else None)
        t = self.s.target
        letter = t.mount[:2].upper() if len(t.mount) >= 2 and t.mount[1] == ":" else ""
        in_bin = [f for f in buf if f.path.lower().startswith("/$recycle.bin")]
        bin_ids = {f.id for f in in_bin}
        for f in buf:
            if f.id not in bin_ids:
                self.emit(f)
        pf = (path_filter or "").lower().rstrip("/") + "/"
        for f in remap_recycle_bin(in_bin, self.src.read):
            drive = f.path[1:3] if f.path[2:3] == ":" else ""
            if drive and (not letter or drive == letter):
                f.path = f.path[3:] or "/"          # show it in its original folder
                f.origin = ORIGIN_FS
            if path_filter and not (f.path.rstrip("/") + "/").lower().startswith(pf):
                continue
            self.emit(f)
        return True

    def _phase_quick(self):
        self._set_phase("quick")
        self.known_part_starts = {0}
        vols = list(self._volumes())
        pf = self._fs_path_filter()
        for i, (sub, fs) in enumerate(vols):
            self.ctl.status = f"Reading {fs} file system" + (f" (partition {i + 1})" if len(vols) > 1 else "")
            if self.s.target.media_only:
                continue
            self._run_fs(sub, fs, pf)
        if not vols:
            self.ctl.status = "No readable file system found - running deep scan"
        self._read_photo_dates()
        self._check_erased()
        self._phase_restore_points()
        self.flush()

    def _phase_restore_points(self):
        """Windows: copies of deleted files kept in restore points (shadow copies).
        This is often the only way to get files back from an SSD."""
        import sys
        t = self.s.target
        if sys.platform != "win32" or t.media_only or not (len(t.mount) >= 2 and t.mount[1] == ":"):
            return
        from .models import Q_ERASED
        from .shadow import deleted_from_shadows
        if t.kind == "folder" and t.folder:
            folders = [t.folder]
        elif t.kind == "volume":
            users = os.path.join(t.mount[:2] + "\\", "Users")
            folders = [users] if os.path.isdir(users) else []
        else:
            folders = []
        for folder in folders:
            self.ctl.status = "Looking for deleted files in Windows restore points"
            try:
                found = deleted_from_shadows(folder, self.ctl, self.next_id)
            except StopScan:
                raise
            except Exception as e:
                self.ctl.status = f"Restore points not readable: {e}"
                continue
            have = {f.full_path.lower() for f in found}
            for f in self.s.found:
                if f.quality == Q_ERASED and f.full_path.lower() in have:
                    f.note = "Erased on the drive - an intact copy from a restore point is listed too"
            for f in found:
                self.emit(f)

    def _check_erased(self, files=None, limit=40000):
        """SSDs erase deleted data (TRIM) - often within seconds. A file whose
        data now reads back as zeros cannot be recovered by any tool; mark it
        instead of handing the user empty files."""
        from .models import Q_ERASED
        pool = self.s.found if files is None else files
        own = self.s.target.raw_path
        todo = [f for f in pool if f.extents and f.is_deleted and f.origin != "trash"
                and f.size >= 512 and f.quality != Q_ERASED
                and (files is not None or not f.src or f.src == own)][:limit]
        if todo:
            self.ctl.status = "Checking which deleted files still have their data"
        erased = 0
        for i, f in enumerate(todo):
            if i % 200 == 0:
                self.ctl.check()
            try:
                off, ln = f.extents[0]
                if off < 0:
                    continue
                head = self.src.read(off, min(4096, ln, f.size))
                if head.count(0) != len(head):
                    continue
                if f.size > 65536:        # files may legitimately start with zeros
                    mid_ext = f.extents[len(f.extents) // 2]
                    if mid_ext[0] >= 0:
                        mid = self.src.read(mid_ext[0] + mid_ext[1] // 2 // 4096 * 4096, 4096)
                        if mid.count(0) != len(mid):
                            continue
                f.quality = Q_ERASED
                f.note = ("Data already erased by the drive (SSD TRIM) - "
                          "cannot be recovered" + (f"; {f.note}" if f.note else ""))
                erased += 1
            except StopScan:
                raise
            except Exception:
                continue
        self.erased = erased

    def _read_photo_dates(self, limit=20000):
        """Read EXIF capture date/camera of photos found via the file system
        (used by the Date view and smart search)."""
        from .models import read_head
        from .signatures import jpeg_exif
        photos = [f for f in self.s.found if f.ext in ("jpg", "jpeg") and f.extents
                  and f.captured is None][:limit]
        if photos:
            self.ctl.status = "Reading photo dates"
        for f in photos:
            self.ctl.check()
            try:
                f.captured, f.camera = jpeg_exif(read_head(f, self.src, 64 * 1024))
            except Exception:
                pass

    def _phase_deep(self):
        self._set_phase("deep")
        self.ctl.status = "Deep scanning (searching raw sectors for files)"
        known = {f.first_offset for f in self.s.found if f.first_offset is not None}
        known |= self.live_starts
        st = settings()

        def boot(off, fs):
            self.lost_parts.append((off, fs))

        car = Carver(self.src, self.ctl, self.next_id, self.emit,
                     types=st.carve_types or None, known_starts=known, start=self.s.carve_pos,
                     media_only=self.s.target.media_only,
                     on_boot_sector=None if self.s.target.media_only else boot)
        orig_progress = self.ctl.progress

        def prog(done, total):
            self.s.carve_pos = car.pos
            orig_progress(done, total)
            if time.time() - self._last_save > 60:
                self.flush()
                self._checkpoint()
        self.ctl.progress = prog
        try:
            car.run()
        finally:
            self.ctl.progress = orig_progress
            self.s.carve_pos = car.pos
        self.flush()

    def _phase_lost(self):
        """Run NTFS metadata recovery on boot sectors found outside known partitions."""
        self._set_phase("lost")
        known = getattr(self, "known_part_starts", {0}) or {0}
        done_offsets = set()
        for off, fs in self.lost_parts:
            if off in known or off in done_offsets:
                continue
            bs = self.src.read(off, 512)
            try:
                bps = struct.unpack_from("<H", bs, 11)[0]
                total = struct.unpack_from("<Q", bs, 0x28)[0] * bps
            except struct.error:
                continue
            # Skip backup boot sectors (stored at the end of a partition)
            if any(k + total == off for k in known) or total <= 0 or bps not in (512, 1024, 2048, 4096):
                continue
            done_offsets.add(off)
            self.ctl.status = f"Recovering lost NTFS partition at {off / (1 << 30):.1f} GB"
            sub = SubSource(self.src, off, total + bps)
            before = len(self.s.found)

            def emit_lost(f, _o=off):
                f.path = f"/Lost Partition @ {_o // (1 << 20)} MB" + f.path
                f.note = (f.note + "; " if f.note else "") + "from lost partition"
                f.origin = ORIGIN_LOST_PART
                self.emit(f)
            try:
                NTFSScanner(sub, self.ctl, self.next_id, emit_lost, include_existing=True).run()
            except StopScan:
                raise
            except Exception:
                del self.s.found[before:]
        self.flush()
