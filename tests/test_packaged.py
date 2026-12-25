"""The finished app (not the source) repairs a recording that was never closed, a document and
a video container. Finds packaging mistakes, such as an FFmpeg that does not start.

Run:  python tests/test_packaged.py dist/Retriva/Retriva        (or: ... flatpak run <id>)
Needs ffmpeg to make the samples.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests.test_repair import frames, pcm, record, unfinished  # noqa

app = sys.argv[1:]
if os.path.exists(app[0]):
    app[0] = os.path.abspath(app[0])
W = tempfile.mkdtemp(prefix="retriva-packaged-", dir=os.path.expanduser("~"))
env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
failed = 0


def repair(name, *extra):
    out = os.path.join(W, "out-" + name)
    r = subprocess.run([*app, "repair", os.path.join(W, name), "--out", out, *extra], capture_output=True, text=True,
                       timeout=300, env=env, stdin=subprocess.DEVNULL)
    got = os.listdir(out) if os.path.isdir(out) else []
    return (os.path.join(out, got[0]) if got else None), f"exit {r.returncode} {r.stdout.strip()} {r.stderr.strip()[-600:]}"


def check(name, ok, info):
    global failed
    failed += not ok
    print("ok  " if ok else "FAIL", name, info, flush=True)


x264 = ["-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-g", "30"]
record(f"{W}/CAM_1.mp4", x264, ["aac"], dur=6)
record(f"{W}/full.mp4", x264, ["aac"], vf="negate", dur=6)
unfinished(f"{W}/full.mp4", f"{W}/CAM_2.mp4")
os.remove(f"{W}/full.mp4")
f, info = repair("CAM_2.mp4")
n = len(frames(f)[0]) if f else 0
sec = len(pcm(f)) / 16000 if f else 0
check("recording that was never closed", n > 130 and sec > 4, f"{n} of 144 pictures, {sec:.1f} s of sound; {info}")
record(f"{W}/a.mkv", x264, ["aac"], dur=6)
d = open(f"{W}/a.mkv", "rb").read()
open(f"{W}/a.mkv", "wb").write(d[:len(d) * 7 // 10])
f, info = repair("a.mkv")
n = len(frames(f)[0]) if f else 0
check("cut off MKV", n > 100, f"{n} of 126 pictures; {info}")
with zipfile.ZipFile(f"{W}/t.epub", "w") as z:
    z.writestr("text.xhtml", "<html><body>" + "<p>text</p>" * 500 + "</body></html>")
d = open(f"{W}/t.epub", "rb").read()
open(f"{W}/t.epub", "wb").write(d[:-60])
f, info = repair("t.epub")
check("document", bool(f) and zipfile.ZipFile(f).testzip() is None, info)
shutil.rmtree(W, ignore_errors=True)
sys.exit(1 if failed else 0)
