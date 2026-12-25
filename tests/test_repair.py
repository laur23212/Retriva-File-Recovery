"""Repair tests: break real files the way real accidents do, repair them, compare the content.

Run:  python tests/test_repair.py   (needs ffmpeg)
"""
import gzip
import io
import os
import random
import re
import shutil
import sqlite3
import struct
import subprocess
import sys
import tarfile
import tempfile
import zipfile
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from retriva.core import repair as R  # noqa

W = tempfile.mkdtemp(prefix="retriva-repair-test-")
FAILED = []


def check(name, ok, info=""):
    print(f"{'ok  ' if ok else 'FAIL'} {name}  {info}")
    if not ok:
        FAILED.append(name)


def ff(*a):
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *a], check=True)


def folder(name):
    p = os.path.join(W, name)
    os.makedirs(p, exist_ok=True)
    return p


def unfinished(src, dst, frac=0.8, size=0):
    """What a camera leaves behind when it loses power: ftyp + open mdat, no moov."""
    d, p, b = open(src, "rb").read(), 0, {}
    while p + 8 <= len(d):
        s, t = struct.unpack_from(">I4s", d, p)
        b.setdefault(t, d[p:p + s])
        p += s
    m = b[b"mdat"][8:]
    with open(dst, "wb") as fh:
        fh.write(b.get(b"ftyp", b"") + struct.pack(">I", size) + b"mdat" + m[:int(len(m) * frac)])


def frames(path):
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-map", "0:v", "-fps_mode", "passthrough",
                        "-f", "framemd5", "-"], capture_output=True, text=True)
    return [x.split(",")[-1].strip() for x in r.stdout.splitlines() if x and x[0] != "#"], len(r.stderr.splitlines())


def pcm(path, rate=8000):
    return subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-map", "0:a", "-ac", "1", "-ar", str(rate),
                           "-f", "s16le", "-"], capture_output=True).stdout


def loudness_pattern(path):
    """Where the beeps are: enough to tell whether sound is complete and in step."""
    import numpy as np
    a = np.frombuffer(pcm(path), "<i2").astype(float)
    n = len(a) // 800
    return (abs(a[:n * 800]).reshape(n, 800).mean(1) > 500).astype(int)


SOUND = "aevalsrc='0.4*sin(2*PI*(300+200*floor(t))*t)*lt(mod(t*(1+0.13*floor(t)),1),0.5)':s={}:c={}:d=12"


def record(dst, vcodec, acodec, rate=48000, layout="stereo", vf="null", dur=12, extra=()):
    v = ["-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=30:duration={dur}"]
    a = ["-f", "lavfi", "-i", SOUND.format(rate, layout)] if acodec else []
    ff(*v, *a, "-vf", vf, *vcodec, *(["-c:a", *acodec] if acodec else []), *extra, "-shortest", dst)


def packets(path):
    """[(offset inside mdat, size)] of the pictures, from the index of a good file."""
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "packet=pos,size",
                        "-of", "csv=p=0", path], capture_output=True, text=True).stdout
    d = open(path, "rb").read()
    from retriva.core import mp4repair as m
    start = m.media_range(d)[0]
    return [(int(x.split(",")[1]) - start, int(x.split(",")[0])) for x in r.split()]


def explain(bad, sample, truth, got, want):
    """Printed when a case fails: which pictures were missed or invented, and where."""
    from retriva.core import mp4repair as m
    d = open(bad, "rb").read()
    c = m.codec_of(next(t for t in m.read_tracks(sample) if t.kind == "vide"))
    start, end, _ = m.media_range(d)
    fr, _ = m.scan_nals(c, d, start, end)
    have = {f.parts[0][0] - start: sum(n for _, n in f.parts) for f in fr}
    real = {o: n for o, n in truth if o + n <= end - start}
    print(f"     real {len(real)}, found {len(have)}, first different picture: "
          f"{next((i for i, (a, b) in enumerate(zip(got, want)) if a != b), None)}")
    for o in sorted(set(real) ^ set(have) | {o for o in set(real) & set(have) if real[o] != have[o]})[:8]:
        print("     at", o, "real", real.get(o), "found", have.get(o), d[start + o - 8:start + o + 24].hex(" "))
    print("     order", [f.poc for f in fr[:40]], [i for i, f in enumerate(fr) if f.key], m.display_order(fr)[:40])


