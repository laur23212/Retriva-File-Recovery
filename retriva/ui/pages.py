"""Home, Photo & Video, Disk Images, Repair, Saved Scans, Settings, About."""
from __future__ import annotations

import os
import sys
import time

from PySide6.QtCore import QThread, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QCheckBox, QComboBox, QDialog, QFileDialog,
                               QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel,
                               QMessageBox, QProgressBar, QRadioButton, QScrollArea,
                               QSpinBox, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .. import APP_NAME, __version__
from ..config import GITHUB_REPO, sessions_dir, settings
from ..core import devices, imaging, phones, repair
from ..core.scanner import ScanSession, ScanTarget
from ..core.docrepair import DOC_EXTS
from ..core.models import GROUPS, category_for
from ..core.signatures import GROUP_KEYS, SIG_BY_KEY
from . import theme
from .widgets import (DriveCard, FeatureRow, FlowLayout, QuickCard, button, fmt_time, human_size,
                      label, logo_pixmap, section)

IS_WIN = sys.platform == "win32"
TRASH_NAME = "Recycle Bin" if IS_WIN else "Trash"


def scroll_page(inner: QWidget) -> QScrollArea:
    sa = QScrollArea()
    sa.setWidgetResizable(True)
    sa.setFrameShape(QFrame.NoFrame)
    sa.setWidget(inner)
    return sa


def page_layout(w: QWidget, margins=(40, 30, 40, 30)) -> QVBoxLayout:
    lay = QVBoxLayout(w)
    lay.setContentsMargins(*margins)
    lay.setSpacing(12)
    return lay


def flow_box():
    w = QWidget()
    fl = FlowLayout(w)
    return w, fl


class _DeviceLoader(QThread):
    loaded = Signal(list)

    def run(self):
        self.loaded.emit(devices.list_devices())


class _PhoneLoader(QThread):
    loaded = Signal(list)

    def run(self):
        self.loaded.emit(phones.list_phones())


PHONE_HELP = """<p>A phone connected by cable does not give a computer access to its storage the way a
USB stick does. Current phones also encrypt every file, and deleting a photo destroys its key.
<b>No computer program can undelete those files</b>, whatever it promises.</p>
<p><b>What Retriva can get from the phone itself</b><br>
Files still in its trash, hidden “trashed” files and small preview copies of photos.</p>
<p><b>If the photos were on the phone's SD card</b><br>
Turn the phone off, put the card in a card reader and scan it as a drive. That is a full scan
that finds deleted and formatted files too.</p>
<p><b>Connecting an Android phone</b><br>
1. Unlock it and connect the cable.<br>
2. In its USB notification choose <i>File transfer</i>.<br>
3. Press refresh in Retriva.<br>
If it is not listed, turn on <i>USB debugging</i> in Developer options (needs Google's free
<i>adb</i> tool on this computer).</p>
<p><b>iPhone:</b> not supported. Look in Photos › Recently Deleted and on iCloud.</p>
<p>Also check the trash of Google Photos, Samsung Cloud, OneDrive or similar.</p>"""

VITA_HELP = """<p>The Vita has to show up as a drive. That needs a Vita that runs <b>VitaShell</b>
(homebrew). Sony's Content Manager only copies existing files, so it can't be used to find deleted
ones.</p>
<p><b>With VitaShell</b><br>
1. Open VitaShell and press <i>Start</i>. Set <i>USB device</i> to the memory card or SD2Vita, and
<i>SELECT button</i> to USB.<br>
2. Connect the cable and press <i>Select</i>.<br>
3. Don't format the card if Windows offers it. Press refresh in Retriva.<br>
4. Scan the card under <i>External Drives</i>. Photos and videos were in <i>picture</i> and
<i>video</i>.</p>
<p><b>With an SD2Vita adapter</b> you can also put the microSD card straight in a card reader.</p>
<p>Stop using the Vita until you are done, so nothing gets overwritten.</p>"""


def show_help(parent, title, html):
    d = QDialog(parent)
    d.setWindowTitle(title)
    d.setMinimumWidth(540)
    lay = QVBoxLayout(d)
    lay.setContentsMargins(26, 22, 26, 20)
    lay.addWidget(label(title, "H1"))
    t = label(html, "", wrap=True)
    t.setTextFormat(Qt.RichText)
    lay.addWidget(t)
    b = button("Close", "Primary")
    b.clicked.connect(d.accept)
    lay.addWidget(b, 0, Qt.AlignRight)
    d.exec()


def volume_target(v: devices.Device, media_only=False) -> ScanTarget:
    return ScanTarget(kind="volume" if v.kind != "disk" else "disk", title=v.title,
                      raw_path=v.raw_path, mount=v.mount, fs=v.fs, media_only=media_only)


def folder_target(path: str) -> ScanTarget:
    v = devices.device_for_path(path)
    name = os.path.basename(path.rstrip("\\/")) or path
    return ScanTarget(kind="folder", title=f"{name}  ({path})", raw_path=v.raw_path if v else "",
                      mount=v.mount if v else "", folder=path, fs=v.fs if v else "")


