"""Rebuild MP4/MOV recordings that were never closed (no "moov" index).

When a camera loses power, or is stopped too quickly, the file holds all pictures and
sound ("mdat") but not the index that says where each one is. This module finds them
again:

  1. Video: H.264/H.265 pictures carry their own length and header. Every header is
     parsed with the stream's real parameter sets, so sound that happens to look like
     a picture is rejected. ProRes frames have an unmistakable marker.
  2. Sound: whatever lies between the pictures. PCM is copied as it is; AAC frames have
     no length, so each piece is handed to FFmpeg's decoder, which finds the borders.
  3. A new index is written. Picture order (B-frames) comes from the slice headers.

The parameter sets come from the broken file itself when the camera repeats them there,
otherwise from a *sample*: any good video from the same device with the same settings.
"""
from __future__ import annotations

import mmap
import os
import re
import struct
from dataclasses import dataclass, field

MAX_NAL = 12 << 20
CONTAINER = {b"trak", b"mdia", b"minf", b"stbl", b"moov", b"edts"}
PCM = {b"sowt", b"twos", b"lpcm", b"in24", b"in32", b"raw ", b"ipcm", b"fl32"}


class Cancelled(Exception):
    pass


# ------------------------------------------------------------------- boxes
def boxes(data, start: int, end: int):
    """(type, box start, content start, content end) of each box."""
    p = start
    while p + 8 <= end:
        sz, typ = struct.unpack_from(">I4s", data, p)
        hdr = 8
        if sz == 1 and p + 16 <= end:
            sz, hdr = struct.unpack_from(">Q", data, p + 8)[0], 16
        elif sz == 0:
            sz = end - p
        if sz < hdr:
            return
        yield typ, p, p + hdr, min(p + sz, end)
        p += sz


def find(data, start, end, want, depth=0):
    for t, _, s, e in boxes(data, start, end):
        if t == want:
            yield s, e
        elif t in CONTAINER and depth < 6:
            yield from find(data, s, e, want, depth + 1)


@dataclass
class Track:
    kind: str                # "vide" / "soun" / other
    codec: bytes             # sample entry type: avc1, hvc1, mp4a, sowt...
    entry: bytes             # the whole sample entry box
    timescale: int = 0
    delta: int = 0           # usual duration of one sample
    matrix: bytes = b""      # rotation
    width: int = 0
    height: int = 0
    skip: int = 0            # samples to drop at the start (encoder delay)


@dataclass
class Codec:
    name: str                # h264 / hevc / prores
    nls: int = 4             # bytes in a NAL length
    params: list = field(default_factory=list)
    sps: dict = field(default_factory=dict)
    pps: dict = field(default_factory=dict)


def read_tracks(path: str) -> list[Track]:
    """Tracks of a working file. Reads only the index, not the whole video."""
    with open(path, "rb") as fh:
        size, p, moov = os.path.getsize(path), 0, None
        while p + 8 <= size:
            fh.seek(p)
            h = fh.read(16)
            sz, t = struct.unpack_from(">I4s", h)
            if sz == 1 and len(h) == 16:
                sz = struct.unpack_from(">Q", h, 8)[0]
            elif sz == 0:
                sz = size - p
            if t == b"moov":
                fh.seek(p)
                moov = fh.read(min(sz, 256 << 20))
                break
            if sz < 8:
                break
            p += sz
    if not moov:
        raise ValueError("The sample video has no index either. Choose a sample that plays.")
    out = []
    for s, e in find(moov, 0, len(moov), b"trak"):
        hd = next(find(moov, s, e, b"hdlr"), None)
        stsd = next(find(moov, s, e, b"stsd"), None)
        if not hd or not stsd or stsd[1] - stsd[0] < 16:
            continue
        esz, etyp = struct.unpack_from(">I4s", moov, stsd[0] + 8)
        t = Track(moov[hd[0] + 8:hd[0] + 12].decode("latin-1"), etyp,
                  moov[stsd[0] + 8:stsd[0] + 8 + esz])
        md = next(find(moov, s, e, b"mdhd"), None)
        if md:
            t.timescale = struct.unpack_from(">I", moov, md[0] + (20 if moov[md[0]] else 12))[0]
        st = next(find(moov, s, e, b"stts"), None)
        if st:
            n = struct.unpack_from(">I", moov, st[0] + 4)[0]
            rows = [struct.unpack_from(">II", moov, st[0] + 8 + 8 * i) for i in range(min(n, 200000))]
            cnt = sum(c for c, _ in rows)
            if cnt:                   # phones record with a varying rate: use the average
                t.delta = max(1, round(sum(c * d for c, d in rows) / cnt))
        tk = next(find(moov, s, e, b"tkhd"), None)
        if tk:
            t.matrix = moov[tk[1] - 44:tk[1] - 8]
            t.width, t.height = (x >> 16 for x in struct.unpack_from(">II", moov, tk[1] - 8))
        el = next(find(moov, s, e, b"elst"), None)
        if el:
            v, n = moov[el[0]], struct.unpack_from(">I", moov, el[0] + 4)[0]
            for i in range(min(n, 4)):
                mt = struct.unpack_from(">q" if v else ">i", moov, el[0] + 8 + i * (20 if v else 12) + (8 if v else 4))[0]
                if mt >= 0:
                    t.skip = mt
                    break
        out.append(t)
    return out


