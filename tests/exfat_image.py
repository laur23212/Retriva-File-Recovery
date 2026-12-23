"""Write files into a freshly formatted exFAT image without mounting it (tests only)."""
import struct


def _checksum(b):
    s = 0
    for i, x in enumerate(b):
        if i not in (2, 3):
            s = (((s << 15) | (s >> 1)) + x) & 0xFFFF
    return s


def _entry(name, first, size, is_dir=False):
    u = name.encode("utf-16-le")
    parts = [u[i:i + 30].ljust(30, b"\0") for i in range(0, len(u), 30)]
    stamp = (2024 - 1980) << 25 | 5 << 21 | 17 << 16 | 14 << 11
    e = bytearray(struct.pack("<BBHHHIIIBBBBB7x", 0x85, 1 + len(parts), 0, 0x10 if is_dir else 0x20, 0,
                              stamp, stamp, stamp, 0, 0, 0, 0, 0))
    e += struct.pack("<BBBBHHQIIQ", 0xC0, 0x03, 0, len(name), 0, 0, size, 0, first, size)
    for p in parts:
        e += b"\xC1\0" + p
    struct.pack_into("<H", e, 2, _checksum(e))
    return bytes(e)


def write_exfat_tree(img, folder, files: dict, deleted=False, skip=0):
    """Create ``folder`` ("a/b") holding ``files`` {name: bytes}; optionally delete the files."""
    with open(img, "r+b") as fh:
        b = fh.read(512)
        _, _, heap, _, root = struct.unpack_from("<IIIII", b, 80)
        bps, spc = 1 << b[108], 1 << b[109]
        cs = bps * spc

        def off(c):
            return (heap + (c - 2) * spc) * bps
        fh.seek(off(root))
        rd = bytearray(fh.read(cs))
        bitmap = next(struct.unpack_from("<I", rd, i + 20)[0] for i in range(0, cs, 32) if rd[i] == 0x81)
        used, nxt = [], root + 1 + skip

        def alloc(data):
            nonlocal nxt
            n = max(1, -(-len(data) // cs))
            c = nxt
            nxt += n
            fh.seek(off(c))
            fh.write(data)
            return c, n
        names = folder.split("/")
        dirs = [alloc(b"\0" * cs)[0] for _ in names]
        used += dirs
        out = bytearray()
        for name, data in files.items():
            c, n = alloc(data)
            if not deleted:
                used += range(c, c + n)
            e = bytearray(_entry(name, c, len(data)))
            if deleted:
                for i in range(0, len(e), 32):
                    e[i] &= 0x7F
            out += e
        assert len(out) < cs
        fh.seek(off(dirs[-1]))
        fh.write(out)
        for i in range(len(names) - 1):
            fh.seek(off(dirs[i]))
            fh.write(_entry(names[i + 1], dirs[i + 1], cs, True))
        end = next(i for i in range(0, cs, 32) if rd[i] == 0)
        fh.seek(off(root) + end)
        fh.write(_entry(names[0], dirs[0], cs, True))
        for c in used:
            p = off(bitmap) + (c - 2) // 8
            fh.seek(p)
            v = fh.read(1)[0] | 1 << (c - 2) % 8
            fh.seek(p)
            fh.write(bytes([v]))