# =================================================================== HOME
class HomePage(QWidget):
    scan = Signal(object, object)      # ScanTarget, Device | None

    def __init__(self, media_only=False):
        super().__init__()
        self.media_only = media_only
        self.devs: list[devices.Device] = []
        inner = QWidget()
        lay = page_layout(inner)
        head = QHBoxLayout()
        if media_only:
            banner = QFrame()
            banner.setObjectName("Banner")
            banner.setMinimumHeight(150)
            bl = QHBoxLayout(banner)
            bl.setContentsMargins(34, 24, 34, 24)
            col = QVBoxLayout()
            t = label("Recover lost photos and videos from any device", "H1")
            t.setStyleSheet("color:white;font-size:22px")
            col.addWidget(t)
            col.addWidget(label("Deep media scan for cameras, drones, dashcams, phones and SD cards. "
                                "Rebuilds JPEG, RAW, HEIC, MP4/MOV, MTS, MKV, AVI and more - even "
                                "when the card was formatted.", wrap=True))
            bl.addLayout(col, 1)
            ic = QLabel()
            ic.setPixmap(theme.icon("camera-outline", "white").pixmap(84, 84))
            bl.addWidget(ic)
            lay.addWidget(banner)
            lay.addSpacing(10)
            head.addWidget(label("Select a drive to search for photos and videos", "H2"))
        else:
            head.addWidget(label("Select a location to start recovery", "H1"))
        self.btn_refresh = button("", "Ghost", "refresh", tip="Refresh drive list")
        self.btn_refresh.clicked.connect(self.refresh)
        head.addWidget(self.btn_refresh)
        head.addStretch()
        lay.addLayout(head)
        self.admin_bar = QFrame()
        self.admin_bar.setObjectName("WarnBar")
        ab = QHBoxLayout(self.admin_bar)
        ab.setContentsMargins(14, 10, 14, 10)
        ic = QLabel()
        ic.setPixmap(theme.icon("shield-lock-outline", theme.c("warn")).pixmap(22, 22))
        ab.addWidget(ic)
        ab.addWidget(label("Administrator rights are needed to read drives directly. Without them "
                           f"only the {TRASH_NAME} can be scanned.", wrap=True), 1)
        b = button("Restart as administrator", "Primary", "shield-check-outline")
        b.clicked.connect(self._elevate)
        ab.addWidget(b)
        self.admin_bar.setVisible(not devices.can_read_drives())
        lay.addWidget(self.admin_bar)
        self.sections = QVBoxLayout()
        self.sections.setSpacing(8)
        lay.addLayout(self.sections)
        self.loading = label("Looking for drives…", "Muted")
        lay.addWidget(self.loading)
        self.phone_loader = None
        if not media_only:
            lay.addWidget(section("Phones & Devices"))
            self.phone_box, self.phone_flow = flow_box()
            lay.addWidget(self.phone_box)
            self._show_phones([])
            lay.addWidget(section("Quick Access"))
            qw, ql = flow_box()
            cards = [
                (TRASH_NAME, ("Files deleted from it - even after emptying it" if IS_WIN
                              else "Files in your Trash"), "delete-restore", self._trash),
                ("Desktop", "Deleted files from your desktop", "monitor", self._desktop),
                ("Select Folder", "Scan one folder for deleted files", "folder-search-outline",
                 self._folder),
                ("Disk Image", "Scan a .img / .dd / .iso / .vhd file", "disc", self._image),
            ]
            for t, s, i, fn in cards:
                c = QuickCard(t, s, i)
                c.clicked.connect(fn)
                ql.addWidget(c)
            lay.addWidget(qw)
        lay.addStretch()
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(scroll_page(inner))
        self.loader = None
        QTimer.singleShot(50, self.refresh)

    def refresh(self):
        if self.loader and self.loader.isRunning():
            return
        self.loading.show()
        self.loader = _DeviceLoader()
        self.loader.loaded.connect(self._show_devices)
        self.loader.start()
        if not self.media_only and not (self.phone_loader and self.phone_loader.isRunning()):
            self.phone_loader = _PhoneLoader()
            self.phone_loader.loaded.connect(self._show_phones)
            self.phone_loader.start()

    def _show_phones(self, found):
        self.phone_flow.clear()
        for ph in found:
            ready = ph.state == phones.READY
            c = QuickCard(ph.name, "Trash, hidden files and preview copies" if ready else ph.hint,
                          "cellphone" if ready else "cellphone-lock")
            if ready:
                c.clicked.connect(lambda p=ph: self.scan.emit(ScanTarget(
                    kind="phone", title=p.name, raw_path=p.id, deep=False), None))
            else:
                c.clicked.connect(self.refresh)
                c.pill.setText("Retry")
            self.phone_flow.addWidget(c)
        for title, sub, icon, html in (
                ("Phone", "What can be recovered, and how to connect", "cellphone-information", PHONE_HELP),
                ("PS Vita", "How to scan its memory card", "sony-playstation", VITA_HELP)):
            c = QuickCard(title, sub, icon)
            c.pill.setText("Guide")
            c.clicked.connect(lambda t=title, h=html: show_help(self, t, h))
            self.phone_flow.addWidget(c)
        self.phone_box.updateGeometry()

    def _clear_sections(self):
        while self.sections.count():
            it = self.sections.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

    def _show_devices(self, devs):
        self.devs = devs
        self.loading.hide()
        self._clear_sections()
        vols = devices.all_volumes(devs)
        fixed = [v for v in vols if not v.removable]
        ext = [v for v in vols if v.removable]
        for title, group, icon in (("Hard Disk Drives", fixed, "harddisk"),
                                   ("External Drives", ext, "usb-flash-drive")):
            self.sections.addWidget(section(f"{title} ({len(group)})"))
            w, fl = flow_box()
            for v in group:
                sub = v.model if v.model and not v.label else ""
                c = DriveCard(v.title, v.size, v.used, v.fs, icon, sub)
                c.clicked.connect(lambda v=v: self.scan.emit(volume_target(v, self.media_only), v))
                fl.addWidget(c)
            if not group:
                w = label("None connected" if title.startswith("External") else "No drives found", "Faint")
            self.sections.addWidget(w)
        disks = [d for d in devs if d.kind == "disk"]
        if disks:
            self.sections.addWidget(section("Whole Disks · finds lost & deleted partitions"))
            w, fl = flow_box()
            for d in disks:
                n = len(d.children)
                sub = f"{n} partition{'' if n == 1 else 's'}"
                c = DriveCard(f"{d.name}  {d.model}".strip(), d.size, None, "", "harddisk", sub)
                c.clicked.connect(lambda d=d: self.scan.emit(ScanTarget(
                    kind="disk", title=f"{d.name} {d.model}".strip(), raw_path=d.raw_path,
                    media_only=self.media_only), d))
                fl.addWidget(c)
            self.sections.addWidget(w)

    def _elevate(self):
        if devices.relaunch_elevated():
            from PySide6.QtWidgets import QApplication
            QApplication.quit()
        else:
            QMessageBox.information(self, "Administrator rights",
                                    "Could not restart automatically. Please start Retriva as "
                                    "administrator (Windows) or with 'sudo retriva' / pkexec (Linux).")

    def _trash(self):
        self.scan.emit(ScanTarget(kind="trash", title=TRASH_NAME, deep=False), None)

    def _desktop(self):
        self.scan.emit(folder_target(devices.desktop_folder()), None)

    def _folder(self):
        p = QFileDialog.getExistingDirectory(self, "Choose the folder that contained the lost files")
        if p:
            self.scan.emit(folder_target(p), None)

    def _image(self):
        p, _ = QFileDialog.getOpenFileName(self, "Choose a disk image", "",
                                           "Disk images (*.img *.dd *.raw *.bin *.iso *.vhd *.001);;All files (*)")
        if p:
            self.scan.emit(ScanTarget(kind="image", title=os.path.basename(p), raw_path=p), None)


