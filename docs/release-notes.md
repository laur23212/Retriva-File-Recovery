Retriva now brings back files **after a quick format**, with their original names and folders where those survive, and runs on **Mac** and as a **Flatpak**.

## New
- **Formatted, RAW and deleted partitions:** Retriva searches for the old file tables of NTFS, FAT and exFAT drives, even after a format to another file system
- **What are you looking for?** Pick photos, videos, audio, documents or your own mix before a scan. Fewer types make the deep scan faster
- **Only recoverable files are listed**, with a tick box for every file type. System and temporary files start hidden
- **Gallery** with previews of recoverable photos and videos
- **Recovered now:** the files saved in this session
- **Warning for programs:** if you recover a program while its DLLs are hidden, Retriva offers to include them
- **Phones & Devices:** what is left in an Android phone's trash, hidden files and thumbnails, plus guides for phones and the PS Vita
- **Check and repair after recovery** (optional): repaired copies of damaged photos and videos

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
- Phone and PS Vita support has been tested with simulated devices only. Reports are welcome
