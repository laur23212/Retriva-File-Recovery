<p align="center">
  <img src="assets/retriva.png" width="104" alt="Retriva File Recovery logo">
</p>

<h1 align="center">Retriva File Recovery</h1>

<p align="center">
  <b>Free, open-source file recovery for Windows, Linux and Mac.</b><br>
  Recover deleted files, photos and videos · find lost partitions · image failing drives · repair broken videos, photos and documents<br>
  <b>No account · no telemetry · no ads · works 100% offline</b>
</p>

<p align="center">
  <a href="https://github.com/laur23212/Retriva-File-Recovery/releases/latest"><img alt="Download" src="https://img.shields.io/github/v/release/laur23212/Retriva-File-Recovery?label=download&style=for-the-badge&color=3D63F5"></a>
  <img alt="Windows | Linux | Mac" src="https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20Mac-6683FF?style=for-the-badge">
  <img alt="License MIT" src="https://img.shields.io/badge/license-MIT-16A36A?style=for-the-badge">
</p>

<p align="center">
  <img src="docs/screenshots/light-results-grid.png" width="90%" alt="Browsing recovered photos with thumbnails">
</p>

<p align="center"><i>A free, private alternative to commercial tools such as Recoverit, EaseUS Data Recovery, Disk Drill and Recuva.</i></p>

---

## Download

