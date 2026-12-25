"""More file types for the deep scan (see signatures.py for how signatures work).

Most formats say how long they are, directly or through their inner structure. A few do
not; those are returned as *open* hits, and the carver ends them where the next file starts.
"""
from __future__ import annotations

import bz2
import lzma
import re
import struct
import zlib

from .signatures import (GB, MB, Hit, Signature, _mp3_frame_len, _scan_for, r_tiff, r_zip, tiff_walk, exif_info,
                         u16, u32, u64)

TEXTUAL = re.compile(rb"[^\t\n\x0c\r\x1b\x20-\xff]")


# ----------------------------------------------------------------- helpers
def _open(ext, limit, note="length estimated"):
    return lambda r, off: Hit(min(limit, r.size - off), ext, note=note, open=True)


def _sized(ext, at, fmt, add=0, low=64, high=8 * GB, check=None):
    """Formats that store their total length at a fixed place."""
    def f(r, off):
        h = r.read(off, max(at + 8, 64))
        n = struct.unpack_from(fmt, h, at)[0] + add
        return Hit(n, ext) if low <= n <= high and (check is None or check(h)) else None
    return f


def _printable(b):
    return all(32 <= c < 127 for c in b)


def _tags(r, pos):
    """End of APEv2 / ID3v1 tags that follow the sound."""
    for _ in range(2):
        t = r.read(pos, 32)
        if t[:8] == b"APETAGEX":
            pos += u32(t, 12) + (32 if t[23] & 0x80 else 0)
        elif t[:3] == b"TAG":
            pos += 128
    return pos


def _text_end(r, off, limit=64 * MB):
    """Text ends at the first byte that cannot be text (files are followed by zeros)."""
    pos = off
    while pos < min(r.size, off + limit):
        b = r.read(pos, 256 * 1024)
        if not b:
            break
        m = TEXTUAL.search(b)
        if m:
            return pos + m.start()
        pos += len(b)
    return min(pos, off + limit)


def _text(ext, stop=None, need=(), limit=64 * MB, low=24):
    """Text with a known beginning, up to its last ``stop`` mark."""
    def f(r, off):
        head = r.read(off, 4096)
        if any(n not in head for n in need):
            return None
        end = _text_end(r, off, limit)
        if stop:
            data = r.read(off, end - off)
            i = data.rfind(stop)
            if i < 0:
                return None
            end = off + i + len(stop)
            end += len(re.match(rb"\r?\n?", r.read(end, 2)).group())
        return Hit(end - off, ext) if end - off >= low else None
    return f


# ---------------------------------------------------------------- pictures
def r_ico(r, off):
    h = r.read(off, 6)
    typ, n = u16(h, 2), u16(h, 4)
    if not 1 <= n <= 64:
        return None
    d, end = r.read(off + 6, 16 * n), 0
    for i in range(n):
        e = d[16 * i:16 * i + 16]
        if len(e) < 16 or e[3] or (typ == 1 and (u16(e, 4) > 1 or u16(e, 6) not in (0, 1, 4, 8, 16, 24, 32))):
            return None
        sz, p = u32(e, 8), u32(e, 12)
        if not 40 < sz < 16 * MB or p < 6 + 16 * n or p > 32 * MB:
            return None
        m = r.read(off + p, 8)
        if m != b"\x89PNG\r\n\x1a\n" and m[:4] != b"\x28\0\0\0":
            return None
        end = max(end, p + sz)
    return Hit(end, "ico" if typ == 1 else "cur")


def _j2k_end(r, pos, limit=1 * GB):
    start = pos
    pos += 2
    while pos < start + limit:
        h = r.read(pos, 12)
        if len(h) < 4 or h[0] != 0xFF:
            return None
        if h[1] == 0xD9:
            return pos + 2
        if h[1] == 0x90:
            n = u32(h, 6, True)
            if n == 0:                      # last part: runs to the end mark
                e = next(_scan_for(r, pos, b"\xff\xd9", limit), None)
                return e + 2 if e else None
            if n < 14:
                return None
            pos += n
        else:
            pos += 2 + u16(h, 2, True)
    return None


def r_j2k(r, off):
    e = _j2k_end(r, off)
    return Hit(e - off, "j2k") if e else None


def r_jp2(r, off):
    pos, n = off, 0
    ext = "jxl" if r.read(off + 4, 4) == b"JXL " else "jp2"
    while pos < off + 1 * GB:
        h = r.read(pos, 16)
        if len(h) < 8 or not _printable(h[4:8]):
            break
        sz = u32(h, 0, True)
        if sz == 1:
            sz = u64(h, 8, True)
        if sz == 0:
            if h[4:8] == b"jp2c":
                e = _j2k_end(r, pos + 8)
                return Hit(e - off, ext) if e else None
            return Hit(min(256 * MB, r.size - off), ext, note="length estimated", open=True)
        if sz < 8 or pos + sz > r.size:
            break
        if n and h[4:8] in (b"jP  ", b"JXL "):
            break
        pos += sz
        n += 1
    return Hit(pos - off, ext) if n >= 3 else None


def r_raf(r, off):
    h = r.read(off, 160)
    end = max(u32(h, o, True) + u32(h, o + 4, True) for o in (84, 92, 100))
    if not 4096 < end < 1 * GB:
        return None
    from .signatures import jpeg_exif
    cap, cam = jpeg_exif(r.read(off + u32(h, 84, True), 128 * 1024))
    return Hit(end, "raf", captured=cap, camera=cam)


def r_orf(r, off):
    hit = r_tiff(r, off)
    if hit:
        hit.ext = "orf"
    return hit


def r_rw2(r, off):
    end, tags = tiff_walk(lambda o, n: r.read(off + o, n), 512 * MB)
    raw, cnt = tags.get(0x118), tags.get(279)
    if len(tags) < 3:
        return None
    if isinstance(raw, int) and isinstance(cnt, int) and 0 < raw < 512 * MB and 0 < cnt < 512 * MB:
        end = max(end, raw + cnt)
        cap, cam = exif_info(tags)
        return Hit(end, "rw2", captured=cap, camera=cam)
    return Hit(min(128 * MB, r.size - off), "rw2", note="length estimated", open=True)


def r_x3f(r, off):
    for p in _scan_for(r, off + 40, b"SECd", 256 * MB):
        n = u32(r.read(p + 8, 4), 0)
        end = p + 12 + 12 * n
        if n < 1000 and u32(r.read(end, 4).ljust(4, b"\0"), 0) == p - off:
            return Hit(end + 4 - off, "x3f")
    return None