def video_case(name, vcodec, acodec, ext=".mp4", need_sample=True, min_frames=0.985, how="sample", sound=True,
               size=0, **k):
    d = folder(name)
    good, other, bad = (os.path.join(d, n + ext) for n in ("CAM_0002", "CAM_0001", "CAM_0003"))
    record(good, vcodec, acodec, **k)
    k2 = dict(k)
    k2["vf"] = k.get("vf", "null") + ",negate"
    record(other, vcodec, acodec, **k2)
    truth, _ = frames(good)
    beat = loudness_pattern(good) if acodec else None
    unfinished(good, bad, size=size)
    real = packets(good)
    os.remove(good)
    if how == "none":
        os.remove(other)
    out = folder(name + "-out")
    r = R.advanced_video_repair(bad, other, out) if how == "sample" else R.quick_video_repair(bad, out)
    if not r.ok:
        return check(name, False, r.message)
    got, errs = frames(r.output)
    same = sum(a == b for a, b in zip(got, truth))
    info = f"{same}/{len(got)} pictures identical and in order, expected about {int(len(truth) * .8)}; {r.message}"
    ok = same >= len(got) - 3 and len(got) >= 0.75 * len(truth)
    if sound and acodec:
        b = loudness_pattern(r.output)
        n = min(len(b), len(beat))
        agree = float((b[:n] == beat[:n]).mean()) if n else 0
        info += f"; sound {n / 10:.1f}s, {agree:.0%} in step"
        ok = ok and n >= 0.75 * len(beat) and agree > (0.9 if how == "none" else 0.95)
    check(name, ok, info)
    if not ok and how != "none" and "prores" not in name:
        explain(bad, other, real, got, truth)


def quiet_sound():
    """Quiet AAC between small H.265 pictures: the exact bytes that once hid four pictures."""
    from retriva.core import mp4repair as m
    d = folder("quiet")
    f = os.path.join(d, "a.mp4")
    record(f, ["-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-tag:v", "hvc1", "-x265-params",
               "log-level=error"], None)
    raw = open(f, "rb").read()
    c = m.codec_of(m.read_tracks(f)[0])
    start = m.media_range(raw)[0]
    pics = [raw[start + o:start + o + n] for o, n in packets(f)]
    silence = bytes.fromhex("211003d87c1c")
    body, want = b"", []
    for i, x in enumerate(pics):
        if i > 80 and i % 40 == 0:           # make the false length end inside the sound of a later gap
            n = sum(len(y) + 40 for y in pics[i:i + 3]) + 24
            body += b"\x91\xe0" + n.to_bytes(4, "big") + b"\x10\x03\xd8\x7c\x1c"
        body += silence * 6 + b"\x7c\x1c\x21\x10"
        want.append(len(body))
        body += x
    fr, _ = m.scan_nals(c, body, 0, len(body))
    got = {y.parts[0][0] for y in fr}
    check("quiet sound does not hide pictures", len(got & set(want)) == len(want) and len(got) == len(want),
          f"{len(got & set(want))}/{len(want)}, {len(got - set(want))} false")


