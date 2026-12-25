"""Repair of documents, archives, databases and e-books.

  ZIP family  (DOCX, XLSX, PPTX, ODT, EPUB, APK, ZIP...): every file inside a ZIP also has a
              local header, so the contents can be read without the index at the end. Cut-off
              XML is closed properly, so Office opens what is left.
  PDF         The table of objects is rebuilt by searching for the objects themselves.
  SQLite      Every table that can still be read is copied to a new database.
  GZip, TAR, BZip2, XZ: everything before the damage is unpacked.
  Text        (HTML, XML, SVG, RTF, JSON...): NUL blocks are removed, open tags are closed.
"""
from __future__ import annotations

import bz2
import lzma
import os
import re
import sqlite3
import struct
import zipfile
import zlib

ZIP_EXTS = tuple(".zip .docx .docm .dotx .xlsx .xlsm .xltx .pptx .pptm .ppsx .odt .ods .odp .odg .epub "
                 ".apk .jar .vsdx .3mf .kra .ora .cbz .xps .oxps .pages .numbers .key .sketch .kmz".split())
SQLITE_EXTS = (".sqlite", ".sqlite3", ".db", ".db3")
PACKED_EXTS = (".gz", ".tgz", ".bz2", ".xz", ".tar")
TEXT_EXTS = (".xml", ".svg", ".html", ".htm", ".xhtml", ".rtf", ".fb2", ".gpx", ".kml")
DOC_EXTS = ZIP_EXTS + (".pdf",) + SQLITE_EXTS + PACKED_EXTS + TEXT_EXTS
MAX_ENTRY = 2 << 30


class Failed(Exception):
    pass


# --------------------------------------------------------------------- ZIP
def close_xml(data: bytes) -> bytes:
    """Cut a truncated XML/HTML text at its last complete tag and close what is open."""
    data = data.replace(b"\0", b"")
    cut = data.rfind(b">")
    if cut < 0:
        return data
    data, tail = data[:cut + 1], data[cut + 1:]
    if b"<" not in tail and tail.strip():
        data += re.sub(rb"&[^;\s]{0,12}$", b"", tail)
        data = data.decode("utf-8", "ignore").encode()
    stack = []
    for m in re.finditer(rb"<!--.*?-->|<!\[CDATA\[.*?\]\]>|<(/?)([A-Za-z_][\w:.\-]*)((?:[^>\"']|\"[^\"]*\"|'[^']*')*?)(/?)>",
                         data, re.S):
        name = m.group(2)
        if not name:
            continue
        if m.group(1):
            if name in stack:
                while stack.pop() != name:
                    pass
        elif not m.group(4):
            stack.append(name)
    return data + b"".join(b"</" + n + b">" for n in reversed(stack))


def sound_xml(data: bytes) -> bytes:
    """Cut XML where it stops making sense (damage unpacks to noise) and close it."""
    from xml.parsers import expat
    data = close_xml(data)
    sep = " "                                 # also refuse names whose prefix was never declared
    for _ in range(60):
        x = expat.ParserCreate(namespace_separator=sep)
        try:
            x.Parse(data, True)
            return data
        except expat.ExpatError:
            if x.ErrorByteIndex <= 0 or not data[:x.ErrorByteIndex].count(b">"):
                if sep is None:
                    return b""
                sep = None                    # the document itself does without declarations
                continue
            cut = data[:x.ErrorByteIndex]
            data = close_xml(cut[:cut.rfind(b"<")] if cut.rfind(b"<") > cut.rfind(b">") else cut)
    return b""