def codec_of(track: Track) -> Codec:
    d = track.entry
    if track.codec[:3] in (b"apc", b"ap4"):
        return Codec("prores")
    for ct, _, s, e in boxes(d, 86, len(d)):
        c, ps = d[s:e], []
        if ct == b"avcC":
            p = 6
            for _ in range(c[5] & 0x1F):
                ln = struct.unpack_from(">H", c, p)[0]
                ps.append(c[p + 2:p + 2 + ln])
                p += 2 + ln
            n = c[p]
            p += 1
            for _ in range(n):
                ln = struct.unpack_from(">H", c, p)[0]
                ps.append(c[p + 2:p + 2 + ln])
                p += 2 + ln
            return with_params(Codec("h264", (c[4] & 3) + 1), ps)
        if ct == b"hvcC":
            p = 23
            for _ in range(c[22]):
                n = struct.unpack_from(">H", c, p + 1)[0]
                p += 3
                for _ in range(n):
                    ln = struct.unpack_from(">H", c, p)[0]
                    ps.append(c[p + 2:p + 2 + ln])
                    p += 2 + ln
            return with_params(Codec("hevc", (c[21] & 3) + 1), ps)
    raise ValueError(f"Unsupported video format in the sample ({track.codec.decode('latin-1')}).")


# ---------------------------------------------------------------- bit parsing
class Bits:
    def __init__(self, nal: bytes):
        d = nal.replace(b"\0\0\3", b"\0\0")
        self.v, self.n, self.p = int.from_bytes(d, "big"), len(d) * 8, 0

    def u(self, k: int) -> int:
        if self.p + k > self.n:
            raise ValueError("end of data")
        self.p += k
        return (self.v >> (self.n - self.p)) & ((1 << k) - 1)

    def ue(self) -> int:
        z = 0
        while not self.u(1):
            z += 1
            if z > 31:
                raise ValueError("bad code")
        return (1 << z) - 1 + (self.u(z) if z else 0)

    def se(self) -> int:
        k = self.ue()
        return (k + 1) // 2 if k & 1 else -(k // 2)


def _h264_sps(nal):
    b = Bits(nal[1:])
    prof = b.u(8)
    b.u(16)
    sid, planes = b.ue(), 0
    if prof in (100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135):
        chroma = b.ue()
        if chroma == 3:
            planes = b.u(1)
        b.ue()
        b.ue()
        b.u(1)
        if b.u(1):
            for i in range(8 if chroma != 3 else 12):
                if b.u(1):
                    last = nxt = 8
                    for _ in range(16 if i < 6 else 64):
                        if nxt:
                            nxt = (last + b.se()) & 255
                        last = nxt or last
    fn = b.ue() + 4
    poc, lsb = b.ue(), 0
    if poc == 0:
        lsb = b.ue() + 4
    elif poc == 1:
        b.u(1)
        b.se()
        b.se()
        for _ in range(b.ue()):
            b.se()
    b.ue()
    b.u(1)
    b.ue()
    b.ue()
    out = {"fn": fn, "poc": poc, "lsb": lsb, "planes": planes, "progressive": b.u(1)}
    try:                                       # pictures per second, if the camera noted it
        if not out["progressive"]:
            b.u(1)
        b.u(1)
        if b.u(1):
            for _ in range(4):
                b.ue()
        if b.u(1):
            if b.u(1) and b.u(8) == 255:
                b.u(32)
            if b.u(1):
                b.u(1)
            if b.u(1):
                b.u(4)
                if b.u(1):
                    b.u(24)
            if b.u(1):
                b.ue(), b.ue()
            if b.u(1):
                units, scale = b.u(32), b.u(32)
                out["rate"] = (scale, units * 2)
    except ValueError:
        pass
    return sid, out


