"""Deep scan: every file type Retriva can find, made here, buried between random data and
found again. The size has to be exact, because a wrong size gives files that do not open.

Run:  python tests/test_types.py   (needs ffmpeg; other tools are used when present)
"""
import bz2
import io
import lzma
import os
import random
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import zipfile
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from retriva.core.carver import Carver  # noqa
from retriva.core.signatures import SIGNATURES, all_extensions  # noqa

RND = random.Random(7)
W = tempfile.mkdtemp(prefix="retriva-types-")
A, B = RND.randbytes(8192), RND.randbytes(200000)


class Mem:
    def __init__(self, d):
        self.d, self.size = d, len(d)

    def read(self, off, n):
        return self.d[off:off + n]


class Ctl:
    def check(self): pass
    def progress(self, a, b): pass


def carve(data):
    out, n = [], iter(range(1, 10 ** 9))
    Carver(Mem(data), Ctl(), lambda: next(n), out.append).run()
    return out


def zipped(*names, mimetype=None):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        if mimetype:
            z.writestr(zipfile.ZipInfo("mimetype"), mimetype)
        for n in names:
            z.writestr(n, RND.randbytes(300).hex())
    return b.getvalue()


def ffmpeg(out, *a, sec=2):
    p = os.path.join(W, out)
    v = ["-f", "lavfi", "-i", f"testsrc=size=320x240:rate=25:duration={sec}"]
    s = ["-f", "lavfi", "-i", f"sine=frequency=440:duration={sec}:sample_rate=48000"]
    kind = a[0]
    r = subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *(v if "v" in kind else []), *(s if "a" in kind else []),
                        *a[1:], p], capture_output=True)
    return open(p, "rb").read() if r.returncode == 0 and os.path.exists(p) else None