def _entries(d: bytes):
    """(name, data, complete) of every file that can still be read from its local header."""
    seen = {}
    for e in _central(d):                       # sizes from the index, if it survived
        seen[e[0]] = e[1:]
    pos = d.find(b"PK\3\4")
    while pos != -1:
        nxt = d.find(b"PK\3\4", pos + 4)
        if len(d) - pos < 30:
            return
        flags, method = struct.unpack_from("<HH", d, pos + 6)
        crc, csz, _, nl, el = struct.unpack_from("<IIIHH", d, pos + 14)
        raw = d[pos + 30:pos + 30 + nl]
        body = pos + 30 + nl + el
        if not raw or method not in (0, 8, 12, 14) or b"\0" in raw or flags & 1 or body > len(d):
            pos = nxt
            continue
        name = raw.decode("utf-8" if flags & 0x800 else "cp437", "replace")
        if (flags & 8 or csz == 0xFFFFFFFF) and pos in seen:
            crc, csz = seen[pos]
        elif flags & 8:
            crc = csz = None
        if csz == 0xFFFFFFFF:
            csz = None
        if method == 0:
            end = body + csz if csz is not None else (nxt if nxt != -1 else len(d))
            out, done = d[body:end], csz is not None and end <= len(d)
            after = end
        elif method == 8:
            z = zlib.decompressobj(-15)
            out, done, after = _inflate(z, d, body)
        else:
            dec = bz2.BZ2Decompressor() if method == 12 else None
            try:
                out = dec.decompress(d[body:body + csz] if csz else d[body:]) if dec else b""
                done = bool(dec and dec.eof)
            except (OSError, EOFError):
                out, done = b"", False
            after = body + (csz or 0)
        good = done and (not crc or zlib.crc32(out) & 0xFFFFFFFF == crc)
        yield name, out, good
        # Continue behind this file, unless that jumps over damage.
        pos = d.find(b"PK\3\4", after) if good else nxt


def _inflate(z, d, body):
    out, p = [], body
    size = 0
    try:
        while p < len(d) and not z.eof and size < MAX_ENTRY:
            out.append(z.decompress(d[p:p + 65536]))
            size += len(out[-1])
            p += 65536
    except zlib.error:
        # Get the last good bytes of the damaged block.
        z2, out2 = zlib.decompressobj(-15), []
        for q in range(body, min(p + 65536, len(d)), 256):
            try:
                out2.append(z2.decompress(d[q:q + 256]))
            except zlib.error:
                break
        return b"".join(out2), False, body
    return b"".join(out), z.eof, min(p, len(d)) - len(z.unused_data) if z.eof else len(d)


def _central(d: bytes):
    for m in re.finditer(b"PK\1\2", d):
        p = m.start()
        if p + 46 <= len(d):
            crc, csz = struct.unpack_from("<II", d, p + 16)
            yield struct.unpack_from("<I", d, p + 42)[0], crc, csz


def repair_zip(src: str, out: str) -> str:
    d = open(src, "rb").read()
    files, partial, lost = {}, 0, 0
    for name, data, good in _entries(d):
        if name.endswith("/"):
            continue
        if not good:
            low = name.lower()
            if low.endswith((".xml", ".rels", ".xhtml", ".html", ".opf", ".ncx", ".svg")):
                data = close_xml(data) if low.endswith(".html") else sound_xml(data)
            elif not low.endswith((".txt", ".csv", ".jpg", ".jpeg", ".mp3", ".mp4", ".json", ".log")):
                data = b""                       # half a program or picture part is useless
            if not data:
                lost += 1
                continue
            partial += 1
        if name not in files or good:
            files[name] = data
    if not files:
        raise Failed("Nothing inside this file can be read any more.")
    ext = os.path.splitext(src)[1].lower()
    if ext in (".docx", ".docm", ".xlsx", ".xlsm", ".pptx", ".pptm"):
        _complete_office(files, ext)
    elif ext in ODF:
        _complete_odf(files, ext)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for n in sorted(files, key=lambda n: (n != "mimetype", n != "[Content_Types].xml")):
            z.writestr(zipfile.ZipInfo(n, (2000, 1, 1, 0, 0, 0)), files[n],
                       zipfile.ZIP_STORED if n == "mimetype" else zipfile.ZIP_DEFLATED)
    msg = f"Rebuilt with {len(files):,} parts"
    if partial:
        msg += f", {partial:,} of them cut off"
    if lost:
        msg += f"; {lost:,} parts were lost"
    return msg