# ============================================================ DISK IMAGES
class _ImageWorker(QThread):
    progress = Signal(float, float, float)
    done = Signal(dict)
    failed = Signal(str)

    def __init__(self, raw, dest):
        super().__init__()
        self.raw, self.dest, self.cancel = raw, dest, False

    def run(self):
        try:
            r = imaging.create_image(self.raw, self.dest, progress=lambda a, b, c: self.progress.emit(a, b, c),
                                     cancelled=lambda: self.cancel)
            self.done.emit(r)
        except Exception as e:
            self.failed.emit(str(e))


class DiskImagePage(QWidget):
    scan = Signal(object, object)

    def __init__(self):
        super().__init__()
        inner = QWidget()
        lay = page_layout(inner)
        lay.addWidget(label("Disk Images", "H1"))
        lay.addWidget(label("For failing or important drives, make an image first and recover from "
                            "the image - the drive is read only once, and bad sectors are skipped.",
                            "Muted", wrap=True))
        grid = QHBoxLayout()
        grid.setSpacing(18)
        # create
        c1 = QFrame()
        c1.setObjectName("Card")
        l1 = QVBoxLayout(c1)
        l1.setContentsMargins(24, 22, 24, 22)
        l1.setSpacing(10)
        hl = QHBoxLayout()
        ic = QLabel()
        ic.setPixmap(theme.icon("harddisk-plus", theme.c("accent")).pixmap(36, 36))
        hl.addWidget(ic)
        hl.addWidget(label("Create a disk image", "H2"), 1)
        l1.addLayout(hl)
        l1.addWidget(label("Sector-by-sector copy (.img). A SHA-256 checksum and a list of "
                           "unreadable sectors are saved next to it.", "Muted", wrap=True))
        self.src_combo = QComboBox()
        l1.addWidget(label("Source drive", "Faint"))
        l1.addWidget(self.src_combo)
        row = QHBoxLayout()
        self.dest_lbl = label("No destination chosen", "Faint")
        row.addWidget(self.dest_lbl, 1)
        b = button("Save as…", "", "content-save-outline")
        b.clicked.connect(self._choose_dest)
        row.addWidget(b)
        l1.addLayout(row)
        self.img_bar = QProgressBar()
        self.img_bar.setRange(0, 1000)
        self.img_bar.hide()
        l1.addWidget(self.img_bar)
        self.img_status = label("", "Muted", wrap=True)
        l1.addWidget(self.img_status)
        row2 = QHBoxLayout()
        row2.addStretch()
        self.btn_scan_new = button("Scan this image", "", "magnify")
        self.btn_scan_new.hide()
        self.btn_scan_new.clicked.connect(lambda: self._scan_file(self.dest))
        row2.addWidget(self.btn_scan_new)
        self.btn_create = button("Create image", "Primary", "content-save-outline")
        self.btn_create.clicked.connect(self._create)
        row2.addWidget(self.btn_create)
        l1.addLayout(row2)
        l1.addStretch()
        grid.addWidget(c1, 1)
        # scan
        c2 = QFrame()
        c2.setObjectName("Card")
        l2 = QVBoxLayout(c2)
        l2.setContentsMargins(24, 22, 24, 22)
        l2.setSpacing(10)
        hl = QHBoxLayout()
        ic = QLabel()
        ic.setPixmap(theme.icon("disc", theme.c("accent")).pixmap(36, 36))
        hl.addWidget(ic)
        hl.addWidget(label("Recover from an image file", "H2"), 1)
        l2.addLayout(hl)
        l2.addWidget(label("Raw images (.img, .dd, .raw, .bin, .001), ISO files and fixed-size "
                           ".vhd files. Partition tables and file systems inside are detected "
                           "automatically.", "Muted", wrap=True))
        l2.addStretch()
        b2 = button("Choose image file…", "Primary", "folder-open-outline")
        b2.clicked.connect(lambda: self._scan_file(None))
        l2.addWidget(b2, 0, Qt.AlignRight)
        grid.addWidget(c2, 1)
        lay.addLayout(grid)
        lay.addStretch()
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(scroll_page(inner))
        self.dest = ""
        self.worker = None
        self._loader = _DeviceLoader()
        self._loader.loaded.connect(self._fill)
        self._loader.start()

    def _fill(self, devs):
        self.src_combo.clear()
        for d in devs:
            if d.kind == "disk":
                self.src_combo.addItem(theme.icon("harddisk-plus"),
                                       f"{d.name} {d.model} — {human_size(d.size)} (whole disk)", d)
            for v in d.children:
                self.src_combo.addItem(theme.icon("harddisk"), f"{v.title} — {human_size(v.size)}", v)

    def _choose_dest(self):
        p, _ = QFileDialog.getSaveFileName(self, "Save disk image", "disk.img", "Disk image (*.img)")
        if p:
            self.dest = p if p.endswith(".img") else p + ".img"
            self.dest_lbl.setText(self.dest)

    def _create(self):
        if self.worker and self.worker.isRunning():
            self.worker.cancel = True
            return
        d = self.src_combo.currentData()
        if not d or not self.dest:
            QMessageBox.information(self, "Disk image", "Choose a source drive and where to save the image.")
            return
        if d.mount and devices.same_device(self.dest, d):
            QMessageBox.warning(self, "Disk image", "The image cannot be saved on the drive being imaged.")
            return
        self.worker = _ImageWorker(d.raw_path, self.dest)
        self.worker.progress.connect(self._prog)
        self.worker.done.connect(self._done)
        self.worker.failed.connect(lambda e: (self.img_status.setText("Failed: " + e),
                                              self.btn_create.setText("Create image")))
        self.img_bar.show()
        self.btn_scan_new.hide()
        self.btn_create.setText("Cancel")
        self.t0 = time.time()
        self.worker.start()

    def _prog(self, done, total, bad):
        self.img_bar.setValue(int(done / max(total, 1) * 1000))
        speed = done / max(time.time() - self.t0, 0.1)
        txt = f"{human_size(done)} of {human_size(total)} · {human_size(speed)}/s"
        if bad:
            txt += f" · {human_size(bad)} unreadable (skipped)"
        self.img_status.setText(txt)

    def _done(self, r):
        self.btn_create.setText("Create image")
        if r["complete"]:
            self.img_status.setText(f"✓ Image created ({human_size(r['bytes'])}). "
                                    + (f"{human_size(r['bad_bytes'])} of bad sectors were zero-filled. "
                                       if r["bad_bytes"] else "No read errors. ")
                                    + f"SHA-256: {r['sha256'][:16]}…")
            self.btn_scan_new.show()
        else:
            self.img_status.setText("Imaging cancelled.")

    def _scan_file(self, p):
        if not p:
            p, _ = QFileDialog.getOpenFileName(self, "Choose a disk image", "",
                                               "Disk images (*.img *.dd *.raw *.bin *.iso *.vhd *.001);;All files (*)")
        if p:
            self.scan.emit(ScanTarget(kind="image", title=os.path.basename(p), raw_path=p), None)


