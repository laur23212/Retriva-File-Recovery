"""File signatures for deep scan (carving) and their size resolvers.

Every signature has *prefilter* conditions - (offset, bytes) pairs tested in
bulk with numpy on the start of every sector - and a *resolver* that parses
the file structure to validate the candidate and work out its exact length.
Parsing the structure (instead of guessing a maximum size) is what makes the
carved files open correctly.
"""
from __future__ import annotations

import datetime as _dt
import re
import struct
import zlib
from dataclasses import dataclass, field
from typing import Callable

MB = 1 << 20
GB = 1 << 30


class Reader:
    """Random-access reader over a source with a small LRU block cache."""
    BLOCK = 1 << 20

    def __init__(self, src, limit: int | None = None):
        self.src = src
        self.size = src.size if limit is None else min(src.size, limit)
        self._cache: dict[int, bytes] = {}
        self._order: list[int] = []

    def _block(self, i: int) -> bytes:
        b = self._cache.get(i)
        if b is None:
            b = self.src.read(i * self.BLOCK, self.BLOCK)
            self._cache[i] = b
            self._order.append(i)
            if len(self._order) > 12:
                self._cache.pop(self._order.pop(0), None)
        return b

    def prime(self, off: int, data: bytes):
        """Hand the carver's current chunk to the cache (must be block aligned)."""
        if off % self.BLOCK == 0:
            for k in range(0, len(data), self.BLOCK):
                i = (off + k) // self.BLOCK
                if i not in self._cache:
                    self._cache[i] = data[k:k + self.BLOCK]
                    self._order.append(i)
            while len(self._order) > 12:
                self._cache.pop(self._order.pop(0), None)

    def read(self, off: int, n: int) -> bytes:
        if off < 0 or off >= self.size or n <= 0:
            return b""
        n = min(n, self.size - off)
        if n > 4 * self.BLOCK:
            return self.src.read(off, n)
        out = []
        while n > 0:
            i, o = divmod(off, self.BLOCK)
            b = self._block(i)
            piece = b[o:o + n]
            if not piece:
                break
            out.append(piece)
            off += len(piece)
            n -= len(piece)
        return b"".join(out)


@dataclass
class Hit:
    size: int
    ext: str
    name: str = ""
    captured: float | None = None
    camera: str = ""
    note: str = ""
    open: bool = False       # no length known: ends where the next file starts (at most ``size``)
    back: int = 0            # the file starts this many bytes before the mark


@dataclass
class Signature:
    key: str                      # id used in settings
    label: str
    conds: list[tuple[int, bytes]]
    resolve: Callable[[Reader, int], Hit | None]
    max_size: int = 512 * MB
    exts: tuple = field(default_factory=tuple)
    alts: list = field(default_factory=list)      # other beginnings of the same type


def u16(b, o, be=False): return struct.unpack_from(">H" if be else "<H", b, o)[0]
def u32(b, o, be=False): return struct.unpack_from(">I" if be else "<I", b, o)[0]
def u64(b, o, be=False): return struct.unpack_from(">Q" if be else "<Q", b, o)[0]


def _scan_for(r: Reader, start: int, needle: bytes, max_len: int, step: int = 4 * MB):
    """Yield absolute offsets of ``needle`` from ``start`` up to ``max_len`` bytes."""
    pos = start
    end = min(r.size, start + max_len)
    overlap = len(needle) - 1
    while pos < end:
        buf = r.read(pos, min(step, end - pos) + overlap)
        if not buf:
            return
        i = buf.find(needle)
        while i != -1:
            if pos + i < end:
                yield pos + i
            i = buf.find(needle, i + 1)
        if len(buf) <= overlap:
            return
        pos += len(buf) - overlap


# ------------------------------------------------------------------ EXIF/TIFF
TYPE_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4}