_CT = "application/vnd.openxmlformats-officedocument."
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"


def _complete_office(files: dict, ext: str):
    """Write the small link files Office needs if they were lost, and drop dead links."""
    kind = ext[1:4]
    main = {"doc": "word/document.xml", "xls": "xl/workbook.xml", "ppt": "ppt/presentation.xml"}[kind]
    if kind == "xls" and main not in files:
        sheets = sorted((n for n in files if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)),
                        key=lambda n: int(re.findall(r"\d+", n)[-1]))
        if sheets:
            files[main] = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="http://schemas.'
                           'openxmlformats.org/spreadsheetml/2006/main" xmlns:r="' + _REL[:-1] + '"><sheets>' + "".join(
                               f'<sheet name="Sheet{i}" sheetId="{i}" r:id="rId{i}"/>'
                               for i in range(1, len(sheets) + 1)) + "</sheets></workbook>").encode()
            rel = [(f"rId{i}", "worksheet", n[3:]) for i, n in enumerate(sheets, 1)]
            rel += [(f"rIdx{i}", t, f) for i, (t, f) in enumerate(
                (("sharedStrings", "sharedStrings.xml"), ("styles", "styles.xml"))) if "xl/" + f in files]
            files["xl/_rels/workbook.xml.rels"] = _rels(rel)
    if main not in files:
        raise Failed("The main part of this document is lost; its text cannot be restored.")
    if "_rels/.rels" not in files:
        files["_rels/.rels"] = _rels([("rId1", "officeDocument", main)])
    for n in [n for n in files if n.endswith(".rels")]:
        base = os.path.dirname(os.path.dirname(n))

        def keep(m, base=base):
            tag = m.group()
            t = re.search(rb'Target="([^"]+)"', tag)
            if not t or b'TargetMode="External"' in tag:
                return tag
            tgt = t.group(1).decode("utf-8", "ignore")
            full = tgt[1:] if tgt.startswith("/") else os.path.normpath(os.path.join(base, tgt)).replace("\\", "/")
            return tag if full in files else b""
        files[n] = re.sub(rb"<Relationship\s[^>]*?/>", keep, files[n])
    ct = files.get("[Content_Types].xml", b"")
    if not ct:
        ov = {"word/document.xml": "wordprocessingml.document.main+xml", "word/styles.xml": "wordprocessingml.styles+xml",
              "word/numbering.xml": "wordprocessingml.numbering+xml", "word/settings.xml": "wordprocessingml.settings+xml",
              "xl/workbook.xml": "spreadsheetml.sheet.main+xml", "xl/styles.xml": "spreadsheetml.styles+xml",
              "xl/sharedStrings.xml": "spreadsheetml.sharedStrings+xml",
              "ppt/presentation.xml": "presentationml.presentation.main+xml"}
        pats = (("xl/worksheets/sheet", "spreadsheetml.worksheet+xml"), ("ppt/slides/slide", "presentationml.slide+xml"),
                ("ppt/slideLayouts/slideLayout", "presentationml.slideLayout+xml"),
                ("ppt/slideMasters/slideMaster", "presentationml.slideMaster+xml"), ("ppt/theme/theme", "theme+xml"),
                ("word/theme/theme", "theme+xml"), ("xl/theme/theme", "theme+xml"),
                ("word/header", "wordprocessingml.header+xml"), ("word/footer", "wordprocessingml.footer+xml"))
        rows = []
        for n in files:
            t = ov.get(n) or next((v for p, v in pats if n.startswith(p) and n.endswith(".xml")), None)
            if t:
                rows.append(f'<Override PartName="/{n}" ContentType="{_CT}{t}"/>')
        files["[Content_Types].xml"] = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/'
            'package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.'
            'relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Default Extension="png" '
            'ContentType="image/png"/><Default Extension="jpeg" ContentType="image/jpeg"/><Default Extension="jpg" '
            'ContentType="image/jpeg"/>' + "".join(rows) + "</Types>").encode()
    else:
        files["[Content_Types].xml"] = re.sub(
            rb'<Override\s[^>]*?PartName="/([^"]+)"[^>]*?/>',
            lambda m: m.group() if m.group(1).decode("utf-8", "ignore") in files else b"", ct)