# ================================================================= REPAIR
class _RepairWorker(QThread):
    item = Signal(int, bool, str, str)
    progress = Signal(int, float)

    def __init__(self, files, mode, sample, out_dir):
        super().__init__()
        self.files, self.mode, self.sample, self.out = files, mode, sample, out_dir
        self.cancel = False

    def run(self):
        for i, f in enumerate(self.files):
            if self.cancel:
                break
            out = self.out or os.path.dirname(f)
            try:
                def step(a, b, i=i):
                    self.progress.emit(i, a / max(b, 1))
                use = self.sample if self.mode == "advanced" else None
                r = repair.repair_any(f, out, use, lambda: self.cancel, step)
                if not r.ok and self.sample and not use:
                    r = repair.repair_any(f, out, self.sample, lambda: self.cancel, step)
            except Exception as e:
                r = repair.RepairResult(False, message=str(e))
            self.item.emit(i, r.ok, r.output, r.message)


class DropTree(QTreeWidget):
    dropped = Signal(list)

    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DropOnly)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dragMoveEvent(self, e):
        e.acceptProposedAction()

    def dropEvent(self, e):
        self.dropped.emit([u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()])


# What each repair page says and accepts
REPAIR_PAGES = {
    "video": ("Video Repair", "videos", "Video", repair.VIDEO_EXTS,
              "MP4, MOV, M4V, 3GP, MKV, AVI, MTS/TS, WMV, FLV, MPG, WebM, MXF and more"),
    "photo": ("Photo Repair", "photos", "Photo", repair.PHOTO_EXTS,
              "JPEG, PNG, GIF, BMP, TIFF, camera RAW, HEIC, PSD"),
    "other": ("Document & Audio Repair", "documents, sound files or archives", "Document", DOC_EXTS + repair.AUDIO_EXTS,
              "Word, Excel, PowerPoint, PDF, OpenDocument, EPUB, ZIP, SQLite, MP3, WAV, M4A, FLAC and more")}