| Platform | File | How to run |
|---|---|---|
| **Windows 10/11** (64-bit) | `Retriva-Setup-x.y.z-windows-x64.exe` | Run the installer, then search **“File Recovery”** in the Start menu |
| Windows (no install) | `Retriva-x.y.z-windows-x64-portable.zip` | Unzip, run `Retriva.exe` |
| **Linux** (x86-64) | `Retriva-x.y.z-linux-x64.AppImage` | `chmod +x Retriva-*.AppImage` then `sudo ./Retriva-*.AppImage` |
| **Linux** (Flatpak, updates with your other apps) | [`Retriva.flatpakref`](https://laur23212.github.io/Retriva-File-Recovery/Retriva.flatpakref) | `flatpak install --user https://laur23212.github.io/Retriva-File-Recovery/Retriva.flatpakref`; no `sudo` needed |
| **Mac** (Apple chip / Intel) | `Retriva-x.y.z-macos-arm64.dmg` / `-x64.dmg` | Drag to Applications. The app is not signed by Apple: the first time use *System Settings › Privacy & Security › Open Anyway* |

➡️ **[Get the latest release](https://github.com/laur23212/Retriva-File-Recovery/releases/latest)**. Every release includes a `SHA256SUMS.txt` so you can verify your download.

> [!IMPORTANT]
> **The golden rules of data recovery**
> 1. Stop using the drive as soon as you notice files are missing; new data can overwrite them.
> 2. **Never** save recovered files to the same drive you are recovering from.
> 3. If a drive clicks, disconnects or is very slow, create a **disk image** first and recover from the image.

Reading drives directly needs administrator rights: Windows asks automatically; on Linux start it with `sudo` (or use the *Restart as administrator* button in the app).

---

## Screenshots

<table>
  <tr>
    <td width="50%"><img src="docs/screenshots/light-home.png" alt="Choose a location"><br><sub><b>Choose what to scan</b>: drives, USB sticks and SD cards, whole disks, Recycle Bin, Desktop, a folder or a disk image</sub></td>
    <td width="50%"><img src="docs/screenshots/dark-results-list.png" alt="Results in dark mode"><br><sub><b>Results with original names and folders</b>, recoverability rating and file details (dark mode)</sub></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/light-smart-search.png" alt="Smart search"><br><sub><b>Offline smart search</b>: type “photos from spring 2024 larger than 2 MB”</sub></td>
    <td><img src="docs/screenshots/dark-results-grid.png" alt="Thumbnail view"><br><sub><b>Thumbnail view</b> to pick photos at a glance</sub></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/light-media.png" alt="Photo and video recovery"><br><sub><b>Photo &amp; Video recovery</b> for cameras, drones, dashcams and SD cards</sub></td>
    <td><img src="docs/screenshots/dark-video-repair.png" alt="Video repair"><br><sub><b>Video repair</b>: also for recordings that were never closed</sub></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/light-disk-images.png" alt="Disk images"><br><sub><b>Disk images</b>: clone a failing drive, skipping bad sectors</sub></td>
    <td><img src="docs/screenshots/light-settings.png" alt="Settings"><br><sub><b>Settings</b>: theme, optional updates, deep-scan file types</sub></td>
  </tr>
</table>

---

## Features

### Recover from anywhere
- Internal drives, **USB sticks, SD/microSD cards, external disks**
- **Whole disks**, including deleted or damaged partitions (lost NTFS partitions are found and rebuilt)
- **Formatted drives**: after a quick format, files that were not overwritten come back, most of them **with their original names and folders** (NTFS, FAT, exFAT), even if the drive was formatted to another file system
- **RAW drives** ("You need to format the disk"): read through the spare boot sector
- **Android phones**: files left in the trash, hidden files and preview copies. Deleted files *inside* a phone are encrypted and can't be recovered by any computer program; a phone's **SD card** in a card reader gets the full scan
- **PS Vita** memory cards and SD2Vita, when connected as a USB drive with VitaShell
- **Recycle Bin**: files **deleted from the Recycle Bin after you emptied it** come back with their original names and folders (NTFS), plus anything still inside it
- **Trash** (Linux), **Desktop**, or **any single folder**
- **Disk image files**: `.img`, `.dd`, `.raw`, `.bin`, `.iso`, `.vhd`, `.001`
- Windows Explorer integration: right-click a folder → **Scan for deleted files with Retriva**

### Two scan engines, run automatically
| | |
|---|---|
| **Quick scan** | Reads the file system's own records, so files come back **with their original names, folders and dates**. Supports **NTFS** (Windows drives; full paths, even inside deleted folders), **FAT12/16/32** (USB sticks; restores the lost first letter of short names like `IMG_1234.JPG`) and **exFAT** (SD cards and cameras; very reliable). |
| **Deep scan** | Searches every sector for known file structures. Works after **formatting**, **file system corruption** or **RAW drives**. Each format is parsed to get its exact size, so carved files open correctly. |

**Deep scan recognises 190+ file types:**
- **Photos & graphics**: JPEG (with HDR, 3D and motion-photo parts), PNG, GIF, BMP, WebP, TIFF, HEIC/AVIF, JPEG 2000, JPEG XL, PSD, GIMP XCF, Krita, OpenRaster, Procreate, SVG, EPS, CorelDRAW, EMF/WMF, OpenEXR, DDS, DICOM, FITS, camera RAW (CR2, CR3, NEF, ARW, DNG, ORF, RW2, PEF, RAF, X3F)
- **Video**: MP4, MOV, M4V, 3GP, MKV, WebM, AVI, WMV, FLV, MPEG-TS (dashcams/CCTV), AVCHD MTS/M2TS, MPG/VOB, MXF, DV, RealMedia, Blackmagic RAW, RED, Flash, and recordings that were never closed
- **Audio**: MP3, WAV, FLAC, AAC, M4A, OGG, Opus, WMA, AIFF, AMR voice recordings, AC-3, DTS, APE, WavPack, TTA, CAF, W64/RF64, DSD, MIDI
- **Documents**: PDF, DOC/XLS/PPT, DOCX/XLSX/PPTX, ODT/ODS/ODP/ODG, Pages/Numbers/Keynote, EPUB, Kindle, FB2, DjVu, CHM, OneNote, Publisher, Visio, InDesign, HWP, WordPerfect, RTF, HTML, XML, GPX, KML
- **CAD & 3D**: DWG, DXF, STEP, STL, 3MF, glTF, FBX, Blender, SketchUp, 3ds Max
- **Email & data**: Outlook PST & MSG, EML, MBOX, contacts (VCF), calendars (ICS), SQLite, Access, KeePass
- **Archives & programs**: ZIP, RAR, 7-Zip, GZip, BZip2, XZ, Zstandard, LZ4, TAR, CAB, ISO, WIM, DEB, RPM, EXE/DLL, APK, IPA, ELF, fonts, PS Vita PKG/VPK

### Browse and choose
- **Only recoverable files are listed**, with a tick box for every file type (system and temporary files start hidden)
- **Gallery** with previews of recoverable photos and videos
- **File Explorer–style browsing**: open folders, go up, clickable path bar; tick a folder to select everything inside
- Views by **location**, **file type** and **capture date** (EXIF date & camera model for photos)
- **List** and **thumbnail** views, select all or whole folders with one tick
- **Filters**: type, size, date, how the file was found, recoverability
- **Smart search** that understands plain English (*“videos last month”*, *“pdf invoice 2023”*, *“photos larger than 5 MB”*), all processed locally
- **Preview** images, play videos and audio, view text or hex before recovering
- **Recoverability rating** (Excellent / Good / Poor) based on whether the data has been overwritten

### SSDs and Windows restore points
Modern SSDs erase deleted data within seconds (TRIM), so **no recovery tool** can rebuild those files from the drive itself. Retriva tells you honestly which files were erased, and it also searches **Windows restore points** ("Previous versions"), where intact copies of deleted files are often still kept.
For the best chance on an SSD: scan **immediately**, and keep *System Protection* turned on in Windows.

### Built for real-world, damaged drives
- **Read-only**: never writes to the drive being scanned
- **Bad sectors** are retried, skipped and logged instead of freezing the scan
- **Waits for and reconnects** to devices that briefly disconnect (loose USB cables, card readers)
- **Pause, stop and resume**: scans are saved automatically and can be continued later from *Saved Scans*
- **Disk imaging** with bad-sector map and SHA-256 checksum

### Repair
- **Recordings that were never closed** (camera switched off too soon, empty battery, crashed phone or drone): Retriva finds the pictures and the sound in the raw data and writes a new index. It uses the settings inside the recording, or any good video from the same camera **in the same folder**, or a sample you choose. MP4/MOV/M4A with H.264, H.265, ProRes or Motion JPEG
- **Other videos**: MKV, AVI, WMV, FLV, MPG, TS/MTS, WebM, MXF… rebuilt without the corrupt parts (lossless when possible)
- **Photos**: cut-off or partly corrupted JPEG, PNG, GIF, BMP and TIFF; JPEGs with a damaged header (using a sample photo); the full-size JPEG inside damaged camera RAW, HEIC and PSD files
- **Sound**: MP3, WAV, FLAC, OGG, Opus, AAC, WMA, AIFF…
- **Documents**: Word, Excel, PowerPoint, OpenDocument, EPUB and other ZIP-based files; PDF; HTML, XML, SVG, RTF
- **Archives and databases**: ZIP, GZip, BZip2, XZ, TAR, SQLite

Repair saves what is still there; data that was overwritten or never written cannot come back.

### Also included
- Light & dark theme, high-DPI support
- **Command-line interface** for servers, NAS boxes and rescue USB sticks
- Optional, **off-by-default** update checker with SHA-256-verified installs

---

## Privacy

Retriva File Recovery is built to be trusted with your most private data:

- ❌ No account or login, ❌ no telemetry or analytics, ❌ no ads, ❌ no cloud processing
- ✅ Everything runs on your computer, **fully offline**
- ✅ The only network feature, checking GitHub for a new version, is **off until you turn it on**, sends no personal data, and verifies every download

Read the details in [PRIVACY.md](PRIVACY.md). The only file that opens a network connection is [`retriva/core/updater.py`](retriva/core/updater.py).

---

## Command line

```bash
retriva list                                        # list drives and partitions
retriva scan /dev/sdb --out /media/usb/rescued      # scan and recover everything
retriva scan \\.\E: --quick --only jpg,docx --out D:\rescued   # Windows drive E:
retriva scan /dev/mmcblk0 --media --out ./photos    # photos & videos from an SD card
retriva scan disk.img --json found.json             # list results only
retriva image /dev/sdb /media/usb/sdb.img           # image a failing drive
retriva repair GOPR0042.MP4                         # repair a broken video, photo, document...
retriva repair GOPR0042.MP4 --sample GOPR0041.MP4   # ... with a good video from the same camera as a guide
```

From source, use `python -m retriva …`. The packaged app accepts the same commands: `Retriva.exe scan …` or `./Retriva-*.AppImage scan …`.

---

## Run from source

```bash
git clone https://github.com/laur23212/Retriva-File-Recovery
cd Retriva-File-Recovery
python -m pip install -r requirements.txt   # Python 3.10+
sudo ./retriva.sh                           # Linux
retriva.bat                                 # Windows, from an administrator prompt
```

Video repair needs **FFmpeg**: on Linux `sudo apt install ffmpeg` (or your distro's equivalent). The Windows release already includes it.

## Build the packages yourself

| Target | Command |
|---|---|
| Windows `.exe` installer + portable zip | `packaging\windows\build.ps1` (needs Python and [Inno Setup 6](https://jrsoftware.org/isinfo.php)) |
| Linux AppImage | `packaging/linux/build_appimage.sh` (build on an older distro such as Ubuntu 22.04 for the widest compatibility) |
| Linux Flatpak | `packaging/flatpak/build_flatpak.sh` (after the AppImage). The release workflow also publishes it to the [update repository](.github/workflows/flatpak-repo.yml) |
| Mac `.dmg` | `packaging/macos/build.sh arm64` (or `x64`) |
| All, automatically | Push a tag like `v0.1.0`. [GitHub Actions](.github/workflows/release.yml) builds everything and publishes a release with checksums |

## Project layout

```
retriva/core/blockio.py     read-only raw disk access, bad-sector skipping, reconnect
retriva/core/devices.py     drive & partition discovery (Windows and Linux)
retriva/core/fs/            MBR/GPT, NTFS, FAT and exFAT recovery
retriva/core/fs/leftover.py old file tables from before a format or damage
retriva/core/phones.py      what is left on a connected Android phone
retriva/core/signatures.py  file formats with structure-aware sizing (more in signatures_more.py)
retriva/core/carver.py      fast deep scan (vectorised with NumPy)
retriva/core/scanner.py     scan pipeline, pause/resume, saved sessions
retriva/core/repair.py      video, photo & sound repair
retriva/core/mp4repair.py   rebuilds MP4/MOV recordings that were never closed
retriva/core/docrepair.py   document, archive & database repair
retriva/core/updater.py     optional update checker (the only network code)
retriva/ui/                 Qt (PySide6) user interface
tests/                      end-to-end tests on real file-system images
```

## Tests

```bash
sudo python tests/test_engine.py    # Linux; needs dosfstools mtools ntfs-3g exfatprogs ffmpeg
sudo python tests/test_format.py    # quick formats, deleted partitions, RAW drives
python tests/test_phones.py
```

The tests create real FAT32, NTFS and partitioned disk images, delete files from them, scan, recover, and check that every recovered file is **byte-for-byte identical** to the original.

A second test runs on **real Windows** (GitHub Actions): it creates an NTFS disk, deletes files with Shift+Delete, through the Recycle Bin and as whole folders, makes a restore point, and checks that Retriva recovers every file byte-for-byte with its original name: [`tests/test_windows_e2e.py`](tests/test_windows_e2e.py).

## Roadmap

ext4 recovery, rebuilding fragmented videos, a bootable rescue USB, NAS recovery over SSH, BitLocker, translations and more. See [ROADMAP.md](ROADMAP.md). Ideas and pull requests are welcome!

## License

[MIT](LICENSE). Free for personal and commercial use.

Retriva File Recovery is an independent open-source project and is not affiliated with Wondershare, EaseUS, CleverFiles, Piriform or any other vendor. Product names are mentioned only for comparison.