ODF = {".odt": "text", ".ods": "spreadsheet", ".odp": "presentation", ".odg": "graphics"}


def _complete_odf(files: dict, ext: str):
    """OpenDocument: the file list is stored last, so it is the first thing a cut destroys."""
    if "content.xml" not in files:
        raise Failed("The main part of this document is lost; its text cannot be restored.")
    kind = files.setdefault("mimetype", f"application/vnd.oasis.opendocument.{ODF[ext]}".encode()).decode("ascii", "ignore")
    types = {"xml": "text/xml", "rdf": "application/rdf+xml", "png": "image/png", "jpg": "image/jpeg",
             "jpeg": "image/jpeg", "svg": "image/svg+xml"}
    from xml.sax.saxutils import quoteattr
    m = re.search(rb'office:version="([\d.]+)"', files["content.xml"][:20000])
    ver = m.group(1).decode() if m else "1.2"         # LibreOffice refuses a file whose versions differ
    rows = "".join(f'<manifest:file-entry manifest:full-path={quoteattr(n)} manifest:media-type='
                   f'"{types.get(n.rsplit(".", 1)[-1].lower(), "")}"/>'
                   for n in files if n != "mimetype" and not n.startswith("META-INF/"))
    files["META-INF/manifest.xml"] = (
        '<?xml version="1.0" encoding="UTF-8"?><manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:'
        f'manifest:1.0" manifest:version="{ver}"><manifest:file-entry manifest:full-path="/" manifest:version="{ver}" '
        f'manifest:media-type="{kind}"/>{rows}</manifest:manifest>').encode()


def _rels(rows) -> bytes:
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.'
            'org/package/2006/relationships">' + "".join(
                f'<Relationship Id="{i}" Type="{_REL}{t}" Target="{g}"/>' for i, t, g in rows)
            + "</Relationships>").encode()


# --------------------------------------------------------------------- PDF
def _pdf_stream(d: bytes, m_end: int, head: bytes):
    """(start, end) of the stream that follows an object's dictionary."""
    s = d.find(b"stream", m_end)
    s += 6
    s += 2 if d[s:s + 2] == b"\r\n" else 1
    ln = re.search(rb"/Length\s+(\d+)(?!\s+\d+\s+R)", head)
    if ln:
        e = s + int(ln.group(1))
        if d[e:e + 20].lstrip().startswith(b"endstream"):
            return s, e
    e = d.find(b"endstream", s)
    if e == -1:
        return s, None
    while e > s and d[e - 1:e] in (b"\n", b"\r"):
        e -= 1
    return s, e


