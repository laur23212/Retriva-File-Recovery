"""Data model shared by the scan engine, recovery and the UI."""
from __future__ import annotations

import base64
import os
from dataclasses import dataclass, field
from typing import Iterator

# ---- file categories -------------------------------------------------------
CATEGORIES = ["Photo", "Video", "Audio", "Document", "Archive", "Email",
              "Database", "Program", "Other"]

EXT_CATEGORY = {}
for _cat, _exts in {
    "Photo": "jpg jpeg png gif bmp webp tif tiff heic heif avif cr2 cr3 nef arw dng "
             "orf rw2 raf pef srw x3f psd psb ico cur icns svg jp2 j2k jxl exr dds xcf kra ora eps ps emf wmf "
             "cdr qoi dcm fits procreate ani",
    "Video": "mp4 mov m4v 3gp 3g2 avi mkv webm wmv asf flv ts mts m2ts mpg mpeg vob mxf "
             "r3d braw f4v ogv rm rmvb ivf dv swf bik",
    "Audio": "mp3 wav m4a aac flac ogg oga opus wma aif aiff amr awb ac3 dts mid ape wv tta au caf w64 dsf dff "
             "ra sf2 dls",
    "Document": "pdf doc docx xls xlsx ppt pptx odt ods odp rtf txt csv md epub html htm "
                "xml json pages key numbers docm xlsm pptm vsd vsdx pub hwp odg xps mobi prc azw3 djvu chm one "
                "indd idml wpd fb2 gpx kml kmz tcx musicxml plist cbz dwg dxf step stl glb fbx dae blend skp "
                "3mf max sketch pem ics",
    "Archive": "zip rar 7z gz tgz tar bz2 xz zst lz4 iso cab deb rpm cpio wim crx pkg vpk pbp",
    "Email": "eml msg pst ost mbox dbx vcf",
    "Database": "sqlite db sqlite3 mdb accdb kdbx",
    "Program": "exe dll sys msi apk ipa jar so elf macho dylib dex sfo ttf otf ttc woff woff2",
}.items():
    for _e in _exts.split():
        EXT_CATEGORY[_e] = _cat


# What the user ticks on and off in the results. System and temporary files start hidden:
# a deleted-file scan of a Windows drive finds thousands of them.
GROUPS = ["Photo", "Video", "Audio", "Document", "Archive", "Email", "Database",
          "Program", "Temporary", "Other"]
HIDDEN_BY_DEFAULT = ["Program", "Temporary"]
SYSTEM_EXTS = set("cat mui drv ocx cpl manifest inf pnf efi pdb lib pyc pyd class node nls "
                  "wasm ko rom ttf otf ttc fon woff woff2 ico cur ani icns dex dylib macho sfo hve a o winmd xbf pri mof bin2 so".split())
TEMP_EXTS = set("tmp temp log etl pf cache dmp crdownload part partial chk gid old evtx regtrans-ms "
                "pcap pcapng blf log1 log2 jfm lock swp journal db-wal db-shm sqlite-wal sqlite-shm "
                "automaticdestinations-ms customdestinations-ms".split())


def group_for(name: str) -> str:
    ext = os.path.splitext(name)[1].lower().lstrip(".")
    if ext in TEMP_EXTS or name.startswith("~"):
        return "Temporary"
    if ext in SYSTEM_EXTS:
        return "Program"
    return EXT_CATEGORY.get(ext, "Other")


def category_for(name: str) -> str:
    ext = os.path.splitext(name)[1].lower().lstrip(".")
    return EXT_CATEGORY.get(ext, "Other")


# ---- how a found file is stored --------------------------------------------
# origin values
ORIGIN_TRASH = "trash"        # still in Recycle Bin / Trash, readable via the OS
ORIGIN_EMPTIED = "recycle-emptied"   # deleted from the Recycle Bin (emptied / removed)
ORIGIN_FS = "filesystem"      # deleted entry found in file system metadata
ORIGIN_CARVED = "carved"      # found by signature (deep scan); no name/path
ORIGIN_LOST_PART = "lost-partition"
ORIGIN_LEFTOVER = "leftover"  # old record from before a format / damage; has its name
ORIGIN_PHONE = "phone"        # still readable on a connected phone