def videos():
    quiet_sound()
    x264 = ["-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-g", "30"]
    x265 = ["-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-tag:v", "hvc1", "-x265-params"]
    aac = ["aac", "-b:a", "128k"]
    video_case("h264-aac", x264 + ["-bf", "0"], aac)
    video_case("h264-bframes-pcm", x264 + ["-bf", "3"], ["pcm_s16le"], ".mov")
    video_case("h264-pcm-be-placeholder-size", x264 + ["-bf", "2"], ["pcm_s16be"], ".mov", size=16)
    video_case("h264-interlaced", x264 + ["-flags", "+ildct+ilme", "-x264opts", "tff=1"], aac)
    video_case("hevc-bframes-aac", x265 + ["log-level=error:keyint=30"], aac)
    video_case("h264-slices", x264 + ["-x264opts", "slices=4"], aac, rate=44100, layout="mono")
    video_case("prores-pcm", ["-c:v", "prores_ks", "-profile:v", "0"], ["pcm_s16le"], ".mov", dur=6)
    video_case("auto-sample-in-folder", x264 + ["-bf", "2"], aac, how="auto")
    video_case("no-sample-h264", x264 + ["-x264opts", "repeat-headers=1"], aac, how="none")
    # "hev1" files keep the settings inside the recording; in "hvc1" files the standard forbids it
    hev1 = [x if x != "hvc1" else "hev1" for x in x265]
    video_case("no-sample-hevc", hev1 + ["log-level=error:repeat-headers=1:keyint=30"], aac, how="none", rate=44100)
    video_case("no-sound", x264, None)
    # Damage in the middle: everything around it must survive.
    d = folder("hole")
    a = os.path.join(d, "a.mp4")
    record(a, x264 + ["-bf", "0"], aac)
    b = os.path.join(d, "b.mp4")
    unfinished(a, b, 1.0)
    raw = bytearray(open(b, "rb").read())
    h = len(raw) // 2
    raw[h:h + 65536] = random.Random(5).randbytes(65536)
    open(b, "wb").write(raw)
    truth, _ = frames(a)
    r = R.advanced_video_repair(b, a, d)
    got = set(frames(r.output)[0]) if r.ok else set()
    check("damage in the middle", len(got & set(truth)) > 0.85 * len(truth), f"{len(got & set(truth))}/{len(truth)}; {r.message}")
    # A sample from a different camera must not produce a "repaired" file full of garbage.
    d = folder("wrong")
    record(os.path.join(d, "x.mp4"), x264 + ["-bf", "0"], aac)
    record(os.path.join(d, "y.mp4"), x265 + ["log-level=error"], aac)
    unfinished(os.path.join(d, "x.mp4"), os.path.join(d, "z.mp4"))
    os.remove(os.path.join(d, "x.mp4"))
    r = R.quick_video_repair(os.path.join(d, "z.mp4"), folder("wrong-out"))
    check("wrong sample is refused", not r.ok and "sample" in r.message and not os.listdir(folder("wrong-out")), r.message)
    d = folder("mjpeg")
    record(os.path.join(d, "m.mov"), ["-c:v", "mjpeg", "-q:v", "3", "-pix_fmt", "yuvj420p"], None)
    unfinished(os.path.join(d, "m.mov"), os.path.join(d, "n.mov"))
    os.remove(os.path.join(d, "m.mov"))
    r = R.quick_video_repair(os.path.join(d, "n.mov"), d)
    check("old camera (motion JPEG)", r.ok and len(frames(r.output)[0]) > 280, r.message)
    # Containers that FFmpeg can read once the damage is skipped
    for ext, v in ((".mkv", x264), (".avi", ["-c:v", "mpeg4"]), (".ts", x264), (".flv", x264), (".wmv", ["-c:v", "wmv2"]),
                   (".mpg", ["-c:v", "mpeg2video"]), (".webm", ["-c:v", "libvpx", "-deadline", "realtime"])):
        d = folder("cut" + ext)
        g, b = os.path.join(d, "g" + ext), os.path.join(d, "b" + ext)
        record(g, v, {".webm": ["libopus"], ".mpg": ["mp2"], ".avi": ["libmp3lame"], ".wmv": ["wmav2"]}.get(ext, aac))
        raw = open(g, "rb").read()
        open(b, "wb").write(raw[:int(len(raw) * .7)])
        r = R.quick_video_repair(b, d)
        n = len(frames(r.output)[0]) if r.ok else 0
        check(f"cut off {ext}", r.ok and n > 0.6 * 360, f"{n}/360 pictures")