class DropZone(QFrame):
    dropped = Signal(list)
    add_clicked = Signal()

    def __init__(self, what, types):
        super().__init__()
        self.setObjectName("DropZone")
        self.setAcceptDrops(True)
        self.setProperty("active", False)
        lay = QVBoxLayout(self)
        lay.addStretch()
        ic = QLabel()
        ic.setPixmap(theme.icon("tray-arrow-down", theme.c("accent")).pixmap(56, 56))
        ic.setAlignment(Qt.AlignCenter)
        lay.addWidget(ic)
        t = label(f"Drop damaged {what} here", "H2")
        t.setAlignment(Qt.AlignCenter)
        lay.addWidget(t)
        sub = label(types, "Faint", wrap=True)
        sub.setAlignment(Qt.AlignCenter)
        lay.addWidget(sub)
        b = button("Add files…", "Primary", "plus")
        b.clicked.connect(self.add_clicked.emit)
        lay.addWidget(b, 0, Qt.AlignCenter)
        lay.addStretch()

    def _active(self, on):
        self.setProperty("active", on)
        self.style().unpolish(self)
        self.style().polish(self)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
            self._active(True)

    def dragLeaveEvent(self, e):
        self._active(False)

    def dropEvent(self, e):
        self._active(False)
        self.dropped.emit([u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()])