def _hevc_sps(nal):
    b = Bits(nal[2:])
    b.u(4)
    sub = b.u(3)
    b.u(1)
    ptl = b.u(96)
    present = [(b.u(1), b.u(1)) for _ in range(sub)]
    if sub:
        b.u(2 * (8 - sub))
    for prof, lev in present:
        b.u(88 * prof + 8 * lev)
    sid, chroma, planes = b.ue(), b.ue(), 0
    if chroma == 3:
        planes = b.u(1)
    w, h = b.ue(), b.ue()
    if b.u(1):
        for _ in range(4):
            b.ue()
    dl, dc, lsb = b.ue(), b.ue(), b.ue() + 4
    for _ in range(0 if b.u(1) else sub, sub + 1):
        b.ue(), b.ue(), b.ue()
    return sid, {"lsb": lsb, "planes": planes, "ptl": ptl, "chroma": chroma, "dl": dl, "dc": dc,
                 "w": w, "h": h, "sub": sub}


def with_params(c: Codec, nals) -> Codec:
    for n in nals:
        try:
            if c.name == "h264":
                if n[0] & 31 == 7:
                    k, v = _h264_sps(n)
                    c.sps[k] = v
                elif n[0] & 31 == 8:
                    b = Bits(n[1:])
                    k = b.ue()
                    c.pps[k] = (b.ue(),)
            else:
                t = n[0] >> 1 & 63
                if t == 33:
                    k, v = _hevc_sps(n)
                    c.sps[k] = v
                elif t == 34:
                    b = Bits(n[2:])
                    k = b.ue()
                    c.pps[k] = (b.ue(), b.u(1), b.u(1), b.u(3))   # sps, dependent, output flag, extra
        except (ValueError, IndexError):
            continue
        c.params.append(n)
    if not c.sps or not c.pps:
        raise ValueError("The video settings could not be read.")
    return c


@dataclass
class Slice:
    first: bool              # starts a new picture
    idr: bool                # picture order restarts here
    key: bool
    poc: int
    lsb: int                 # bits in poc
    fn: int = 0
    fnmod: int = 1
    field2: bool = False     # second field of an interlaced picture
    ref: bool = True


def parse_slice(c: Codec, h: bytes) -> Slice | None:
    """Parse a slice header; None if it cannot belong to this stream."""
    try:
        if c.name == "h264":
            t = h[0] & 31
            b = Bits(h[1:])
            first, st = b.ue(), b.ue()
            if st > 9 or first > 140000 or (t == 5 and st % 5 not in (2, 4)):
                return None
            pps = c.pps.get(b.ue())
            s = c.sps.get(pps[0]) if pps else None
            if not s:
                return None
            if s["planes"]:
                b.u(2)
            fn, bottom, fld = b.u(s["fn"]), 0, 0
            if not s["progressive"]:
                fld = b.u(1)
                bottom = b.u(1) if fld else 0
            if t == 5 and (fn or b.ue() > 65535):
                return None
            poc = b.u(s["lsb"]) if s["poc"] == 0 else -1
            return Slice(first == 0, t == 5, t == 5, poc, s["lsb"], fn, 1 << s["fn"],
                         bool(fld and bottom), bool(h[0] & 0x60))
        t = h[0] >> 1 & 63
        b = Bits(h[2:])
        first = b.u(1)
        if 16 <= t <= 23:
            b.u(1)
        pps = c.pps.get(b.ue())
        s = c.sps.get(pps[0]) if pps else None
        if not s:
            return None
        if not first:
            return Slice(False, False, False, -1, s["lsb"])
        b.u(pps[3])
        if b.ue() > 2:
            return None
        if pps[2]:
            b.u(1)
        if s["planes"]:
            b.u(2)
        idr = t in (19, 20)
        return Slice(True, idr, 16 <= t <= 23, 0 if idr else b.u(s["lsb"]), s["lsb"])
    except (ValueError, IndexError):
        return None


# ---------------------------------------------------------------- the search
@dataclass
class Frame:
    parts: list              # [(offset, length)] in the broken file
    key: bool
    idr: bool
    poc: int
    lsb: int