def audio():
    d = folder("audio")
    src = ["-f", "lavfi", "-i", SOUND.format(44100, "mono")]
    for ext, codec in ((".mp3", "libmp3lame"), (".flac", "flac"), (".ogg", "libvorbis"), (".opus", "libopus"),
                       (".aac", "aac"), (".wma", "wmav2"), (".wav", "pcm_s16le"), (".m4a", "aac"), (".aiff", "pcm_s16be")):
        g, b = f"{d}/g{ext}", f"{d}/bad{ext}"
        ff(*src, *(["-ar", "48000"] if ext == ".opus" else []), "-c:a", codec, g)
        raw = open(g, "rb").read()
        if ext == ".m4a":
            unfinished(g, b)
            os.remove(g)
        elif ext == ".wav":                     # recorder crashed: sizes still zero
            i = raw.find(b"data")
            open(b, "wb").write(raw[:4] + bytes(4) + raw[8:i + 4] + bytes(4) + raw[i + 8:int(len(raw) * .8)])
        else:
            h = len(raw) // 3
            open(b, "wb").write(raw[:h] + random.Random(9).randbytes(3000) + raw[h + 3000:int(len(raw) * .8)])
        r = R.repair_audio(b, d)
        sec = len(pcm(r.output)) / 16000 if r.ok else 0
        check(f"audio {ext}", r.ok and sec > (5.5 if ext in (".ogg", ".opus") else 7) and not R.is_damaged(r.output), f"{sec:.1f} of 12 s; {r.message}")


def photos():
    from PIL import Image, ImageChops, ImageStat
    d = folder("photo")
    im = Image.effect_noise((800, 600), 60).convert("RGB")
    ex = Image.Exif()
    ex[271] = "Canon"
    for ext in ("webp", "jpg", "png", "gif", "bmp", "tif"):
        g, b = f"{d}/g.{ext}", f"{d}/b.{ext}"
        im.save(g, **({"exif": ex.tobytes()} if ext == "jpg" else {}))
        raw = open(g, "rb").read()
        open(b, "wb").write(raw[:int(len(raw) * .7)])
        shutil.rmtree(o := folder("photo-out"))
        r = R.repair_photo(b, folder("photo-out"))
        if ext == "webp":                       # WebP cannot be decoded in part
            check("webp cut off is reported honestly", not r.ok and not os.listdir(o), r.message)
            continue
        ok = r.ok
        if ok:
            top = (0, 350, 800, 600) if ext == "bmp" else (0, 0, 800, 250)     # BMP starts at the bottom
            diff = ImageChops.difference(Image.open(r.output).convert("RGB").crop(top),
                                         Image.open(g).convert("RGB").crop(top)).convert("L")
            ok = ImageStat.Stat(diff).mean[0] < 6
        check(f"photo {ext} cut off", ok, r.message)
    raw = open(f"{d}/g.jpg", "rb").read()
    q = R._scan_start(raw)
    open(f"{d}/h.jpg", "wb").write(b"\xff\xd8" + os.urandom(q - 2) + raw[q:])
    r = R.repair_photo(f"{d}/h.jpg", d, f"{d}/g.jpg")
    ok = r.ok and Image.open(r.output).size == (800, 600)
    check("photo with destroyed header + sample", ok, r.message)
    open(f"{d}/raw.cr2", "wb").write(b"II*\0" + os.urandom(5000) + raw + os.urandom(90000))
    r = R.repair_photo(f"{d}/raw.cr2", d)
    check("camera RAW: embedded JPEG", r.ok and open(r.output, "rb").read() == raw, r.message)