def pictures():
    from PIL import Image
    im = Image.effect_mandelbrot((256, 192), (-2, -1.2, 1, 1.2), 100).convert("RGB")
    icon = im.resize((64, 64)).convert("RGBA")
    for ext, fmt, i, kw in (("ico", "ICO", icon, {}), ("icns", "ICNS", icon, {}), ("jp2", "JPEG2000", im, {}),
                            ("dds", "DDS", icon, {}), ("eps", "EPS", im, {}), ("avif", "AVIF", im, {}), ("psd", None, im, {})):
        if fmt:
            b = io.BytesIO()
            try:
                i.save(b, fmt, **kw)
            except (KeyError, OSError, ValueError):
                continue
            yield ext, b.getvalue()
    b = io.BytesIO()
    try:
        im.save(b, "JPEG2000", no_jp2=True)
        yield "j2k", b.getvalue()
    except (KeyError, OSError):
        pass
    w, h = im.size
    yield "psd", b"8BPS\0\1" + bytes(6) + struct.pack(">HIIHH", 3, h, w, 8, 3) + bytes(12) + b"\0\0" + im.tobytes()
    yield "qoi", b"qoif" + struct.pack(">IIBB", 8, 8, 3, 0) + b"\xfe\1\2\3" * 64 + b"\0" * 7 + b"\1"
    ifd = struct.pack("<H", 4) + struct.pack("<HHII", 271, 2, 8, 200) + struct.pack("<HHII", 272, 2, 8, 210) + \
        struct.pack("<HHII", 273, 4, 1, 1000) + struct.pack("<HHII", 279, 4, 1, 50000) + bytes(4)
    body = (ifd.ljust(192, b"\0") + b"OLYMPUS\0\0\0E-M1XXX\0").ljust(992, b"\0") + RND.randbytes(49999) + b"\1"
    yield "orf", b"IIRO\x08\0\0\0" + body
    ifd = struct.pack("<H", 4) + struct.pack("<HHII", 271, 2, 10, 200) + struct.pack("<HHII", 272, 2, 8, 212) + \
        struct.pack("<HHII", 279, 4, 1, 60000) + struct.pack("<HHII", 0x118, 4, 1, 1000) + bytes(4)
    yield "rw2", b"IIU\0\x08\0\0\0" + (ifd.ljust(192, b"\0") + b"Panasonic\0\0\0DC-GH5\0\0").ljust(992, b"\0") + RND.randbytes(59999) + b"\1"
    j = b"\xff\xd8\xff\xe0" + bytes(2000)
    raf = bytearray(b"FUJIFILMCCD-RAW 0201".ljust(160, b"\0"))
    struct.pack_into(">6I", raf, 84, 160, len(j), 3000, 500, 4000, 90000)
    yield "raf", (bytes(raf) + j).ljust(4000, b"\0") + RND.randbytes(89999) + b"\1"
    d = b"FOVb" + RND.randbytes(5000)
    yield "x3f", d + b"SECd\0\0\2\0" + struct.pack("<I", 2) + bytes(24) + struct.pack("<I", len(d))
    yield "emf", struct.pack("<II", 1, 88) + bytes(32) + b" EMF" + struct.pack("<II", 0x10000, 5000) + RND.randbytes(5000 - 52)
    head = b"\xd7\xcd\xc6\x9a" + struct.pack("<H4hHI", 0, 0, 0, 100, 100, 96, 0)
    x = 0
    for v in struct.unpack("<10H", head):
        x ^= v
    yield "wmf", head + struct.pack("<H", x) + struct.pack("<HHHI", 1, 9, 0x300, 500) + RND.randbytes(1000 - 10)
    # GIMP: one 100 x 70 layer, run-length packed
    rle = lambda n: b"".join(bytes([127]) + struct.pack(">H", n) + bytes([RND.randrange(256)]) for _ in range(3))  # noqa: E731
    xcf = b"gimp xcf file\0" + struct.pack(">III", 100, 70, 0) + struct.pack(">IIB", 17, 1, 1) + bytes(8)
    ly = len(xcf) + 12
    xcf += struct.pack(">III", ly, 0, 0)
    xcf += struct.pack(">IIII", 100, 70, 0, 3) + b"BG\0" + bytes(8)
    hi = len(xcf) + 8
    xcf += struct.pack(">II", hi, 0)
    xcf += struct.pack(">III", 100, 70, 3) + struct.pack(">II", hi + 20, 0)
    tiles = [rle(64 * 64), rle(36 * 64), rle(64 * 6), rle(36 * 6)]
    p = hi + 20 + 8 + 20
    xcf += struct.pack(">II", 100, 70)
    for t in tiles:
        xcf += struct.pack(">I", p)
        p += len(t)
    yield "xcf", xcf + bytes(4) + b"".join(tiles)
    el = lambda g, e, vr, v: struct.pack("<HH", g, e) + vr + struct.pack("<H", len(v)) + v     # noqa: E731
    px = RND.randbytes(64 * 64)
    yield "dcm", bytes(128) + b"DICM" + el(2, 16, b"UI", b"1.2.840.10008.1.2.1\0") + b"".join(
        el(16, k, b"LO", b"Test") for k in (16, 32)) + el(40, 16, b"US", b"\x40\0") + el(40, 17, b"US", b"\x40\0") + \
        struct.pack("<HH", 0x7FE0, 16) + b"OW\0\0" + struct.pack("<I", len(px)) + px
    card = lambda k, v: f"{k:8}= {v:>20}".ljust(80)                             # noqa: E731
    yield "fits", "".join([card("SIMPLE", "T"), card("BITPIX", 16), card("NAXIS", 2), card("NAXIS1", 100), card("NAXIS2", 50),
                           "END"]).ljust(2880).encode() + (RND.randbytes(10000)).ljust(11520, b"\0")
    yield "svg", b'<?xml version="1.0"?>\n<svg xmlns="http://www.w3.org/2000/svg">' + b"<rect/>" * 200 + b"</svg>\n"
    yield "cdr", b"RIFF" + struct.pack("<I", 5004) + b"CDR9" + RND.randbytes(5000)
    yield "ani", b"RIFF" + struct.pack("<I", 5004) + b"ACON" + RND.randbytes(5000)
    yield "kra", zipped("maindoc.xml", mimetype="application/x-krita")
    yield "ora", zipped("stack.xml", mimetype="image/openraster")
    yield "procreate", zipped("Document.archive", "QuickLook/Thumbnail.png")


