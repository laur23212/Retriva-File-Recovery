# Changelog

## 0.3.1 – 2026-12-25

- Fix: video and sound repair, and video previews, did not work in the Linux app on newer systems: FFmpeg could not start
- Fix: the `.flatpak` file of a release could not be installed (the `Retriva.flatpakref` way was not affected)

## 0.3.0 – 2026-12-25

- **Recordings that were never closed** (MP4/MOV/M4A; camera off too soon, empty battery) are now repaired **with their sound** and without losing pictures. Before, the sound was lost, and pictures went missing where sound looked like a picture. Pictures with B-frames come back in the right order
- **No sample needed most of the time**: Retriva uses the settings inside the recording, or finds a good video from the same camera in the same folder by itself
- **Document & Audio Repair**: Word, Excel, PowerPoint, OpenDocument, EPUB, PDF, ZIP, GZip, BZip2, XZ, TAR, SQLite, HTML/XML/SVG/RTF, and MP3, WAV, FLAC, OGG, Opus, AAC, M4A, WMA, AIFF
- **Photo repair** also for GIF, BMP, TIFF, and for camera RAW, HEIC and PSD (saves the JPEG inside); keeps the EXIF data of repaired JPEGs
- **Deep scan: 190+ file types** instead of 50+, for example FLAC, AAC, AMR, RAF, XCF, SVG, DWG, DXF, Blender, Kindle, OneNote, Access, EML, contacts, TAR, ISO, XZ, fonts, and PS Vita PKG/VPK. System types stay hidden in the results until you switch them on
- Unfinished recordings are found by the deep scan, too
- Olympus ORF and Panasonic RW2 photos were listed as supported, but were never found; they are now
- HDR, 3D and motion photos from phones come back complete, not only their first picture
- Fix: a PDF without its last line could swallow the files after it
- Fix: repairing a badly damaged video could hang forever on Windows
- "Check and repair after recovery" now also checks documents and sound files
- **The Flatpak updates itself** together with your other Flatpak apps, from a signed repository

## 0.2.0 – 2026-12-23

- **Files from before a quick format come back with their names and folders.** Retriva now searches the whole drive for the old file tables that a format leaves behind (NTFS, FAT16/32, exFAT), also when the drive was formatted to a different file system
- **Drives that show as RAW or "needs to be formatted"** are read through their spare boot sector
- **Deleted FAT32 and exFAT partitions** are found (before: NTFS only)
- Nothing is skipped any more behind large or half-overwritten files, and files are compared with the drive's map of used space: overwritten files are marked *Poor* instead of *Good*, and parts of existing files are no longer listed as lost
- **Results show only recoverable files**, with a switch for every file type. System and temporary files start switched off; damaged files are one tick away
- **Gallery** with previews of recoverable photos *and videos*. Files whose preview turns out damaged drop out
- **Recovered now**: the files you have saved in this session
- **Phones & Devices**: lists what is left in an Android phone's trash, hidden files and thumbnails; guides for phones, SD cards and the PS Vita
- **What are you looking for?** Choose photos, videos, audio, documents or your own mix before a scan; fewer types make the deep scan faster
- **Hidden program files warning** when a program is recovered without its DLLs
- **Mac app** (Apple and Intel chips) and a **Flatpak** that opens drives through the system's disk service, without running as root
- **Check and repair after recovery** (optional): damaged photos and videos get a repaired copy
- Fix: a file that could only be read in part was reported as recovered; resumed scans listed existing files as lost

## 0.1.3 – 2026-12-14

- **Verified on real Windows**: a new automatic test deletes files on an NTFS disk (Shift+Delete, Recycle Bin + empty, whole folders, restore points) and checks that Retriva gets them back byte-for-byte
- **Windows restore points**: deleted files that still exist in a restore point ("Previous versions") are found and copied back intact. On SSDs this is often the only way to get a file back
- **SSD-erased files are labelled "Erased"** instead of being recovered as empty files, with a clear explanation (TRIM)
- **New File Explorer–style results**: browse folders, double-click to open, Up button, clickable path bar, folder tick boxes (with partial state), folder previews
- Much faster NTFS scanning (≈250,000 records/s) – large system drives are read in seconds
- Windows raw disk reading rewritten on the Win32 API: full-volume access, 4 MB reads, fast handling of unreadable areas
- Fix: files on one drive could be checked against another drive

## 0.1.2 – 2026-12-14

- **Desktop / folder / drive scans now find files that went through the Recycle Bin.** Windows moves a deleted file into `$Recycle.Bin`; after the bin is emptied, its record lives there. Retriva now maps those records back to their original folder and name, so they show up where you deleted them from.
- Desktop scan uses your real Desktop folder (also when it is inside OneDrive)
- The window can be made much smaller (720×480): the sidebar collapses to icons and the preview panel hides in narrow windows
- New *Settings → Interface size*: Compact 80% / Small 90% / Normal / Large 115%
- More robust NTFS record reading on 4K-sector drives

## 0.1.1 – 2026-12-14

- **Recycle Bin: finds files you deleted *from* the Recycle Bin** (emptied bin or removed items), with their original names and folders, on every NTFS drive. Previously only files still inside the bin were listed.
- Results now separate *Deleted from Recycle Bin* and *Still in Recycle Bin*
- Shortcut to scan the whole drive for files removed with Shift+Delete
- Warning when saving recovered Recycle Bin files back to the same drive
- Settings and saved scans stay owned by your user when Retriva runs with sudo (Linux)

## 0.1.0 – 2026-12-14

First release.

- Recovery from internal/external drives, whole disks, Recycle Bin/Trash, Desktop, folders and disk images
- NTFS, FAT12/16/32 and exFAT deleted-file recovery with original names and folders
- Deep scan for ~45 file formats; lost NTFS partition recovery
- Photo & Video recovery mode
- Results browser with location / type / capture-date views, thumbnails, filters, offline smart search and preview
- Resumable scans, bad-sector skipping, disk imaging with SHA-256
- Video repair (quick and advanced with sample), photo repair
- Light/dark theme, command-line interface, Explorer context menu
- Optional, off-by-default update checker with SHA-256 verification