def repair_pdf(src: str, out: str) -> str:
    d = open(src, "rb").read()
    objs, packed = {}, []
    root = info = None
    enc = re.search(rb"/Encrypt\s+\d+\s+\d+\s+R", d)
    ident = re.search(rb"/ID\s*\[\s*(<[^>]*>)\s*(<[^>]*>)\s*\]", d)
    pos = 0
    pat = re.compile(rb"(?<!\d)(\d{1,8})\s+(\d{1,5})\s+obj\b")
    while True:
        m = pat.search(d, pos)
        if not m:
            break
        num, gen, b = int(m.group(1)), int(m.group(2)), m.end()
        nxt = pat.search(d, b)
        lim = nxt.start() if nxt else len(d)
        e = d.find(b"endobj", b)
        st = re.compile(rb">>\s*stream\r?\n").search(d, b, e if e != -1 else len(d))
        if st:
            head = d[b:st.start() + 2]
            s0, s1 = _pdf_stream(d, st.start() + 2, head)
            if s1 is None:                       # the file ends inside this stream
                if b"/FlateDecode" in head and b"/DecodeParms" not in head and not enc:
                    data = _pdf_unpack(d[s0:])
                    head = re.sub(rb"/Filter\s*(\[\s*)?/FlateDecode(\s*\])?", b"", head)
                else:
                    data = d[s0:]
                body = _set_length(head, len(data)) + b"\nstream\n" + data + b"\nendstream"
                pos = len(d)
            else:
                data = d[s0:s1]
                body = _set_length(head, len(data)) + b"\nstream\n" + data + b"\nendstream"
                pos = s1
            if re.search(rb"/Type\s*/ObjStm", head):
                if not enc:
                    packed.append((head, data))
                    continue
            if re.search(rb"/Type\s*/XRef", head):
                r = re.search(rb"/Root\s+(\d+)\s+(\d+)\s+R", head)
                root = r.group(0) if r else root
                i = re.search(rb"/Info\s+(\d+)\s+(\d+)\s+R", head)
                info = i.group(0) if i else info
                continue
        elif e == -1 or e > lim:
            pos = lim                            # object without an end: cut off
            continue
        else:
            body = d[b:e].strip()
            pos = e + 6
        objs[num] = (gen, body)
    if enc and packed:
        raise Failed("This PDF is password-protected; its damaged index cannot be rebuilt.")
    for head, data in packed:
        try:
            n = int(re.search(rb"/N\s+(\d+)", head).group(1))
            first = int(re.search(rb"/First\s+(\d+)", head).group(1))
            t = _pdf_unpack(data) if b"/FlateDecode" in head else data
            idx = [int(x) for x in t[:first].split()[:2 * n]]
        except (AttributeError, ValueError):
            continue
        for k in range(0, len(idx) - 1, 2):
            a = first + idx[k + 1]
            z = first + idx[k + 3] if k + 3 < len(idx) else len(t)
            if a < len(t) and idx[k] not in objs:
                objs[idx[k]] = (0, t[a:z].strip())
    for t in re.finditer(rb"trailer\s*<<(.*?)>>\s*(?:startxref|$|\r|\n)", d, re.S):
        r = re.search(rb"/Root\s+(\d+)\s+(\d+)\s+R", t.group(1))
        root = r.group(0) if r else root
        i = re.search(rb"/Info\s+(\d+)\s+(\d+)\s+R", t.group(1))
        info = i.group(0) if i else info
    pages = [n for n, (_, b) in objs.items() if re.search(rb"/Type\s*/Page(?![A-Za-z])", b)]
    if not pages:
        raise Failed("No pages are left in this PDF.")
    rn = int(re.search(rb"\d+", root).group()) if root else None
    if rn not in objs:
        rn = next((n for n, (_, b) in objs.items() if re.search(rb"/Type\s*/Catalog", b)), None)
    reach = _pdf_pages(objs, rn) if rn else set()
    rebuilt = False
    if not reach or len(reach) < len(pages) * 0.9:
        # The page tree is lost or has holes: write a flat one (page numbers follow the file).
        top = max(objs) + 1
        for n in pages:
            g, b = objs[n]
            for key in (b"Resources", b"MediaBox", b"Rotate"):      # values kept in lost parents
                if not re.search(rb"/" + key + rb"\b", b):
                    v = _pdf_inherit(objs, b, key)
                    b = b.replace(b"<<", b"<</" + key + b" " + v + b" ", 1) if v else b
            b = re.sub(rb"/Parent\s+\d+\s+\d+\s+R", b"", b)
            objs[n] = (g, b.replace(b"<<", b"<</Parent %d 0 R " % top, 1))
        order = [n for n in _pdf_order(objs, rn) if n in pages] if rn else []
        order += [n for n in pages if n not in order]
        objs[top] = (0, b"<</Type/Pages/Count %d/Kids[%s]>>" % (
            len(order), b" ".join(b"%d %d R" % (n, objs[n][0]) for n in order)))
        rn = top + 1
        objs[rn] = (0, b"<</Type/Catalog/Pages %d 0 R>>" % top)
        rebuilt = True
    head = re.match(rb"%PDF-1\.\d", d[max(0, d.find(b"%PDF-")):][:8])
    off = {}
    with open(out, "wb") as fo:
        fo.write((head.group() if head else b"%PDF-1.7") + b"\n%\xe2\xe3\xcf\xd3\n")
        for n in sorted(objs):
            off[n] = fo.tell()
            fo.write(b"%d %d obj\n" % (n, objs[n][0]) + objs[n][1] + b"\nendobj\n")
        x = fo.tell()
        size = max(objs) + 1
        fo.write(b"xref\n0 1\n0000000000 65535 f \n")
        ns = sorted(n for n in objs if n)
        i = 0
        while i < len(ns):
            j = i
            while j + 1 < len(ns) and ns[j + 1] == ns[j] + 1:
                j += 1
            fo.write(b"%d %d\n" % (ns[i], j - i + 1))
            for n in ns[i:j + 1]:
                fo.write(b"%010d %05d n \n" % (off[n], objs[n][0]))
            i = j + 1
        extra = b" /" + info.lstrip(b"/") if info and int(re.search(rb"\d+", info).group()) in objs else b""
        if enc:
            extra += b" " + enc.group()
        if ident:
            extra += b" /ID[" + ident.group(1) + ident.group(2) + b"]"
        fo.write(b"trailer\n<</Size %d/Root %d %d R%s>>\nstartxref\n%d\n%%%%EOF\n" % (size, rn, objs[rn][0], extra, x))
    return f"Index rebuilt, {len(pages):,} page{'s' if len(pages) != 1 else ''}" + (
        " (some document parts were missing)" if rebuilt else "")


