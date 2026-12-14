# Roadmap

Retriva is built in steps. Each step adds features similar to those in commercial recovery tools, done the open, offline way.

## ✅ Step 1 – v0.1 (this release)

- Drives & locations, whole disks, Recycle Bin/Trash, Desktop, folders, disk images
- Quick scan: NTFS (MFT + paths), FAT12/16/32, exFAT
- Deep scan: ~45 formats with structure-aware sizing; lost NTFS partitions
- Photo & Video recovery mode with EXIF capture date/camera
- Results browser: location/type/date trees, list & thumbnails, filters, offline smart search, preview
- Resumable scans, bad-sector skipping, device-reconnect wait, disk imaging
- Video repair (quick + advanced with sample), photo repair
- Dark mode, CLI, Windows Explorer context menu, opt-in verified updater

## 🔜 Step 2 – deeper recovery

- **ext4 / ext3 / ext2**: journal-based undelete and orphan-inode recovery (Linux drives)
- **Fragmented video reconstruction**: rebuild MP4/MOV whose `moov` and `mdat` are stored apart (cameras, drones, dashcams)
- **NTFS compressed files** (LZNT1) and `$ATTRIBUTE_LIST`-heavy fragmented files
- Lost **FAT32 / exFAT** partitions; partition table rebuild
- More formats: FLAC, AAC/ADTS, HEIF sequences, DXF, CDR, BRAW, R3D, ICO, EML/MBOX
- Duplicate grouping in results; better previews of Office/PDF documents
- Document repair (DOCX/XLSX/PPTX: rebuild damaged ZIP structure)

## 🗺️ Step 3 – special cases

- **Crashed computer**: build a bootable rescue USB (small Linux live image with Retriva)
- **NAS & Linux servers**: connect over SSH, run the Retriva engine remotely, browse and copy results locally
- **BitLocker** volumes (with the user's password or recovery key), LUKS
- **HFS+ / APFS** read-only recovery
- VHDX, VMDK and E01 image formats
- **Translations** (Qt Linguist): Romanian, Spanish, German, French, Portuguese, Italian, Dutch…
- Optional **on-device** AI photo tagging (local ONNX model, still fully offline, opt-in)
- Faster carving core (Rust/C extension) for multi-terabyte drives
