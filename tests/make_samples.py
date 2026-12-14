"""Generate a set of real sample files in many formats (used by the tests)."""
import gzip
import io
import os
import sqlite3
import subprocess
import sys
import zipfile


def ff(args, out):
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *args, out], check=True)


def make(dst):
    os.makedirs(dst, exist_ok=True)
    from PIL import Image
    im = Image.effect_mandelbrot((640, 480), (-2, -1.2, 1, 1.2), 100).convert("RGB")
    exif = Image.Exif()
    exif[271] = "Canon"
    exif[272] = "Canon EOS R6"
    exif[306] = "2024:05:17 14:22:31"
    im.save(f"{dst}/photo.jpg", quality=90, exif=exif.tobytes())
    im.save(f"{dst}/image.png")
    im.convert("P").save(f"{dst}/anim.gif")
    im.save(f"{dst}/bitmap.bmp")
    im.save(f"{dst}/pic.webp")
    im.save(f"{dst}/scan.tif")
    pdf = (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
           b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
           b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>endobj\n"
           + b"%" + os.urandom(3000).replace(b"%%EOF", b"xxxxx") + b"\n"
           b"xref\n0 4\n0000000000 65535 f \ntrailer<</Size 4/Root 1 0 R>>\nstartxref\n9\n%%EOF\n")
    open(f"{dst}/report.pdf", "wb").write(pdf)
    with zipfile.ZipFile(f"{dst}/letter.docx", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", "<w:document>" + "hello " * 5000 + "</w:document>")
    with zipfile.ZipFile(f"{dst}/archive.zip", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("a.txt", os.urandom(20000).hex())
    open(f"{dst}/notes.txt.gz", "wb").write(gzip.compress(b"some notes\n" * 4000))
    db = sqlite3.connect(f"{dst}/contacts.sqlite")
    db.execute("create table t(a,b)")
    db.executemany("insert into t values(?,?)", [(i, "x" * 100) for i in range(2000)])
    db.commit()
    db.close()
    open(f"{dst}/doc.rtf", "wb").write(b"{\\rtf1\\ansi{\\fonttbl\\f0 Arial;}\\f0 Hello {\\b world}\\par}" )
    v = ["-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=3",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=3"]
    ff(v + ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac"], f"{dst}/clip.mp4")
    ff(v + ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac"], f"{dst}/movie.mov")
    ff(v + ["-c:v", "libx264", "-c:a", "aac"], f"{dst}/dashcam.ts")
    ff(v + ["-c:v", "mpeg4", "-c:a", "libmp3lame"], f"{dst}/old.avi")
    ff(v + ["-c:v", "libx264", "-c:a", "aac"], f"{dst}/film.mkv")
    ff(v + ["-c:v", "mpeg2video", "-c:a", "mp2"], f"{dst}/dvd.mpg")
    ff(v + ["-c:v", "wmv2", "-c:a", "wmav2"], f"{dst}/old.wmv")
    ff(v + ["-c:v", "flv", "-c:a", "libmp3lame", "-ar", "44100"], f"{dst}/web.flv")
    ff(["-f", "lavfi", "-i", "sine=frequency=440:duration=3", "-c:a", "libmp3lame",
        "-metadata", "title=Test"], f"{dst}/song.mp3")
    ff(["-f", "lavfi", "-i", "sine=frequency=440:duration=3"], f"{dst}/voice.wav")
    ff(["-f", "lavfi", "-i", "sine=frequency=440:duration=3", "-c:a", "libvorbis"], f"{dst}/track.ogg")
    return sorted(os.listdir(dst))


if __name__ == "__main__":
    print(make(sys.argv[1]))