def media():
    yield "exr", ffmpeg("a.exr", "v", "-frames:v", "1", "-pix_fmt", "gbrpf32le")
    yield "flac", ffmpeg("a.flac", "a")
    yield "aac", ffmpeg("a.aac", "a")
    yield "ac3", ffmpeg("a.ac3", "a")
    yield "ac3", ffmpeg("b.ac3", "a", "-ar", "44100")
    yield "dts", ffmpeg("a.dts", "a", "-ac", "2", "-strict", "-2")
    yield "wv", ffmpeg("a.wv", "a")
    yield "tta", ffmpeg("a.tta", "a")
    yield "au", ffmpeg("a.au", "a")
    yield "caf", ffmpeg("a.caf", "a")
    yield "w64", ffmpeg("a.w64", "a")
    yield "wav", ffmpeg("a.wav", "a", "-rf64", "always")
    yield "mp3", ffmpeg("a.mp3", "a", "-c:a", "libmp3lame", "-id3v2_version", "0", "-write_id3v1", "1", "-metadata", "title=x")
    yield "m4a", ffmpeg("a.mp4", "a", "-c:a", "aac")
    yield "rm", ffmpeg("a.rm", "v", "-c:v", "rv10", "-s", "352x288")
    yield "ivf", ffmpeg("a.ivf", "v", "-c:v", "libvpx", "-deadline", "realtime")
    yield "dv", ffmpeg("a.dv", "va", "-s", "720x576", "-r", "25", "-pix_fmt", "yuv420p", "-ar", "48000", "-ac", "2")
    yield "swf", ffmpeg("a.swf", "v", "-c:v", "flv1")
    m = ffmpeg("b.mov", "v", "-c:v", "mpeg4")
    if m:                                     # QuickTime from before "ftyp"
        yield "mov", m[struct.unpack(">I", m[:4])[0]:]
    yield "swf", b"CWS\x08" + struct.pack("<I", 9000) + zlib.compress(RND.randbytes(8992))
    yield "bik", b"BIKi" + struct.pack("<I", 9000) + RND.randbytes(9000)
    yield "r3d", b"".join(struct.pack(">I", 1000) + t + RND.randbytes(992) for t in (b"RED1", b"REDV", b"REDA", b"REOB"))
    yield "amr", b"#!AMR\n" + b"".join(b"\x3c" + RND.randbytes(31) for _ in range(50))
    yield "awb", b"#!AMR-WB\n" + b"".join(b"\x14" + RND.randbytes(32) for _ in range(50))
    yield "mid", b"MThd" + struct.pack(">IHHH", 6, 1, 2, 96) + (b"MTrk" + struct.pack(">I", 500) + RND.randbytes(500)) * 2
    yield "ape", b"MAC " + struct.pack("<HHIIIIIII", 3990, 0, 52, 24, 40, 44, 7000, 0, 10) + RND.randbytes(16 + 24 + 40 + 44 + 7000 + 10)
    yield "dsf", b"DSD " + struct.pack("<QQQ", 28, 9000, 0) + RND.randbytes(9000 - 28)
    yield "dff", b"FRM8" + struct.pack(">Q", 9000) + b"DSD " + RND.randbytes(8996)
    yield "sf2", b"RIFF" + struct.pack("<I", 5004) + b"sfbk" + RND.randbytes(5000)