class RepairPage(QWidget):
    def __init__(self, kind="video"):
        super().__init__()
        self.kind = kind
        photo = kind == "photo"
        title, what, self.cat, self.exts, types = REPAIR_PAGES[kind]
        inner = QWidget()
        lay = page_layout(inner)
        lay.addWidget(label(title, "H1"))
        if photo:
            lay.addWidget(label("Fix photos that open with grey areas, are cut off, or do not open at "
                                "all. For a damaged header, add a sample photo from the same camera. From "
                                "damaged camera RAW, HEIC and Photoshop files Retriva saves the JPEG "
                                "inside.", "Muted", wrap=True))
        elif kind == "other":
            lay.addWidget(label("Get the contents out of documents, archives, databases and sound "
                                "recordings that are cut off or refuse to open. What is destroyed stays "
                                "lost; everything around it is put into a new file. The original is not "
                                "changed.", "Muted", wrap=True))
        else:
            feats = QHBoxLayout()
            feats.addWidget(FeatureRow("flash-outline", "Quick repair",
                                       "Rebuilds the index and skips damage. Also for recordings that "
                                       "were never closed (camera off too soon): keep a good video from "
                                       "the same camera in the same folder."), 1)
            feats.addWidget(FeatureRow("movie-cog-outline", "Advanced repair",
                                       "You choose the good video that Retriva uses as a guide. Same "
                                       "camera, same settings (resolution, frames per second)."), 1)
            lay.addLayout(feats)
        self.list = DropTree()
        self.list.setColumnCount(3)
        self.list.setHeaderLabels(["File", "Size", "Status"])
        self.list.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.list.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.list.header().setSectionResizeMode(2, QHeaderView.Interactive)
        self.list.setColumnWidth(2, 320)
        self.list.setRootIsDecorated(False)
        self.list.setMinimumHeight(240)
        self.list.dropped.connect(self.add_files)
        self.list.itemDoubleClicked.connect(self._open_item)
        self.empty = DropZone(what, types)
        self.empty.dropped.connect(self.add_files)
        self.empty.add_clicked.connect(self._add_dialog)
        from PySide6.QtWidgets import QStackedWidget
        self.list_stack = QStackedWidget()
        frame = QFrame()
        frame.setObjectName("Panel")
        fl = QVBoxLayout(frame)
        fl.setContentsMargins(10, 10, 10, 10)
        fl.addWidget(self.list)
        self.list_stack.addWidget(self.empty)
        self.list_stack.addWidget(frame)
        lay.addWidget(self.list_stack, 1)
        opts = QHBoxLayout()
        b_add = button("Add…", "", "plus")
        b_add.clicked.connect(self._add_dialog)
        b_clear = button("Clear", "Ghost", "close")
        b_clear.clicked.connect(self._clear)
        opts.addWidget(b_add)
        opts.addWidget(b_clear)
        opts.addSpacing(18)
        if kind == "video":
            self.rb_quick = QRadioButton("Quick")
            self.rb_adv = QRadioButton("Advanced")
            self.rb_quick.setChecked(True)
            g = QButtonGroup(self)
            g.addButton(self.rb_quick)
            g.addButton(self.rb_adv)
            opts.addWidget(self.rb_quick)
            opts.addWidget(self.rb_adv)
        self.sample_lbl = label("No sample", "Faint")
        b_sample = button("Sample file…", "", "file-check-outline",
                          tip="A working file recorded by the same device with the same settings")
        b_sample.clicked.connect(self._sample)
        b_sample.setVisible(kind != "other")
        self.sample_lbl.setVisible(kind != "other")
        opts.addWidget(b_sample)
        opts.addWidget(self.sample_lbl)
        opts.addStretch()
        lay.addLayout(opts)
        opts = QHBoxLayout()
        self.out_lbl = label("Save next to originals", "Faint")
        b_out = button("Output folder…", "", "folder-outline")
        b_out.clicked.connect(self._out)
        opts.addWidget(self.out_lbl)
        opts.addWidget(b_out)
        opts.addStretch()
        self.btn = button("Repair", "Primary", "auto-fix")
        self.btn.clicked.connect(self._run)
        opts.addWidget(self.btn)
        lay.addLayout(opts)
        if kind == "video" and not repair.ffmpeg_path():
            warn = QFrame()
            warn.setObjectName("WarnBar")
            wl = QHBoxLayout(warn)
            wl.setContentsMargins(14, 10, 14, 10)
            wl.addWidget(label("FFmpeg was not found. Video repair needs FFmpeg: install it "
                               "(Linux: your package manager; Windows: put ffmpeg.exe and ffprobe.exe "
                               "in the 'ffmpeg' folder next to Retriva).", wrap=True), 1)
            lay.addWidget(warn)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(inner)
        self.sample = None
        self.out_dir = ""
        self.files: list[str] = []
        self.worker = None

    def add_files(self, paths):
        for p in paths:
            if os.path.isfile(p) and p not in self.files:
                self.files.append(p)
                it = QTreeWidgetItem([os.path.basename(p), human_size(os.path.getsize(p)), "Ready"])
                it.setIcon(0, theme.cat_icon(category_for(p) if self.kind == "other" else self.cat))
                it.setToolTip(0, p)
                self.list.addTopLevelItem(it)
        self.list_stack.setCurrentIndex(1 if self.files else 0)

    def _add_dialog(self):
        flt = f"Supported files ({' '.join('*' + e for e in self.exts)});;All files (*)"
        ps, _ = QFileDialog.getOpenFileNames(self, "Add files to repair", "", flt)
        self.add_files(ps)

    def _clear(self):
        if self.worker and self.worker.isRunning():
            return
        self.files.clear()
        self.list.clear()
        self.list_stack.setCurrentIndex(0)

    def _sample(self):
        p, _ = QFileDialog.getOpenFileName(self, "Choose a working sample file")
        if p:
            self.sample = p
            self.sample_lbl.setText(os.path.basename(p))
            if self.kind == "video":
                self.rb_adv.setChecked(True)

    def _out(self):
        d = QFileDialog.getExistingDirectory(self, "Where to save repaired files")
        if d:
            self.out_dir = d
            self.out_lbl.setText(d)

    def _run(self):
        if self.worker and self.worker.isRunning():
            self.worker.cancel = True
            return
        if not self.files:
            return
        mode = "advanced" if (self.rb_adv.isChecked() if self.kind == "video" else self.sample) else "quick"
        if mode == "advanced" and not self.sample:
            QMessageBox.information(self, "Advanced repair", "Advanced repair needs a sample video "
                                    "recorded by the same camera with the same settings.")
            return
        for i in range(self.list.topLevelItemCount()):
            self.list.topLevelItem(i).setText(2, "Waiting…")
        self.worker = _RepairWorker(list(self.files), mode, self.sample, self.out_dir)
        self.worker.item.connect(self._item_done)
        self.worker.progress.connect(lambda i, f: self.list.topLevelItem(i).setText(2, f"Repairing… {f * 100:.0f}%"))
        self.worker.finished.connect(lambda: self.btn.setText("Repair"))
        self.btn.setText("Cancel")
        self.worker.start()

    def _item_done(self, i, ok, out, msg):
        it = self.list.topLevelItem(i)
        it.setText(2, ("✓ " if ok else "✗ ") + msg)
        it.setForeground(2, Qt.GlobalColor.transparent if False else
                         __import__("PySide6.QtGui", fromlist=["QColor"]).QColor(theme.c("ok" if ok else "bad")))
        it.setData(0, Qt.UserRole, out)
        it.setToolTip(2, msg + (f"\n{out}" if out else ""))

    def _open_item(self, it):
        out = it.data(0, Qt.UserRole)
        if out and os.path.exists(out):
            QDesktopServices.openUrl(QUrl.fromLocalFile(out))


