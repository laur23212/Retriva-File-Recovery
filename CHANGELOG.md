# Changelog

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