def _set_length(head: bytes, n: int) -> bytes:
    head = re.sub(rb"/Length\s+\d+(\s+\d+\s+R)?", b"", head)
    i = head.rfind(b">>")
    return head[:i] + b"/Length %d" % n + head[i:]


def _pdf_unpack(data: bytes) -> bytes:
    try:
        return zlib.decompressobj().decompress(data)
    except zlib.error:
        z, out = zlib.decompressobj(), []
        for i in range(0, len(data), 64):
            try:
                out.append(z.decompress(data[i:i + 64]))
            except zlib.error:
                break
        return b"".join(out)


def _pdf_order(objs, rn) -> list[int]:
    """Pages in reading order, as far as the page tree is still there."""
    out, seen = [], set()

    def walk(n, depth):
        if n in seen or n not in objs or depth > 60:
            return
        seen.add(n)
        b = objs[n][1]
        k = re.search(rb"/Kids\s*\[(.*?)\]", b, re.S)
        if k:
            for x in re.findall(rb"(\d+)\s+\d+\s+R", k.group(1)):
                walk(int(x), depth + 1)
        elif re.search(rb"/Type\s*/Page(?![A-Za-z])", b):
            out.append(n)
    p = re.search(rb"/Pages\s+(\d+)", objs[rn][1]) if rn in objs else None
    if p:
        walk(int(p.group(1)), 0)
    return out


def _pdf_pages(objs, rn) -> set:
    return set(_pdf_order(objs, rn))