def _nal_ok(c: Codec, mm, p, end, strict):
    """(type, length, slice) for a NAL whose length field is at p, else None."""
    q = p + c.nls
    if q + 3 > end:
        return None
    ln = int.from_bytes(mm[p:q], "big")
    if not 2 <= ln <= MAX_NAL or q + ln > end:
        return None
    b0, b1 = mm[q], mm[q + 1]
    if b0 & 0x80:
        return None
    sl = None
    if c.name == "h264":
        t = b0 & 31
        if t in (1, 5):
            if t == 5 and not b0 & 0x60:
                return None
            sl = parse_slice(c, mm[q:q + min(ln, 40)])
            if not sl:
                return None
        elif t == 9:
            if ln != 2:
                return None
        elif t not in (6, 7, 8, 12) or (t in (7, 8) and ln > 1024) or (t == 6 and ln > 1 << 18):
            return None
    else:
        t = b0 >> 1 & 63
        if b0 & 1 or b1 >> 3 or not b1 & 7:
            return None
        if t <= 9 or 16 <= t <= 21:
            sl = parse_slice(c, mm[q:q + min(ln, 40)])
            if not sl:
                return None
        elif t not in (32, 33, 34, 35, 38, 39, 40, 62, 63) or (t < 35 and ln > 4096):
            return None
    if mm[q + ln - 1] == 0 and strict:
        return None
    # Encoders never produce these byte runs inside a NAL; wrong lengths nearly always do.
    if strict and any(mm.find(x, q, q + ln) != -1 for x in (b"\0\0\0", b"\0\0\1", b"\0\0\2")):
        return None
    return t, ln, sl


def _is_vcl(c, t):
    return t in (1, 5) if c.name == "h264" else t < 32


def _chain_ok(c, mm, p, end, strict, last_fn, relaxed):
    """Does a new picture start at p (possibly after its headers)?"""
    for _ in range(12):
        r = _nal_ok(c, mm, p, end, strict)
        if not r:
            return False
        t, ln, sl = r
        if _is_vcl(c, t):
            if not sl.first:
                return False
            if c.name == "h264" and not relaxed and last_fn is not None and not sl.idr:
                return (sl.fn - last_fn) % sl.fnmod <= 2
            return True
        p += c.nls + ln
    return False


def _leads_on(c, mm, p, end, strict, pat, biggest):
    """A real picture ends where the next one starts (or shortly before, with sound between).
    Sound that only looks like a picture has a random length and ends nowhere in particular."""
    fn = None
    for _ in range(64):
        r = _nal_ok(c, mm, p, end, strict)
        if not r:
            break
        t, ln, sl = r
        if biggest and ln > 4 * biggest:
            return False
        p += c.nls + ln
        if sl:
            fn = sl.fn
            if _nal_ok(c, mm, p, end, strict):
                return True
            break
    if p >= end - 64:
        return True
    for i, m in enumerate(pat.finditer(mm, p, min(end, p + (64 << 10)))):
        if i > 4000:
            break
        if _chain_ok(c, mm, m.start(), end, strict, fn, False):
            return True
    return False


def _hides_pictures(c, mm, k, end, strict, pat, biggest):
    """Would a picture at k swallow at least two proper pictures that follow each other? Then
    k is only sound: quiet AAC often looks like the start of a picture."""
    r = _nal_ok(c, mm, k, end, strict)
    stop = k + c.nls + r[1]
    for i, m in enumerate(pat.finditer(mm, k + 1, min(stop, k + (64 << 10)))):
        if i > 500:
            break
        p, n = m.start(), 0
        while p < stop and _chain_ok(c, mm, p, end, strict, None, True) and \
                _leads_on(c, mm, p, end, strict, pat, biggest):
            n += 1
            while True:                      # to the end of this picture
                r = _nal_ok(c, mm, p, end, strict)
                if not r:
                    break
                p += c.nls + r[1]
                if r[2]:
                    break
            if n == 2:
                return True
            p = next((x.start() for x in pat.finditer(mm, p, min(end, p + 8192))
                      if _chain_ok(c, mm, x.start(), end, strict, None, True)), end)
    return False


def _start_pattern(c: Codec):
    """Quick filter for places where a length field and a plausible NAL header may be."""
    if c.name == "h264":
        kinds = bytes(b for b in range(128) if b & 31 in (1, 5, 6, 7, 8, 9))
        head = b"[" + b"".join(b"\\x%02x" % b for b in kinds) + b"]"
    else:
        kinds = [*range(10), *range(16, 22), 32, 33, 34, 35, 39]
        head = b"[" + b"".join(b"\\x%02x" % (t << 1) for t in kinds) + b"][\\x01-\\x07]"
    lead = b"." * (c.nls - 1)
    return re.compile(b"\\x00(?=" + lead + head + b")" if c.nls == 4 else b"(?=." + lead + head + b")", re.S)