# ========================================================== SAVED SCANS
class SessionsPage(QWidget):
    open_session = Signal(object, bool)

    def __init__(self):
        super().__init__()
        lay = page_layout(self)
        lay.addWidget(label("Saved Scans", "H1"))
        lay.addWidget(label("Scans are saved automatically, so you can review results later or "
                            "continue a deep scan that was stopped or interrupted - without "
                            "starting over.", "Muted", wrap=True))
        self.list = QTreeWidget()
        self.list.setHeaderLabels(["Location", "Date", "State"])
        self.list.setRootIsDecorated(False)
        self.list.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.list.setColumnWidth(1, 170)
        self.list.itemDoubleClicked.connect(lambda *_: self._open(False))
        frame = QFrame()
        frame.setObjectName("Panel")
        fl = QVBoxLayout(frame)
        fl.addWidget(self.list)
        lay.addWidget(frame, 1)
        row = QHBoxLayout()
        b_del = button("Delete", "", "delete-outline")
        b_del.clicked.connect(self._delete)
        row.addWidget(b_del)
        b_folder = button("Open folder", "Ghost", "folder-open-outline")
        b_folder.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(sessions_dir()))))
        row.addWidget(b_folder)
        row.addStretch()
        self.b_resume = button("Resume scan", "", "play")
        self.b_resume.clicked.connect(lambda: self._open(True))
        row.addWidget(self.b_resume)
        b_open = button("View results", "Primary", "eye-outline")
        b_open.clicked.connect(lambda: self._open(False))
        row.addWidget(b_open)
        lay.addLayout(row)

    def refresh(self):
        self.list.clear()
        for s in ScanSession.list_saved():
            state = {"done": "Completed", "deep": "Stopped during deep scan - can resume",
                     "stopped": "Stopped", "lost": "Stopped - can resume"}.get(s["phase"], s["phase"])
            it = QTreeWidgetItem([s["title"], fmt_time(s["created"]), state])
            it.setData(0, Qt.UserRole, s)
            it.setIcon(0, theme.icon("history"))
            self.list.addTopLevelItem(it)

    def _cur(self):
        it = self.list.currentItem()
        return it.data(0, Qt.UserRole) if it else None

    def _open(self, resume):
        s = self._cur()
        if not s:
            return
        try:
            sess = ScanSession.load(s["path"])
        except Exception as e:
            QMessageBox.warning(self, "Saved scan", f"Could not open this scan: {e}")
            return
        if resume and sess.phase not in ("deep", "lost"):
            QMessageBox.information(self, "Resume", "Only scans stopped during the deep scan can be resumed.")
            return
        self.open_session.emit(sess, resume)

    def _delete(self):
        s = self._cur()
        if s and QMessageBox.question(self, "Delete", "Delete this saved scan? (Your files are not "
                                      "affected.)") == QMessageBox.Yes:
            try:
                os.remove(s["path"])
            except OSError:
                pass
            self.refresh()