def documents():
    d = folder("docs")
    ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    rnd = random.Random(3)
    para = [" ".join(rnd.choice("alfa beta gama delta omega casa masa".split()) + str(rnd.randint(0, 999))
                     for _ in range(12)) for _ in range(3000)]
    doc = f"<?xml version='1.0'?><w:document {ns}><w:body>" + "".join(
        f"<w:p><w:r><w:t>{t}</w:t></w:r></w:p>" for t in para) + "</w:body></w:document>"
    with zipfile.ZipFile(f"{d}/a.docx", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Override PartName="/word/document.xml" ContentType="x"/><Override PartName="/word/gone.xml" ContentType="x"/></Types>')
        z.writestr("_rels/.rels", '<Relationships><Relationship Id="rId1" Type="t" Target="word/document.xml"/>'
                   '<Relationship Id="rId2" Type="t" Target="docProps/app.xml"/></Relationships>')
        z.writestr("word/document.xml", doc)
        z.writestr("docProps/app.xml", "<Properties/>")
    raw = open(f"{d}/a.docx", "rb").read()
    import xml.dom.minidom as dom
    for name, data, least in (("no index", raw[:raw.rfind(b"PK\1\2") - 200], 3000), ("half", raw[:len(raw) // 2], 1200),
                              ("hole", raw[:40000] + os.urandom(800) + raw[40800:], 500)):
        open(f"{d}/b.docx", "wb").write(data)
        r = R.repair_document(f"{d}/b.docx", d)
        n = 0
        if r.ok:
            with zipfile.ZipFile(r.output) as z:
                x = z.read("word/document.xml").decode()
                dom.parseString(x)
                dom.parseString(z.read("[Content_Types].xml"))
                assert z.testzip() is None
                n = sum(a == b for a, b in zip(re.findall(r"<w:t>(.*?)</w:t>", x), para))
            os.remove(r.output)
        check(f"docx {name}", n >= least, f"{n} of 3000 paragraphs; {r.message}")
    worst = 3000
    for i in range(60):                          # damage in many places: the result must always be valid
        q = random.Random(i)
        o = q.randrange(20000, len(raw) - 5000)
        open(f"{d}/c.docx", "wb").write(raw[:o] + q.randbytes(800) + raw[o + 800:])
        r = R.repair_document(f"{d}/c.docx", d)
        with zipfile.ZipFile(r.output) as z:
            x = z.read("word/document.xml").decode()
        os.remove(r.output)
        dom.parseString(x)
        worst = min(worst, sum(a == b for a, b in zip(re.findall(r"<w:t>(.*?)</w:t>", x), para)))
    check("docx damaged in 60 different places", worst > 200, f"at least {worst} paragraphs each time")
    with zipfile.ZipFile(f"{d}/a.odt", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/vnd.oasis.opendocument.text")
        z.writestr("content.xml", doc)
        z.writestr("META-INF/manifest.xml", "<x/>")
    raw = open(f"{d}/a.odt", "rb").read()
    open(f"{d}/b.odt", "wb").write(raw[:raw.find(b"META-INF")])
    r = R.repair_document(f"{d}/b.odt", d)
    ok = r.ok
    if ok:
        with zipfile.ZipFile(r.output) as z:
            ok = "content.xml" in z.read("META-INF/manifest.xml").decode() and z.read("content.xml").decode() == doc \
                and z.namelist()[0] == "mimetype"
    check("odt without its file list", ok, r.message)
    pg = [f"BT /F1 24 Tf 72 700 Td (Pagina {i}) Tj ET ".encode() * 30 for i in range(1, 13)]
    objs = [b"<</Type/Catalog/Pages 2 0 R>>",
            b"<</Type/Pages/MediaBox[0 0 612 792]/Count 12/Kids[" + b" ".join(b"%d 0 R" % (4 + 2 * i) for i in range(12)) + b"]>>",
            b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    for i, t in enumerate(pg):
        z = zlib.compress(t)
        objs += [b"<</Type/Page/Parent 2 0 R/Resources<</Font<</F1 3 0 R>>>>/Contents %d 0 R>>" % (5 + 2 * i),
                 b"<</Length %d/Filter/FlateDecode>>\nstream\n" % len(z) + z + b"\nendstream"]
    pdf = b"%PDF-1.5\n" + b"".join(b"%d 0 obj\n" % n + o + b"\nendobj\n" for n, o in enumerate(objs, 1))
    tail = b"trailer\n<</Size 40/Root 1 0 R>>\nstartxref\n999999\n%%EOF\n"
    # The same document with page objects packed in an object stream (PDF 1.5)
    small = {n: o for n, o in enumerate(objs, 1) if b"stream" not in o}
    idx, body = b"", b""
    for n, o in small.items():
        idx += b"%d %d " % (n, len(body))
        body += o + b" "
    z = zlib.compress(idx + body)
    new = b"%PDF-1.5\n" + b"".join(b"%d 0 obj\n" % n + o + b"\nendobj\n" for n, o in enumerate(objs, 1) if n not in small) + \
        b"90 0 obj\n<</Type/ObjStm/N %d/First %d/Length %d/Filter/FlateDecode>>\nstream\n" % (len(small), len(idx), len(z)) + \
        z + b"\nendstream\nendobj\n"
    for name, data, least in (("wrong index", pdf + tail, 12), ("half", pdf[:len(pdf) // 2], 5), ("packed, cut", new, 12)):
        open(f"{d}/b.pdf", "wb").write(data)
        bad = R.is_damaged(f"{d}/b.pdf")
        r = R.repair_document(f"{d}/b.pdf", d)
        n = 0
        if r.ok:
            o = open(r.output, "rb").read()
            n = len(re.findall(rb"/Type\s*/Page(?![A-Za-z])", o))
            x = int(re.search(rb"startxref\n(\d+)", o).group(1))
            assert o[x:x + 4] == b"xref"
            if shutil.which("pdftotext"):
                t = subprocess.run(["pdftotext", r.output, "-"], capture_output=True, text=True).stdout
                n = len(set(re.findall(r"Pagina (\d+)", t)))
            assert not R.is_damaged(r.output)
            os.remove(r.output)
        check(f"pdf {name}", bad and n >= least, f"{n} of 12 pages; {r.message}")
    db = sqlite3.connect(f"{d}/a.sqlite")
    db.execute("create table msgs(id integer primary key, body text, pic blob)")
    db.execute("create table people(name text)")
    db.executemany("insert into msgs values(?,?,?)", [(i, f"mesaj {i} ăîș" * 5, bytes([i % 256]) * 40) for i in range(1, 5001)])
    db.executemany("insert into people values(?)", [(f"p{i}",) for i in range(50)])
    db.commit()
    db.close()
    raw = bytearray(open(f"{d}/a.sqlite", "rb").read())
    raw[400000:412000] = os.urandom(12000)
    open(f"{d}/b.sqlite", "wb").write(raw)
    r = R.repair_document(f"{d}/b.sqlite", d)
    n = p = 0
    if r.ok:
        c = sqlite3.connect(r.output)
        n = c.execute("select count(*) from msgs where body like 'mesaj '||id||' ăîș%'").fetchone()[0]
        p = c.execute("select count(*) from people").fetchone()[0]
        c.close()
    check("sqlite with damaged pages", n > 4000 and p == 50 and R.is_damaged(f"{d}/b.sqlite"), f"{n} of 5000 rows; {r.message}")
    text = "".join(f"line {i}\n" for i in range(50000)).encode()
    open(f"{d}/n.txt.gz", "wb").write(gzip.compress(text)[:60000])
    r = R.repair_document(f"{d}/n.txt.gz", d)
    check("gzip cut off", r.ok and text.startswith(open(r.output, "rb").read()) and os.path.getsize(r.output) > 100000, r.message)
    b = io.BytesIO()
    with tarfile.open(fileobj=b, mode="w") as t:
        for i in range(10):
            ti = tarfile.TarInfo(f"f{i}")
            ti.size = 5000
            t.addfile(ti, io.BytesIO(bytes([65 + i]) * 5000))
    open(f"{d}/x.tar", "wb").write(b.getvalue()[:40000])
    r = R.repair_document(f"{d}/x.tar", d)
    check("tar cut off", r.ok and len(tarfile.open(r.output).getnames()) == 7, r.message)
    open(f"{d}/x.svg", "wb").write(b"<svg xmlns='http://www.w3.org/2000/svg'><g><rect width='5'/><circle r='4'/><pa" + bytes(500))
    r = R.repair_document(f"{d}/x.svg", d)
    check("svg cut off", r.ok and dom.parse(r.output) is not None, r.message)
    for n in ("b.docx", "b.pdf", "b.sqlite", "x.mp4", "x.jpg", "x.mp3"):       # pure garbage must fail cleanly
        d2 = folder("garbage")
        open(f"{d2}/{n}", "wb").write(os.urandom(200000))
        o2 = folder("garbage-out")
        r = R.repair_any(f"{d2}/{n}", o2)
        check(f"garbage {n}", not r.ok and r.message and not os.listdir(o2), r.message)
        shutil.rmtree(o2)


if __name__ == "__main__":
    for part in (videos, audio, photos, documents):
        if len(sys.argv) < 2 or part.__name__ in sys.argv[1:]:
            part()
    shutil.rmtree(W, ignore_errors=True)
    print("ALL PASSED" if not FAILED else f"FAILED: {FAILED}")
    sys.exit(1 if FAILED else 0)
