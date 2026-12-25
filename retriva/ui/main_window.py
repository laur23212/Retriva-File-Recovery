"""Main window: sidebar navigation, pages, first-run and update prompts."""
from __future__ import annotations


from PySide6.QtCore import QThread, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QApplication, QButtonGroup, QCheckBox, QDialog, QFrame, QGridLayout, QHBoxLayout,
                               QLabel, QMainWindow, QMessageBox, QProgressBar, QPushButton,
                               QStackedWidget, QTextBrowser, QVBoxLayout, QWidget)

from .. import APP_NAME, DISPLAY_NAME, __version__
from ..config import GITHUB_REPO, settings
from ..core import updater
from ..core.models import GROUPS
from ..core.scanner import ScanSession, ScanTarget
from ..core.signatures import GROUP_KEYS
from . import theme
from .pages import (AboutPage, DiskImagePage, HomePage, RepairPage, SessionsPage, SettingsPage)
from .results import GROUP_LABEL, ResultsPage
from .widgets import QuickCard, app_icon, button, label, logo_pixmap

NAV = [
    ("RECOVER", None, None),
    ("home", "Drives && Locations", "harddisk"),
    ("media", "Photo && Video Recovery", "image-multiple-outline"),
    ("images", "Disk Images", "disc"),
    ("REPAIR", None, None),
    ("vrepair", "Video Repair", "movie-open-outline"),
    ("prepair", "Photo Repair", "image-broken-variant"),
    ("frepair", "Document && Audio Repair", "file-document-edit-outline"),
    ("MORE", None, None),
    ("sessions", "Saved Scans", "history"),
    ("settings", "Settings", "cog-outline"),
    ("about", "About", "information-outline"),
]


class FirstRunDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Welcome to {APP_NAME}")
        self.setFixedWidth(520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(30, 28, 30, 24)
        lay.setSpacing(12)
        row = QHBoxLayout()
        ic = QLabel()
        ic.setPixmap(logo_pixmap(56))
        row.addWidget(ic)
        row.addWidget(label(f"Welcome to {APP_NAME}", "H1"), 1)
        lay.addLayout(row)
        lay.addWidget(label("Free, open-source file recovery. No account, no telemetry and no "
                            "internet connection needed - everything happens on this computer.",
                            "Muted", wrap=True))
        box = QFrame()
        box.setObjectName("InfoBar")
        bl = QVBoxLayout(box)
        bl.setContentsMargins(16, 14, 16, 14)
        self.chk = QCheckBox("Check for updates (optional)")
        self.chk.setChecked(False)
        bl.addWidget(self.chk)
        bl.addWidget(label("Once a day at most, Retriva asks GitHub whether a newer version exists. "
                           "No personal information is sent. You can change this at any time in "
                           "Settings.", "Faint", wrap=True))
        lay.addWidget(box)
        lay.addWidget(label("Tip: stop using the drive you lost files on, and always recover to a "
                            "different drive.", "Faint", wrap=True))
        b = button("Get started", "Primary")
        b.clicked.connect(self.accept)
        lay.addWidget(b, 0, Qt.AlignRight)


class WhatDialog(QDialog):
    """What are you looking for?"""
    CHOICES = [("Everything", "All file types. Best if you are not sure", "file-search-outline", []),
               ("Photos", "JPG, PNG, HEIC, camera RAW…", "image-outline", ["Photo"]),
               ("Videos", "MP4, MOV, MKV, AVI…", "movie-outline", ["Video"]),
               ("Audio", "MP3, WAV, M4A, OGG…", "music-note-outline", ["Audio"]),
               ("Documents", "PDF, Word, Excel, PowerPoint…", "file-document-outline", ["Document"])]

    def __init__(self, parent, title):
        super().__init__(parent)
        self.groups: list[str] = []
        self.setWindowTitle(title)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(26, 22, 26, 20)
        lay.setSpacing(12)
        lay.addWidget(label("What are you looking for?", "H1"))
        t = label("Looking for one kind of file makes the deep scan faster, most of all on fast "
                  "drives. If you need something else later, you have to scan again.", "Muted", wrap=True)
        lay.addWidget(t)
        grid = QGridLayout()
        grid.setSpacing(12)
        for i, (name, sub, icon, groups) in enumerate(self.CHOICES):
            c = QuickCard(name, sub, icon)
            c.clicked.connect(lambda g=groups: self._go(g))
            grid.addWidget(c, i // 2, i % 2)
        own = QuickCard("Choose types…", "Pick two or more kinds of files", "format-list-checks")
        own.pill.setText("Choose")
        own.clicked.connect(self._own)
        grid.addWidget(own, 2, 1)
        lay.addLayout(grid)
        self.box = QWidget()
        bl = QGridLayout(self.box)
        bl.setContentsMargins(0, 0, 0, 0)
        self.checks = {}
        for i, g in enumerate(x for x in GROUPS if x in GROUP_KEYS):
            cb = QCheckBox(GROUP_LABEL[g])
            cb.toggled.connect(lambda _: self.start.setEnabled(
                any(c.isChecked() for c in self.checks.values())))
            bl.addWidget(cb, i // 4, i % 4)
            self.checks[g] = cb
        self.box.hide()
        lay.addWidget(self.box)
        row = QHBoxLayout()
        row.addStretch()
        b = button("Cancel")
        b.clicked.connect(self.reject)
        row.addWidget(b)
        self.start = button("Start scan", "Primary")
        self.start.setEnabled(False)
        self.start.hide()
        self.start.clicked.connect(lambda: self._go([g for g, c in self.checks.items() if c.isChecked()]))
        row.addWidget(self.start)
        lay.addLayout(row)

    def _own(self):
        self.box.show()
        self.start.show()
        QTimer.singleShot(0, self.adjustSize)

    def _go(self, groups):
        self.groups = list(groups)
        self.accept()


class _UpdateCheck(QThread):
    result = Signal(object)

    def __init__(self, force):
        super().__init__()
        self.force = force

    def run(self):
        self.result.emit(updater.check(force=self.force))


class _UpdateDownload(QThread):
    progress = Signal(int)
    done = Signal(str)
    failed = Signal(str)

    def __init__(self, info):
        super().__init__()
        self.info = info

    def run(self):
        try:
            p = updater.download(self.info, lambda d, t: self.progress.emit(int(d * 1000 / max(t, 1))))
            self.done.emit(p)
        except Exception as e:
            self.failed.emit(str(e))


class UpdateDialog(QDialog):
    def __init__(self, parent, info):
        super().__init__(parent)
        self.info = info
        self.setWindowTitle("Update available")
        self.setMinimumSize(520, 420)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(26, 22, 26, 20)
        lay.addWidget(label(f"{APP_NAME} {info.version} is available", "H1"))
        lay.addWidget(label(f"You have version {__version__}.", "Muted"))
        notes = QTextBrowser()
        notes.setMarkdown(info.notes or "No release notes.")
        lay.addWidget(notes, 1)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.hide()
        lay.addWidget(self.bar)
        self.msg = label("", "Muted", wrap=True)
        lay.addWidget(self.msg)
        row = QHBoxLayout()
        skip = button("Skip this version", "Ghost")
        skip.clicked.connect(self._skip)
        row.addWidget(skip)
        row.addStretch()
        page = button("Release page", "", "open-in-new")
        page.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(info.page_url)))
        row.addWidget(page)
        later = button("Later")
        later.clicked.connect(self.reject)
        row.addWidget(later)
        self.inst = button("Download & install", "Primary", "download")
        self.inst.clicked.connect(self._install)
        self.inst.setVisible(bool(info.asset_url) and updater.install_kind() != "source")
        row.addWidget(self.inst)
        lay.addLayout(row)
        if updater.install_kind() == "source":
            self.msg.setText("You are running from source: update with git pull / pip.")

    def _skip(self):
        st = settings()
        st.skipped_version = "v" + self.info.version if not self.info.version.startswith("v") else self.info.version
        st.skipped_version = self.info.version
        st.save()
        self.reject()

    def _install(self):
        self.inst.setEnabled(False)
        self.bar.show()
        self.msg.setText("Downloading and verifying…")
        self.dl = _UpdateDownload(self.info)
        self.dl.progress.connect(self.bar.setValue)
        self.dl.failed.connect(lambda e: (self.msg.setText(e), self.inst.setEnabled(True)))
        self.dl.done.connect(self._apply)
        self.dl.start()

    def _apply(self, path):
        self.msg.setText("Verified. Installing and restarting…")
        if updater.apply(path):
            QTimer.singleShot(400, QApplication.quit)
        else:
            self.msg.setText(f"Downloaded to {path}. Please install it manually.")


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(DISPLAY_NAME)
        self.setWindowIcon(app_icon())
        scr = QApplication.primaryScreen()
        avail = scr.availableGeometry() if scr else None
        if avail is not None:
            self.resize(min(1320, int(avail.width() * 0.82)), min(840, int(avail.height() * 0.85)))
        else:
            self.resize(1180, 760)
        self.setMinimumSize(720, 480)
        self._compact = None
        root = QWidget()
        root.setObjectName("Root")
        self.setCentralWidget(root)
        h = QHBoxLayout(root)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        h.addWidget(self._sidebar())
        self.stack = QStackedWidget()
        h.addWidget(self.stack, 1)
        self.pages = {
            "home": HomePage(), "media": HomePage(media_only=True), "images": DiskImagePage(),
            "vrepair": RepairPage(), "prepair": RepairPage("photo"), "frepair": RepairPage("other"),
            "sessions": SessionsPage(),
            "settings": SettingsPage(), "about": AboutPage(),
        }
        self.results = ResultsPage()
        for p in self.pages.values():
            self.stack.addWidget(p)
        self.stack.addWidget(self.results)
        for k in ("home", "media", "images"):
            self.pages[k].scan.connect(self.ask_scan)
        self.pages["sessions"].open_session.connect(self.open_session)
        self.pages["settings"].theme_changed.connect(self.set_theme)
        self.pages["settings"].check_updates.connect(lambda: self.check_updates(force=True))
        self.results.back.connect(lambda: self.go(self._last_nav))
        self.results.deep_scan_requested.connect(self._deep_from_folder)
        self._last_nav = "home"
        self.go("home")
        QTimer.singleShot(300, self._startup)

    # ------------------------------------------------------------ sidebar
    def _sidebar(self):
        side = QFrame()
        side.setObjectName("Sidebar")
        side.setFixedWidth(246)
        self.side = side
        self.side_labels = []
        v = QVBoxLayout(side)
        v.setContentsMargins(0, 18, 0, 14)
        v.setSpacing(0)
        brand = QHBoxLayout()
        brand.setContentsMargins(20, 0, 16, 10)
        ic = QLabel()
        ic.setPixmap(logo_pixmap(34))
        brand.addWidget(ic)
        brand.addSpacing(6)
        self.brand_names = QWidget()
        names = QVBoxLayout(self.brand_names)
        names.setContentsMargins(0, 0, 0, 0)
        names.setSpacing(0)
        names.addWidget(label(APP_NAME, "Brand"))
        names.addWidget(label("File Recovery", "Faint"))
        brand.addWidget(self.brand_names, 1)
        self.brand_layout = brand
        v.addLayout(brand)
        self.nav = {}
        grp = QButtonGroup(self)
        self.nav_group = grp
        for key, text, icon in NAV:
            if text is None:
                sl = label(key, "SideSection")
                sl.setProperty("orig", key)
                self.side_labels.append(sl)
                v.addWidget(sl)
                continue
            b = QPushButton("  " + text)
            b.setObjectName("NavButton")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setProperty("icon_name", icon)
            b.setProperty("nav_text", text)
            b.clicked.connect(lambda _=False, k=key: self.go(k))
            grp.addButton(b)
            v.addWidget(b)
            self.nav[key] = b
        v.addStretch()
        self.update_btn = button("Update available", "Primary", "download")
        self.update_btn.hide()
        self.update_btn.clicked.connect(lambda: UpdateDialog(self, self._update_info).exec())
        wrap = QHBoxLayout()
        wrap.setContentsMargins(14, 0, 14, 8)
        wrap.addWidget(self.update_btn)
        v.addLayout(wrap)
        bottom = QHBoxLayout()
        bottom.setContentsMargins(18, 0, 12, 0)
        self.ver_label = label(f"v{__version__} · offline", "Faint")
        bottom.addWidget(self.ver_label, 1)
        self.theme_btn = button("", "Ghost", "theme-light-dark", tip="Switch light / dark theme")
        self.theme_btn.clicked.connect(self._toggle_theme)
        bottom.addWidget(self.theme_btn)
        v.addLayout(bottom)
        self._refresh_icons()
        return side

    def _set_compact(self, on: bool):
        """Icon-only sidebar for small windows."""
        if on == self._compact:
            return
        self._compact = on
        self.side.setFixedWidth(68 if on else 246)
        self.brand_names.setVisible(not on)
        self.brand_layout.setContentsMargins(17 if on else 20, 0, 0 if on else 16, 10)
        self.ver_label.setVisible(not on)
        for sl in self.side_labels:
            sl.setText("·" if on else sl.property("orig"))
        for b in self.nav.values():
            t = b.property("nav_text")
            b.setText("" if on else "  " + t)
            b.setToolTip(t.replace("&&", "&") if on else "")
        self.update_btn.setText("" if on else self.update_btn.property("full") or "  Update")

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._set_compact(self.width() < 1100)

    def _refresh_icons(self):
        for k, b in getattr(self, "nav", {}).items():
            on = b.isChecked()
            b.setIcon(theme.icon(b.property("icon_name"), theme.c("accent") if on else theme.c("muted")))

    def go(self, key):
        if key in self.nav:
            self.nav[key].setChecked(True)
            self._last_nav = key
        if key == "sessions":
            self.pages["sessions"].refresh()
        self.stack.setCurrentWidget(self.pages[key])
        self._refresh_icons()

    # --------------------------------------------------------------- scans
    def ask_scan(self, target: ScanTarget, device=None):
        """Drives and images: ask what to look for first (fewer types = faster deep scan)."""
        if target.kind in ("volume", "disk", "image") and target.deep and not target.media_only:
            d = WhatDialog(self, target.title)
            if d.exec() != QDialog.Accepted:
                return
            target.groups = d.groups
        self.start_scan(target, device)

    def start_scan(self, target: ScanTarget, device=None):
        if self.results.scanning():
            if QMessageBox.question(self, "Scan running", "Another scan is running. Stop it and "
                                    "start this one?") != QMessageBox.Yes:
                self.stack.setCurrentWidget(self.results)
                return
        self.stack.setCurrentWidget(self.results)
        self.nav_group.setExclusive(False)
        for b in self.nav.values():
            b.setChecked(False)
        self.nav_group.setExclusive(True)
        self._refresh_icons()
        self.results.start(ScanSession(target), device)

    def open_session(self, sess, resume):
        self.stack.setCurrentWidget(self.results)
        self.nav_group.setExclusive(False)
        for b in self.nav.values():
            b.setChecked(False)
        self.nav_group.setExclusive(True)
        self._refresh_icons()
        self.results.start(sess, None, resume=resume)

    def _deep_from_folder(self, t: ScanTarget):
        if t.raw_path:
            self.ask_scan(ScanTarget(kind="volume", title=t.mount or t.raw_path,
                                       raw_path=t.raw_path, mount=t.mount, fs=t.fs))

    # ---------------------------------------------------------- theme
    def set_theme(self, mode):
        theme.apply(QApplication.instance(), mode)
        # Rebuild widgets so icons pick up new colours.
        cur = self.stack.currentWidget()
        on_results = cur is self.results
        old = self.pages
        new = {
            "home": HomePage(), "media": HomePage(media_only=True), "images": DiskImagePage(),
            "vrepair": old["vrepair"], "prepair": old["prepair"], "frepair": old["frepair"],
            "sessions": old["sessions"],
            "settings": old["settings"], "about": AboutPage(),
        }
        for k in ("home", "media", "images", "about"):
            self.stack.removeWidget(old[k])
            old[k].deleteLater()
            self.stack.insertWidget(0, new[k])
        self.pages = new
        for k in ("home", "media", "images"):
            new[k].scan.connect(self.ask_scan)
        self._refresh_icons()
        if on_results:
            self.stack.setCurrentWidget(self.results)
            self.results.model.layoutChanged.emit()
        else:
            self.go(self._last_nav)

    def _toggle_theme(self):
        mode = "light" if theme.current() == "dark" else "dark"
        st = settings()
        st.theme = mode
        st.save()
        s = self.pages["settings"].theme
        s.blockSignals(True)
        s.setCurrentIndex(["system", "light", "dark"].index(mode))
        s.blockSignals(False)
        self.set_theme(mode)

    # ---------------------------------------------------------- startup
    def _startup(self):
        st = settings()
        if st.check_for_updates is None and updater.install_kind() != "flatpak":
            d = FirstRunDialog(self)
            d.exec()
            st.check_for_updates = d.chk.isChecked()
            st.save()
            self.pages["settings"].chk_upd.setChecked(bool(st.check_for_updates))
        if updater.due():
            self.check_updates(force=False)

    def check_updates(self, force=False):
        self._chk = _UpdateCheck(force)
        self._chk.result.connect(lambda info: self._update_result(info, force))
        self._chk.start()

    def _update_result(self, info, force):
        self.pages["settings"]._refresh_last()
        if info is None:
            if force and updater.install_kind() == "flatpak":
                QMessageBox.information(self, "Updates", "Flatpak updates Retriva together with your other apps. "
                                        "To update now, use your software manager or run:\n\n"
                                        "flatpak update io.github.laur23212.Retriva")
            elif force:
                msg = ("You have the latest version." if "YOUR-GITHUB-USER" not in GITHUB_REPO else
                       "Update source not configured yet (set GITHUB_REPO in retriva/config.py).")
                QMessageBox.information(self, "Updates", msg)
            return
        self._update_info = info
        self.update_btn.setProperty("full", f"  Update to {info.version}")
        self.update_btn.setText("" if self._compact else f"  Update to {info.version}")
        self.update_btn.show()
        if force or (settings().auto_download_updates and info.asset_url):
            dlg = UpdateDialog(self, info)
            if settings().auto_download_updates and not force:
                QTimer.singleShot(200, dlg._install)
            dlg.exec()

    def closeEvent(self, e):
        if self.results.scanning():
            if QMessageBox.question(self, "Quit", "A scan is running. Quit anyway? The scan is "
                                    "saved and can be resumed later.") != QMessageBox.Yes:
                e.ignore()
                return
            self.results.stop_scan(wait=True)
        e.accept()
