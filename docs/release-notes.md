Retriva can now repair **recordings that were never closed** (camera switched off too soon, empty battery) **with their sound**, repairs documents and sound files too, and finds **190+ file types**.

**0.3.1** fixes video repair and video previews in the Linux app on newer systems. Everything below is new since 0.2.0.

## New
- **Unfinished MP4/MOV recordings:** press *Quick repair*. Keep a good video from the same camera in the same folder, and Retriva uses it as a guide by itself. Some cameras store enough inside the recording to need none
- **Document & Audio Repair:** Word, Excel, PowerPoint, OpenDocument, EPUB, PDF, ZIP, SQLite, MP3, WAV, FLAC, OGG, M4A and more
- **Photo repair** also for GIF, BMP and TIFF. From damaged camera RAW, HEIC and Photoshop files it saves the JPEG inside
- **Deep scan for 190+ file types** instead of 50+, for example FLAC, Fujifilm RAW, GIMP, DWG, Blender, Kindle, e-mails, contacts, TAR, ISO and PS Vita packages
- **Olympus and Panasonic RAW photos** are really found now
- **HDR, 3D and motion photos** from phones come back complete
- **Check and repair after recovery** (optional) now also covers documents and sound files

## Downloads
| System | File |
|---|---|
| Windows 10/11 | `Retriva-Setup-…-windows-x64.exe`, or the portable zip |
| Linux | `.AppImage`, or `.flatpak` |
| Mac with Apple chip (M1 or newer) | `…-macos-arm64.dmg` |
| Mac with Intel chip | `…-macos-x64.dmg` |

**Flatpak:** `flatpak install --user https://laur23212.github.io/Retriva-File-Recovery/Retriva.flatpakref`. Drives open after the normal password prompt. New versions arrive with your other Flatpak updates.

**Mac:** the app is not signed by Apple. The first time, open it, close the warning, then choose *System Settings › Privacy & Security › Open Anyway*. If a drive can't be read, also allow Retriva under *Full Disk Access*. Video preview and repair need FFmpeg (`brew install ffmpeg`).

## Good to know
- **SSDs** usually erase deleted or formatted data within seconds. No program can bring that back
- **Formatting on a Mac** can clear a drive that supports it, as an SSD does. Then nothing is left to recover. Deleted files on USB sticks and cards come back normally
- **Mac's own disks (APFS, HFS+) and Linux ext4** only get a deep scan: no original names, and existing files are listed too. USB sticks and SD cards work fully
- **Phones:** deleted files inside a phone are encrypted and can't be recovered. A phone's SD card in a card reader can be scanned
- **Repair** saves what is still there. What the camera never wrote, or what was overwritten, cannot come back. It has been tested with recordings broken on purpose, not yet with many real cameras. Reports are welcome
- Phone and PS Vita support has been tested with simulated devices only. Reports are welcome