def scan_nals(c: Codec, mm, start, end, strict=True, cancelled=None, progress=None):
    """Return (frames, gaps): pictures, and the areas between them (sound, metadata)."""
    pat = _start_pattern(c)
    frames, gaps = [], []
    pend = []                 # headers that belong to the next picture
    pos = gap = start
    last_fn = None
    ticks = biggest = 0
    kinds = set()             # picture kinds so far; an unknown one late in a file is suspicious
    kind = (lambda k: mm[k + c.nls]) if c.name == "h264" else (lambda k: mm[k + c.nls + 1] & 7)
    while pos < end:
        ticks += 1
        if not ticks & 255:
            if cancelled and cancelled():
                raise Cancelled
            if progress:
                progress(pos - start, end - start)
        r = _nal_ok(c, mm, pos, end, strict)
        good = False
        if r:
            t, ln, sl = r
            if sl:
                good = sl.first or bool(frames)
            elif c.name == "hevc" and t in (38, 40, 62, 63):
                good = bool(frames)
            else:
                good = _chain_ok(c, mm, pos, end, strict, last_fn, True)
        if good:
            if pos > gap:
                gaps.append((gap, pos - gap, len(frames)))
            part = (pos, c.nls + ln)
            if sl and sl.first and not (sl.field2 and frames and frames[-1].poc >= 0 and not sl.idr
                                        and last_fn == sl.fn):
                frames.append(Frame(pend + [part], sl.key, sl.idr, sl.poc, sl.lsb))
                pend = []
            elif sl or (c.name == "hevc" and t in (38, 40, 62, 63)):
                frames[-1].parts += pend + [part]
                pend = []
            else:
                pend.append(part)
            if sl:
                last_fn = sl.fn if sl.first else last_fn
                biggest = max(biggest, ln)
                kinds.add(kind(pos))
            pos += c.nls + ln
            gap = pos
            continue
        # Sound or damage here: find where the next picture starts.
        if pend:                       # headers without a picture
            pend = []
        q, nxt, maybe = pos, None, None
        while q < end:
            if maybe is not None and q > maybe + (1 << 20):
                break
            relaxed = q - pos > 4 << 20
            stop = min(end, q + (4 << 20))
            for m in pat.finditer(mm, q + 1, stop):
                k = m.start()
                if maybe is not None and k > maybe + (1 << 20):
                    break
                if _chain_ok(c, mm, k, end, strict, last_fn, relaxed):
                    limit = biggest if len(frames) > 9 else 0
                    first = _nal_ok(c, mm, k, end, strict)
                    odd = len(frames) > 60 and first[2] and not first[2].key and kind(k) not in kinds
                    if not odd and _leads_on(c, mm, k, end, strict, pat, limit) and \
                            not _hides_pictures(c, mm, k, end, strict, pat, limit):
                        # A zero at the end of the sound can look like the start of the length field.
                        nxt = next((x for x in (k + 3, k + 2, k + 1)
                                    if _chain_ok(c, mm, x, end, strict, last_fn, relaxed)
                                    and _leads_on(c, mm, x, end, strict, pat, limit)), k)
                        break
                    maybe = k if maybe is None else maybe
            if nxt is not None:
                break
            q = stop - 1 if stop < end else end
            if cancelled and cancelled():
                raise Cancelled
            if progress:
                progress(q - start, end - start)
        nxt = maybe if nxt is None else nxt        # nothing better: the last picture before damage
        pos = nxt if nxt is not None else end
    if pos > gap:
        gaps.append((gap, pos - gap, len(frames)))
    return frames, gaps


def scan_prores(mm, start, end, cancelled=None):
    frames, gaps, pos, gap = [], [], start, start
    while True:
        i = mm.find(b"icpf", pos + 4 if pos == gap and pos + 8 <= end and mm[pos + 4:pos + 8] == b"icpf"
                    else pos, end)
        if i < 4:
            break
        if cancelled and cancelled():
            raise Cancelled
        ln = struct.unpack_from(">I", mm, i - 4)[0]
        if ln < 64 or i - 4 + ln > end or i - 4 < gap:
            pos = i + 4
            continue
        if i - 4 > gap:
            gaps.append((gap, i - 4 - gap, len(frames)))
        frames.append(Frame([(i - 4, ln)], True, True, 0, 0))
        pos = gap = i - 4 + ln
    if end > gap:
        gaps.append((gap, end - gap, len(frames)))
    return frames, gaps