def tiff_walk(get, base_len_limit: int):
    """Walk TIFF IFDs. ``get(off, n)`` reads relative to the TIFF header.
    Returns (max_extent, tags{tag: value}) - only small scalar/ascii tags kept."""
    head = get(0, 8)
    if len(head) < 8:
        return 0, {}
    be = head[:2] == b"MM"
    H, I = (">H", ">I") if be else ("<H", "<I")
    max_end = 8
    tags: dict[int, object] = {}
    todo = [struct.unpack_from(I, head, 4)[0]]
    seen = set()
    while todo and len(seen) < 64:
        ifd = todo.pop()
        if ifd in seen or ifd < 8 or ifd > base_len_limit:
            continue
        seen.add(ifd)
        cnt_b = get(ifd, 2)
        if len(cnt_b) < 2:
            continue
        cnt = struct.unpack(H, cnt_b)[0]
        if cnt == 0 or cnt > 1000:
            continue
        ent = get(ifd + 2, cnt * 12 + 4)
        if len(ent) < cnt * 12 + 4:
            continue
        max_end = max(max_end, ifd + 2 + cnt * 12 + 4)
        arrays = {}
        for k in range(cnt):
            e = ent[k * 12:(k + 1) * 12]
            tag, typ = struct.unpack_from(H + H[1:], e, 0)
            count = struct.unpack_from(I, e, 4)[0]
            tsz = TYPE_SIZES.get(typ, 1)
            dsz = tsz * count
            if dsz > 4:
                off = struct.unpack_from(I, e, 8)[0]
                if off + dsz <= base_len_limit:
                    max_end = max(max_end, off + dsz)
                    if tag in (273, 279, 324, 325, 330) and dsz <= 1 << 20:
                        arrays[tag] = (typ, count, get(off, dsz))
                    elif typ == 2 and dsz < 256:
                        tags[tag] = get(off, dsz).split(b"\0")[0].decode("latin-1", "ignore")
            else:
                raw = e[8:8 + dsz]
                if typ == 3:
                    vals = struct.unpack((">" if be else "<") + "H" * count, raw)
                elif typ in (4, 13):
                    vals = struct.unpack((">" if be else "<") + "I" * count, raw)
                elif typ == 2:
                    tags[tag] = raw.split(b"\0")[0].decode("latin-1", "ignore")
                    continue
                else:
                    vals = ()
                if vals:
                    if tag in (273, 279, 324, 325, 330):
                        arrays[tag] = (typ, count, raw)
                    tags[tag] = vals[0]
        def arr(tag):
            if tag not in arrays:
                return []
            typ, count, raw = arrays[tag]
            f = "H" if typ == 3 else "I"
            n = min(count, len(raw) // struct.calcsize(f))
            return list(struct.unpack((">" if be else "<") + f * n, raw[:n * struct.calcsize(f)]))
        for o_tag, c_tag in ((273, 279), (324, 325)):
            for o, c in zip(arr(o_tag), arr(c_tag)):
                if o + c <= base_len_limit:
                    max_end = max(max_end, o + c)
        if 513 in tags and 514 in tags:
            o, c = tags[513], tags[514]
            if isinstance(o, int) and isinstance(c, int) and o + c <= base_len_limit:
                max_end = max(max_end, o + c)
        todo.extend(arr(330))
        for t in (34665, 34853):
            if isinstance(tags.get(t), int):
                todo.append(tags.pop(t))
        nxt = struct.unpack_from(I, ent, cnt * 12)[0]
        if nxt:
            todo.append(nxt)
    return max_end, tags


def exif_info(tags) -> tuple[float | None, str]:
    ts = None
    for t in (36867, 306):   # DateTimeOriginal, DateTime
        v = tags.get(t)
        if isinstance(v, str) and len(v) >= 19:
            try:
                ts = _dt.datetime.strptime(v[:19], "%Y:%m:%d %H:%M:%S").timestamp()
                break
            except ValueError:
                pass
    make = tags.get(271, "") if isinstance(tags.get(271), str) else ""
    model = tags.get(272, "") if isinstance(tags.get(272), str) else ""
    cam = model if model.lower().startswith(make.lower().split(" ")[0]) else f"{make} {model}".strip()
    return ts, cam.strip()


def jpeg_exif(head: bytes):
    """(captured, camera) from the first bytes of a JPEG, or (None, "")."""
    if head[:2] != b"\xff\xd8":
        return None, ""
    p = 2
    while p + 4 <= len(head) and head[p] == 0xFF:
        m, ln = head[p + 1], u16(head, p + 2, True)
        if m == 0xE1 and head[p + 4:p + 10] == b"Exif\0\0":
            t = head[p + 10:p + 2 + ln]
            try:
                _, tags = tiff_walk(lambda o, n: t[o:o + n], len(t))
                return exif_info(tags)
            except Exception:
                return None, ""
        if m == 0xDA:
            break
        p += 2 + ln
    return None, ""


# --------------------------------------------------------------- resolvers
def r_jpeg(r: Reader, off: int):
    max_len = 128 * MB
    pos = off + 2
    seen_sof = seen_sos = False
    captured, camera = None, ""
    first, mpf = True, None
    while pos < off + max_len:
        h = r.read(pos, 4)
        if len(h) < 2 or h[0] != 0xFF:
            return None
        m = h[1]
        if m == 0xFF:
            pos += 1
            continue
        if first and not (0xC0 <= m <= 0xFE):
            return None
        first = False
        if m == 0xD9:
            if not (seen_sof and seen_sos):
                return None
            end = pos + 2
            if mpf:                          # 3D photos and HDR photos hold several pictures
                end = max(end, _mpf_end(r, *mpf, off))
            if r.read(end + 4, 4) == b"ftyp":            # "motion photo": a video follows
                clip = r_bmff(r, end)
                end += clip.size if clip and not clip.open else 0
            return Hit(end - off, "jpg", captured=captured, camera=camera)
        if 0xD0 <= m <= 0xD7 or m == 0x01:
            pos += 2
            continue
        if len(h) < 4:
            return None
        ln = u16(h, 2, True)
        if ln < 2:
            return None
        if m == 0xE1 and captured is None:
            seg = r.read(pos + 4, ln - 2)
            if seg[:6] == b"Exif\0\0":
                t = seg[6:]
                try:
                    _, tags = tiff_walk(lambda o, n: t[o:o + n], len(t))
                    captured, camera = exif_info(tags)
                except Exception:
                    pass
        if m == 0xE2 and ln > 20 and r.read(pos + 4, 4) == b"MPF\0":
            mpf = pos + 8, ln - 6
        if m in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            seen_sof = True
        pos += 2 + ln
        if m == 0xDA:
            seen_sos = True
            # entropy-coded data: find next real marker
            while True:
                buf = r.read(pos, MB)
                if len(buf) < 2:
                    return None
                i = 0
                found = False
                while True:
                    i = buf.find(b"\xff", i)
                    if i == -1 or i + 1 >= len(buf):
                        break
                    nb = buf[i + 1]
                    if nb == 0x00 or 0xD0 <= nb <= 0xD7 or nb == 0xFF:
                        i += 1
                        continue
                    found = True
                    break
                if found:
                    pos += i
                    break
                pos += max(1, len(buf) - 1)
                if pos > off + max_len:
                    return None
    return None


def _mpf_end(r, at, ln, off):
    """End of the last picture in a multi-picture JPEG (CIPA DC-007 index at ``at``)."""
    t = r.read(at, ln)
    try:
        be = t[:2] == b"MM"
        ifd, end = u32(t, 4, be), 0
        for i in range(u16(t, ifd, be)):
            e = ifd + 2 + 12 * i
            if u16(t, e, be) == 0xB002:
                n, p = u32(t, e + 4, be), u32(t, e + 8, be)
                for k in range(p, p + n, 16):
                    size, o = u32(t, k + 4, be), u32(t, k + 8, be)
                    start = at + o if o else off
                    if size < 128 * MB and r.read(start, 2) == b"\xff\xd8" and r.read(start + size - 2, 2) == b"\xff\xd9":
                        end = max(end, start + size)
        return end
    except struct.error:
        return 0


def r_png(r, off):
    pos = off + 8
    first = True
    while pos < off + 512 * MB:
        h = r.read(pos, 8)
        if len(h) < 8:
            return None
        ln = u32(h, 0, True)
        typ = h[4:8]
        if not typ.isalpha() or ln > 0x7FFFFFFF:
            return None
        if first and typ != b"IHDR":
            return None
        first = False
        pos += 12 + ln
        if typ == b"IEND":
            return Hit(pos - off, "png")
    return None


def _skip_subblocks(r, pos, limit):
    while pos < limit:
        b = r.read(pos, 1)
        if not b:
            return None
        if b[0] == 0:
            return pos + 1
        pos += 1 + b[0]
    return None


def r_gif(r, off):
    h = r.read(off, 13)
    flags = h[10]
    pos = off + 13
    if flags & 0x80:
        pos += 3 * (2 ** ((flags & 7) + 1))
    limit = off + 128 * MB
    frames = 0
    while pos < limit:
        b = r.read(pos, 1)
        if not b:
            return None
        if b[0] == 0x3B:
            return Hit(pos + 1 - off, "gif") if frames else None
        if b[0] == 0x21:
            pos = _skip_subblocks(r, pos + 2, limit)
        elif b[0] == 0x2C:
            d = r.read(pos, 10)
            if len(d) < 10:
                return None
            pos += 10
            if d[9] & 0x80:
                pos += 3 * (2 ** ((d[9] & 7) + 1))
            pos = _skip_subblocks(r, pos + 1, limit)
            frames += 1
        else:
            return None
        if pos is None:
            return None
    return None


def r_bmp(r, off):
    h = r.read(off, 30)
    size, res, data_off, dib = u32(h, 2), u32(h, 6), u32(h, 10), u32(h, 14)
    if res != 0 or dib not in (12, 40, 52, 56, 108, 124) or not (26 <= data_off < size):
        return None
    if size < 64 or size > 512 * MB or u16(h, 26) != 1:
        return None
    return Hit(size, "bmp")


def r_riff(r, off):
    h = r.read(off, 12)
    form = h[8:12]
    ext = {b"WEBP": "webp", b"AVI ": "avi", b"WAVE": "wav", b"RMID": "mid", b"ACON": "ani", b"sfbk": "sf2",
           b"DLS ": "dls"}.get(form) or ("cdr" if form[:3] in (b"CDR", b"cdr") else None)
    if not ext:
        return None
    size = u32(h, 4) + 8
    if size < 64:
        return None
    if ext == "avi":   # OpenDML: further RIFF AVIX chunks follow
        while True:
            nh = r.read(off + size, 12)
            if len(nh) == 12 and nh[:4] == b"RIFF" and nh[8:12] == b"AVIX":
                size += u32(nh, 4) + 8 + (u32(nh, 4) & 1)
            else:
                break
    return Hit(size, ext)


def r_aiff(r, off):
    h = r.read(off, 12)
    if h[8:12] not in (b"AIFF", b"AIFC"):
        return None
    return Hit(u32(h, 4, True) + 8, "aiff")


RAW_MAKES = {"canon": "cr2", "nikon": "nef", "sony": "arw", "olympus": "orf",
             "om digital": "orf", "panasonic": "rw2", "pentax": "pef", "fujifilm": "raf"}


def r_tiff(r, off):
    limit = 512 * MB
    try:
        end, tags = tiff_walk(lambda o, n: r.read(off + o, n), limit)
    except Exception:
        return None
    if end < 1024 or len(tags) < 3:
        return None
    ext = "tif"
    hdr = r.read(off, 12)
    make = str(tags.get(271, "")).lower()
    if 50706 in tags:
        ext = "dng"
    elif hdr[8:10] == b"CR":
        ext = "cr2"
    else:
        for k, v in RAW_MAKES.items():
            if make.startswith(k):
                ext = v
    cap, cam = exif_info(tags)
    return Hit(end, ext, captured=cap, camera=cam)


def r_pdf(r, off):
    for p in _scan_for(r, off + 5, b"%%EOF", 1 * GB):
        tail = r.read(p + 5, 2048).split(bytes(16))[0]      # what follows empty space is another file
        if b" obj" in tail[:1024] or b"xref" in tail[:1024]:
            continue   # incremental update / linearised part continues
        end = p + 5
        if tail[:2] == b"\r\n":
            end += 2
        elif tail[:1] in (b"\n", b"\r"):
            end += 1
        return Hit(end - off, "pdf")
    return None


def _zip_kind(r, off, cd_off, cd_size):
    cd = r.read(off + cd_off, min(cd_size, 256 * 1024))
    names = []
    p = 0
    while p + 46 <= len(cd) and cd[p:p + 4] == b"PK\x01\x02" and len(names) < 400:
        nl, el, cl = u16(cd, p + 28), u16(cd, p + 30), u16(cd, p + 32)
        names.append(cd[p + 46:p + 46 + nl].decode("utf-8", "ignore"))
        p += 46 + nl + el + cl
    s = set(names)
    has = lambda *p: any(n.startswith(p) for n in names)                       # noqa: E731
    if "[Content_Types].xml" in s:
        macro = any(n.endswith("vbaProject.bin") for n in names)
        for pre, e in (("word/", "docx"), ("xl/", "xlsx"), ("ppt/", "pptx"), ("visio/", "vsdx")):
            if has(pre):
                return e[:-1] + "m" if macro else e
        return "3mf" if has("3D/") else "xps" if has("Documents/", "FixedDoc") else "zip"
    if "mimetype" in s:
        lh = r.read(off, 30 + 8 + 80)
        mt = lh[38:38 + 80]
        for k, e in ((b"opendocument.text", "odt"), (b"opendocument.spreadsheet", "ods"),
                     (b"opendocument.presentation", "odp"), (b"opendocument.graphics", "odg"), (b"epub", "epub"),
                     (b"x-krita", "kra"), (b"openraster", "ora"), (b"indesign-idml", "idml")):
            if k in mt:
                return e
    if "AndroidManifest.xml" in s:
        return "apk"
    if "sce_sys/param.sfo" in s:
        return "vpk"                       # PS Vita homebrew
    if has("Payload/"):
        return "ipa"
    if has("Index/", "Index.zip"):         # Apple iWork
        return "key" if has("Index/Slide") else "numbers" if has("Index/Tables/") and has("Index/CalculationEngine") \
            and not has("Index/Document-") and not has("Index/Section") else "pages"
    if "doc.kml" in s:
        return "kmz"
    if "document.json" in s and "meta.json" in s:
        return "sketch"
    if "Document.archive" in s:
        return "procreate"
    if "META-INF/MANIFEST.MF" in s:
        return "jar"
    files = [n for n in names if not n.endswith("/")]
    if len(files) > 3 and all(n.lower().endswith((".jpg", ".jpeg", ".png", ".webp", "comicinfo.xml")) for n in files):
        return "cbz"
    return "zip"


def r_zip(r, off):
    for p in _scan_for(r, off + 4, b"PK\x05\x06", 4 * GB, step=8 * MB):
        e = r.read(p, 22)
        if len(e) < 22:
            return None
        cd_size, cd_off, clen = u32(e, 12), u32(e, 16), u16(e, 20)
        rel = p - off
        if cd_off == 0xFFFFFFFF or cd_off + cd_size == rel:
            ext = _zip_kind(r, off, cd_off, cd_size) if cd_off != 0xFFFFFFFF else "zip"
            return Hit(rel + 22 + clen, ext)
    return None


def _vint(b, p):
    v = 0
    shift = 0
    while p < len(b):
        x = b[p]
        v |= (x & 0x7F) << shift
        p += 1
        if not x & 0x80:
            return v, p
        shift += 7
        if shift > 63:
            break
    return None, p


def r_rar(r, off):
    h = r.read(off, 8)
    limit = off + 8 * GB
    if h[6] == 0x00:      # RAR 4
        pos, files = off + 7, 0
        while pos < limit:
            b = r.read(pos, 32)
            typ, flags, hsize = (b[2], u16(b, 3), u16(b, 5)) if len(b) >= 7 else (0, 0, 0)
            if hsize < 7 or typ < 0x72 or typ > 0x7B:      # old versions write no end block
                return Hit(pos - off, "rar") if files else None
            files += typ == 0x74
            add = 0
            if flags & 0x8000 or typ == 0x74:
                add = u32(b, 7)
                if typ == 0x74 and flags & 0x100:
                    hb = r.read(pos + 32, 4)
                    add |= u32(hb, 0) << 32 if len(hb) == 4 else 0
            pos += hsize + add
            if typ == 0x7B:
                return Hit(pos - off, "rar")
        return None
    pos = off + 8         # RAR 5
    while pos < limit:
        b = r.read(pos, 64)
        if len(b) < 8:
            return None
        hsize, p = _vint(b, 4)
        if hsize is None or hsize == 0 or hsize > 2 * MB:
            return None
        hdr = b[p:] if p + hsize <= len(b) else r.read(pos + p, hsize)
        typ, q = _vint(hdr, 0)
        flags, q = _vint(hdr, q)
        dsize = 0
        if flags is None or typ is None or typ > 5:
            return None
        if flags & 1:
            _, q = _vint(hdr, q)
        if flags & 2:
            dsize, q = _vint(hdr, q)
        pos += p + hsize + (dsize or 0)
        if typ == 5:
            return Hit(pos - off, "rar")
    return None


def r_7z(r, off):
    h = r.read(off, 32)
    nho, nhs = u64(h, 12), u64(h, 20)
    if nhs == 0 or nhs > 256 * MB or nho > 64 * GB:
        return None
    return Hit(32 + nho + nhs, "7z")


def r_gzip(r, off):
    h = r.read(off, 512)
    if h[2] != 8:
        return None
    flg = h[3]
    p = 10
    name = ""
    if flg & 4:
        p += 2 + u16(h, 10)
    if flg & 8:
        e = h.find(b"\0", p)
        if e == -1:
            return None
        name = h[p:e].decode("latin-1", "ignore")
        p = e + 1
    if flg & 16:
        e = h.find(b"\0", p)
        p = e + 1 if e != -1 else p
    if flg & 2:
        p += 2
    d = zlib.decompressobj(-15)
    pos = off + p
    limit = off + 256 * MB
    try:
        while pos < limit:
            chunk = r.read(pos, MB)
            if not chunk:
                return None
            d.decompress(chunk, 64 * 1024)
            while d.unconsumed_tail and not d.eof:
                d.decompress(d.unconsumed_tail, 64 * 1024)
            if d.eof:
                consumed = len(chunk) - len(d.unused_data)
                end = pos + consumed + 8
                ext = "tgz" if name.endswith(".tar") else "gz"
                nm = (name + ".gz") if name and "/" not in name and "\\" not in name else ""
                return Hit(end - off, ext, name=nm)
            pos += len(chunk)
    except zlib.error:
        return None
    return None


BMFF_BOXES = {b"ftyp", b"moov", b"mdat", b"free", b"skip", b"wide", b"uuid", b"meta",
              b"moof", b"mfra", b"pdin", b"styp", b"sidx", b"pnot", b"junk", b"prfl",
              b"udta", b"jp2h", b"ssix", b"prft", b"emsg", b"PICT", b"Xtra", b"idat",
              b"iloc", b"iinf", b"iprp", b"pitm", b"iref", b"dinf", b"hdlr"}
BRANDS = {b"qt  ": "mov", b"M4A ": "m4a", b"M4B ": "m4a", b"M4V ": "m4v", b"M4VH": "m4v",
          b"heic": "heic", b"heix": "heic", b"heim": "heic", b"heis": "heic",
          b"hevc": "heic", b"mif1": "heic", b"msf1": "heic", b"avif": "avif",
          b"avis": "avif", b"crx ": "cr3", b"3gp4": "3gp", b"3gp5": "3gp", b"3gp6": "3gp",
          b"3g2a": "3g2", b"f4v ": "f4v"}


def r_bmff(r, off):
    h = r.read(off, 16)
    brand = h[8:12]
    ext = BRANDS.get(brand) or {b"3gp": "3gp", b"3g2": "3g2"}.get(brand[:3], "mp4")
    pos = off
    limit = off + 64 * GB
    seen = set()
    while pos < limit:
        b = r.read(pos, 16)
        if len(b) < 8:
            break
        sz, typ = u32(b, 0, True), b[4:8]
        if typ not in BMFF_BOXES:
            break
        if typ == b"mdat" and pos > off and (sz == 0 or (sz == 1 and len(b) == 16 and u64(b, 8, True) == 0)):
            return Hit(min(limit, r.size) - off, ext, open=True,     # recording that was never closed
                       note="" if b"moov" in seen else "Video index (moov) missing - try Video Repair")
        if sz == 1:
            if len(b) < 16:
                break
            sz = u64(b, 8, True)
        elif sz == 0:
            break
        if sz < 8:
            break
        seen.add(typ)
        if typ == b"moov" and ext in ("mp4", "3gp"):         # voice recordings use video names too
            m = r.read(pos, min(sz, 4 * MB))
            if b"soun" in m and b"vide" not in m:
                ext = "m4a"
        pos += sz
    size = min(pos, r.size) - off
    if size < 64 or b"ftyp" not in seen:
        return None
    note = ""
    if ext in ("mp4", "mov", "m4v", "3gp") and b"mdat" in seen and b"moov" not in seen \
            and b"moof" not in seen:
        note = "Video index (moov) missing - try Video Repair"
    if len(seen) == 1:   # only ftyp found: header of a fragmented file
        return None
    return Hit(size, ext, note=note)


EBML_TOP = {0x114D9B74, 0x1549A966, 0x1654AE6B, 0x1F43B675, 0x1C53BB6B, 0x1043A770,
            0x1254C367, 0x1941A469, 0xEC, 0xBF}


def _ebml_id(b, p):
    if p >= len(b):
        return None, p
    x = b[p]
    for n in range(1, 5):
        if x & (0x80 >> (n - 1)):
            return int.from_bytes(b[p:p + n], "big"), p + n
    return None, p


def _ebml_size(b, p):
    if p >= len(b):
        return None, p, False
    x = b[p]
    for n in range(1, 9):
        if x & (0x80 >> (n - 1)):
            v = int.from_bytes(b[p:p + n], "big") & ((1 << (7 * n)) - 1)
            return v, p + n, v == (1 << (7 * n)) - 1
    return None, p, False


def r_ebml(r, off):
    h = r.read(off, 64)
    hs, p, _ = _ebml_size(h, 4)
    if hs is None or hs > 4096:
        return None
    head = r.read(off, p + hs)
    ext = "webm" if b"webm" in head else "mkv" if b"matroska" in head else None
    if not ext:
        return None
    seg = off + p + hs
    sb = r.read(seg, 16)
    sid, q = _ebml_id(sb, 0)
    if sid != 0x18538067:
        return None
    ssz, q, unknown = _ebml_size(sb, q)
    if ssz is None:
        return None
    if not unknown:
        return Hit(seg + q + ssz - off, ext)
    pos = seg + q
    limit = off + 64 * GB
    while pos < limit:     # walk top-level elements of a live-recorded segment
        b = r.read(pos, 16)
        eid, k = _ebml_id(b, 0)
        if eid not in EBML_TOP:
            break
        esz, k, unk = _ebml_size(b, k)
        if esz is None or unk:
            break
        pos += k + esz
    return Hit(pos - off, ext) if pos - off > 1024 else None


MP3_BR = {1: [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320],
          2: [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160]}
MP3_SR = {3: [44100, 48000, 32000], 2: [22050, 24000, 16000], 0: [11025, 12000, 8000]}


def _mp3_frame_len(h):
    if len(h) < 4 or h[0] != 0xFF or (h[1] & 0xE0) != 0xE0:
        return 0
    ver = (h[1] >> 3) & 3
    layer = (h[1] >> 1) & 3
    bri = h[2] >> 4
    sri = (h[2] >> 2) & 3
    pad = (h[2] >> 1) & 1
    if ver == 1 or layer != 1 or bri in (0, 15) or sri == 3:
        return 0       # only Layer III handled
    br = MP3_BR[1 if ver == 3 else 2][bri] * 1000
    sr = MP3_SR[ver][sri]
    return (144 if ver == 3 else 72) * br // sr + pad


def r_mp3(r, off):
    h = r.read(off, 10)
    if h[3] > 4 or any(x & 0x80 for x in h[6:10]):
        return None
    tag = ((h[6] & 0x7F) << 21) | ((h[7] & 0x7F) << 14) | ((h[8] & 0x7F) << 7) | (h[9] & 0x7F)
    pos = off + 10 + tag + (10 if h[5] & 0x10 else 0)
    # some encoders pad the tag: find first frame within 64 KiB
    probe = r.read(pos, 65536)
    i = 0
    while i < len(probe) - 4 and not _mp3_frame_len(probe[i:i + 4]):
        i += 1
    if i >= len(probe) - 4:
        return None
    pos += i
    frames = 0
    limit = off + 256 * MB
    buf_off, buf = pos, r.read(pos, MB)
    while pos < limit:
        if pos + 4 > buf_off + len(buf):
            buf_off, buf = pos, r.read(pos, MB)
            if len(buf) < 4:
                break
        fl = _mp3_frame_len(buf[pos - buf_off:pos - buf_off + 4])
        if not fl:
            break
        pos += fl
        frames += 1
    if frames < 4:
        return None
    t = r.read(pos, 3)
    if t == b"TAG":
        pos += 128
    return Hit(pos - off, "mp3")


def r_ogg(r, off):
    pos = off
    limit = off + 4 * GB
    first = r.read(off, 64)
    ext = "ogg"
    if b"OpusHead" in first:
        ext = "opus"
    elif b"\x7fFLAC" in first:
        ext = "oga"
    elif b"theora" in first:
        ext = "ogv"
    pages = 0
    while pos < limit:
        h = r.read(pos, 27)
        if len(h) < 27 or h[:4] != b"OggS" or h[4] != 0:
            break
        n = h[26]
        seg = r.read(pos + 27, n)
        if len(seg) < n:
            break
        pos += 27 + n + sum(seg)
        pages += 1
    return Hit(pos - off, ext) if pages >= 2 else None


ASF_FILEPROP = bytes.fromhex("A1DCAB8C47A9CF118EE400C00C205365")


def r_asf(r, off):
    h = r.read(off, 30)
    hsize = u64(h, 16)
    if hsize < 30 or hsize > 16 * MB:
        return None
    hdr = r.read(off, hsize)
    i = hdr.find(ASF_FILEPROP)
    if i == -1:
        return None
    fsize = u64(hdr, i + 40)
    if fsize < hsize:
        return None
    video_guid = bytes.fromhex("C0EF19BC4D5BCF11A8FD00805F5C442B")
    ext = "wmv" if video_guid in hdr else "wma"
    return Hit(fsize, ext)


def r_flv(r, off):
    h = r.read(off, 9)
    pos = off + u32(h, 5, True) + 4
    tags = 0
    limit = off + 8 * GB
    while pos < limit:
        t = r.read(pos, 11)
        if len(t) < 11 or t[0] & 0x1F not in (8, 9, 18):
            break
        ds = int.from_bytes(t[1:4], "big")
        pos += 11 + ds + 4
        tags += 1
    return Hit(pos - off, "flv") if tags else None


def _ts_walk(r, off, pkt, sync_off, ext):
    pos = off
    limit = off + 64 * GB
    step = pkt * 4096
    while pos < limit:
        buf = r.read(pos, step)
        n = len(buf) // pkt
        if n == 0:
            break
        col = buf[sync_off::pkt][:n]
        bad = -1
        if col.count(0x47) != n:
            bad = next(i for i, b in enumerate(col) if b != 0x47)
        if bad != -1:
            pos += bad * pkt
            break
        pos += n * pkt
        if n * pkt < step:
            break
    size = pos - off
    return Hit(size, ext) if size >= pkt * 16 else None


def r_ts(r, off):
    return _ts_walk(r, off, 188, 0, "ts")


def r_m2ts(r, off):
    return _ts_walk(r, off, 192, 4, "mts")


def r_mpg(r, off):
    pos = off
    limit = off + 16 * GB
    packs = 0
    buf_off, buf = pos, r.read(pos, MB)
    while pos < limit:
        if pos + 32 > buf_off + len(buf):
            buf_off, buf = pos, r.read(pos, MB)
            if len(buf) < 4:
                break
        b = buf[pos - buf_off:pos - buf_off + 32]
        if len(b) < 4 or b[:3] != b"\0\0\1":
            break
        c = b[3]
        if c == 0xB9:
            pos += 4
            break
        if c == 0xBA:
            if len(b) < 14:
                break
            pos += 14 + (b[13] & 7) if (b[4] & 0xC0) == 0x40 else 12
            packs += 1
        elif c >= 0xBB:
            pos += 6 + u16(b, 4, True)
        else:
            break
    return Hit(pos - off, "mpg") if packs >= 4 else None


def r_sqlite(r, off):
    h = r.read(off, 100)
    ps = u16(h, 16, True)
    ps = 65536 if ps == 1 else ps
    if ps < 512 or ps & (ps - 1):
        return None
    cnt = u32(h, 28, True)
    if cnt == 0 or u32(h, 92, True) != u32(h, 24, True):
        return None
    return Hit(ps * cnt, "sqlite")


def r_psd(r, off):
    h = r.read(off, 30)
    ver = u16(h, 4, True)
    if ver not in (1, 2):
        return None
    ch, hgt, wid, depth = u16(h, 12, True), u32(h, 14, True), u32(h, 18, True), u16(h, 22, True)
    if not (1 <= ch <= 56 and 0 < hgt <= 300000 and 0 < wid <= 300000 and depth in (1, 8, 16, 32)):
        return None
    pos = off + 26
    for _ in range(2):
        pos += 4 + u32(r.read(pos, 4), 0, True)
    lm = r.read(pos, 8)
    pos += (8 + u64(lm, 0, True)) if ver == 2 else (4 + u32(lm, 0, True))
    comp = u16(r.read(pos, 2), 0, True)
    pos += 2
    if comp == 0:
        pos += ch * hgt * ((wid * depth + 7) // 8)
    elif comp == 1:
        n = ch * hgt
        w = 4 if ver == 2 else 2
        tbl = r.read(pos, n * w)
        if len(tbl) < n * w:
            return None
        counts = struct.unpack(">" + ("I" if w == 4 else "H") * n, tbl)
        pos += n * w + sum(counts)
    else:
        return None
    return Hit(pos - off, "psd" if ver == 1 else "psb")


def r_ole(r, off):
    h = r.read(off, 512)
    shift = u16(h, 30)
    if shift not in (9, 12):
        return None
    ss = 1 << shift
    nfat, dir_first = u32(h, 44), u32(h, 48)
    if nfat == 0 or nfat > 100000:
        return None
    difat = list(struct.unpack_from("<109I", h, 76))
    dfirst, dcount = u32(h, 68), u32(h, 72)
    per = ss // 4 - 1
    while dfirst < 0xFFFFFFFA and dcount > 0 and len(difat) < nfat + 109:
        blk = r.read(off + (dfirst + 1) * ss, ss)
        if len(blk) < ss:
            break
        vals = struct.unpack(f"<{ss // 4}I", blk)
        difat += vals[:per]
        dfirst, dcount = vals[per], dcount - 1
    fat_secs = [s for s in difat if s < 0xFFFFFFFA][:nfat]
    max_used = -1
    idx = 0
    for s in fat_secs:
        blk = r.read(off + (s + 1) * ss, ss)
        if len(blk) < ss:
            return None
        vals = struct.unpack(f"<{ss // 4}I", blk)
        for k, v in enumerate(vals):
            if v != 0xFFFFFFFF:
                max_used = idx + k
        idx += len(vals)
    if max_used < 0:
        return None
    size = (max_used + 2) * ss
    d = r.read(off + (dir_first + 1) * ss, ss * 4)
    names = set()
    for k in range(0, len(d), 128):
        nl = u16(d, k + 64) if k + 66 <= len(d) else 0
        if 2 <= nl <= 64:
            names.add(d[k:k + nl - 2].decode("utf-16-le", "ignore"))
    ext = "ole"
    if "WordDocument" in names:
        ext = "doc"
    elif "Workbook" in names or "Book" in names:
        ext = "xls"
    elif "PowerPoint Document" in names:
        ext = "ppt"
    elif any(n.startswith("__substg1.0_") or n.startswith("__properties") for n in names):
        ext = "msg"
    elif "VisioDocument" in names:
        ext = "vsd"
    elif "Quill" in names:
        ext = "pub"
    elif "HwpSummaryInformation" in names or {"DocInfo", "BodyText"} <= names:
        ext = "hwp"
    elif "VideoPostQueue" in names:
        ext = "max"
    elif d[80:96] == bytes.fromhex("84100C0000000000C000000000000046"):
        ext = "msi"
    elif "Thumbs" in "".join(names) or "Catalog" in names:
        ext = "db"
    return Hit(size, ext)


_RTF_RE = re.compile(rb"\\[\\{}]|[{}]")


def r_rtf(r, off):
    depth = 0
    pos = off
    limit = off + 256 * MB
    while pos < limit:
        buf = r.read(pos, MB)
        if not buf:
            return None
        last = 0
        for m in _RTF_RE.finditer(buf):
            t = m.group()
            last = m.end()
            if t == b"{":
                depth += 1
            elif t == b"}":
                depth -= 1
                if depth == 0:
                    return Hit(pos + m.end() - off, "rtf")
        if b"\0" in buf[:last or len(buf)]:
            return None
        pos += len(buf) - (1 if buf.endswith(b"\\") else 0)
    return None


def r_pe(r, off):
    h = r.read(off, 64)
    lfa = u32(h, 60)
    if lfa < 64 or lfa > 4096:
        return None
    p = r.read(off + lfa, 24 + 240)
    if p[:4] != b"PE\0\0":
        return None
    nsec, opt_sz, chars = u16(p, 6), u16(p, 20), u16(p, 22)
    if nsec == 0 or nsec > 96:
        return None
    opt = r.read(off + lfa + 24, opt_sz)
    magic = u16(opt, 0) if len(opt) >= 2 else 0
    end = lfa + 24 + opt_sz + nsec * 40
    secs = r.read(off + lfa + 24 + opt_sz, nsec * 40)
    for k in range(nsec):
        s = secs[k * 40:(k + 1) * 40]
        if len(s) < 40:
            return None
        rs, rp = u32(s, 16), u32(s, 20)
        if rp and rs:
            end = max(end, rp + rs)
    dd = 96 if magic == 0x10B else 112 if magic == 0x20B else None
    if dd is not None and len(opt) >= dd + 40:
        so, sz = u32(opt, dd + 32), u32(opt, dd + 36)
        if so and sz and so + sz < 1 * GB:
            end = max(end, so + sz)
    if end > 1 * GB:
        return None
    return Hit(end, "dll" if chars & 0x2000 else "exe")


def r_mxf(r, off):
    pos = off
    limit = off + 256 * GB
    n = 0
    while pos < limit:
        b = r.read(pos, 25)
        if len(b) < 17 or b[:4] != b"\x06\x0e\x2b\x34":
            break
        l = b[16]
        if l < 0x80:
            ln, k = l, 17
        else:
            nb = l & 0x7F
            if nb == 0 or nb > 8:
                break
            ln, k = int.from_bytes(b[17:17 + nb], "big"), 17 + nb
        pos += k + ln
        n += 1
    return Hit(pos - off, "mxf") if n >= 3 else None


def r_pst(r, off):
    h = r.read(off, 0xC0)
    ver = u16(h, 10)
    size = u64(h, 0xB8) if ver >= 23 else u32(h, 0xA8)
    if size < 1024 or size > 64 * GB:
        return None
    return Hit(size, "pst")


# ------------------------------------------------------------- the table
SIGNATURES: list[Signature] = [
    Signature("jpg", "JPEG image", [(0, b"\xff\xd8\xff")], r_jpeg, 128 * MB, ("jpg",)),
    Signature("png", "PNG image", [(0, b"\x89PNG\r\n\x1a\n")], r_png, 512 * MB, ("png",)),
    Signature("gif", "GIF image", [(0, b"GIF8")], r_gif, 128 * MB, ("gif",)),
    Signature("bmp", "Bitmap image", [(0, b"BM"), (6, b"\0\0\0\0")], r_bmp, 512 * MB, ("bmp",)),
    Signature("riff", "WebP / AVI / WAV", [(0, b"RIFF")], r_riff, 64 * GB, ("webp", "avi", "wav", "ani", "sf2", "cdr")),
    Signature("aiff", "AIFF audio", [(0, b"FORM")], r_aiff, 2 * GB, ("aiff",)),
    Signature("tiff", "TIFF / camera RAW", [(0, b"II*\0")], r_tiff, 512 * MB,
              ("tif", "cr2", "nef", "arw", "dng", "pef")),
    Signature("tiffbe", "TIFF / camera RAW (BE)", [(0, b"MM\0*")], r_tiff, 512 * MB, ("tif", "nef")),
    Signature("psd", "Photoshop", [(0, b"8BPS")], r_psd, 8 * GB, ("psd",)),
    Signature("pdf", "PDF document", [(0, b"%PDF-")], r_pdf, 1 * GB, ("pdf",)),
    Signature("zip", "ZIP / Office / ODF / EPUB", [(0, b"PK\x03\x04")], r_zip, 4 * GB,
              tuple("zip docx xlsx pptx docm xlsm pptm vsdx odt ods odp odg epub apk jar vpk ipa pages numbers key "
                    "kra ora 3mf xps cbz kmz sketch procreate idml".split())),
    Signature("ole", "Office 97-2003 / Outlook MSG",
              [(0, b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")], r_ole, 2 * GB,
              ("doc", "xls", "ppt", "msg", "vsd", "pub", "hwp", "msi", "max")),
    Signature("rtf", "Rich Text", [(0, b"{\\rtf")], r_rtf, 256 * MB, ("rtf",)),
    Signature("rar", "RAR archive", [(0, b"Rar!\x1a\x07")], r_rar, 8 * GB, ("rar",)),
    Signature("7z", "7-Zip archive", [(0, b"7z\xbc\xaf\x27\x1c")], r_7z, 64 * GB, ("7z",)),
    Signature("gz", "GZip archive", [(0, b"\x1f\x8b\x08")], r_gzip, 256 * MB, ("gz",)),
    Signature("mp4", "MP4 / MOV / HEIC / CR3", [(4, b"ftyp")], r_bmff, 64 * GB,
              ("mp4", "mov", "m4a", "m4v", "3gp", "3g2", "f4v", "heic", "avif", "cr3")),
    Signature("mkv", "Matroska / WebM", [(0, b"\x1a\x45\xdf\xa3")], r_ebml, 64 * GB, ("mkv", "webm")),
    Signature("asf", "WMV / WMA", [(0, bytes.fromhex("3026B2758E66CF11A6D900AA0062CE6C"))],
              r_asf, 64 * GB, ("wmv", "wma")),
    Signature("flv", "Flash video", [(0, b"FLV\x01")], r_flv, 8 * GB, ("flv",)),
    Signature("ts", "MPEG-TS (dashcam/TV)", [(0, b"G"), (188, b"G"), (376, b"G")], r_ts,
              64 * GB, ("ts",)),
    Signature("m2ts", "AVCHD .MTS/.M2TS", [(4, b"G"), (196, b"G"), (388, b"G")], r_m2ts,
              64 * GB, ("mts",)),
    Signature("mpg", "MPEG-PS / VOB", [(0, b"\x00\x00\x01\xba")], r_mpg, 16 * GB, ("mpg",)),
    Signature("mxf", "MXF pro video", [(0, b"\x06\x0e\x2b\x34\x02\x05\x01\x01\x0d\x01\x02\x01\x01")],
              r_mxf, 256 * GB, ("mxf",)),
    Signature("mp3", "MP3 audio", [(0, b"ID3")], r_mp3, 256 * MB, ("mp3",)),
    Signature("ogg", "Ogg audio/video", [(0, b"OggS\x00\x02")], r_ogg, 4 * GB, ("ogg", "opus", "oga", "ogv")),
    Signature("sqlite", "SQLite database", [(0, b"SQLite format 3\0")], r_sqlite, 64 * GB, ("sqlite",)),
    Signature("pst", "Outlook PST", [(0, b"!BDN")], r_pst, 64 * GB, ("pst",)),
    Signature("exe", "Windows program", [(0, b"MZ")], r_pe, 1 * GB, ("exe", "dll")),
]

# Which signatures can hold files of a group (see GROUPS in models.py)
GROUP_KEYS = {
    "Photo": "jpg png gif bmp riff tiff tiffbe psd mp4", "Video": "mp4 mkv riff asf flv ts m2ts mpg mxf ogg",
    "Audio": "mp3 riff aiff ogg asf mp4", "Document": "pdf zip ole rtf", "Archive": "zip rar 7z gz",
    "Email": "pst ole", "Database": "sqlite", "Program": "exe zip"}

from .signatures_more import MORE, MORE_GROUPS  # noqa: E402  (needs the definitions above)

SIGNATURES += MORE
for _g, _k in MORE_GROUPS.items():
    GROUP_KEYS[_g] += " " + _k
SIG_BY_KEY = {s.key: s for s in SIGNATURES}


def keys_for(groups) -> list[str]:
    return sorted({k for g in groups for k in GROUP_KEYS.get(g, "").split()})


def all_extensions() -> list[str]:
    return sorted({e for s in SIGNATURES for e in s.exts})
