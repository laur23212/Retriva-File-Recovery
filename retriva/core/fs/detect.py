"""Partition table (MBR/GPT) parsing and file-system detection."""
from __future__ import annotations

import struct
import uuid
from dataclasses import dataclass


@dataclass
class Partition:
    index: int
    offset: int         # bytes from start of disk
    length: int
    type_name: str
    fs: str = ""


def detect_fs(head: bytes) -> str:
    """Identify the file system from the first 4 KiB of a volume."""
    if len(head) < 512:
        return ""
    if head[3:11] == b"NTFS    ":
        return "NTFS"
    if head[3:11] == b"EXFAT   ":
        return "exFAT"
    if head[3:7] == b"-FVE":
        return "BitLocker"
    if head[510:512] == b"\x55\xaa":
        if head[82:87] == b"FAT32":
            return "FAT32"
        if head[54:59] in (b"FAT16", b"FAT12", b"FAT  "):
            return "FAT16" if head[54:59] == b"FAT16" else "FAT12"
        # FAT without a type string: check BPB sanity
        bps = struct.unpack_from("<H", head, 11)[0]
        spc = head[13]
        if bps in (512, 1024, 2048, 4096) and spc and (spc & (spc - 1)) == 0 and head[16] in (1, 2):
            if struct.unpack_from("<H", head, 22)[0] == 0:
                return "FAT32"
            return "FAT16"
    if len(head) >= 1024 + 58 and head[1024 + 56:1024 + 58] == b"\x53\xef":
        return "ext4"
    if len(head) >= 1024 + 2 and head[1024:1026] in (b"H+", b"HX"):
        return "HFS+"
    if len(head) >= 36 and head[32:36] == b"NXSB":
        return "APFS"
    return ""


MBR_TYPES = {0x07: "NTFS/exFAT", 0x0B: "FAT32", 0x0C: "FAT32 LBA", 0x0E: "FAT16 LBA",
             0x06: "FAT16", 0x83: "Linux", 0x82: "Linux swap", 0x8E: "Linux LVM",
             0xEE: "GPT protective", 0x27: "Windows RE", 0xAF: "HFS+"}

GPT_TYPES = {
    "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7": "Basic data",
    "c12a7328-f81f-11d2-ba4b-00a0c93ec93b": "EFI System",
    "e3c9e316-0b5c-4db8-817d-f92df00215ae": "Microsoft reserved",
    "de94bba4-06d1-4d40-a16a-bfd50179d6ac": "Windows recovery",
    "0fc63daf-8483-4772-8e79-3d69d8477de4": "Linux filesystem",
    "0657fd6d-a4ab-43c4-84e5-0933c84b4f4f": "Linux swap",
    "e6d6d379-f507-44c2-a23c-238f2a3df928": "Linux LVM",
}


def parse_partitions(src) -> list[Partition]:
    """Parse GPT or MBR partition tables of a whole-disk source."""
    ss = getattr(src, "sector_size", 512)
    mbr = src.read(0, 512)
    parts: list[Partition] = []
    if len(mbr) < 512 or mbr[510:512] != b"\x55\xaa":
        return parts
    # GPT?
    for sec in (ss, 512, 4096):
        hdr = src.read(sec, 92)
        if hdr[:8] == b"EFI PART":
            lba_entries, n, esz = struct.unpack_from("<QII", hdr, 72)
            raw = src.read(lba_entries * sec, n * esz)
            for i in range(n):
                e = raw[i * esz:(i + 1) * esz]
                if len(e) < 56 or e[:16] == b"\0" * 16:
                    continue
                tguid = str(uuid.UUID(bytes_le=e[:16]))
                first, last = struct.unpack_from("<QQ", e, 32)
                name = e[56:128].decode("utf-16-le", "ignore").rstrip("\0")
                parts.append(Partition(i + 1, first * sec, (last - first + 1) * sec,
                                       name or GPT_TYPES.get(tguid, "Partition")))
            break
    else:
        def walk_mbr(table_off: int, ext_base: int, depth=0):
            data = src.read(table_off, 512)
            if data[510:512] != b"\x55\xaa" or depth > 64:
                return
            for i in range(4):
                e = data[446 + i * 16: 462 + i * 16]
                ptype = e[4]
                lba, cnt = struct.unpack_from("<II", e, 8)
                if ptype == 0 or cnt == 0:
                    continue
                if ptype in (0x05, 0x0F, 0x85):
                    base = ext_base or lba * ss
                    walk_mbr(base + (lba * ss if ext_base else 0), base, depth + 1)
                    continue
                start = (table_off if ext_base else 0) + lba * ss
                parts.append(Partition(len(parts) + 1, start, cnt * ss,
                                       MBR_TYPES.get(ptype, f"Type 0x{ptype:02X}")))
        walk_mbr(0, 0)
        if len(parts) == 1 and parts[0].type_name == "GPT protective":
            parts = []
    for p in parts:
        p.fs = detect_fs(src.read(p.offset, 4096))
    return parts