def media_range(mm) -> tuple[int, int, bool]:
    """(start, end, has index) of the raw picture/sound data."""
    size, start, end, moov = len(mm), None, len(mm), False
    prev = 0
    for t, p, s, e in boxes(mm, 0, size):
        if not re.fullmatch(rb"[A-Za-z0-9 \xa9]{4}", t):
            break
        if t == b"mdat" and (start is None or e - s > end - start):
            start, end = s, e
            prev = e
        elif t == b"moov":
            moov = True
    if start is None:
        i = mm.find(b"mdat", 0, min(size, 64 << 20))
        return (i + 4 if i >= 4 else 0), size, moov
    if prev < size:      # a placeholder length: does a real box follow?
        nx = mm[prev + 4:prev + 8]
        if nx not in (b"moov", b"free", b"skip", b"uuid", b"mdat", b"wide", b"udta", b"meta", b"mfra"):
            end = size
    return start, end, moov


def inband_codec(mm, start, end) -> Codec | None:
    """Parameter sets stored inside the recording itself (GoPro, dashcams, drones...)."""
    lim = min(end, start + (64 << 20))
    for name, pat in (("h264", rb"\x00\x00\x00[\x08-\xff]\x67[\x42\x4d\x58\x64\x6e\x7a\xf4]"),
                      ("hevc", rb"\x00\x00\x00[\x10-\xff]\x40\x01")):
        for m in re.compile(pat, re.S).finditer(mm, start, lim):
            p, nals = m.start(), []
            for _ in range(8):
                ln = int.from_bytes(mm[p:p + 4], "big")
                if not 2 <= ln < 4096 or p + 4 + ln > end:
                    break
                n = mm[p + 4:p + 4 + ln]
                t = n[0] & 31 if name == "h264" else n[0] >> 1 & 63
                if t in ((7, 8) if name == "h264" else (32, 33, 34)):
                    nals.append(n)
                elif t not in (6, 9, 35, 39):
                    break
                p += 4 + ln
            try:
                return with_params(Codec(name, 4), nals)
            except ValueError:
                continue
    return None


# ------------------------------------------------------------- writing files
def box(t: bytes, *parts) -> bytes:
    d = b"".join(parts)
    return struct.pack(">I4s", len(d) + 8, t) + d


def entry_for(c: Codec, w: int, h: int) -> bytes:
    """Sample entry built from parameter sets alone (no sample video)."""
    ps = {}
    for n in c.params:
        ps.setdefault(n[0] & 31 if c.name == "h264" else n[0] >> 1 & 63, [])
        k = ps[n[0] & 31 if c.name == "h264" else n[0] >> 1 & 63]
        if n not in k:
            k.append(n)
    arr = lambda ns: b"".join(struct.pack(">H", len(n)) + n for n in ns)     # noqa: E731
    if c.name == "h264":
        s = ps[7][0]
        conf = box(b"avcC", bytes([1, s[1], s[2], s[3], 0xFF, 0xE0 | len(ps[7])]), arr(ps[7]),
                   bytes([len(ps[8])]), arr(ps[8]))
        typ = b"avc1"
    else:
        s = next(iter(c.sps.values()))
        conf = box(b"hvcC", b"\1", s["ptl"].to_bytes(12, "big"), b"\xf0\0\xfc",
                   bytes([0xFC | s["chroma"], 0xF8 | s["dl"], 0xF8 | s["dc"]]), b"\0\0",
                   bytes([(s["sub"] + 1) << 3 | 7, len(ps)]),
                   *(bytes([0x80 | t]) + struct.pack(">H", len(ns)) + arr(ns) for t, ns in sorted(ps.items())))
        typ = b"hvc1"
    return box(typ, bytes(6), b"\0\1", bytes(16), struct.pack(">HH", w, h), b"\0\x48\0\0" * 2, bytes(4),
               b"\0\1", bytes(32), b"\0\x18\xff\xff", conf)


def display_order(frames: list[Frame]) -> list[int]:
    """Composition offsets (in frames) from the picture order counts."""
    n = len(frames)
    rank = [0] * n
    i = 0
    while i < n:
        j = i + 1
        while j < n and not frames[j].idr:
            j += 1
        if any(f.poc < 0 for f in frames[i:j]):
            order = list(range(i, j))
        else:
            msb = prev = 0
            full = []
            for f in frames[i:j]:
                half = 1 << f.lsb >> 1
                if f.poc < prev and prev - f.poc >= half:
                    msb += 1 << f.lsb
                elif f.poc > prev and f.poc - prev > half:
                    msb -= 1 << f.lsb
                prev = f.poc
                full.append(msb + f.poc)
            order = [i + k for k in sorted(range(j - i), key=lambda k: (full[k], k))]
            # Damage can make the counts useless: never delay a picture by more than 16.
            if any(abs(k + i - o) > 16 for k, o in enumerate(order)):
                order = list(range(i, j))
        for k, o in enumerate(order):
            rank[o] = i + k
        i = j
    delay = max((d - r for d, r in enumerate(rank)), default=0)
    return [r - d + delay for d, r in enumerate(rank)]