def documents():
    txt = b"".join(b"<p>line %d</p>\n" % i for i in range(300))
    yield "html", b"<!DOCTYPE html>\n<html><body>" + txt + b"</body></html>\n"
    yield "xml", b'<?xml version="1.0"?>\n<config>' + txt + b"</config>\n"
    yield "gpx", b'<?xml version="1.0"?>\n<gpx>' + txt + b"</gpx>"
    yield "kml", b'\xef\xbb\xbf<?xml version="1.0"?>\n<kml>' + txt + b"</kml>\r\n"
    yield "fb2", b'<?xml version="1.0"?>\n<FictionBook>' + txt + b"</FictionBook>\n"
    recs = [RND.randbytes(400) for _ in range(9)] + [b"\xe9\x8e\r\n"]
    o, tab = 78 + 8 * len(recs) + 2, b""
    for i, x in enumerate(recs):
        tab += struct.pack(">II", o, i)
        o += len(x)
    yield "mobi", b"Book".ljust(60, b"\0") + b"BOOKMOBI" + bytes(8) + struct.pack(">H", len(recs)) + tab + b"\0\0" + b"".join(recs)
    yield "djvu", b"AT&TFORM" + struct.pack(">I", 5000) + b"DJVU" + RND.randbytes(4996)
    chm = bytearray(b"ITSF\3\0\0\0" + bytes(88))
    struct.pack_into("<Q", chm, 0x38, 0x60)
    yield "chm", bytes(chm) + struct.pack("<IIQQ", 0x1FE, 0, 9000, 0) + RND.randbytes(9000 - 96 - 24)
    yield "dxf", b"  0\r\nSECTION\r\n  2\r\nHEADER\r\n" + b"  9\r\n$ACADVER\r\n" * 200 + b"  0\r\nENDSEC\r\n  0\r\nEOF\r\n"
    yield "step", b"ISO-10303-21;\nHEADER;\n" + b"#1=CARTESIAN_POINT('',(0.,0.,0.));\n" * 100 + b"END-ISO-10303-21;\n"
    yield "stl", b"solid cube\n" + b"facet normal 0 0 1\nouter loop\nvertex 0 0 0\nendloop\nendfacet\n" * 60 + b"endsolid cube\n"
    yield "glb", b"glTF" + struct.pack("<II", 2, 5000) + RND.randbytes(4988)
    blk = lambda c, d: c + struct.pack("<IQII", len(d), 1, 0, 1) + d             # noqa: E731
    yield "blend", b"BLENDER-v293" + blk(b"REND", RND.randbytes(72)) + blk(b"DATA", RND.randbytes(5000)) + blk(b"ENDB", b"")
    f = b"Kaydara FBX Binary  \0\x1a\0" + struct.pack("<I", 7400)
    for i in range(3):
        f += struct.pack("<IIIB", len(f) + 13 + 4 + 500, 0, 0, 4) + b"Node" + RND.randbytes(500)
    yield "fbx", f + bytes(13) + bytes(range(1, 17)) + bytes(20) + struct.pack("<I", 7400) + bytes(120) + \
        bytes.fromhex("F85A8C6ADEF5D97EECE90CE3758F290B")
    for ext, magic in (("one", bytes.fromhex("E4525C7B8CD8A74DAEB15378D02996D3")), ("dwg", b"AC1032\0\0\0\0\0"),
                       ("indd", bytes.fromhex("0606EDF5D81D46E5BD31EFE7FE74B71D")), ("wpd", b"\xffWPC"),
                       ("skp", b"\xff\xfe\xff\x0eS\0k\0e\0t\0c\0h\0U\0p\0")):
        yield ext, magic + RND.randbytes(30000) + b"\1"
    yield "pem", b"-----BEGIN CERTIFICATE-----\n" + (b"QUJD" * 16 + b"\n") * 20 + b"-----END CERTIFICATE-----\n"
    yield "rtf", b"{\\rtf1\\ansi{\\fonttbl\\f0 Arial;}\\f0 Hello {\\b world}" + b"\\par more text " * 50 + b"}"
    yield "3mf", zipped("[Content_Types].xml", "3D/3dmodel.model")
    yield "xps", zipped("[Content_Types].xml", "FixedDocSeq.fdseq", "Documents/1/FixedDoc.fdoc")
    yield "docm", zipped("[Content_Types].xml", "word/document.xml", "word/vbaProject.bin")
    yield "odg", zipped("content.xml", mimetype="application/vnd.oasis.opendocument.graphics")
    yield "key", zipped("Index/Document.iwa", "Index/Slide-1.iwa")
    yield "pages", zipped("Index/Document.iwa", "Index/ViewState.iwa")
    yield "kmz", zipped("doc.kml", "files/a.png")
    yield "cbz", zipped(*(f"p{i:03}.jpg" for i in range(6)))
    yield "sketch", zipped("document.json", "meta.json")
    yield "idml", zipped("designmap.xml", mimetype="application/vnd.adobe.indesign-idml-package")