# ============================================================== SETTINGS
class SettingsPage(QWidget):
    theme_changed = Signal(str)
    check_updates = Signal()

    def __init__(self):
        super().__init__()
        st = settings()
        inner = QWidget()
        lay = page_layout(inner)
        lay.addWidget(label("Settings", "H1"))

        def card(title, icon):
            f = QFrame()
            f.setObjectName("Card")
            l = QVBoxLayout(f)
            l.setContentsMargins(22, 18, 22, 18)
            l.setSpacing(10)
            h = QHBoxLayout()
            ic = QLabel()
            ic.setPixmap(theme.icon(icon, theme.c("accent")).pixmap(22, 22))
            h.addWidget(ic)
            h.addWidget(label(title, "H2"), 1)
            l.addLayout(h)
            lay.addWidget(f)
            return l

        a = card("Appearance", "theme-light-dark")
        row = QHBoxLayout()
        row.addWidget(label("Theme"))
        self.theme = QComboBox()
        for k, t in (("system", "Follow system"), ("light", "Light"), ("dark", "Dark")):
            self.theme.addItem(t, k)
        self.theme.setCurrentIndex(["system", "light", "dark"].index(st.theme))
        self.theme.currentIndexChanged.connect(self._theme)
        row.addWidget(self.theme)
        row.addStretch()
        a.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(label("Interface size"))
        self.scale = QComboBox()
        for v, t in ((0.8, "Compact (80%)"), (0.9, "Small (90%)"), (1.0, "Normal (100%)"),
                     (1.15, "Large (115%)")):
            self.scale.addItem(t, v)
        cur = min(range(self.scale.count()), key=lambda i: abs(self.scale.itemData(i) - st.ui_scale))
        self.scale.setCurrentIndex(cur)
        self.scale.currentIndexChanged.connect(self._scale)
        row.addWidget(self.scale)
        self.btn_restart = button("Restart to apply", "Primary", "refresh")
        self.btn_restart.hide()
        self.btn_restart.clicked.connect(self._restart)
        row.addWidget(self.btn_restart)
        row.addStretch()
        a.addLayout(row)

        u = card("Updates", "update")
        u.addWidget(label("Retriva works completely offline. Update checks are optional: when "
                          "enabled, Retriva makes one anonymous request to GitHub "
                          f"(github.com/{GITHUB_REPO}) at most once a day. Nothing about you or "
                          "your files is ever sent.", "Muted", wrap=True))
        self.chk_upd = QCheckBox("Check for updates automatically")
        self.chk_upd.setChecked(bool(st.check_for_updates))
        self.chk_upd.toggled.connect(self._upd)
        u.addWidget(self.chk_upd)
        self.chk_auto = QCheckBox("Download and install updates automatically (verified with SHA-256)")
        self.chk_auto.setChecked(st.auto_download_updates)
        self.chk_auto.setEnabled(bool(st.check_for_updates))
        self.chk_auto.toggled.connect(lambda v: self._set("auto_download_updates", v))
        u.addWidget(self.chk_auto)
        row = QHBoxLayout()
        b = button("Check now", "", "refresh")
        b.clicked.connect(self.check_updates.emit)
        row.addWidget(b)
        self.last = label("", "Faint")
        row.addWidget(self.last)
        row.addStretch()
        u.addLayout(row)
        self._refresh_last()

        s = card("Scanning", "magnify-scan")
        self.chk_struct = QCheckBox("Keep original folder structure when recovering")
        self.chk_struct.setChecked(st.keep_folder_structure)
        self.chk_struct.toggled.connect(lambda v: self._set("keep_folder_structure", v))
        s.addWidget(self.chk_struct)
        row = QHBoxLayout()
        row.addWidget(label("Retries for unreadable sectors"))
        sp = QSpinBox()
        sp.setRange(0, 10)
        sp.setValue(st.read_retries)
        sp.valueChanged.connect(lambda v: self._set("read_retries", v))
        row.addWidget(sp)
        row.addStretch()
        s.addLayout(row)
        s.addWidget(label("File types searched by the deep scan", "Faint"))
        grid = QGridLayout()
        self.type_checks = {}
        row = 0
        for g in GROUPS:
            sigs = [SIG_BY_KEY[k] for k in GROUP_KEYS.get(g, "").split() if k not in self.type_checks]
            if not sigs:
                continue
            grid.addWidget(label(g, "Faint"), row, 0, 1, 2)
            for i, sig in enumerate(sigs):
                cb = QCheckBox(sig.label)
                cb.setToolTip(", ".join(sig.exts).upper())
                cb.setChecked(not st.carve_types or sig.key in st.carve_types)
                cb.toggled.connect(self._types)
                grid.addWidget(cb, row + 1 + i // 2, i % 2)
                self.type_checks[sig.key] = cb
            row += 2 + (len(sigs) + 1) // 2
        s.addLayout(grid)

        p = card("Privacy", "shield-check-outline")
        p.addWidget(label("No account, no telemetry, no analytics, no ads. Scans run on this "
                          "computer only and never modify the scanned drive. Saved scans live in: "
                          f"{sessions_dir()}", "Muted", wrap=True))
        lay.addStretch()
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(scroll_page(inner))

    def _set(self, k, v):
        st = settings()
        setattr(st, k, v)
        st.save()

    def _theme(self):
        k = self.theme.currentData()
        self._set("theme", k)
        self.theme_changed.emit(k)

    def _scale(self):
        self._set("ui_scale", float(self.scale.currentData()))
        self.btn_restart.show()

    def _restart(self):
        from PySide6.QtCore import QProcess
        from PySide6.QtWidgets import QApplication
        args = [] if getattr(sys, "frozen", False) else ["-m", "retriva"]
        if QProcess.startDetached(sys.executable, args):
            QApplication.quit()

    def _upd(self, v):
        self._set("check_for_updates", v)
        self.chk_auto.setEnabled(v)

    def _types(self):
        on = [k for k, cb in self.type_checks.items() if cb.isChecked()]
        self._set("carve_types", [] if len(on) == len(self.type_checks) else on)

    def _refresh_last(self):
        t = settings().last_update_check
        self.last.setText(f"Last checked: {fmt_time(t)}" if t else "Never checked")


# ================================================================= ABOUT
class AboutPage(QWidget):
    def __init__(self):
        super().__init__()
        lay = page_layout(self, (60, 50, 60, 40))
        row = QHBoxLayout()
        ic = QLabel()
        ic.setPixmap(logo_pixmap(84))
        row.addWidget(ic)
        col = QVBoxLayout()
        col.addWidget(label(APP_NAME, "H1"))
        col.addWidget(label(f"Version {__version__} · Free and open-source data recovery", "Muted"))
        row.addLayout(col, 1)
        lay.addLayout(row)
        lay.addSpacing(10)
        for icon, t, d in (
            ("shield-check-outline", "Private by design",
             "No login, no telemetry, no tracking. Works fully offline. The optional update check "
             "is off unless you turn it on."),
            ("eye-off-outline", "Read-only scanning",
             "Retriva never writes to the drive it is recovering from."),
            ("source-branch", "Open source",
             f"MIT licensed. Source code: github.com/{GITHUB_REPO}"),
            ("lifebuoy", "Recovery tips",
             "Stop using a drive as soon as you notice data loss. Always recover to a different "
             "drive. For failing drives, create a disk image first."),
        ):
            lay.addWidget(FeatureRow(icon, t, d))
        lay.addStretch()
        lay.addWidget(label("Built with Python, Qt (PySide6), NumPy and FFmpeg.", "Faint"))