def _runs(vals):
    out = []
    for v in vals:
        if out and out[-1][1] == v:
            out[-1][0] += 1
        else:
            out.append([1, v])
    return out


IDENT = struct.pack(">9I", 0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000)


def write_mp4(out, src, tracks, cancelled=None):
    """tracks: list of dicts(kind, entry, timescale, delta, chunks=[[(off, len)...]...],
    per_chunk (samples in each chunk), size (fixed sample size or 0), offsets, keys, matrix, w, h).
    Every chunk is a list of file parts copied one after another."""
    mov = any(t["entry"][4:8] in PCM for t in tracks)
    with open(out, "wb") as fo:
        fo.write(box(b"ftyp", b"qt  \0\0\2\0qt  " if mov else b"isom\0\0\2\0isomiso2mp41"))
        mdat = fo.tell()
        fo.write(struct.pack(">I4sQ", 1, b"mdat", 0))
        # Interleave by time, so players do not have to jump around.
        order = sorted((t["starts"][i] if t["size"] else i * t["delta"] / t["timescale"], k, i)
                       for k, t in enumerate(tracks) for i in range(len(t["chunks"])))
        for t in tracks:
            t["co"] = [0] * len(t["chunks"])
        for n, (_, k, i) in enumerate(order):
            if cancelled and not n & 127 and cancelled():
                raise Cancelled
            tracks[k]["co"][i] = fo.tell()
            for off, ln in tracks[k]["chunks"][i]:
                fo.write(src[off:off + ln])
        end = fo.tell()
        fo.seek(mdat + 8)
        fo.write(struct.pack(">Q", end - mdat))
        fo.seek(end)
        traks, longest = [], 0
        for k, t in enumerate(tracks, 1):
            n = sum(t["per_chunk"])
            dur = n * t["delta"]
            ms = dur * 1000 // t["timescale"]
            longest = max(longest, ms)
            video = t["kind"] == "vide"
            stbl = [box(b"stsd", bytes(4), struct.pack(">I", 1), t["entry"]),
                    box(b"stts", struct.pack(">IIII", 0, 1, n, t["delta"]))]
            offs = t.get("offsets")
            edts = b""
            if offs and any(offs):
                r = _runs(offs)
                stbl.append(box(b"ctts", struct.pack(">II", 0, len(r)),
                                *(struct.pack(">II", c, v * t["delta"]) for c, v in r)))
                edts = box(b"edts", box(b"elst", struct.pack(">IIIiI", 0, 1, ms, offs[0] * t["delta"], 0x10000)))
            if t.get("keys") is not None:
                stbl.append(box(b"stss", struct.pack(">II", 0, len(t["keys"])),
                                struct.pack(f">{len(t['keys'])}I", *t["keys"])))
            rows, first = [], 1
            for c, v in _runs(t["per_chunk"]):
                rows.append(struct.pack(">III", first, v, 1))
                first += c
            stbl.append(box(b"stsc", struct.pack(">II", 0, len(rows)), *rows))
            if t["size"]:
                stbl.append(box(b"stsz", struct.pack(">III", 0, t["size"], n)))
            else:
                sz = [sum(ln for _, ln in c) for c in t["chunks"]]
                stbl.append(box(b"stsz", struct.pack(">III", 0, 0, n), struct.pack(f">{n}I", *sz)))
            stbl.append(box(b"co64", struct.pack(">II", 0, len(t["co"])),
                            struct.pack(f">{len(t['co'])}Q", *t["co"])))
            tkhd = box(b"tkhd", struct.pack(">IIIIII", 7, 0, 0, k, 0, ms), bytes(12),
                       b"\0\0" if video else b"\1\0", bytes(2), t.get("matrix") or IDENT,
                       struct.pack(">II", t.get("w", 0) << 16, t.get("h", 0) << 16))
            mdhd = box(b"mdhd", struct.pack(">IIIII", 0, 0, 0, t["timescale"], min(dur, 0xFFFFFFFF)),
                       b"\x55\xc4\0\0")
            hdlr = box(b"hdlr", bytes(8), t["kind"].encode(), bytes(12), b"Retriva\0")
            mh = box(b"vmhd", b"\0\0\0\1", bytes(8)) if video else box(b"smhd", bytes(8))
            dinf = box(b"dinf", box(b"dref", struct.pack(">II", 0, 1), box(b"url ", b"\0\0\0\1")))
            traks.append(box(b"trak", tkhd, edts, box(b"mdia", mdhd, hdlr, box(
                b"minf", mh, dinf, box(b"stbl", *stbl)))))
        mvhd = box(b"mvhd", struct.pack(">IIIII", 0, 0, 0, 1000, longest), b"\0\1\0\0\1\0", bytes(10),
                   IDENT, bytes(24), struct.pack(">I", len(tracks) + 1))
        fo.write(box(b"moov", mvhd, *traks))