def r_exr(r, off):
    h = r.read(off, 64 * 1024)
    if h[5] & 0x10:
        return None                         # several images in one file
    tiled, p, at = bool(h[5] & 2), 8, {}
    while h[p]:
        a = h.index(b"\0", p)
        b = h.index(b"\0", a + 1)
        n = u32(h, b + 1)
        at[h[p:a]] = h[b + 5:b + 5 + n]
        p = b + 5 + n
    p += 1
    x0, y0, x1, y1 = struct.unpack("<4i", at[b"dataWindow"])
    if tiled:
        tw, th = struct.unpack_from("<2I", at[b"tiles"])
        if at[b"tiles"][8] & 15:
            return None
        n = -(-(x1 - x0 + 1) // tw) * -(-(y1 - y0 + 1) // th)
    else:
        n = -(-(y1 - y0 + 1) // {0: 1, 1: 1, 2: 1, 3: 16, 4: 32, 5: 16, 6: 32, 7: 32, 8: 32, 9: 256}[at[b"compression"][0]])
    if not 0 < n < 1 << 20:
        return None
    last = max(struct.unpack(f"<{n}Q", r.read(off + p, 8 * n)))
    k = 16 if tiled else 4
    return Hit(last + k + 4 + u32(r.read(off + last + k, 4), 0), "exr")


def r_dds(r, off):
    h = r.read(off, 148)
    if u32(h, 4) != 124 or u32(h, 76) != 32:
        return None
    hgt, wid, mips, cc, bpp = u32(h, 12), u32(h, 16), max(1, u32(h, 28)), h[84:88], u32(h, 88)
    size = 128
    blk = {b"DXT1": 8, b"ATI1": 8, b"BC4U": 8}.get(cc) or (16 if cc in (b"DXT2", b"DXT3", b"DXT4", b"DXT5", b"ATI2", b"BC5U") else 0)
    if cc == b"DX10":
        size, f = 148, u32(h, 128)
        blk = 8 if f in (70, 71, 72, 79, 80, 81) else 16 if 73 <= f <= 99 else 0
        bpp = 32
    elif not blk and (u32(h, 80) & 4 or bpp not in (8, 16, 24, 32)):
        return None
    if not (0 < wid <= 32768 and 0 < hgt <= 32768) or mips > 16:
        return None
    faces = 6 if u32(h, 112) & 0x200 else 1
    for _ in range(mips):
        size += faces * (max(1, (wid + 3) // 4) * max(1, (hgt + 3) // 4) * blk if blk else wid * hgt * bpp // 8)
        wid, hgt = max(1, wid // 2), max(1, hgt // 2)
    return Hit(size, "dds")


def r_xcf(r, off):
    """GIMP picture: follow the pointers down to the last tile."""
    h = r.read(off, 32)
    if h[9:13] == b"file":
        ver = 0
    elif h[9:10] == b"v" and h[10:13].isdigit():
        ver = int(h[10:13])
    else:
        return None
    ps = 8 if ver >= 11 else 4
    big, tile, pack = [0], (0, 0, 0), 1

    def ptrs(p):
        out = []
        while len(out) < 1 << 20:
            b = r.read(off + p, ps)
            p += ps
            if len(b) < ps or not any(b):
                break
            out.append(int.from_bytes(b, "big"))
        big[0] = max(big[0], p)
        return out, p

    def props(p):
        nonlocal pack
        for _ in range(10000):
            t, n = struct.unpack(">II", r.read(off + p, 8))
            if t == 17 and n == 1:
                pack = r.read(off + p + 8, 1)[0]
            p += 8 + n
            if t == 0:
                return p
        raise ValueError

    def drawable(p, layer):
        nonlocal tile
        n = u32(r.read(off + p + (12 if layer else 8), 4), 0, True)
        p = props(p + (16 if layer else 12) + n)
        hier, _ = ptrs(p)
        b = r.read(off + p, ps * 2)
        big[0] = max(big[0], p + ps * 2)
        if layer and len(hier) > 1:
            drawable(int.from_bytes(b[ps:], "big"), False)
        q = int.from_bytes(b[:ps], "big")
        bpp = u32(r.read(off + q + 8, 4), 0, True)
        levels, _ = ptrs(q + 12)
        for lv in levels[:1]:
            tiles, _ = ptrs(lv + 8)
            if tiles and max(tiles) > tile[0]:
                w, h = struct.unpack(">II", r.read(off + lv, 8))
                k = tiles.index(max(tiles))
                cols = -(-w // 64)
                tile = (tiles[k], min(64, w - k % cols * 64) * min(64, h - k // cols * 64), bpp)
        for lv in levels:
            big[0] = max(big[0], lv + 12)
    layers, p = ptrs(props(26 if ver < 4 else 30))
    if not layers or len(layers) > 10000:
        return None
    chans, _ = ptrs(p)
    for x in layers:
        drawable(x, True)
    for x in chans:
        drawable(x, False)
    p, area, bpp = tile
    if p:                                    # how long is the last tile?
        if pack == 2:
            p = (_unzlib(r, off + p, MB) or off + p) - off
        elif pack == 0:
            p += area * bpp
        else:
            for _ in range(bpp):
                left = area
                while left > 0:
                    b = r.read(off + p, 3)
                    c = b[0]
                    if c < 127:
                        n, p = c + 1, p + 2
                    elif c == 127:
                        n, p = u16(b, 1, True), p + 4
                    elif c == 128:
                        n = u16(b, 1, True)
                        p += 3 + n
                    else:
                        n = 256 - c
                        p += 1 + n
                    left -= max(n, 1)
    big[0] = max(big[0], p)
    return Hit(min(big[0], r.size - off), "xcf") if big[0] < 16 * GB else None


def r_eps(r, off):
    """Ends at the last %%EOF (Illustrator writes its own data behind the first one)."""
    end = _text_end(r, off, 512 * MB)
    if end - off > 512 * MB or b"%%" not in r.read(off, 1024):
        return None
    d = r.read(off, end - off)
    i = d.rfind(b"%%EOF")
    if i < 0:                                # the end mark is optional
        return Hit(len(d), "eps") if b"EPSF" in d[:64] or b"showpage" in d[-4096:] else None
    return Hit(i + 5 + len(re.match(rb"\r?\n?", d[i + 5:i + 7]).group()), "eps" if b"EPSF" in d[:64] else "ps")


def r_epsbin(r, off):
    h = r.read(off, 30)
    return Hit(max(u32(h, o) + u32(h, o + 4) for o in (4, 12, 20)), "eps")


def r_wmf(r, off):
    h = r.read(off, 40)
    x = 0
    for i in range(0, 20, 2):
        x ^= u16(h, i)
    return Hit(22 + 2 * u32(h, 28), "wmf") if x == u16(h, 20) else None


def r_qoi(r, off):
    h = r.read(off, 14)
    if h[12] not in (3, 4) or h[13] > 1:
        return None
    p = next(_scan_for(r, off + 14, b"\0\0\0\0\0\0\0\1", 512 * MB), None)
    return Hit(p + 8 - off, "qoi") if p else None


def r_dicom(r, off):
    """Medical images: walk the data elements."""
    long_vr = {b"OB", b"OW", b"OF", b"OD", b"OL", b"SQ", b"UC", b"UN", b"UR", b"UT", b"OV", b"SV", b"UV"}

    def element(pos, implicit, be):
        """(tag, length, start of the value) or None"""
        h = r.read(pos, 12)
        if len(h) < 8:
            return None
        tag = u16(h, 0, be) << 16 | u16(h, 2, be)
        vr = h[4:6]
        if tag >> 16 == 0xFFFE or implicit:
            return tag, u32(h, 4, be), pos + 8
        if not vr.isalpha() or not vr.isupper():
            return None
        if vr in long_vr:
            return (tag, u32(h, 8, be), pos + 12) if len(h) == 12 else None
        return tag, u16(h, 6, be), pos + 8

    def skip(pos, implicit, be, depth=0):
        """End of a value without a length: items up to the end mark."""
        while depth < 32:
            e = element(pos, implicit, be)
            if not e or e[0] not in (0xFFFEE000, 0xFFFEE0DD):
                return None
            if e[0] == 0xFFFEE0DD:
                return e[2]
            pos = e[2]
            if e[1] != 0xFFFFFFFF:
                pos += e[1]
                continue
            while True:
                e = element(pos, implicit, be)
                if not e:
                    return None
                pos = e[2]
                if e[0] == 0xFFFEE00D:
                    break
                pos = skip(pos, implicit, be, depth + 1) if e[1] == 0xFFFFFFFF else pos + e[1]
                if pos is None:
                    return None
        return None
    pos, n, last, implicit, be = off + 132, 0, 0, False, False
    syntax = b""
    while pos < off + 4 * GB:
        if last >> 16 == 2 and u16(r.read(pos, 2).ljust(2, b"\0"), 0) != 2:      # the picture data starts
            implicit, be = syntax == b"1.2.840.10008.1.2", syntax == b"1.2.840.10008.1.2.2"
            if syntax == b"1.2.840.10008.1.2.1.99":
                return None                      # compressed as a whole
        e = element(pos, implicit, be)
        if not e or e[0] <= last or (e[1] != 0xFFFFFFFF and e[2] + e[1] > r.size):
            break
        if e[0] == 0x00020010:
            syntax = r.read(e[2], min(e[1], 64)).rstrip(b"\0 ")
        nxt = skip(e[2], implicit, be) if e[1] == 0xFFFFFFFF else e[2] + e[1]
        if nxt is None:
            break
        pos, last, n = nxt, e[0], n + 1
    return Hit(pos - off, "dcm") if n >= 5 and last >> 16 > 2 else None


def r_fits(r, off):
    pos, units = off, 0
    while pos < off + 16 * GB:
        head, p = {}, pos
        first = r.read(pos, 10)
        if first[:9] != (b"SIMPLE  =" if units == 0 else b"XTENSION="):
            break
        done = False
        while not done and p < pos + 4 * MB:
            b = r.read(p, 2880)
            if len(b) < 2880:
                return None
            p += 2880
            for i in range(0, 2880, 80):
                c = b[i:i + 80]
                if c[:8] == b"END     ":
                    done = True
                    break
                if c[8:9] == b"=":
                    head[c[:8].strip()] = c[10:].split(b"/")[0].strip()
        n = abs(int(head[b"BITPIX"])) // 8
        ax = [int(head[b"NAXIS%d" % i]) for i in range(1, int(head[b"NAXIS"]) + 1)]
        for a in ax[1:] if ax and ax[0] == 0 and b"GROUPS" in head else ax:
            n *= a
        n = 0 if not ax else (n + int(head.get(b"PCOUNT", 0))) * max(1, int(head.get(b"GCOUNT", 1)))
        pos = p + -(-n // 2880) * 2880
        units += 1
    return Hit(pos - off, "fits") if units else None


# ------------------------------------------------------------------- video
def r_mov(r, off):
    """QuickTime files from before "ftyp" existed, and Blackmagic RAW."""
    pos, seen, ext = off, {}, "mov"
    while pos < off + 64 * GB:
        h = r.read(pos, 24)
        if len(h) < 8 or h[4:8] not in (b"moov", b"mdat", b"wide", b"free", b"skip", b"pnot", b"PICT", b"udta", b"uuid"):
            break
        sz = u32(h, 0, True)
        if sz == 1 and len(h) >= 16:
            sz = u64(h, 8, True)
        if sz < 8 or pos + sz > r.size:
            break
        if h[4:8] == b"moov":
            if h[12:16] not in (b"mvhd", b"cmov"):
                return None
            if b"braw" in r.read(pos, min(sz, 2 * MB)):
                ext = "braw"
        seen[h[4:8]] = 1
        pos += sz
    return Hit(pos - off, ext) if b"moov" in seen and b"mdat" in seen else None


def r_rm(r, off):
    pos, n, ext = off, 0, "rm"
    while pos < off + 16 * GB:
        h = r.read(pos, 8)
        if h[:4] not in (b".RMF", b"PROP", b"MDPR", b"CONT", b"DATA", b"INDX", b"RJMD"):
            break
        sz = u32(h, 4, True)
        if sz < 10:
            break
        if h[:4] == b"MDPR" and b"video" in r.read(pos, min(sz, 256)):
            ext = "rmvb"
        pos += sz
        n += 1
    if n < 3:
        return None
    return Hit(pos - off, "rm" if ext == "rmvb" else "ra")


def r_ivf(r, off):
    pos, n = off + u16(r.read(off + 6, 2), 0), 0
    while pos < off + 16 * GB:
        h = r.read(pos, 12)
        if len(h) < 12 or not 0 < u32(h, 0) < 64 * MB or u64(h, 4) > n * 1000 + 100000:
            break
        pos += 12 + u32(h, 0)
        n += 1
    return Hit(pos - off, "ivf") if n and pos <= r.size else None


def r_dv(r, off):
    h = r.read(off, 4)
    if h[3] & 0x7F != 0x3F:
        return None
    fs, pos = (144000 if h[3] & 0x80 else 120000), off
    while r.read(pos, 3) == b"\x1f\x07\0" and r.read(pos + 80, 1)[:1] and pos + fs <= r.size:
        pos += fs
    return Hit(pos - off, "dv") if pos - off >= 2 * fs else None


def r_swf(r, off):
    h = r.read(off, 8)
    n = u32(h, 4)
    if not 3 <= h[3] <= 60 or not 32 < n < 512 * MB:
        return None
    if h[:1] == b"F":
        return Hit(n, "swf")
    e = _unzlib(r, off + 8, 512 * MB)
    return Hit(e - off, "swf") if e else None


def _unzlib(r, pos, limit):
    z, end = zlib.decompressobj(), pos + limit
    try:
        while pos < end:
            b = r.read(pos, MB)
            if not b:
                return None
            z.decompress(b, MB)
            while z.unconsumed_tail and not z.eof:
                z.decompress(z.unconsumed_tail, MB)
            if z.eof:
                return pos + len(b) - len(z.unused_data)
            pos += len(b)
    except zlib.error:
        pass
    return None


def r_r3d(r, off):
    pos, n = off, 0
    while pos < off + 64 * GB:
        h = r.read(pos, 8)
        if len(h) < 8 or h[4:6] not in (b"RE", b"RD"):
            break
        sz = u32(h, 0, True)
        if sz < 8 or pos + sz > r.size:
            break
        pos += sz
        n += 1
    return Hit(pos - off, "r3d") if n >= 3 else None


# ------------------------------------------------------------------- sound
def _crc8(b):
    c = 0
    for x in b:
        c ^= x
        for _ in range(8):
            c = (c << 1 ^ 7) & 255 if c & 128 else c << 1
    return c


_CRC16 = []
for _i in range(256):
    _c = _i << 8
    for _ in range(8):
        _c = (_c << 1 ^ 0x8005) & 0xFFFF if _c & 0x8000 else _c << 1 & 0xFFFF
    _CRC16.append(_c)


def _flac_head(b, i, bs_fixed):
    """(first sample, samples) of a FLAC frame header at b[i], or None."""
    h = b[i:i + 17]
    if len(h) < 17 or h[3] & 1 or h[2] >> 4 == 0 or h[2] & 15 == 15 or h[3] >> 4 > 10:
        return None
    x, k = h[4], 5
    extra = 0
    if x & 0x80:
        extra = 8 - (x ^ 0xFF).bit_length()
        if not 2 <= extra <= 7:
            return None
        v = x & (0x7F >> extra)
        for c in h[5:4 + extra]:
            if c & 0xC0 != 0x80:
                return None
            v = v << 6 | c & 0x3F
        k = 4 + extra
    else:
        v = x
    c = h[2] >> 4
    n = (192 if c == 1 else 576 << c - 2 if c <= 5 else 256 << c - 8 if c >= 8 else 0)
    if c == 6:
        n = h[k] + 1
        k += 1
    elif c == 7:
        n = u16(h, k, True) + 1
        k += 2
    c = h[2] & 15
    k += 1 if c == 12 else 2 if c in (13, 14) else 0
    if k >= 17 or _crc8(h[:k]) != h[k]:
        return None
    return (v if h[1] & 1 else v * bs_fixed), n


def r_flac(r, off):
    pos, last, info = off + 4, False, b""
    while not last:
        h = r.read(pos, 4)
        if len(h) < 4 or h[0] & 127 > 6:
            return None
        last, n = bool(h[0] & 128), int.from_bytes(h[1:4], "big")
        if h[0] & 127 == 0:
            info = r.read(pos + 4, 34)
        pos += 4 + n
    if len(info) < 34:
        return None
    bs, maxf = u16(info, 2, True), int.from_bytes(info[7:10], "big") or MB
    total = int.from_bytes(info[13:18], "big") & 0xFFFFFFFFF
    want, end, frame = 0, None, None
    buf_off, buf = pos, r.read(pos, 4 * MB)
    i = 0
    while True:                             # frame by frame: each header is checked
        m = buf.find(b"\xff", i)
        if m == -1 or m + 17 > len(buf):
            keep = m if m != -1 else len(buf)
            nxt = r.read(buf_off + keep, 4 * MB)
            if len(nxt) < 17 or (frame is not None and buf_off + keep - frame > maxf + 64 + MB):
                break
            if len(nxt) == len(buf) - keep:
                break
            buf_off, buf, i = buf_off + keep, nxt, 0
            continue
        i = m + 1
        if buf[m + 1] & 0xFE != 0xF8:
            continue
        g = _flac_head(buf, m, bs)
        if not g or g[0] != want:
            if frame is not None and buf_off + m - frame > maxf + 64:
                break
            continue
        frame, want = buf_off + m, g[0] + g[1]
        if total and want >= total:
            break
    if frame is None:
        return None
    d, crc, ends = r.read(frame, maxf + 16), 0, []
    for k, x in enumerate(d):
        crc = (crc << 8 & 0xFFFF) ^ _CRC16[crc >> 8 ^ x]
        if crc == 0 and k > 8:
            ends.append(k + 1)
    clean = [e for e in ends if not any(d[e:e + 64])]
    end = frame + ((clean or ends or [len(d)])[0 if clean else -1])
    return Hit(end - off, "flac")


def _frames(ext, length, least=12, limit=1 * GB, head=0, tags=False):
    """Sound made of frames that each tell their length."""
    def f(r, off):
        pos, n = off + head, 0
        base, buf = pos, r.read(pos, MB)
        while pos < off + limit:
            if pos + 16 > base + len(buf):
                base, buf = pos, r.read(pos, MB)
                if len(buf) < 1:
                    break
            k = length(buf[pos - base:pos - base + 16])
            if not k or pos + k > r.size:
                break
            pos += k
            n += 1
        return Hit((_tags(r, pos) if tags else pos) - off, ext) if n >= least else None
    return f


def _adts_len(h):
    if len(h) < 7 or h[0] != 0xFF or h[1] & 0xF6 != 0xF0 or h[2] >> 2 & 15 > 12:
        return 0
    n = (h[3] & 3) << 11 | h[4] << 3 | h[5] >> 5
    return n if n > 8 else 0


def _ac3_len(h):
    if len(h) < 6 or h[:2] != b"\x0b\x77":
        return 0
    if h[5] >> 3 > 10:
        return ((h[2] & 7) << 8 | h[3]) * 2 + 2 if h[5] >> 3 <= 16 else 0
    fs, c = h[4] >> 6, h[4] & 63
    if fs == 3 or c > 37:
        return 0
    br = (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384, 448, 512, 576, 640)[c >> 1]
    return br * 4 if fs == 0 else (br * 96000 // 44100 + (c & 1)) * 2 if fs == 1 else br * 6


def _dts_len(h):
    if len(h) < 8 or h[:4] != b"\x7f\xfe\x80\x01":
        return 0
    return ((h[5] & 3) << 12 | h[6] << 4 | h[7] >> 4) + 1


def _amr_len(sizes):
    def f(h):
        return sizes[h[0] >> 3 & 15] if h and h[0] & 0x87 == 4 else 0
    return f


def r_midi(r, off):
    h = r.read(off, 14)
    if u32(h, 4, True) != 6 or u16(h, 8, True) > 2:
        return None
    pos, n = off + 14, 0
    for _ in range(u16(h, 10, True)):
        t = r.read(pos, 8)
        if t[:4] != b"MTrk" or u32(t, 4, True) > 64 * MB:
            break
        pos += 8 + u32(t, 4, True)
        n += 1
    return Hit(pos - off, "mid") if n else None


def r_ape(r, off):
    h = r.read(off, 52)
    if u16(h, 4) < 3980:
        return None
    n = sum(u32(h, o) for o in (8, 12, 16, 20, 24, 32)) + (u32(h, 28) << 32)
    return Hit(_tags(r, off + n) - off, "ape") if 100 < n < 4 * GB else None


def r_wv(r, off):
    pos, n = off, 0
    while pos < off + 4 * GB:
        h = r.read(pos, 12)
        if h[:4] != b"wvpk" or not 24 <= u32(h, 4) < 16 * MB or not 0x402 <= u16(h, 8) <= 0x410:
            break
        pos += 8 + u32(h, 4)
        n += 1
    return Hit(_tags(r, pos) - off, "wv") if n else None


def r_tta(r, off):
    h = r.read(off, 22)
    rate, n = u32(h, 10), u32(h, 14)
    if not 8000 <= rate <= 768000 or not n:
        return None
    k = -(-n // (256 * rate // 245))
    t = r.read(off + 22, 4 * k)
    return Hit(_tags(r, off + 22 + 4 * k + 4 + sum(struct.unpack(f"<{k}I", t))) - off, "tta")


def r_au(r, off):
    h = r.read(off, 24)
    s, n = u32(h, 4, True), u32(h, 8, True)
    return Hit(s + n, "au") if 24 <= s < 64 * 1024 and 0 < n < 0xFFFFFFFF and u32(h, 12, True) < 40 else None


def r_caf(r, off):
    pos, n = off + 8, 0
    while pos < off + 16 * GB:
        h = r.read(pos, 12)
        if len(h) < 12 or not _printable(h[:4]):
            break
        sz = struct.unpack_from(">q", h, 4)[0]
        if sz < 0 or pos + 12 + sz > r.size:
            break
        pos += 12 + sz
        n += 1
    return Hit(pos - off, "caf") if n >= 2 else None


# --------------------------------------------------- documents and drawings
def r_xml(r, off):
    end = _text_end(r, off, 512 * MB)
    d = r.read(off, min(end - off, 512 * MB))
    m = re.search(rb"<([A-Za-z_][\w.:\-]*)", d[:65536])
    if not m:
        return None
    root = m.group(1)
    i = d.rfind(b"</" + root)
    j = d.find(b">", i) if i > 0 else -1
    if j < 0:
        return None
    ext = {b"svg": "svg", b"gpx": "gpx", b"kml": "kml", b"FictionBook": "fb2", b"html": "html", b"plist": "plist",
           b"score-partwise": "musicxml", b"TrainingCenterDatabase": "tcx", b"COLLADA": "dae"}.get(root.split(b":")[-1], "xml")
    return Hit(j + 1 + len(re.match(rb"\r?\n?", d[j + 1:j + 3]).group()), ext)


MAIL = re.compile(rb"(?im)^(from|to|date|subject|message-id|received|mime-version|return-path|delivered-to|content-type):")


def r_mail(r, off):
    h = r.read(off, 32 * 1024)
    if len({m.group(1).lower() for m in MAIL.finditer(h)}) < 4:
        return None
    n = _text_end(r, off, 256 * MB) - off
    if re.match(rb"From \S+ .*\d{4}\r?\n", h):
        return Hit(n, "mbox")
    return Hit(n, "eml") if n > 100 else None


def r_mobi(r, off):
    h = r.read(off, 78)
    n = u16(h, 76, True)
    t = r.read(off + 78, 8 * n)
    if n < 2 or len(t) < 8 * n:
        return None
    o = [u32(t, 8 * i, True) for i in range(n)]
    if any(a > b for a, b in zip(o, o[1:])) or o[0] < 78 + 8 * n:
        return None
    tail = r.read(off + o[-1], 64 * 1024)
    end = 4 if tail[:4] == b"\xe9\x8e\r\n" else len(tail.rstrip(b"\0"))
    return Hit(o[-1] + end, "mobi" if h[60:68] == b"BOOKMOBI" else "prc")


def r_chm(r, off):
    h = r.read(off, 96)
    s0 = u64(h, 0x38)
    t = r.read(off + s0, 24)
    return Hit(u64(t, 8), "chm") if u32(t, 0) == 0x1FE and 1024 < u64(t, 8) < 4 * GB else None


def r_dxf(r, off):
    if b"HEADER" not in r.read(off, 512) and b"ENTITIES" not in r.read(off, 65536):
        return None
    d = r.read(off, _text_end(r, off, 512 * MB) - off)
    m = re.search(rb"\n *0\r?\nEOF\r?\n?", d)
    return Hit(m.end(), "dxf") if m else None


def r_stl(r, off):
    if b"facet normal" not in r.read(off, 1024):
        return None
    d = r.read(off, _text_end(r, off, 1 * GB) - off)
    i = d.rfind(b"endsolid")
    return Hit(i + len(re.match(rb"endsolid[^\r\n]*\r?\n?", d[i:i + 400]).group()), "stl") if i > 0 else None


def r_blend(r, off):
    h = r.read(off, 12)
    if h[7:8] not in b"_-" or h[8:9] not in b"vV" or not h[9:12].isdigit():
        return None
    ps, be, pos = (8 if h[7:8] == b"-" else 4), h[8:9] == b"V", off + 12
    while pos < off + 16 * GB:
        b = r.read(pos, 8)
        if len(b) < 8:
            return None
        if b[:4] == b"ENDB":
            return Hit(pos + 16 + ps - off, "blend")
        if not _printable(b[:2]):
            return None
        pos += 16 + ps + u32(b, 4, be)
    return None


def r_fbx(r, off):
    wide, pos = u32(r.read(off + 23, 4), 0) >= 7500, 27
    for _ in range(100000):
        e = u64(r.read(off + pos, 8), 0) if wide else u32(r.read(off + pos, 4), 0)
        if e == 0:
            break
        if e <= pos or e > 4 * GB:
            return None
        pos = e
    p = next(_scan_for(r, off + pos, bytes.fromhex("F85A8C6ADEF5D97EECE90CE3758F290B"), 1024), None)
    return Hit(p + 16 - off, "fbx") if p else Hit(pos + 25, "fbx")


# ---------------------------------------------------------------- archives
def r_tar(r, off):
    pos, n = off, 0
    while pos < off + 64 * GB:
        h = r.read(pos, 512)
        if len(h) < 512:
            break
        if not any(h):
            if n and not any(r.read(pos + 512, 512)):
                e = pos + 1024                  # writers fill up to 10 KiB
                full = off + -(-(e - off) // 10240) * 10240
                return Hit((full if full <= r.size and not any(r.read(e, full - e)) else e) - off, "tar")
            break
        try:
            if int(h[148:156].strip(b" \0") or b"0", 8) != sum(h[:148]) + 256 + sum(h[156:]):
                break
            size = int.from_bytes(h[125:136], "big") if h[124] & 0x80 else int(h[124:136].strip(b" \0") or b"0", 8)
        except ValueError:
            break
        pos += 512 + -(-size // 512) * 512
        n += 1
    return Hit(min(pos, r.size) - off, "tar", note="the end of the archive is missing") if n else None


def _unpack(ext, make, limit=2 * GB):
    """BZip2 / XZ: unpack to see where the archive ends."""
    def f(r, off):
        z, pos, out = make(), off, 0
        try:
            while pos < off + limit and out < 16 * GB:
                b = r.read(pos, MB)
                if not b:
                    return None
                out += len(z.decompress(b, 8 * MB))
                while not z.eof and not z.needs_input:
                    out += len(z.decompress(b"", 8 * MB))
                pos += len(b)
                if z.eof:
                    return Hit(pos - len(z.unused_data) - off, ext)
        except (OSError, lzma.LZMAError, EOFError):
            pass
        return None
    return f


def r_zst(r, off):
    h = r.read(off, 18)
    d = h[4]
    if d & 8:
        return None
    single = d >> 5 & 1
    fcs = (1 if single else 0, 2, 4, 8)[d >> 6]
    pos = off + 5 + (not single) + (0, 1, 2, 4)[d & 3] + fcs
    while pos < off + 64 * GB:
        b = r.read(pos, 3)
        if len(b) < 3:
            return None
        v = int.from_bytes(b, "little")
        t, n = v >> 1 & 3, v >> 3
        if t == 3 or n > 128 * 1024:
            return None
        pos += 3 + (1 if t == 1 else n)
        if v & 1:
            return Hit(pos + (4 if d & 4 else 0) - off, "zst")
    return None


def r_lz4(r, off):
    h = r.read(off, 6)
    f = h[4]
    if f >> 6 != 1:
        return None
    pos = off + 7 + (8 if f & 8 else 0) + (4 if f & 1 else 0)
    while pos < off + 64 * GB:
        b = r.read(pos, 4)
        if len(b) < 4:
            return None
        n = u32(b, 0) & 0x7FFFFFFF
        if n == 0:
            return Hit(pos + 4 + (4 if f & 4 else 0) - off, "lz4")
        if n > 4 * MB + 1024:
            return None
        pos += 4 + n + (4 if f & 16 else 0)
    return None


def r_iso(r, off):
    """The mark is 32 KiB inside the disc image."""
    h = r.read(off, 2048)
    n = u32(h, 80) * u16(h, 128)
    if off <= 32768 or h[6] != 1 or u16(h, 128) != 2048 or u32(h, 80) != u32(h, 84, True) or n < 34 * 1024:
        return None
    return Hit(n, "iso", back=32768)


def r_ar(r, off):
    pos, n = off + 8, 0
    deb = r.read(off + 8, 13) == b"debian-binary"
    while pos < off + 8 * GB:
        h = r.read(pos, 60)
        if len(h) < 60 or h[58:60] != b"`\n" or not h[48:58].strip().isdigit():
            break
        s = int(h[48:58])
        pos += 60 + s + (s & 1)
        n += 1
    return Hit(pos - off, "deb" if deb else "a") if n else None


def r_rpm(r, off):
    p = off + 96
    h = r.read(p, 16)
    if h[:3] != b"\x8e\xad\xe8":
        return None
    n, hs = u32(h, 8, True), u32(h, 12, True)
    idx, data = r.read(p + 16, 16 * n), p + 16 + 16 * n
    end = data + hs + (-(data + hs - off) % 8)
    for i in range(n):
        tag, _, o, _ = struct.unpack_from(">4I", idx, 16 * i)
        if tag in (1000, 270):
            b = r.read(data + o, 8)
            return Hit(end + (u64(b, 0, True) if tag == 270 else u32(b, 0, True)) - off, "rpm")
    return None


def r_cpio(r, off):
    pos = off
    while pos < off + 16 * GB:
        h = r.read(pos, 110)
        if h[:5] != b"07070":
            return None
        size, nl = int(h[54:62], 16), int(h[94:102], 16)
        name = r.read(pos + 110, min(nl, 4096))
        pos += 110 + nl
        pos += -(pos - off) % 4
        pos += size
        pos += -(pos - off) % 4
        if name[:10] == b"TRAILER!!!":
            e = off + -(-(pos - off) // 512) * 512
            return Hit((e if not any(r.read(pos, e - pos)) else pos) - off, "cpio")
    return None


def r_wim(r, off):
    h = r.read(off, 208)
    e = max((u64(h, o) & (1 << 56) - 1) + u64(h, o + 8) for o in (48, 72, 96, 124))
    return Hit(e, "wim") if u32(h, 8) == 208 and 208 < e < 64 * GB else None


def r_crx(r, off):
    h = r.read(off, 16)
    k = 12 + u32(h, 8) if u32(h, 4) == 3 else 16 + u32(h, 8) + u32(h, 12)
    z = r_zip(r, off + k) if k < MB and r.read(off + k, 4) == b"PK\3\4" else None
    return Hit(k + z.size, "crx") if z else None


# ------------------------------------------------- fonts, programs, system
def _sfnt_end(r, off, at):
    h = r.read(off + at, 12)
    n = u16(h, 4, True)
    t = r.read(off + at + 12, 16 * n)
    if not 4 <= n <= 64 or len(t) < 16 * n:
        return None
    end, tags = 0, set()
    for i in range(n):
        tag, _, o, ln = struct.unpack_from(">4sIII", t, 16 * i)
        if not _printable(tag) or o + ln > 128 * MB:
            return None
        tags.add(tag)
        end = max(end, o + ln)
    return end if {b"head", b"maxp"} & tags and b"name" in tags | ({b"name"} if at else set()) else None


def r_font(r, off):
    e = _sfnt_end(r, off, 0)
    return Hit(e + -e % 4, "otf" if r.read(off, 4) == b"OTTO" else "ttf") if e else None


def r_ttc(r, off):
    n = u32(r.read(off + 8, 4), 0, True)
    ends = [_sfnt_end(r, off, u32(r.read(off + 12 + 4 * i, 4), 0, True)) for i in range(n)] if 0 < n < 64 else []
    return Hit(max(ends) + -max(ends) % 4, "ttc") if ends and all(ends) else None


def r_elf(r, off):
    h = r.read(off, 64)
    be, w = h[5] == 2, h[4] == 2
    if h[4] not in (1, 2) or h[5] not in (1, 2) or h[6] != 1:
        return None
    typ = u16(h, 16, be)
    po, so = (u64(h, 32, be), u64(h, 40, be)) if w else (u32(h, 28, be), u32(h, 32, be))
    pe, pn, se, sn = (u16(h, o, be) for o in ((54, 56, 58, 60) if w else (42, 44, 46, 48)))
    end = so + se * sn
    ph = r.read(off + po, pe * pn)
    for i in range(0, len(ph) - pe + 1, pe or 1):
        a, b = (u64(ph, i + 8, be), u64(ph, i + 32, be)) if w else (u32(ph, i + 4, be), u32(ph, i + 16, be))
        end = max(end, a + b)
    sh = r.read(off + so, se * sn)
    for i in range(0, len(sh) - se + 1, se or 1):
        a, b = (u64(sh, i + 24, be), u64(sh, i + 32, be)) if w else (u32(sh, i + 16, be), u32(sh, i + 20, be))
        if u32(sh, i + 4, be) != 8 and a + b < 4 * GB:             # 8: takes no space in the file
            end = max(end, a + b)
    return Hit(end, "so" if typ == 3 else "o" if typ == 1 else "elf") if 64 < end < 4 * GB else None


def r_macho(r, off):
    w = r.read(off, 1) == b"\xcf"
    h = r.read(off, 32)
    n, sz, pos, end = u32(h, 16), u32(h, 20), 32 if w else 28, 0
    if n > 1000 or sz > MB:
        return None
    for _ in range(n):
        c = r.read(off + pos, 72)
        if len(c) < 56 or u32(c, 4) < 8:
            return None
        if u32(c, 0) == 0x19:
            end = max(end, u64(c, 40) + u64(c, 48))
        elif u32(c, 0) == 1:
            end = max(end, u32(c, 32) + u32(c, 36))
        pos += u32(c, 4)
    return Hit(end, "dylib" if u32(h, 12) == 6 else "macho") if end else None


def r_wasm(r, off):
    pos, n = off + 8, 0
    while pos < off + 1 * GB:
        h = r.read(pos, 6)
        if len(h) < 2 or h[0] > 13 or (n and h[0] == 0 and h[1] == 0):
            break
        v = k = 0
        while k < 5 and k + 1 < len(h):
            v |= (h[k + 1] & 127) << 7 * k
            k += 1
            if not h[k] & 128:
                break
        if pos + 1 + k + v > r.size:
            break
        pos += 1 + k + v
        n += 1
    return Hit(pos - off, "wasm") if n >= 2 else None


def r_evtx(r, off):
    return Hit(4096 + 65536 * u16(r.read(off + 42, 2), 0), "evtx")


def r_pcap(r, off):
    be = r.read(off, 1) == b"\xa1"
    pos, n = off + 24, 0
    while pos < off + 16 * GB:
        h = r.read(pos, 16)
        if len(h) < 16:
            break
        a, b = u32(h, 8, be), u32(h, 12, be)
        if not 0 < a <= b or b > 262144 * 4 or pos + 16 + a > r.size:
            break
        pos += 16 + a
        n += 1
    return Hit(pos - off, "pcap") if n else None


def r_pcapng(r, off):
    be, pos, n = r.read(off + 8, 1) == b"\x1a", off, 0
    while pos < off + 16 * GB:
        h = r.read(pos, 8)
        s = u32(h, 4, be) if len(h) == 8 else 0
        if s < 12 or s % 4 or s > 64 * MB or u32(r.read(pos + s - 4, 4).ljust(4, b"\0"), 0, be) != s:
            break
        pos += s
        n += 1
    return Hit(pos - off, "pcapng") if n >= 2 else None


# ---------------------------------------------------- PlayStation (PS Vita)
def r_sfo(r, off):
    h = r.read(off, 20)
    data, n = u32(h, 12), u32(h, 16)
    if u32(h, 8) != 20 + 16 * n or not 0 < n < 256 or data > 64 * 1024:
        return None
    t = r.read(off + 20, 16 * n)
    return Hit(data + max(u32(t, 16 * i + 12) + u32(t, 16 * i + 8) for i in range(n)), "sfo")


def _m(o, b):
    return [(o, b)]


S = Signature
MORE: list[Signature] = [
    # pictures
    S("ico", "Icon / cursor", _m(0, b"\0\0\1\0"), r_ico, 32 * MB, ("ico", "cur"), [_m(0, b"\0\0\2\0")]),
    S("icns", "Mac icon", _m(0, b"icns"), _sized("icns", 4, ">I", high=64 * MB, check=lambda h: _printable(h[8:12])), 64 * MB, ("icns",)),
    S("jp2", "JPEG 2000 / JPEG XL", _m(0, b"\0\0\0\x0cjP  \r\n\x87\n"), r_jp2, 1 * GB, ("jp2", "jxl"),
      [_m(0, b"\0\0\0\x0cJXL \r\n\x87\n")]),
    S("j2k", "JPEG 2000 codestream", _m(0, b"\xff\x4f\xff\x51"), r_j2k, 1 * GB, ("j2k",)),
    S("raf", "Fujifilm RAW", _m(0, b"FUJIFILMCCD-RAW "), r_raf, 1 * GB, ("raf",)),
    S("orf", "Olympus RAW", _m(0, b"IIRO"), r_orf, 512 * MB, ("orf",), [_m(0, b"IIRS"), _m(0, b"MMOR")]),
    S("rw2", "Panasonic RAW", _m(0, b"IIU\0"), r_rw2, 512 * MB, ("rw2",)),
    S("x3f", "Sigma RAW", _m(0, b"FOVb"), r_x3f, 256 * MB, ("x3f",)),
    S("exr", "OpenEXR", _m(0, b"\x76\x2f\x31\x01"), r_exr, 4 * GB, ("exr",)),
    S("dds", "DirectDraw texture", _m(0, b"DDS \x7c\0\0\0"), r_dds, 1 * GB, ("dds",)),
    S("xcf", "GIMP picture", _m(0, b"gimp xcf "), r_xcf, 16 * GB, ("xcf",)),
    S("eps", "PostScript / EPS", _m(0, b"%!PS"), r_eps, 512 * MB, ("eps", "ps")),
    S("epsb", "EPS with preview", _m(0, b"\xc5\xd0\xd3\xc6"), r_epsbin, 512 * MB, ("eps",)),
    S("emf", "Windows metafile", [(0, b"\1\0\0\0"), (40, b" EMF")], _sized("emf", 48, "<I", high=512 * MB), 512 * MB, ("emf", "wmf"), ),
    S("wmf", "Windows metafile (WMF)", _m(0, b"\xd7\xcd\xc6\x9a\0\0"), r_wmf, 512 * MB, ("wmf",)),
    S("qoi", "QOI image", _m(0, b"qoif"), r_qoi, 512 * MB, ("qoi",)),
    S("dcm", "DICOM medical image", _m(128, b"DICM"), r_dicom, 4 * GB, ("dcm",)),
    S("fits", "FITS astronomy image", _m(0, b"SIMPLE  =                    T"), r_fits, 16 * GB, ("fits",)),
    # video
    S("mov", "QuickTime (old) / BRAW", _m(4, b"moov"), r_mov, 64 * GB, ("mov", "braw"), [_m(4, b"mdat"), _m(4, b"wide")]),
    S("rm", "RealMedia", _m(0, b".RMF\0\0\0"), r_rm, 16 * GB, ("rm", "ra")),
    S("ivf", "IVF video", _m(0, b"DKIF\0\0"), r_ivf, 16 * GB, ("ivf",)),
    S("dv", "DV camcorder video", _m(0, b"\x1f\x07\0"), r_dv, 64 * GB, ("dv",)),
    S("swf", "Flash animation", _m(0, b"FWS"), r_swf, 512 * MB, ("swf",), [_m(0, b"CWS")]),
    S("bik", "Bink video", _m(0, b"BIKi"), _sized("bik", 4, "<I", 8, 1024), 8 * GB, ("bik",)),
    S("r3d", "RED camera", _m(4, b"RED1"), r_r3d, 64 * GB, ("r3d",), [_m(4, b"RED2")]),
    # sound
    S("flac", "FLAC audio", _m(0, b"fLaC"), r_flac, 4 * GB, ("flac",)),
    S("mp3raw", "MP3 without tags", _m(0, b"\xff\xfb"), _frames("mp3", _mp3_frame_len, 24, tags=True), 1 * GB, ("mp3",),
      [_m(0, b"\xff\xfa"), _m(0, b"\xff\xf3"), _m(0, b"\xff\xf2")]),
    S("aac", "AAC audio", _m(0, b"\xff\xf1"), _frames("aac", _adts_len, 24, tags=True), 1 * GB, ("aac",), [_m(0, b"\xff\xf9")]),
    S("ac3", "Dolby Digital", _m(0, b"\x0b\x77"), _frames("ac3", _ac3_len, 24), 4 * GB, ("ac3",)),
    S("dts", "DTS audio", _m(0, b"\x7f\xfe\x80\x01"), _frames("dts", _dts_len, 24), 8 * GB, ("dts",)),
    S("amr", "AMR voice recording", _m(0, b"#!AMR\n"),
      _frames("amr", _amr_len([13, 14, 16, 18, 20, 21, 27, 32, 6, 0, 0, 0, 0, 0, 0, 1]), 2, head=6), 256 * MB, ("amr",)),
    S("awb", "AMR-WB voice recording", _m(0, b"#!AMR-WB\n"),
      _frames("awb", _amr_len([18, 24, 33, 37, 41, 47, 51, 59, 61, 6, 0, 0, 0, 0, 1, 1]), 2, head=9), 256 * MB, ("awb",)),
    S("mid", "MIDI music", _m(0, b"MThd\0\0\0\6"), r_midi, 64 * MB, ("mid",)),
    S("ape", "Monkey's Audio", _m(0, b"MAC "), r_ape, 4 * GB, ("ape",)),
    S("wv", "WavPack", _m(0, b"wvpk"), r_wv, 4 * GB, ("wv",)),
    S("tta", "True Audio", _m(0, b"TTA1"), r_tta, 4 * GB, ("tta",)),
    S("au", "Sun audio", _m(0, b".snd\0\0"), r_au, 4 * GB, ("au",)),
    S("caf", "Apple CAF audio", _m(0, b"caff\0\1"), r_caf, 16 * GB, ("caf",)),
    S("w64", "Wave64 / RF64", _m(0, bytes.fromhex("726966662E91CF11A5D628DB04C10000")), _sized("w64", 16, "<Q", high=64 * GB),
      64 * GB, ("w64",)),
    S("rf64", "RF64 / BW64 studio WAV", [(0, b"RF64"), (8, b"WAVEds64")], _sized("wav", 20, "<Q", 8, high=64 * GB), 64 * GB, ("wav",),
      [[(0, b"BW64"), (8, b"WAVEds64")]]),
    S("dsf", "DSD audio", _m(0, b"DSD \x1c\0\0\0"), _sized("dsf", 12, "<Q", high=16 * GB), 16 * GB, ("dsf",)),
    S("dff", "DSDIFF audio", [(0, b"FRM8"), (12, b"DSD ")], _sized("dff", 4, ">Q", 12, high=16 * GB), 16 * GB, ("dff",)),
    # documents and drawings
    S("html", "Web page", _m(0, b"<!DOCTYPE"), _text("html", b"</html>"), 64 * MB, ("html",),
      [_m(0, b"<!doctype"), _m(0, b"<html"), _m(0, b"<HTML")]),
    S("xml", "XML / SVG / GPX / KML / FB2", _m(0, b"<?xml"), r_xml, 512 * MB, ("xml", "svg", "gpx", "kml", "fb2"),
      [_m(0, b"\xef\xbb\xbf<?xml"), _m(0, b"<svg")]),
    S("mobi", "Kindle / Mobipocket", _m(60, b"BOOKMOBI"), r_mobi, 1 * GB, ("mobi",), [_m(60, b"TEXtREAd")]),
    S("djvu", "DjVu", _m(0, b"AT&TFORM"), _sized("djvu", 8, ">I", 12, high=2 * GB), 2 * GB, ("djvu",)),
    S("chm", "Windows help", _m(0, b"ITSF\3\0\0\0"), r_chm, 4 * GB, ("chm",)),
    S("one", "OneNote", _m(0, bytes.fromhex("E4525C7B8CD8A74DAEB15378D02996D3")), _open("one", 256 * MB), 256 * MB, ("one",)),
    S("indd", "InDesign", _m(0, bytes.fromhex("0606EDF5D81D46E5BD31EFE7FE74B71D")), _open("indd", 2 * GB), 2 * GB, ("indd",)),
    S("wpd", "WordPerfect", _m(0, b"\xffWPC"), _open("wpd", 32 * MB), 32 * MB, ("wpd",)),
    S("dwg", "AutoCAD DWG", _m(0, b"AC10"), lambda r, o: _open("dwg", 256 * MB)(r, o) if r.read(o + 4, 2).isdigit() and
      not any(r.read(o + 6, 5)) else None, 256 * MB, ("dwg",)),
    S("dxf", "AutoCAD DXF", _m(0, b"  0\r\nSECTION"), r_dxf, 512 * MB, ("dxf",), [_m(0, b"  0\nSECTION"), _m(0, b"0\r\nSECTION"),
                                                                              _m(0, b"0\nSECTION")]),
    S("step", "STEP 3D model", _m(0, b"ISO-10303-21;"), _text("step", b"END-ISO-10303-21;", limit=1 * GB), 1 * GB, ("step",)),
    S("stl", "STL 3D model (text)", _m(0, b"solid "), r_stl, 1 * GB, ("stl",)),
    S("glb", "glTF 3D model", _m(0, b"glTF\2\0\0\0"), _sized("glb", 8, "<I", high=4 * GB), 4 * GB, ("glb",)),
    S("fbx", "FBX 3D model", _m(0, b"Kaydara FBX Binary  \0"), r_fbx, 4 * GB, ("fbx",)),
    S("blend", "Blender", _m(0, b"BLENDER"), r_blend, 16 * GB, ("blend",)),
    S("skp", "SketchUp", _m(0, b"\xff\xfe\xff\x0eS\0k\0e\0t\0c\0h\0U\0p\0"), _open("skp", 1 * GB), 1 * GB, ("skp",)),
    S("pem", "Keys and certificates", _m(0, b"-----BEGIN "), _text("pem", b"-----", limit=1 * MB), 1 * MB, ("pem",)),
    # mail, contacts, calendars, databases
    S("eml", "E-mail (EML / MBOX)", _m(0, b"Return-Path:"), r_mail, 4 * GB, ("eml", "mbox"),
      [_m(0, x) for x in (b"Received:", b"From: ", b"From ", b"Delivered-To:", b"Message-I", b"MIME-Version:", b"Date: ", b"Subject: ",
                          b"To: ", b"X-")]),
    S("vcf", "Contacts (vCard)", _m(0, b"BEGIN:VCARD"), _text("vcf", b"END:VCARD"), 64 * MB, ("vcf",)),
    S("ics", "Calendar", _m(0, b"BEGIN:VCALENDAR"), _text("ics", b"END:VCALENDAR"), 64 * MB, ("ics",)),
    S("dbx", "Outlook Express", _m(0, b"\xcf\xad\x12\xfe"), _sized("dbx", 0x7C, "<I"), 4 * GB, ("dbx",)),
    S("mdb", "Microsoft Access", _m(4, b"Standard Jet DB\0"), _open("mdb", 2 * GB), 2 * GB, ("mdb", "accdb")),
    S("accdb", "Microsoft Access 2007+", _m(4, b"Standard ACE DB\0"), _open("accdb", 2 * GB), 2 * GB, ("accdb",)),
    S("kdbx", "KeePass passwords", _m(0, b"\x03\xd9\xa2\x9a\x67\xfb\x4b\xb5"), _open("kdbx", 64 * MB), 64 * MB, ("kdbx",)),
    # archives
    S("tar", "TAR archive", _m(257, b"ustar"), r_tar, 64 * GB, ("tar",)),
    S("bz2", "BZip2 archive", [(0, b"BZh"), (4, b"1AY&SY")], _unpack("bz2", bz2.BZ2Decompressor), 2 * GB, ("bz2",)),
    S("xz", "XZ archive", _m(0, b"\xfd7zXZ\0"), _unpack("xz", lambda: lzma.LZMADecompressor(lzma.FORMAT_XZ)), 2 * GB, ("xz",)),
    S("zst", "Zstandard archive", _m(0, b"\x28\xb5\x2f\xfd"), r_zst, 64 * GB, ("zst",)),
    S("lz4", "LZ4 archive", _m(0, b"\x04\x22\x4d\x18"), r_lz4, 64 * GB, ("lz4",)),
    S("cab", "Windows CAB", _m(0, b"MSCF\0\0\0\0"), _sized("cab", 8, "<I", high=2 * GB), 2 * GB, ("cab",)),
    S("iso", "CD/DVD image", _m(0, b"\1CD001\1\0"), r_iso, 64 * GB, ("iso",)),
    S("ar", "Debian package / library", _m(0, b"!<arch>\n"), r_ar, 8 * GB, ("deb", "a")),
    S("rpm", "RPM package", _m(0, b"\xed\xab\xee\xdb"), r_rpm, 8 * GB, ("rpm",)),
    S("cpio", "CPIO archive", _m(0, b"070701"), r_cpio, 16 * GB, ("cpio",), [_m(0, b"070702")]),
    S("wim", "Windows image", _m(0, b"MSWIM\0\0\0"), r_wim, 64 * GB, ("wim",)),
    S("crx", "Chrome extension", _m(0, b"Cr24"), r_crx, 1 * GB, ("crx",)),
    # PlayStation
    S("pkg", "PlayStation package (PS Vita)", _m(0, b"\x7fPKG"), _sized("pkg", 0x18, ">Q", high=64 * GB), 64 * GB, ("pkg",)),
    S("sfo", "PlayStation game info", _m(0, b"\0PSF\1\1\0\0"), r_sfo, 1 * MB, ("sfo",)),
    S("pbp", "PSP game", _m(0, b"\0PBP\0\0\1\0"), _open("pbp", 2 * GB), 2 * GB, ("pbp",)),
    # fonts, programs, system files (hidden in the results until switched on)
    S("font", "Font (TTF / OTF)", _m(0, b"\0\1\0\0\0"), r_font, 128 * MB, ("ttf", "otf"), [_m(0, b"OTTO"), _m(0, b"true\0")]),
    S("ttc", "Font collection", _m(0, b"ttcf"), r_ttc, 256 * MB, ("ttc",)),
    S("woff", "Web font", _m(0, b"wOFF"), _sized("woff", 8, ">I", high=64 * MB), 64 * MB, ("woff",)),
    S("woff2", "Web font 2", _m(0, b"wOF2"), _sized("woff2", 8, ">I", high=64 * MB), 64 * MB, ("woff2",)),
    S("elf", "Linux / Android program", _m(0, b"\x7fELF"), r_elf, 4 * GB, ("elf", "so")),
    S("macho", "Mac program", _m(0, b"\xcf\xfa\xed\xfe"), r_macho, 4 * GB, ("macho", "dylib"), [_m(0, b"\xce\xfa\xed\xfe")]),
    S("dex", "Android code", _m(0, b"dex\n0"), _sized("dex", 32, "<I", high=256 * MB), 256 * MB, ("dex",)),
    S("wasm", "WebAssembly", _m(0, b"\0asm\1\0\0\0"), r_wasm, 1 * GB, ("wasm",)),
    S("evtx", "Windows event log", _m(0, b"ElfFile\0"), r_evtx, 4 * GB, ("evtx",)),
    S("regf", "Windows registry", _m(0, b"regf"), _sized("hve", 40, "<I", 4096, 8192, 1 * GB), 1 * GB, ("hve",)),
    S("pcap", "Network capture", _m(0, b"\xd4\xc3\xb2\xa1\2\0\4\0"), r_pcap, 16 * GB, ("pcap",), [_m(0, b"\xa1\xb2\xc3\xd4\0\2\0\4")]),
    S("pcapng", "Network capture (NG)", [(0, b"\n\r\r\n"), (8, b"\x4d\x3c\x2b\x1a")], r_pcapng, 16 * GB, ("pcapng",),
      [[(0, b"\n\r\r\n"), (8, b"\x1a\x2b\x3c\x4d")]]),
]

MORE_GROUPS = {
    "Photo": "jp2 j2k raf orf rw2 x3f exr dds xcf eps epsb emf wmf qoi dcm fits xml",
    "Video": "mov rm ivf dv swf bik r3d", "Audio": "flac mp3raw aac ac3 dts amr awb mid ape wv tta au caf w64 rf64 dsf dff rm",
    "Document": "html xml mobi djvu chm one indd wpd dwg dxf step stl glb fbx blend skp pem eps",
    "Archive": "tar bz2 xz zst lz4 cab iso ar rpm cpio wim crx pkg pbp", "Email": "eml vcf ics dbx",
    "Database": "mdb accdb kdbx", "Program": "ico icns sfo font ttc woff woff2 elf macho dex wasm evtx regf pcap pcapng ole"}
