"""Repair of videos, photos, sound files and documents. The original is never changed.

Video
  * Quick repair - remux with FFmpeg, discarding corrupt packets and regenerating
    timestamps/index; falls back to re-encoding.
  * MP4/MOV recordings that were never closed (no "moov" index), e.g. a camera that lost
    power: rebuilt by mp4repair.py, with a good video from the same camera as a guide.
    Quick repair looks for one in the same folder; Advanced repair lets the user choose.

Photo
  * Rebuild cut-off or partly damaged pictures with Pillow; transplant the header of a
    sample photo (same camera + size) into JPEGs whose header is damaged.
  * Camera RAW, HEIC, PSD: save the full-size JPEG that these files carry inside.

Sound: skip damage, correct sizes, rebuild M4A.  Documents, archives, databases: docrepair.py.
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
    share: float = 1.0       # part of the raw data that could be used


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
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, creationflags=_NOWIN)     # an unread pipe fills up and blocks
    while p.poll() is None:
        try:
            p.wait(0.3)
        except subprocess.TimeoutExpired:
            if cancelled and cancelled():
                p.kill()
                return False
    return p.returncode == 0


def quick_video_repair(src: str, out_dir: str, cancelled=None, progress=None) -> RepairResult:
    if not ffmpeg_path():
        return RepairResult(False, message="FFmpeg not found. Install FFmpeg or place it in "
                                           "the 'ffmpeg' folder next to Retriva.")
    ext = os.path.splitext(src)[1].lower()
    family = ext in MP4_EXTS + M4A_EXTS[:2] and _is_mp4(src)
    if family and not probe(src):            # no index: a recording that was never closed
        r = auto_rebuild(src, out_dir, cancelled, progress)
        return r if r.ok or r.message == "Cancelled" else _mjpeg_rescue(src, out_dir, cancelled) or r
    f = (probe(src) or {}).get("format", {})
    if f.get("probe_score", 100) <= 25 and f.get("format_name") in ("h263", "h261", "m4v", "mpegvideo", "mjpeg", "vc1",
                                                                    "dirac", "cavsvideo"):
        return RepairResult(False, message="Too little of this video is left to repair it.")   # noise, not video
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
    if family:
        return auto_rebuild(src, out_dir, cancelled, progress)
    return RepairResult(False, message="Too little of this video is left to repair it.")


def _mjpeg_rescue(src: str, out_dir: str, cancelled=None) -> RepairResult | None:
    """Older cameras record a row of JPEG pictures; those need no index."""
    with open(src, "rb") as fh:
        if fh.read(16 << 20).count(b"\xff\xd8\xff") < 10:
            return None
    out = _out_name(src, out_dir, ".mov")
    if _run_ff(["-err_detect", "ignore_err", "-f", "mjpeg", "-framerate", "30", "-i", src, "-c:v", "copy",
                out], cancelled) and _playable(out):
        return RepairResult(True, out, "Rebuilt from its single pictures at 30 per second (no sound)")
    if os.path.exists(out):
        os.remove(out)
    return None


# ------------------------------------------------------------------- audio
AUDIO_EXTS = (".mp3", ".wav", ".m4a", ".m4b", ".aac", ".flac", ".ogg", ".opus", ".oga", ".wma", ".amr", ".aif",
              ".aiff", ".ac3", ".caf", ".w64", ".wv", ".mka")


def repair_audio(src: str, out_dir: str, sample: str | None = None, cancelled=None) -> RepairResult:
    ext = os.path.splitext(src)[1].lower()
    if ext in (".wav",):
        r = _repair_wav(src, out_dir)
        if r:
            return r
    if not ffmpeg_path():
        return RepairResult(False, message="FFmpeg not found.")
    if ext in (".m4a", ".m4b") and not probe(src):
        return rebuild_mp4(src, out_dir, sample, cancelled) if sample else auto_rebuild(src, out_dir, cancelled)
    out = _out_name(src, out_dir)
    base = ["-err_detect", "ignore_err", "-fflags", "+genpts+discardcorrupt", "-i", src, "-map", "0:a:0"]
    if _run_ff(base + ["-c", "copy", out], cancelled) and _seconds(out, "audio") > 0 and not is_damaged(out):
        return RepairResult(True, out, "Repaired without quality loss")
    if _run_ff(base + ["-af", "aresample=async=1", *(["-q:a", "0"] if ext in (".mp3", ".ogg", ".oga") else []),
                       out], cancelled) and _seconds(out, "audio") > 0:
        return RepairResult(True, out, "Repaired by re-encoding; damaged moments were skipped")
    if os.path.exists(out):
        os.remove(out)
    return RepairResult(False, message="Too little of this recording is left to repair it.")


def _repair_wav(src: str, out_dir: str) -> RepairResult | None:
    """Recorders write the sizes last; after a crash they are 0. Work them out again."""
    size = os.path.getsize(src)
    with open(src, "rb") as fh:
        h = fh.read(1 << 16)
    i = h.find(b"data", 12)
    if h[:4] != b"RIFF" or h[8:12] != b"WAVE" or i < 0 or b"fmt " not in h[:i] or size - i - 8 <= 0:
        return None
    said = struct.unpack_from("<I", h, i + 4)[0]
    if 0 < said <= size - i - 8 and struct.unpack_from("<I", h, 4)[0] <= size:
        return None                                   # sizes are fine, the damage is elsewhere
    align = struct.unpack_from("<H", h, h.find(b"fmt ") + 20)[0] or 1
    n = min((size - i - 8) // align * align, 0xFFFFFFFF - i - 8)
    out = _out_name(src, out_dir)
    with open(src, "rb") as a, open(out, "wb") as b:
        b.write(h[:4] + struct.pack("<I", n + (n & 1) + i) + h[8:i + 4] + struct.pack("<I", n))
        a.seek(i + 8)
        left = n
        while left:
            d = a.read(min(left, 4 << 20))
            if not d:
                break
            b.write(d)
            left -= len(d)
        b.write(b"\0" * (n & 1))
    return RepairResult(True, out, "Sizes corrected, no quality loss")


# ------------------------------------------------------- documents, archives, databases
def repair_document(src: str, out_dir: str) -> RepairResult:
    from . import docrepair as d
    ext = os.path.splitext(src)[1].lower()
    with open(src, "rb") as fh:
        head = fh.read(1024)
    out = _out_name(src, out_dir)
    try:
        if ext == ".pdf" or b"%PDF-" in head:
            msg = d.repair_pdf(src, out)
        elif head[:16] == b"SQLite format 3\0" or ext in d.SQLITE_EXTS:
            msg = d.repair_sqlite(src, out)
        elif ext in d.PACKED_EXTS:
            out, msg = d.repair_packed(src, out)
        elif ext in d.TEXT_EXTS:
            msg = d.repair_text(src, out)
        else:
            msg = d.repair_zip(src, out)
        return RepairResult(True, out, msg)
    except d.Failed as e:
        why = str(e)
    except (struct.error, ValueError, IndexError, MemoryError) as e:
        why = f"This file is too damaged to repair ({e})."
    if os.path.exists(out):
        os.remove(out)
    return RepairResult(False, message=why)


# ---------------------------------------- recordings that were never closed (MP4/MOV)
MP4_EXTS = (".mp4", ".mov", ".m4v", ".3gp", ".3g2", ".insv", ".lrv", ".360", ".qt")
M4A_EXTS = (".m4a", ".m4b", ".aac")


def _is_mp4(path: str) -> bool:
    with open(path, "rb") as fh:
        h = fh.read(16)
    return h[4:8] in (b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip")


def _seconds(path: str, kind: str) -> float:
    for s in (probe(path) or {}).get("streams", []):
        if s.get("codec_type") == kind:
            try:
                return float(s.get("duration") or 0)
            except ValueError:
                return 0.0
    return 0.0


def _decode_errors(path: str, seconds: int = 6) -> int:
    """How many complaints the decoder has about the start of a video (0 = clean)."""
    r = subprocess.run([ffmpeg_path(), "-v", "error", "-i", path, "-t", str(seconds), "-map", "0:v:0",
                        "-f", "null", "-"], capture_output=True, stdin=subprocess.DEVNULL,
                       creationflags=_NOWIN)
    return len(r.stderr.splitlines())


def similar_files(src: str, exts, limit: int = 8) -> list[str]:
    """Working files from the same folder that could serve as a sample, best guess first."""
    folder = os.path.dirname(os.path.abspath(src))
    me, ext = os.path.basename(src), os.path.splitext(src)[1].lower()
    try:
        t = os.path.getmtime(src)
        c = [e for e in os.scandir(folder) if e.is_file() and e.name != me and "_repaired" not in e.name
             and os.path.splitext(e.name)[1].lower() in exts]
        c.sort(key=lambda e: (os.path.splitext(e.name)[1].lower() != ext,
                              -len(os.path.commonprefix([e.name.lower(), me.lower()])),
                              abs(e.stat().st_mtime - t)))
    except OSError:
        return []
    return [e.path for e in c[:limit]]


def _rescue_sound(mm, pieces, entry, rate, tmp, want: float, cancelled, skip: int = 0):
    """Decode sound without an index. Returns (file, seconds) or None."""
    from . import mp4repair as m
    raw = os.path.join(tmp, "sound.bin")
    out = os.path.join(tmp, "sound.m4a")
    codec = entry[4:8]
    if codec in (b".mp3", b"ac-3", b"ec-3"):
        with open(raw, "wb") as fo:
            for off, ln in pieces:
                fo.write(mm[off:off + ln])
        src = ["-f", {b".mp3": "mp3", b"ac-3": "ac3", b"ec-3": "eac3"}[codec], "-i", raw]
    else:
        m.write_mp4(raw, mm, [m.packet_track(pieces, entry, rate)], cancelled)
        src = ["-f", "mov", "-i", raw]
    # The pieces carry no times: string the decoded sound together.
    ok = _run_ff(["-err_detect", "ignore_err", *src, "-map", "0:a:0", "-af",
                  f"asetpts=N/SR/TB,atrim=start={skip / rate if rate and skip < rate else 0:.6f},asetpts=N/SR/TB",
                  "-c:a", "aac", "-b:a", "192k", out], cancelled)
    sec = _seconds(out, "audio") if ok else 0
    if sec < 0.2 or (want and not 0.3 * want <= sec <= 1.15 * want):
        return None
    return out, sec


def _guess_sound(mm, pieces, tmp, want, cancelled):
    """AAC without a sample: try the usual settings, keep what fits the picture best."""
    from . import mp4repair as m
    best = None
    total = 0
    probe_pieces = []
    for p in pieces:                       # a few seconds are enough to tell
        probe_pieces.append(p)
        total += p[1]
        if total > 400_000:
            break
    share = total / max(1, sum(p[1] for p in pieces))
    settings = ((48000, 2), (44100, 2), (48000, 1), (44100, 1), (32000, 2), (16000, 1), (8000, 1),
                (24000, 1), (22050, 1))
    for rate, ch in settings if want else sorted(settings, key=lambda x: x[0] != 44100):
        if cancelled and cancelled():
            raise m.Cancelled
        raw = os.path.join(tmp, "guess.bin")
        entry = m.aac_entry(rate, ch)
        m.write_mp4(raw, mm, [m.packet_track(probe_pieces, entry, rate)])
        r = subprocess.run([ffmpeg_path(), "-hide_banner", "-v", "error", "-stats", "-f", "mov", "-i", raw,
                            "-map", "0:a:0", "-af", "asetpts=N/SR/TB", "-f", "s16le", "-ac", "1",
                            "-ar", str(rate), "-y", raw + ".pcm"], capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, creationflags=_NOWIN)
        try:
            sec = os.path.getsize(raw + ".pcm") / 2 / rate
        except OSError:
            continue
        errs = sum("Error" in x or "error" in x or "invalid" in x.lower() for x in r.stderr.splitlines())
        if want:
            score = errs / max(len(probe_pieces), 1) + abs(sec - want * share) / max(want * share, 1)
        else:                              # sound only: wrong settings stop the decoder early
            score = -int(sec * rate) if sec > 1 else 9
        if sec > 0.2 and (best is None or score < best[0] - 1e-6):
            best = (score, entry, rate)
    if not best or best[0] > 0.35:
        return None
    return _rescue_sound(mm, pieces, best[1], best[2], tmp, want, cancelled)


def rebuild_mp4(src: str, out_dir: str, sample: str | None = None, cancelled=None,
                progress=None) -> RepairResult:
    """Rebuild an MP4/MOV/M4A without a usable index. ``sample``: good file, same device."""
    from . import mp4repair as m
    if not ffmpeg_path() or not ffprobe_path():
        return RepairResult(False, message="FFmpeg not found.")
    if os.path.getsize(src) < 1024:
        return RepairResult(False, message="The file is empty.")
    tmp = tempfile.mkdtemp(prefix="retriva-repair-")
    fh, mm = m.open_map(src)
    out, got = "", 0
    try:
        start, end, _ = m.media_range(mm)
        vid = snd = codec = None
        if sample:
            tracks = m.read_tracks(sample)
            vid = next((t for t in tracks if t.kind == "vide" and t.codec not in (b"jpeg", b"mjpa")), None)
            snd = next((t for t in tracks if t.kind == "soun"), None)
            if vid:
                codec = m.codec_of(vid)
            elif not snd:
                raise ValueError("The sample has no picture or sound that can be used.")
        else:
            codec = m.inband_codec(mm, start, end)
        frames, gaps = [], [(start, end - start, 0)]
        if codec and codec.name == "prores":
            frames, gaps = m.scan_prores(mm, start, end, cancelled)
        elif codec:
            frames, gaps = m.scan_nals(codec, mm, start, end, True, cancelled, progress)
            got = sum(ln for f in frames for _, ln in f.parts)
            if got < 0.4 * (end - start):       # unusual encoder: accept looser data
                f2, g2 = m.scan_nals(codec, mm, start, end, False, cancelled, progress)
                if sum(ln for f in f2 for _, ln in f.parts) > got * 1.2:
                    frames, gaps = f2, g2
        got = sum(ln for f in frames for _, ln in f.parts)
        if codec and (len(frames) < 2 or got < 0.05 * (end - start)):
            return RepairResult(False, message="No usable pictures found in this file"
                                + (" with these settings. Try another sample video." if sample else "."))
        if not codec and not snd and sample is None and \
                os.path.splitext(src)[1].lower() not in M4A_EXTS:
            return RepairResult(False, message="needs-sample")
        video = None
        ext = os.path.splitext(src)[1].lower()
        ext = ext if ext in MP4_EXTS + (".m4a", ".m4b") else ".mp4"
        if frames:
            first = next((i for i, f in enumerate(frames) if f.key), 0)
            frames = frames[first:]              # nothing before a key picture can be shown
            gaps = [g for g in gaps if g[2] >= first]
            if vid:
                video = m.video_track(frames, vid.entry, vid.timescale or 30000,
                                      vid.delta or 1001, vid.matrix, vid.width, vid.height)
            else:
                raw = os.path.join(tmp, "head." + codec.name)
                with open(raw, "wb") as fo:
                    for f in frames[:120]:
                        for off, ln in f.parts:
                            q = off
                            while q < off + ln:
                                k = int.from_bytes(mm[q:q + codec.nls], "big")
                                fo.write(b"\0\0\0\1" + mm[q + codec.nls:q + codec.nls + k])
                                q += codec.nls + k
                st = next(iter((probe(raw) or {}).get("streams", [])), {})
                w, h = int(st.get("width", 0)), int(st.get("height", 0))
                if not w or not h:
                    return RepairResult(False, message="needs-sample")
                try:
                    a, b = next(iter(codec.sps.values())).get("rate") or (
                        (30, 1) if codec.name == "h264" else
                        [int(x) for x in st.get("r_frame_rate", "30/1").split("/")])
                except ValueError:
                    a, b = 30, 1
                if not (a and b and 5 <= a / b <= 480):
                    a, b = 30, 1
                video = m.video_track(frames, m.entry_for(codec, w, h), a, b, b"", w, h)
        want = len(frames) * video["delta"] / video["timescale"] if video else 0
        pieces = m.sound_pieces(mm, gaps, bool(snd and snd.codec in m.PCM))
        sound, pcm, how = None, None, ""
        if pieces:
            if snd and snd.codec in m.PCM:
                pcm = m.pcm_track(pieces, snd.entry)
                if pcm and want:
                    sec = sum(pcm["per_chunk"]) / pcm["timescale"]
                    pcm = pcm if 0.3 * want <= sec <= 1.15 * want else None
            elif snd:
                sound = _rescue_sound(mm, pieces, snd.entry, snd.timescale, tmp, want, cancelled, snd.skip)
            elif not sample:
                sound = _guess_sound(mm, pieces, tmp, want, cancelled)
        if not video:
            if not sound and not pcm:
                return RepairResult(False, message="The sound could not be read. Try a sample recording "
                                                   "from the same device.")
            out = _out_name(src, out_dir, ext if ext != ".mp4" or not sound else ".m4a")
            if sound:
                shutil.move(sound[0], out)
            else:
                m.write_mp4(out, mm, [pcm], cancelled)
            return RepairResult(True, out, "Sound recording rebuilt" + ("" if sample else (
                ". If it plays too fast or too slow, add a good recording from the same device as a sample")))
        out = _out_name(src, out_dir, ext)
        if sound:
            part = os.path.join(tmp, "video.mov")
            m.write_mp4(part, mm, [video], cancelled)
            if not _run_ff(["-i", part, "-i", sound[0], "-map", "0:v:0", "-map", "1:a:0", "-c", "copy",
                            "-movflags", "+faststart", "-f",
                            "mov" if ext in (".mov", ".qt") else "mp4", out], cancelled):
                sound = None
        if not sound:
            m.write_mp4(out, mm, [video] + ([pcm] if pcm else []), cancelled)
        if not _playable(out):
            os.remove(out)
            return RepairResult(False, message="Could not rebuild the video from its raw data.")
        if sound or pcm:
            sec = sound[1] if sound else sum(pcm["per_chunk"]) / pcm["timescale"]
            how = " with sound" + ("" if sec >= 0.95 * want else " (some sound is missing, so it may "
                                                               "drift from the picture)")
        elif snd or (pieces and not sample):
            how = "; the sound could not be restored"
        return RepairResult(True, out, f"Rebuilt {len(frames):,} pictures "
                                       f"({int(want) // 60}:{int(want) % 60:02d}){how}",
                            share=got / max(1, end - start))
    except m.Cancelled:
        if out and os.path.exists(out):
            os.remove(out)
        return RepairResult(False, message="Cancelled")
    except (ValueError, struct.error, IndexError, StopIteration) as e:
        return RepairResult(False, message=str(e) or "Could not read this file.")
    finally:
        try:
            mm.close()
            fh.close()
        except (BufferError, OSError):
            pass
        shutil.rmtree(tmp, ignore_errors=True)


def auto_rebuild(src: str, out_dir: str, cancelled=None, progress=None) -> RepairResult:
    """Rebuild without asking for a sample: settings stored in the recording itself, or a
    good video from the same folder (cameras put them side by side)."""
    r = rebuild_mp4(src, out_dir, None, cancelled, progress)
    if r.ok or r.message == "Cancelled":
        return r
    sound_only = os.path.splitext(src)[1].lower() in M4A_EXTS
    best = None
    for s in similar_files(src, M4A_EXTS if sound_only else MP4_EXTS):
        if cancelled and cancelled():
            break
        if not _playable(s):
            continue
        t = rebuild_mp4(src, out_dir, s, cancelled, progress)
        if t.message == "Cancelled":
            return t
        if not t.ok:
            continue
        errs = 0 if sound_only else 999 if t.share < 0.25 else _decode_errors(t.output)
        if best is None or errs < best[0]:
            if best:
                os.remove(best[1].output)
            best = (errs, t, s)
        else:
            os.remove(t.output)
        if errs <= 2:
            break
    if best and best[0] <= 40:
        best[1].message += f". Used {os.path.basename(best[2])} from the same folder as a guide"
        return best[1]
    if best:
        os.remove(best[1].output)
    return RepairResult(False, message="This recording was never closed, and nothing in its folder "
                                       "matches it. Add a sample: any good video from the same camera "
                                       "with the same settings.")


def advanced_video_repair(src: str, sample: str, out_dir: str, cancelled=None,
                          progress=None) -> RepairResult:
    return rebuild_mp4(src, out_dir, sample, cancelled, progress)


# ------------------------------------------------------------------- photos
JPEG_EXTS = (".jpg", ".jpeg", ".jpe", ".jfif")
RAW_EXTS = (".cr2", ".cr3", ".nef", ".nrw", ".arw", ".sr2", ".srf", ".dng", ".orf", ".rw2", ".pef", ".raf", ".srw",
            ".3fr", ".erf", ".kdc", ".dcr", ".mrw", ".x3f", ".rwl", ".iiq", ".mos", ".mef", ".gpr")
PHOTO_EXTS = JPEG_EXTS + (".png", ".gif", ".bmp", ".webp", ".tif", ".tiff", ".tga", ".ico", ".jp2", ".psd", ".heic",
                          ".heif", ".avif") + RAW_EXTS


def _embedded_jpeg(data: bytes) -> bytes | None:
    """The biggest complete JPEG inside a file (RAW, PSD and HEIC files carry previews)."""
    from .signatures import Reader, r_jpeg

    class Mem:
        size = len(data)

        def read(self, off, n):
            return data[off:off + n]
    r, best, i = Reader(Mem()), (0, 0), data.find(b"\xff\xd8\xff")
    while i != -1:
        try:
            hit = r_jpeg(r, i)
        except Exception:
            hit = None
        if hit and hit.size > best[1]:
            best = (i, hit.size)
        i = data.find(b"\xff\xd8\xff", i + (hit.size if hit else 3))
    return data[best[0]:best[0] + best[1]] if best[1] > 4096 else None


def repair_photo(src: str, out_dir: str, sample: str | None = None) -> RepairResult:
    try:
        from PIL import Image, ImageFile
    except ImportError:
        return RepairResult(False, message="Pillow is not installed.")
    import io
    ext = os.path.splitext(src)[1].lower()
    with open(src, "rb") as fh:
        data = fh.read()
    if ext in RAW_EXTS + (".psd", ".heic", ".heif", ".avif"):
        j = _embedded_jpeg(data)
        if not j:
            return RepairResult(False, message="No intact preview picture is left inside this file.")
        out = _out_name(src, out_dir, ".jpg")
        with open(out, "wb") as fh:
            fh.write(j)
        with Image.open(io.BytesIO(j)) as im:
            w, h = im.size
        return RepairResult(True, out, f"Saved the camera's own JPEG from inside the file ({w} × {h})")
    out = _out_name(src, out_dir, ".jpg" if ext in JPEG_EXTS else ".png")
    attempts = [(data, "damaged data skipped")]
    if ext in JPEG_EXTS:
        i = data.find(b"\xff\xd8\xff", 1, 1 << 20)
        if data[:3] != b"\xff\xd8\xff" and i > 0:
            attempts.append((data[i:], "junk before the photo removed"))
        if sample:
            with open(sample, "rb") as fh:
                s = fh.read()
            si, bi = _scan_start(s), _scan_start(data)
            if si and bi:
                attempts.append((s[:si] + data[bi:], "header rebuilt from sample"))
            elif si:
                attempts.append((s[:si] + data[max(0, len(data) - (len(s) - si)):], "header rebuilt from sample"))
        attempts += [(a + b"\xff\xd9", how) for a, how in attempts if not a.endswith(b"\xff\xd9")]
    old = ImageFile.LOAD_TRUNCATED_IMAGES
    ImageFile.LOAD_TRUNCATED_IMAGES = True
    try:
        for a, how in attempts:
            try:
                im = Image.open(io.BytesIO(a))
                im.load()
                keep = {k: im.info[k] for k in ("exif", "icc_profile") if im.info.get(k)}
                try:
                    im.convert("RGB").save(out, quality=95, **keep) if out.endswith(".jpg") else im.save(out)
                except (ValueError, OSError):          # damaged EXIF block
                    im.convert("RGB").save(out)
                return RepairResult(True, out, f"Photo repaired ({how}); grey or black areas could not be saved")
            except Exception:
                continue
    finally:
        ImageFile.LOAD_TRUNCATED_IMAGES = old
    if ext in JPEG_EXTS:
        j = _embedded_jpeg(data[2:])
        if j:
            with open(out, "wb") as fh:
                fh.write(j)
            return RepairResult(True, out, "Only the small preview inside the photo could be saved")
    if os.path.exists(out):
        os.remove(out)
    return RepairResult(False, message="Could not decode the photo." + (
        " Try again with a sample photo taken by the same camera at the same size." if ext in JPEG_EXTS else ""))


def _scan_start(d: bytes) -> int:
    """Where the picture data (SOS) of a JPEG begins; skips the thumbnail in the EXIF block."""
    p = 2
    while p + 4 <= len(d) and d[p] == 0xFF:
        if d[p + 1] == 0xDA:
            return p
        p += 2 + struct.unpack_from(">H", d, p + 2)[0]
    return max(0, d.rfind(b"\xff\xda"))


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


PHOTO_CHECK = (".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tif", ".tiff")
VIDEO_CHECK = (".mp4", ".mov", ".m4v", ".mkv", ".avi", ".3gp", ".mts", ".m2ts", ".wmv", ".webm",
               ".mpg", ".flv")
VIDEO_EXTS = VIDEO_CHECK + (".3g2", ".ts", ".m2t", ".asf", ".mpeg", ".vob", ".mxf", ".f4v", ".ogv", ".rm", ".rmvb",
                            ".divx", ".dv", ".insv", ".lrv", ".360", ".qt")


def _zip_bad(path):
    import zipfile
    with zipfile.ZipFile(path) as z:
        if any(i.flag_bits & 1 for i in z.infolist()):
            return None                       # password-protected: cannot be judged
        return z.testzip() is not None


def _pdf_bad(path):
    with open(path, "rb") as fh:
        fh.seek(0, 2)
        size = fh.tell()
        fh.seek(max(0, size - 4096))
        t = fh.read()
        m = re.findall(rb"startxref\s+(\d+)\s+%%EOF", t)
        if not m:
            return True
        fh.seek(int(m[-1]))
        h = fh.read(40).lstrip()
    return not (h.startswith(b"xref") or re.match(rb"\d+\s+\d+\s+obj", h))


def _sqlite_bad(path):
    import sqlite3
    with open(path, "rb") as fh:
        if fh.read(16) != b"SQLite format 3\0":
            return None                       # many other programs use .db too
    c = sqlite3.connect(path_uri(path) + "?mode=ro&immutable=1", uri=True)
    try:
        return c.execute("pragma quick_check(1)").fetchone()[0] != "ok"
    finally:
        c.close()


def path_uri(path):
    import pathlib
    return pathlib.Path(os.path.abspath(path)).as_uri()


CHECK_DOCS = {**dict.fromkeys(".zip .docx .docm .xlsx .xlsm .pptx .pptm .odt .ods .odp .epub .jar .apk".split(), _zip_bad),
              ".pdf": _pdf_bad, ".sqlite": _sqlite_bad, ".sqlite3": _sqlite_bad, ".db": _sqlite_bad}


def repair_kind(path: str) -> str | None:
    """photo / video / audio / document, or None if Retriva cannot repair this type."""
    from .docrepair import DOC_EXTS
    ext = os.path.splitext(path)[1].lower()
    return ("photo" if ext in PHOTO_EXTS else "video" if ext in VIDEO_EXTS else
            "audio" if ext in AUDIO_EXTS else "document" if ext in DOC_EXTS else None)


def repair_any(src: str, out_dir: str, sample: str | None = None, cancelled=None, progress=None) -> RepairResult:
    kind = repair_kind(src)
    if kind == "photo":
        return repair_photo(src, out_dir, sample)
    if kind == "audio":
        return repair_audio(src, out_dir, sample, cancelled)
    if kind == "document":
        return repair_document(src, out_dir)
    if sample and _is_mp4(src):
        return advanced_video_repair(src, sample, out_dir, cancelled, progress)
    if kind == "video":
        return quick_video_repair(src, out_dir, cancelled, progress)
    return RepairResult(False, message="Retriva cannot repair this type of file.")


def is_damaged(path: str) -> bool | None:
    """True/False for files that can be checked, None for everything else."""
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
    if ext in CHECK_DOCS:
        try:
            return CHECK_DOCS[ext](path)
        except Exception:
            return True
    if ext in AUDIO_EXTS and ffmpeg_path() and ffprobe_path():
        if _seconds(path, "audio") <= 0 and ext != ".aac":
            return True
        r = subprocess.run([ffmpeg_path(), "-v", "error", "-i", path, "-map", "0:a:0?", "-f", "null", "-"],
                           capture_output=True, stdin=subprocess.DEVNULL, creationflags=_NOWIN)
        return r.returncode != 0 or bool(r.stderr.strip())
    if ext in VIDEO_CHECK and ffmpeg_path() and ffprobe_path():
        if not _playable(path):
            return True
        r = subprocess.run([ffmpeg_path(), "-v", "error", "-i", path, "-map", "0:v:0?", "-c", "copy",
                            "-f", "null", "-"], capture_output=True, stdin=subprocess.DEVNULL,
                           creationflags=_NOWIN)
        return r.returncode != 0
    return None


def repair_recovered(paths: list[str], out_dir: str, progress=None, cancelled=None) -> dict:
    """Check recovered files; save repaired *copies* of damaged ones to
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
        r = repair_any(p, out_dir, cancelled=cancelled)
        if r.ok:
            res["repaired"].append(r.output)
    return res