def video_track(frames, entry, timescale, delta, matrix=b"", w=0, h=0) -> dict:
    keys = [i + 1 for i, f in enumerate(frames) if f.key]
    return {"kind": "vide", "entry": entry, "timescale": timescale, "delta": delta, "size": 0,
            "chunks": [f.parts for f in frames], "per_chunk": [1] * len(frames),
            "offsets": display_order(frames), "keys": keys if len(keys) < len(frames) else None,
            "matrix": matrix, "w": w, "h": h}


def sound_pieces(mm, gaps, pcm=False):
    """The gaps without camera metadata (GoPro GPMF) and empty filling (in PCM: silence)."""
    out = []
    for off, ln, _ in gaps:
        end = off + ln
        while end - off >= 8 and mm[off:off + 4] == b"DEVC":
            sz, rep = mm[off + 5], struct.unpack_from(">H", mm, off + 6)[0]
            off += 8 + (sz * rep + 3 & ~3)
        if end > off and (pcm or any(mm[off:min(end, off + 4096)])):
            out.append((off, end - off))
    return out


def pcm_frame(entry: bytes) -> tuple[int, int]:
    """(bytes per sample frame, sample rate) of a PCM sample entry."""
    ver, ch, bits = struct.unpack_from(">H", entry, 16)[0], *struct.unpack_from(">HH", entry, 24)
    if ver == 2:
        rate = struct.unpack_from(">d", entry, 40)[0]
        ch, _, bits = struct.unpack_from(">III", entry, 48)
        return max(1, ch * bits // 8), int(rate)
    if ver == 1:
        per = struct.unpack_from(">I", entry, 44)[0]
        if per:
            return per, struct.unpack_from(">H", entry, 32)[0]
    bits = {b"in24": 24, b"in32": 32, b"fl32": 32}.get(entry[4:8], bits)
    return max(1, ch * bits // 8), struct.unpack_from(">H", entry, 32)[0]


def pcm_track(pieces, entry) -> dict | None:
    fs, rate = pcm_frame(entry)
    if not rate:
        return None
    chunks, per, starts, n = [], [], [], 0
    for off, ln in pieces:
        k = ln // fs
        if k:
            chunks.append([(off, k * fs)])
            per.append(k)
            starts.append(n / rate)
            n += k
    return {"kind": "soun", "entry": entry, "timescale": rate, "delta": 1, "size": fs,
            "chunks": chunks, "per_chunk": per, "starts": starts} if chunks else None


def aac_entry(rate: int, ch: int) -> bytes:
    rates = [96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000]
    asc = struct.pack(">H", 2 << 11 | rates.index(rate) << 7 | ch << 3)
    d = lambda t, *p: (lambda b: bytes([t, len(b)]) + b)(b"".join(p))         # noqa: E731
    es = d(3, b"\0\1\0", d(4, b"\x40\x15", bytes(3), bytes(8), d(5, asc)), d(6, b"\2"))
    return box(b"mp4a", bytes(6), b"\0\1", bytes(8), struct.pack(">HHI", ch, 16, 0),
               struct.pack(">I", rate << 16 & 0xFFFFFFFF), box(b"esds", bytes(4), es))


def packet_track(pieces, entry, rate) -> dict:
    """Each piece as one oversized packet: the decoder splits it into frames itself."""
    return {"kind": "soun", "entry": entry, "timescale": rate or 48000, "delta": 1024, "size": 0,
            "chunks": [[p] for p in pieces], "per_chunk": [1] * len(pieces)}


def open_map(path):
    fh = open(path, "rb")
    return fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ)
