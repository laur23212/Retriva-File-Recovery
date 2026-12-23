"""Video and photo repair.

Video
  * Quick repair - remux with FFmpeg, discarding corrupt packets and
    regenerating timestamps/index; falls back to re-encoding.
  * Advanced repair (needs a *sample* video from the same camera/settings) -
    for MP4/MOV files whose index ("moov") is missing or broken, e.g. a camera
    that lost power while recording. The H.264/H.265 frames are pulled out of
    the raw "mdat" data, the codec parameters are copied from the sample, and
    a new playable file is written.

Photo
  * Rebuild truncated/partially corrupt JPEG/PNG with Pillow.
  * Header transplant from a sample photo (same camera + resolution) for JPEGs
    whose header is damaged.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from dataclasses import dataclass

IS_WIN = sys.platform == "win32"
_NOWIN = 0x08000000 if IS_WIN else 0


def _tool(name: str) -> str | None:
    exe = name + (".exe" if IS_WIN else "")
    here = os.path.dirname(sys.executable if getattr(sys, "frozen", False) else __file__)
    for d in (os.path.join(here, "ffmpeg"), here, os.path.join(here, "..", "..", "ffmpeg")):
        p = os.path.join(d, exe)
        if os.path.isfile(p):
            return p
    return shutil.which(name) or next(         # Mac apps do not see the Homebrew folders
        (p for p in (f"/opt/homebrew/bin/{name}", f"/usr/local/bin/{name}")
         if sys.platform == "darwin" and os.path.isfile(p)), None)


def ffmpeg_path():
    return _tool("ffmpeg")


def ffprobe_path():
    return _tool("ffprobe")


@dataclass
class RepairResult:
    ok: bool
    output: str = ""
    message: str = ""


def probe(path: str) -> dict | None:
    fp = ffprobe_path()
    if not fp:
        return None
    r = subprocess.run([fp, "-v", "error", "-print_format", "json", "-show_streams",
                        "-show_format", path], capture_output=True, text=True,
                       creationflags=_NOWIN)
    try:
        d = json.loads(r.stdout or "{}")
        return d if d.get("streams") else None
    except json.JSONDecodeError:
        return None


def _playable(path: str) -> bool:
    if not os.path.exists(path) or os.path.getsize(path) < 1024:
        return False
    d = probe(path)
    if not d:
        return False
    try:
        return float(d.get("format", {}).get("duration", 0)) > 0
    except ValueError:
        return False


def _out_name(src: str, out_dir: str, ext: str | None = None) -> str:
    base, e = os.path.splitext(os.path.basename(src))
    out = os.path.join(out_dir, f"{base}_repaired{ext or e or '.mp4'}")
    i = 2
    while os.path.exists(out):
        out = os.path.join(out_dir, f"{base}_repaired ({i}){ext or e}")
        i += 1
    return out


def _run_ff(args, cancelled=None) -> bool:
    ff = ffmpeg_path()
    p = subprocess.Popen([ff, "-hide_banner", "-loglevel", "error", "-y", *args],
                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=_NOWIN)
    while p.poll() is None:
        try:
            p.wait(0.3)
        except subprocess.TimeoutExpired:
            if cancelled and cancelled():
                p.kill()
                return False
    return p.returncode == 0


def quick_video_repair(src: str, out_dir: str, cancelled=None) -> RepairResult:
    if not ffmpeg_path():
        return RepairResult(False, message="FFmpeg not found. Install FFmpeg or place it in "
                                           "the 'ffmpeg' folder next to Retriva.")
    ext = os.path.splitext(src)[1].lower()
    cont = ext if ext in (".mp4", ".mov", ".mkv", ".m4v", ".avi", ".ts", ".mts", ".wmv",
                          ".asf", ".flv", ".mpg", ".webm", ".3gp", ".mxf") else ".mp4"
    out = _out_name(src, out_dir, cont)
    base = ["-err_detect", "ignore_err", "-fflags", "+genpts+discardcorrupt+igndts", "-i", src]
    if _run_ff(base + ["-map", "0:v?", "-map", "0:a?", "-c", "copy",
                       *(["-movflags", "+faststart"] if cont in (".mp4", ".mov", ".m4v") else []),
                       out], cancelled) and _playable(out):
        return RepairResult(True, out, "Repaired by rebuilding the container (no quality loss)")
    out2 = _out_name(src, out_dir, ".mp4")
    enc = (["-c:v", "libx264", "-preset", "veryfast", "-crf", "18"],   # GPL FFmpeg builds
           ["-c:v", "mpeg4", "-q:v", "2"])                              # LGPL builds
    if any(_run_ff(base + ["-map", "0:v?", "-map", "0:a?", *e, "-c:a", "aac",
                           "-movflags", "+faststart", out2], cancelled) and _playable(out2)
           for e in enc):
        if os.path.exists(out) and out != out2:
            os.remove(out)
        return RepairResult(True, out2, "Repaired by re-encoding the damaged parts")
    for p in (out, out2):
        if os.path.exists(p):
            os.remove(p)
    return RepairResult(False, message="Quick repair failed. If this is an MP4/MOV from a "
                                       "camera, try Advanced repair with a sample video.")


# ----------------------------------------------------------- advanced (MP4)
def _boxes(data: bytes, start: int, end: int):
    p = start
    while p + 8 <= end:
        sz, typ = struct.unpack_from(">I4s", data, p)
        hdr = 8
        if sz == 1:
            sz = struct.unpack_from(">Q", data, p + 8)[0]
            hdr = 16
        elif sz == 0:
            sz = end - p
        if sz < hdr:
            break
        yield typ, p, p + hdr, min(p + sz, end)
        p += sz


def _video_config(sample: str):
    """Return (codec, nal_len_size, [parameter-set NALs], fps) from a sample file."""
    with open(sample, "rb") as fh:
        data = fh.read()
    moov = next(((s, e) for t, _, s, e in _boxes(data, 0, len(data)) if t == b"moov"), None)
    if not moov:
        raise ValueError("The sample video has no index (moov) either - choose a sample that plays.")
    container = {b"trak", b"mdia", b"minf", b"stbl"}

    def find(start, end, want, depth=0):
        for t, _, s, e in _boxes(data, start, end):
            if t == want:
                yield s, e
            elif t in container and depth < 6:
                yield from find(s, e, want, depth + 1)

    for t, _, s, e in _boxes(data, *moov):
        if t != b"trak":
            continue
        hd = next(find(s, e, b"hdlr"), None)
        if not hd or data[hd[0] + 8:hd[0] + 12] != b"vide":
            continue
        stsd = next(find(s, e, b"stsd"), None)
        if not stsd:
            continue
        entry = stsd[0] + 8
        esz, etyp = struct.unpack_from(">I4s", data, entry)
        for ct, _, cs, ce in _boxes(data, entry + 86, entry + esz):
            if ct == b"avcC":
                c = data[cs:ce]
                nls = (c[4] & 3) + 1
                ps, p = [], 6
                for _ in range(c[5] & 0x1F):
                    ln = struct.unpack_from(">H", c, p)[0]
                    ps.append(c[p + 2:p + 2 + ln]); p += 2 + ln
                for _ in range(c[p]):
                    ln = struct.unpack_from(">H", c, p + 1)[0]
                    ps.append(c[p + 3:p + 3 + ln]); p += 2 + ln
                return "h264", nls, ps, _fps(sample)
            if ct in (b"hvcC",):
                c = data[cs:ce]
                nls = (c[21] & 3) + 1
                ps, p = [], 23
                for _ in range(c[22]):
                    n = struct.unpack_from(">H", c, p + 1)[0]; p += 3
                    for _ in range(n):
                        ln = struct.unpack_from(">H", c, p)[0]
                        ps.append(c[p + 2:p + 2 + ln]); p += 2 + ln
                return "hevc", nls, ps, _fps(sample)
        raise ValueError(f"Unsupported video codec in sample ({etyp.decode(errors='ignore')}).")
    raise ValueError("No video track found in the sample.")


def _fps(sample):
    d = probe(sample) or {}
    for s in d.get("streams", []):
        if s.get("codec_type") == "video":
            try:
                a, b = s.get("avg_frame_rate", "30/1").split("/")
                return float(a) / float(b) if float(b) else 30.0
            except Exception:
                return 30.0
    return 30.0


def _valid_nal(codec, b0, b1):
    if b0 & 0x80:
        return False
    if codec == "h264":
        t = b0 & 0x1F
        return t in (1, 5, 6, 7, 8, 9) and (t != 5 or b0 & 0x60) and (t != 6 or not b0 & 0x60)
    t = (b0 >> 1) & 0x3F
    return (b0 & 1) == 0 and (b1 >> 3) == 0 and (b1 & 7) >= 1 and \
        (t <= 9 or 16 <= t <= 21 or 32 <= t <= 40)


def _slice_start(codec, buf, i):
    """True if a NAL at buf[i] is the first slice of a picture (strong signal)."""
    if i + 3 > len(buf):
        return False
    b0 = buf[i]
    if codec == "h264":
        return (b0 & 0x1F) in (1, 5) and not b0 & 0x80 and bool(buf[i + 1] & 0x80)
    t = (b0 >> 1) & 0x3F
    return (t <= 9 or 16 <= t <= 21) and (b0 & 1) == 0 and (buf[i + 1] >> 3) == 0 \
        and (buf[i + 1] & 7) >= 1 and bool(buf[i + 2] & 0x80)


def advanced_video_repair(src: str, sample: str, out_dir: str, cancelled=None,
                          progress=None) -> RepairResult:
    if not ffmpeg_path():
        return RepairResult(False, message="FFmpeg not found.")
    try:
        codec, nls, params, fps = _video_config(sample)
    except Exception as e:
        return RepairResult(False, message=str(e))
    size = os.path.getsize(src)
    with open(src, "rb") as fh:
        head = fh.read(1 << 20)
    start, end = None, size
    for t, p, s, e in _boxes(head, 0, len(head)):
        if t == b"mdat":
            start = s
            raw_sz = struct.unpack_from(">I", head, p)[0]
            if raw_sz > 1:
                end = min(size, p + raw_sz) if raw_sz != 1 else size
            break
    if start is None:
        i = head.find(b"mdat")
        start = i + 4 if i >= 4 else 0
    hdr_bytes = 2 if codec == "hevc" else 1
    tmp = tempfile.mkdtemp(prefix="retriva-repair-")
    raw = os.path.join(tmp, "video." + ("h265" if codec == "hevc" else "h264"))
    sc = b"\x00\x00\x00\x01"
    nals = 0
    pat = re.compile(rb"\x00[\x00-\x7f]", re.S)
    with open(src, "rb") as fh, open(raw, "wb") as out:
        for ps in params:
            out.write(sc + ps)
        pos = start
        buf_off, buf = pos, b""
        while pos + nls + hdr_bytes < end:
            if cancelled and cancelled():
                shutil.rmtree(tmp, ignore_errors=True)
                return RepairResult(False, message="Cancelled")
            if pos + 16 > buf_off + len(buf) or pos < buf_off:
                fh.seek(pos)
                buf_off, buf = pos, fh.read(8 << 20)
                if progress:
                    progress(pos - start, end - start)
            o = pos - buf_off
            ln = int.from_bytes(buf[o:o + nls], "big")
            ok = 0 < ln < (16 << 20) and pos + nls + ln <= end and \
                o + nls + hdr_bytes <= len(buf) and \
                _valid_nal(codec, buf[o + nls], buf[o + nls + 1] if hdr_bytes == 2 else 0)
            if ok:
                nal_end = o + nls + ln
                if nal_end > len(buf):
                    fh.seek(pos + nls)
                    nal = fh.read(ln)
                else:
                    nal = buf[o + nls:nal_end]
                out.write(sc + nal)
                nals += 1
                pos += nls + ln
                continue
            # Not a video NAL here (audio or garbage): find the next plausible one.
            m = pat.search(buf, o + 1) if nls == 4 else None
            found = False
            while m and m.start() + nls + hdr_bytes + 8 < len(buf):
                q = m.start()
                ln2 = int.from_bytes(buf[q:q + nls], "big")
                if 0 < ln2 < (16 << 20) and _valid_nal(
                        codec, buf[q + nls], buf[q + nls + 1] if hdr_bytes == 2 else 0):
                    nx = q + nls + ln2
                    if _slice_start(codec, buf, q + nls) or (
                            nx + nls + hdr_bytes < len(buf) and buf[q + nls] & 0x1F in (6, 7, 8, 9)
                            and _valid_nal(codec, buf[nx + nls],
                                           buf[nx + nls + 1] if hdr_bytes == 2 else 0)):
                        pos = buf_off + q
                        found = True
                        break
                m = pat.search(buf, q + 1)
            if not found:
                pos = buf_off + max(o + 1, len(buf) - 64)
    if nals < 10:
        shutil.rmtree(tmp, ignore_errors=True)
        return RepairResult(False, message="No usable video frames found in this file.")
    out = _out_name(src, out_dir, ".mp4")
    ok = _run_ff(["-fflags", "+genpts", "-r", f"{fps:.3f}", "-f", codec, "-i", raw,
                  "-c", "copy", "-movflags", "+faststart", out], cancelled)
    shutil.rmtree(tmp, ignore_errors=True)
    if ok and _playable(out):
        return RepairResult(True, out, "Rebuilt the video stream using the sample's settings "
                                       "(audio could not be restored)")
    return RepairResult(False, message="Could not rebuild the video from its raw data.")


# ------------------------------------------------------------------- photos
def repair_photo(src: str, out_dir: str, sample: str | None = None) -> RepairResult:
    try:
        from PIL import Image, ImageFile
    except ImportError:
        return RepairResult(False, message="Pillow is not installed.")
    ImageFile.LOAD_TRUNCATED_IMAGES = True
    ext = os.path.splitext(src)[1].lower()
    out = _out_name(src, out_dir, ".jpg" if ext in (".jpg", ".jpeg") else ".png")
    data = open(src, "rb").read()
    attempts = [data]
    if sample and ext in (".jpg", ".jpeg"):
        s = open(sample, "rb").read()
        si, bi = s.find(b"\xff\xda"), data.find(b"\xff\xda")
        if si > 0 and bi > 0:
            attempts.append(s[:si] + data[bi:])          # transplant header
        if si > 0:
            attempts.append(s[:si] + data[max(0, len(data) - (len(s) - si)):]) if bi < 0 else None
        if not data.endswith(b"\xff\xd9"):
            attempts.append(attempts[-1] + b"\xff\xd9")
    import io
    for a in [x for x in attempts if x]:
        try:
            im = Image.open(io.BytesIO(a))
            im.load()
            im.convert("RGB").save(out, quality=95) if out.endswith(".jpg") else im.save(out)
            how = "header rebuilt from sample" if a is not data else "damaged data skipped"
            return RepairResult(True, out, f"Photo repaired ({how}); grey areas were unrecoverable")
        except Exception:
            continue
    return RepairResult(False, message="Could not decode the photo. Try again with a sample "
                                       "photo taken by the same camera at the same resolution.")


# ------------------------------------------------- previews and checking ----
def video_frame(path: str, width: int = 320) -> bytes | None:
    """One picture from a video as PNG data (None: no FFmpeg or no readable frame)."""
    ff = ffmpeg_path()
    if not ff:
        return None
    for seek in (["-ss", "1"], []):
        try:
            r = subprocess.run([ff, "-hide_banner", "-loglevel", "error", *seek, "-i", path, "-an",
                                "-frames:v", "1", "-vf", f"scale={width}:-2", "-f", "image2pipe",
                                "-c:v", "png", "-"], capture_output=True, timeout=30,
                               stdin=subprocess.DEVNULL, creationflags=_NOWIN)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if r.stdout:
            return r.stdout
    return None


PHOTO_CHECK = (".jpg", ".jpeg", ".png")
VIDEO_CHECK = (".mp4", ".mov", ".m4v", ".mkv", ".avi", ".3gp", ".mts", ".m2ts", ".wmv", ".webm",
               ".mpg", ".flv")


def is_damaged(path: str) -> bool | None:
    """True/False for photos and videos that can be checked, None for everything else."""
    ext = os.path.splitext(path)[1].lower()
    if ext in PHOTO_CHECK:
        try:
            from PIL import Image, ImageFile
        except ImportError:
            return None
        ImageFile.LOAD_TRUNCATED_IMAGES = False
        try:
            with Image.open(path) as im:
                im.load()
            return False
        except Exception:
            return True
    if ext in VIDEO_CHECK and ffmpeg_path() and ffprobe_path():
        if not _playable(path):
            return True
        r = subprocess.run([ffmpeg_path(), "-v", "error", "-i", path, "-map", "0:v:0?", "-c", "copy",
                            "-f", "null", "-"], capture_output=True, stdin=subprocess.DEVNULL,
                           creationflags=_NOWIN)
        return r.returncode != 0
    return None


def repair_recovered(paths: list[str], out_dir: str, progress=None, cancelled=None) -> dict:
    """Check recovered photos and videos; save repaired *copies* of damaged ones to
    ``out_dir``. The recovered files themselves are never changed."""
    res = {"checked": 0, "damaged": 0, "repaired": []}
    for i, p in enumerate(paths):
        if cancelled and cancelled():
            break
        if progress:
            progress(i, len(paths), os.path.basename(p))
        bad = is_damaged(p)
        if bad is None:
            continue
        res["checked"] += 1
        if not bad:
            continue
        res["damaged"] += 1
        os.makedirs(out_dir, exist_ok=True)
        photo = p.lower().endswith(PHOTO_CHECK)
        r = repair_photo(p, out_dir) if photo else quick_video_repair(p, out_dir, cancelled)
        if r.ok:
            res["repaired"].append(r.output)
    return res