def rest():
    mail = b"Return-Path: <a@b.ro>\r\nReceived: from x\r\nFrom: Ana <a@b.ro>\r\nTo: Ion <i@b.ro>\r\nSubject: Salut\r\n" \
           b"Date: Mon, 1 Jan 2024 10:00:00 +0200\r\nMIME-Version: 1.0\r\n\r\n" + b"Text\r\n" * 100
    yield "eml", mail
    yield "mbox", b"From a@b.ro Mon Jan  1 10:00:00 2024\n" + mail
    yield "vcf", b"BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Ana\r\nEND:VCARD\r\n" * 40
    yield "ics", b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\n" + b"BEGIN:VEVENT\r\nSUMMARY:x\r\nEND:VEVENT\r\n" * 30 + b"END:VCALENDAR\r\n"
    d = bytearray(b"\xcf\xad\x12\xfe" + RND.randbytes(8996))
    struct.pack_into("<I", d, 0x7C, 9000)
    yield "dbx", bytes(d)
    yield "mdb", b"\0\1\0\0Standard Jet DB\0" + RND.randbytes(40000) + b"\1"
    yield "accdb", b"\0\1\0\0Standard ACE DB\0" + RND.randbytes(40000) + b"\1"
    yield "kdbx", b"\x03\xd9\xa2\x9a\x67\xfb\x4b\xb5" + RND.randbytes(9000) + b"\1"
    b = io.BytesIO()
    with tarfile.open(fileobj=b, mode="w") as t:
        for i in range(5):
            ti = tarfile.TarInfo(f"file{i}.bin")
            ti.size = 3000
            t.addfile(ti, io.BytesIO(RND.randbytes(3000)))
    yield "tar", b.getvalue()
    raw = RND.randbytes(3000).hex().encode() * 60
    yield "bz2", bz2.compress(raw)
    yield "xz", lzma.compress(raw)
    p = os.path.join(W, "raw")
    open(p, "wb").write(raw)
    for tool, ext, args in (("zstd", "zst", ["-qf", "--check"]), ("lz4", "lz4", ["-qf"])):
        if shutil.which(tool):
            subprocess.run([tool, *args, p, p + "." + ext], check=True)
            yield ext, open(p + "." + ext, "rb").read()
    yield "lz4", b"\x04\x22\x4d\x18\x64\x40\xa7" + struct.pack("<I", 0x80000000 | 5000) + RND.randbytes(5000) + bytes(4) + b"\1\2\3\4"
    yield "zst", b"\x28\xb5\x2f\xfd\x60\x88\x12" + ((5000 << 3) | 1).to_bytes(3, "little") + RND.randbytes(5000)
    yield "cab", b"MSCF" + struct.pack("<III", 0, 9000, 0) + RND.randbytes(8984)
    iso = bytearray(bytes(32768) + b"\1CD001\1\0".ljust(2048, b"\0") + RND.randbytes(2048 * 30))
    struct.pack_into("<I", iso, 32768 + 80, 47)
    struct.pack_into(">I", iso, 32768 + 84, 47)
    struct.pack_into("<HH", iso, 32768 + 128, 2048, 8)
    yield "iso", bytes(iso[:47 * 2048 - 1]) + b"\1"
    m = lambda n, x: f"{n:16}{0:<12}{0:<6}{0:<6}{100644:<8}{len(x):<10}`\n".encode() + x + b"\n" * (len(x) & 1)     # noqa: E731
    yield "deb", b"!<arch>\n" + m("debian-binary", b"2.0\n") + m("control.tar.gz", RND.randbytes(501)) + m("data.tar.xz", RND.randbytes(3000))
    yield "a", b"!<arch>\n" + m("/", RND.randbytes(40)) + m("x.o/", RND.randbytes(3000))
    sig = struct.pack(">4I", 1000, 4, 0, 1) + struct.pack(">I", 7000)
    yield "rpm", b"\xed\xab\xee\xdb".ljust(96, b"\0") + b"\x8e\xad\xe8\1" + bytes(4) + struct.pack(">II", 1, 4) + sig + bytes(4) + RND.randbytes(7000)
    c = b""
    for n, x in ((b"a.txt\0", RND.randbytes(333)), (b"TRAILER!!!\0", b"")):
        c += b"070701" + b"".join(b"%08X" % v for v in (1, 33188, 0, 0, 1, 0, len(x), 0, 0, 0, 0, len(n), 0)) + n
        c += bytes(-len(c) % 4) + x
        c += bytes(-len(c) % 4)
    yield "cpio", c.ljust(-(-len(c) // 512) * 512, b"\0")
    w = bytearray(b"MSWIM\0\0\0" + struct.pack("<I", 208) + bytes(196))
    struct.pack_into("<QQ", w, 48, 1000, 5000)
    struct.pack_into("<QQ", w, 72, 3000, 6000)
    yield "wim", bytes(w) + RND.randbytes(9000 - 208)
    yield "crx", b"Cr24" + struct.pack("<II", 3, 40) + RND.randbytes(40) + zipped("manifest.json", "a.js")
    yield "ipa", zipped("Payload/App.app/Info.plist")
    yield "vpk", zipped("eboot.bin", "sce_sys/param.sfo")
    yield "pkg", b"\x7fPKG" + bytes(20) + struct.pack(">Q", 9000) + RND.randbytes(9000 - 32)
    yield "sfo", b"\0PSF\1\1\0\0" + struct.pack("<III", 36, 44, 1) + struct.pack("<HHIII", 0, 0x204, 5, 128, 0) + b"TITLE\0\0\0" + b"Joc\0".ljust(128, b"\0")
    yield "pbp", b"\0PBP\0\0\1\0" + RND.randbytes(9000) + b"\1"
    tabs = b""
    o = 12 + 16 * 5
    for t in (b"cmap", b"glyf", b"head", b"maxp", b"name"):
        tabs += t + struct.pack(">III", 0, o, 400)
        o += 400
    yield "ttf", b"\0\1\0\0" + struct.pack(">HHHH", 5, 64, 2, 16) + tabs + RND.randbytes(2000)
    yield "otf", b"OTTO" + struct.pack(">HHHH", 5, 64, 2, 16) + tabs + RND.randbytes(2000)
    yield "woff", b"wOFF" + bytes(4) + struct.pack(">I", 5000) + RND.randbytes(4988)
    yield "woff2", b"wOF2" + bytes(4) + struct.pack(">I", 5000) + RND.randbytes(4988)
    exe = "/bin/true"
    if os.path.exists(exe) and open(exe, "rb").read(4) == b"\x7fELF":
        d = open(exe, "rb").read()
        yield ("so" if d[16] == 3 else "elf"), d
    mh = struct.pack("<8I", 0xFEEDFACF, 0x100000C, 0, 2, 1, 72, 0, 0) + struct.pack("<II16sQQQQ", 0x19, 72, b"__LINKEDIT", 0, 0, 0, 9000) + bytes(16)
    yield "macho", mh + RND.randbytes(9000 - len(mh))
    yield "dex", b"dex\n035\0" + RND.randbytes(24) + struct.pack("<I", 9000) + RND.randbytes(9000 - 36)
    yield "wasm", b"\0asm\1\0\0\0" + b"\1\x05" + bytes(5) + b"\x0a\x88\x27" + RND.randbytes(5000)
    yield "evtx", b"ElfFile\0" + bytes(34) + struct.pack("<H", 1) + RND.randbytes(4096 + 65536 - 44)
    yield "hve", b"regf" + bytes(36) + struct.pack("<I", 8192) + RND.randbytes(8192 + 4096 - 44)
    yield "pcap", struct.pack("<IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1) + (struct.pack("<IIII", 0, 0, 60, 60) + RND.randbytes(60)) * 20
    yield "pcapng", struct.pack("<IIIHHqI", 0x0A0D0D0A, 28, 0x1A2B3C4D, 1, 0, -1, 28) + (struct.pack("<II", 6, 72) + RND.randbytes(60) + struct.pack("<I", 72)) * 9


def main():
    bad, seen, n = [], set(), 0
    for group in (pictures, media, documents, rest):
        for ext, data in group():
            if not data:
                print(f"--   {ext}: this FFmpeg cannot make a sample")
                continue
            n += 1
            image = A + data + bytes(-len(data) % 4096) + B
            hits = [f for f in carve(image) if f.extents[0][0] == len(A)]
            f = hits[0] if hits else None
            size = len(data)
            ok = f and f.ext == ext and size <= f.size and not any(image[len(A) + size:len(A) + f.size]) if f and \
                f.ext in ("sfo",) else f and f.ext == ext and (f.size == size or ext == "rm" and 0 <= f.size - size <= 64)   # FFmpeg's own miscount
            if "estimated" in (f.note if f else ""):          # ends at the next file or the end of the drive
                again = carve(A + data + bytes(-len(data) % 4096) + zipped("a", "b") + B)
                ok = f.ext == ext and any(x.extents[0] == (len(A), size) for x in again)
            seen.add(ext)
            if not ok:
                bad.append(ext)
                print(f"FAIL {ext}: made {size}, found {(f.ext, f.size) if f else None}")
    other = {"jpg", "png", "gif", "bmp", "tif", "webp", "pdf", "docx", "zip", "gz", "sqlite", "mp4", "avi", "mkv", "ts", "mpg",
             "wmv", "flv", "ogg"}                             # covered by test_engine.py
    print(f"{n - len(bad)}/{n} samples found with their exact size; {len(SIGNATURES)} signatures, "
          f"{len(all_extensions())} file types; not tested: {' '.join(sorted(set(all_extensions()) - seen - other))}")
    # Random data must not turn into files
    ghost = carve(RND.randbytes(64 << 20))
    print(f"64 MB of random data: {len(ghost)} false files", [(f.ext, f.size) for f in ghost][:5])
    shutil.rmtree(W, ignore_errors=True)
    return 1 if bad or ghost else 0


if __name__ == "__main__":
    sys.exit(main())