def _pdf_inherit(objs, b, key):
    for _ in range(20):
        p = re.search(rb"/Parent\s+(\d+)", b)
        if not p or int(p.group(1)) not in objs:
            return b"[0 0 595 842]" if key == b"MediaBox" else None
        b = objs[int(p.group(1))][1]
        m = re.search(rb"/" + key + rb"\s*(\d+\s+\d+\s+R|\[[^\]]*\]|-?\d+)", b)
        if m:
            return m.group(1)
        m = re.search(rb"/" + key + rb"\s*<<", b)
        if m:
            depth, i = 0, m.end() - 2
            for t in re.finditer(rb"<<|>>", b[i:]):
                depth += 1 if t.group() == b"<<" else -1
                if depth == 0:
                    return b[i:i + t.end()]
    return None


# ------------------------------------------------------------------ SQLite
def repair_sqlite(src: str, out: str) -> str:
    import tempfile
    d = bytearray(open(src, "rb").read())
    if len(d) < 512:
        raise Failed("The database is empty.")
    ps = struct.unpack_from(">H", d, 16)[0]
    ps = 65536 if ps == 1 else ps
    if d[:16] != b"SQLite format 3\0" or ps < 512 or ps & (ps - 1):
        raise Failed("The start of the database is lost, so its tables cannot be read.")
    want = max(struct.unpack_from(">I", d, 28)[0], len(d) // ps)
    if len(d) < want * ps and want * ps < 4 << 30:       # cut off: fill up, so reading can start
        d += bytes(want * ps - len(d))
    d[18:20] = b"\1\1"                                    # do not look for a -wal file
    tmp = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
    tmp.write(d)
    tmp.close()
    rows = tables = bad = 0
    a = b = None
    try:
        a = sqlite3.connect(tmp.name)
        a.text_factory = bytes
        b = sqlite3.connect(out)
        a.execute("pragma writable_schema=on")
        schema = []
        try:
            for r in a.execute("select type,name,sql from sqlite_master"):
                schema.append([x.decode("utf-8", "replace") if isinstance(x, bytes) else x for x in r])
        except sqlite3.DatabaseError:
            pass
        for typ, name, sql in schema:
            if typ != "table" or not sql or name.startswith("sqlite_"):
                continue
            try:
                b.execute(sql)
            except sqlite3.Error:
                continue
            tables += 1
            q = '"' + name.replace('"', '""') + '"'
            n, broken = _copy_rows(a, b, q)
            rows += n
            bad += broken
        for typ, name, sql in schema:
            if typ != "table" and sql:
                try:
                    b.execute(sql)
                except sqlite3.Error:
                    pass
        b.commit()
    except sqlite3.DatabaseError as e:
        raise Failed(f"The database cannot be read ({e}).")
    finally:
        for c in (a, b):
            if c:
                c.close()
        os.unlink(tmp.name)
    if not tables or not rows:
        raise Failed("No rows could be read from this database.")
    return f"Copied {rows:,} rows from {tables:,} tables" + (
        f"; {bad:,} tables were damaged and may be incomplete" if bad else "")


def _copy_rows(a, b, q) -> tuple[int, int]:
    def put(row):
        row = [x.decode("utf-8", "replace") if isinstance(x, bytes) and t == b"text" else x
               for x, t in zip(row[::2], row[1::2])]
        b.execute(f"insert or ignore into {q} values({','.join('?' * len(row))})", row)
    try:
        cols = [c[1].decode("utf-8", "replace").replace('"', '""') for c in a.execute(f"pragma table_info({q})")]
        sel = ",".join(f'"{c}",typeof("{c}")' for c in cols)
    except sqlite3.DatabaseError:
        return 0, 1
    n = 0
    try:
        for row in a.execute(f"select {sel} from {q}"):
            put(row)
            n += 1
        return n, 0
    except (sqlite3.DatabaseError, OverflowError):
        pass
    try:                                       # read backwards from the end, up to the damage
        for row in a.execute(f"select {sel} from {q} order by rowid desc"):
            put(row)
            n += 1
    except (sqlite3.DatabaseError, OverflowError):
        pass
    try:
        return b.execute(f"select count(*) from {q}").fetchone()[0], 1
    except sqlite3.Error:
        return n, 1


# --------------------------------------------------------- gz / bz2 / xz / tar
def repair_packed(src: str, out: str) -> tuple[str, str]:
    """Returns (output path, message); the content is saved unpacked."""
    low = src.lower()
    if low.endswith(".tar"):
        return out, _repair_tar(open(src, "rb"), out)
    mk = (lambda: zlib.decompressobj(31)) if low.endswith((".gz", ".tgz")) else \
        bz2.BZ2Decompressor if low.endswith(".bz2") else lzma.LZMADecompressor
    base = re.sub(r"(?i)\.(tgz)$", ".tar", os.path.splitext(out)[0] if not low.endswith(".tgz") else out)
    if not os.path.splitext(base)[1]:
        base += ".txt" if low.endswith(".gz") else ".bin"
    if os.path.exists(base):
        raise Failed(f"{os.path.basename(base)} already exists in this folder.")
    n, broken, dec = 0, True, mk()
    with open(src, "rb") as fh, open(base, "wb") as fo:
        try:
            while True:
                b = fh.read(4096)
                if not b:
                    break
                while b:
                    o = dec.decompress(b)
                    fo.write(o)
                    n += len(o)
                    broken = not dec.eof
                    b = dec.unused_data if dec.eof else b""
                    if dec.eof:
                        b = b.lstrip(b"\0")
                        dec = mk()
        except (zlib.error, OSError, lzma.LZMAError, EOFError):
            broken = True
    if not n:
        os.remove(base)
        raise Failed("Nothing could be unpacked; the start of the file is damaged.")
    return base, f"Unpacked {n:,} bytes" + (" up to the damaged place" if broken else "")


def _repair_tar(fh, out: str) -> str:
    """Keep every complete member; search on behind damaged headers."""
    n = lost = 0
    with fh, open(out, "wb") as fo:
        while True:
            h = fh.read(512)
            if len(h) < 512:
                break
            if not any(h):
                continue
            try:
                ok = int(h[148:156].strip(b" \0") or b"0", 8) == sum(h[:148]) + 256 + sum(h[156:])
                size = int.from_bytes(h[125:136], "big") if h[124] & 0x80 else int(h[124:136].strip(b" \0") or b"0", 8)
            except ValueError:
                ok = False
            if not ok:
                lost += 1
                continue
            left = size + (-size % 512)
            mark = fo.tell()
            fo.write(h)
            while left:
                b = fh.read(min(left, 1 << 20))
                if not b:
                    break
                fo.write(b)
                left -= len(b)
            if left:
                fo.truncate(mark)
                fo.seek(mark)
                break
            n += 1
        fo.write(bytes(1024))
    if not n:
        raise Failed("No complete files are left in this archive.")
    return f"Kept {n:,} complete entries"


# -------------------------------------------------------------------- text
def repair_text(src: str, out: str) -> str:
    d = open(src, "rb").read()
    if d[:2] in (b"\xff\xfe", b"\xfe\xff"):
        d = d.decode("utf-16", "ignore").encode()
    clean = d.replace(b"\0", b"")
    if len(clean) < 16:
        raise Failed("The file only holds empty data.")
    if src.lower().endswith(".rtf"):
        depth = 0
        for m in re.finditer(rb"\\[\\{}]|[{}]", clean):
            depth += {b"{": 1, b"}": -1}.get(m.group(), 0)
        clean = re.sub(rb"\\[a-z]*-?\d*$|\\'[0-9a-f]?$", b"", clean) + b"}" * max(depth, 0)
    else:
        clean = close_xml(clean) if src.lower().endswith((".html", ".htm")) else sound_xml(clean)
        if not clean:
            raise Failed("The start of this file is damaged, so nothing could be saved.")
    open(out, "wb").write(clean)
    return "Empty blocks removed and open parts closed"