# recoverability estimate
Q_EXCELLENT, Q_GOOD, Q_POOR, Q_UNKNOWN = "Excellent", "Good", "Poor", "Unknown"
Q_ERASED = "Erased"   # data area reads back as zeros (SSD TRIM / wiped): not recoverable


@dataclass
class FoundFile:
    id: int
    name: str
    path: str                       # folder path inside the scanned location, "/"-separated
    size: int
    origin: str
    # Data location (one of):
    extents: list[tuple[int, int]] = field(default_factory=list)  # (abs byte offset, length)
    resident: bytes | None = None   # tiny files stored inside metadata (NTFS)
    local_path: str | None = None   # file accessible through the OS (trash)
    # Metadata
    mtime: float | None = None
    ctime: float | None = None
    deleted_time: float | None = None
    captured: float | None = None   # EXIF capture time for photos
    camera: str = ""
    quality: str = Q_UNKNOWN
    is_deleted: bool = True
    note: str = ""
    src: str = ""                   # raw device to read from, if not the scan target
    remote: str = ""                # path on a connected phone (see phones.py)

    @property
    def ext(self) -> str:
        return os.path.splitext(self.name)[1].lower().lstrip(".")

    @property
    def category(self) -> str:
        return category_for(self.name)

    @property
    def group(self) -> str:
        return group_for(self.name)

    @property
    def full_path(self) -> str:
        p = self.path.rstrip("/")
        return f"{p}/{self.name}" if p else self.name

    @property
    def first_offset(self) -> int | None:
        return self.extents[0][0] if self.extents else None

    # -- (de)serialisation for resumable sessions ---------------------------
    def to_json(self) -> dict:
        d = {k: getattr(self, k) for k in (
            "id", "name", "path", "size", "origin", "local_path", "mtime", "ctime",
            "deleted_time", "captured", "camera", "quality", "is_deleted", "note", "src", "remote")}
        d["extents"] = self.extents
        if self.resident is not None:
            d["resident"] = base64.b64encode(self.resident).decode()
        return d

    @classmethod
    def from_json(cls, d: dict) -> "FoundFile":
        d = dict(d)
        res = d.pop("resident", None)
        ext = [tuple(e) for e in d.pop("extents", [])]
        f = cls(**d, extents=ext)
        if res is not None:
            f.resident = base64.b64decode(res)
        return f


def iter_file_data(f: FoundFile, source, chunk: int = 4 << 20,
                   limit: int | None = None) -> Iterator[bytes]:
    """Yield the bytes of a found file. ``source`` is a BlockSource (or None
    for trash/resident files). ``limit`` stops after that many bytes."""
    remaining = f.size if limit is None else min(f.size, limit)
    if f.resident is not None:
        yield f.resident[:remaining]
        return
    if f.remote:
        from .phones import read_remote
        yield from read_remote(f.remote, remaining, chunk)
        return
    if f.local_path:
        with open(f.local_path, "rb") as fh:
            while remaining > 0:
                b = fh.read(min(chunk, remaining))
                if not b:
                    break
                remaining -= len(b)
                yield b
        return
    for off, length in f.extents:
        if remaining <= 0:
            break
        length = min(length, remaining)
        pos = off
        end = off + length
        while pos < end:
            n = min(chunk, end - pos)
            b = b"\0" * n if off < 0 else source.read(pos, n)   # off<0: sparse run
            if not b:
                return
            yield b
            pos += len(b)
            remaining -= len(b)


def read_head(f: FoundFile, source, n: int) -> bytes:
    return b"".join(iter_file_data(f, source, chunk=min(n, 4 << 20), limit=n))
