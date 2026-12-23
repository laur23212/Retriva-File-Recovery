"""Scan results browser: tree (location / type / date), list & grid views,
filters, smart search, preview panel and recovery."""
from __future__ import annotations

import os
import tempfile
import time

from PySide6.QtCore import (QAbstractTableModel, QModelIndex, QObject, QPoint, QRect, QRunnable, QSize, Qt,
                            QThread, QThreadPool, QTimer, QUrl, Signal)
from PySide6.QtGui import QFont, QKeySequence, QShortcut, QColor, QDesktopServices, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QCheckBox, QDialog, QFileDialog,
                               QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListView,
                               QMenu, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QSplitter,
                               QStackedWidget, QStyledItemDelegate, QTableView, QTabWidget,
                               QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from ..config import settings
from ..core import devices
from ..core.blockio import BlockSource
from ..core.models import (CATEGORIES, GROUPS, ORIGIN_EMPTIED, ORIGIN_TRASH, Q_ERASED, Q_EXCELLENT, Q_GOOD, Q_POOR, FoundFile,
                           iter_file_data, read_head)
from ..core.recovery import open_folder, recover_files
from ..core.repair import VIDEO_CHECK, ffmpeg_path, repair_recovered, video_frame
from ..core.scanner import ScanSession, Scanner
from ..core.search import matches, parse
from . import theme
from .widgets import FlowLayout, button, fmt_time, human_size, label

IMAGE_EXTS = {"jpg", "jpeg", "png", "gif", "bmp", "webp", "tif", "tiff", "ico"}
TEXT_EXTS = {"txt", "csv", "md", "json", "xml", "html", "htm", "log", "ini", "cfg", "py", "js",
             "css", "rtf", "srt", "yaml", "yml", "sh", "bat", "ps1"}
CHECKED_EXTS = {"jpg", "jpeg", "png", "gif", "bmp"}     # formats Qt can always decode
MEDIA_EXTS = {"mp4", "mov", "m4v", "mkv", "webm", "avi", "wmv", "mp3", "wav", "m4a", "ogg",
              "opus", "flac", "aac", "3gp", "ts", "mts", "mpg", "flv", "wma"}
ORIGIN_LABEL = {"trash": "Still in the Recycle Bin / Trash",
                ORIGIN_EMPTIED: "Deleted from the Recycle Bin",
                "restore-point": "Windows restore point (intact copy)", "filesystem": "File system record",
                "carved": "Deep scan (no original name)", "lost-partition": "Lost partition",
                "leftover": "Old file record (from before a format or damage)",
                "phone": "Phone (trash or hidden copy)"}
VIDEO_EXTS = {e.lstrip(".") for e in VIDEO_CHECK} | {"ts"}
VIDEO_HEAD = 96 << 20             # preview data read from larger videos
GROUP_LABEL = {"Photo": "Photos", "Video": "Videos", "Audio": "Audio", "Document": "Documents",
               "Archive": "Archives", "Email": "Email", "Database": "Databases",
               "Program": "Programs && system", "Temporary": "Temporary", "Other": "Other"}
BAD_QUALITY = (Q_POOR, Q_ERASED)
QUALITY_COLOR = {Q_EXCELLENT: "ok", Q_GOOD: "accent", Q_POOR: "warn", Q_ERASED: "bad"}


def tree_path(f: FoundFile) -> str:
    if f.origin == ORIGIN_EMPTIED:
        return "/Deleted from Recycle Bin" + ("/" + f.path.strip("/") if f.path.strip("/") else "")
    if f.origin == ORIGIN_TRASH:
        return "/Still in Recycle Bin" + ("/" + f.path.strip("/") if f.path.strip("/") else "")
    return f.path.rstrip("/") or "/"


# =================================================================== model
def folder_key(f: FoundFile) -> str:
    """Folder of a file in the browser: "" is the top level, else "/A/B"."""
    p = tree_path(f)
    return "" if p == "/" else p.rstrip("/")


class FolderRow:
    """A folder shown in the file list (File Explorer style)."""
    __slots__ = ("key", "name")
    id = None

    def __init__(self, key: str):
        self.key = key
        self.name = key.rsplit("/", 1)[-1] or "/"


class FilesModel(QAbstractTableModel):
    COLS = ["Name", "Size", "Type", "Date Modified", "Path", "Recoverability"]
    checkedChanged = Signal()
    ThumbRole = Qt.UserRole + 1
    FileRole = Qt.UserRole + 2

    def __init__(self):
        super().__init__()
        self.all: list[FoundFile] = []
        self.view: list = []                       # FolderRow | FoundFile
        self.checked: set[int] = set()
        self.thumbs: dict[int, QPixmap] = {}
        self.pred = lambda f: True
        self._sort = (None, Qt.AscendingOrder)
        # folder index for browsing
        self.dir_files: dict[str, list[FoundFile]] = {}
        self.dir_children: dict[str, set[str]] = {}
        self.browse = True                         # False = flat list (search / type / date)
        self.cur = ""                              # current folder in browse mode
        self._rec: dict[str, list[FoundFile]] = {}
        self.dirty = False
        self.recovered: dict[int, str] = {}        # file id -> saved copy, this session

    def clear(self):
        self.beginResetModel()
        self.all, self.view, self.checked, self.thumbs = [], [], set(), {}
        self.dir_files, self.dir_children, self._rec = {}, {}, {}
        self.recovered = {}
        self.cur = ""
        self.endResetModel()

    # ---------------------------------------------------------------- index
    def _index(self, files):
        for f in files:
            k = folder_key(f)
            self.dir_files.setdefault(k, []).append(f)
            while k:
                parent = k.rsplit("/", 1)[0]
                ch = self.dir_children.setdefault(parent, set())
                if k in ch:
                    break
                ch.add(k)
                k = parent

    def reindex(self):
        """Files were given their real name and folder after they had been listed."""
        self.dir_files, self.dir_children = {}, {}
        self._index(self.all)
        if self.cur and self.cur not in self.dir_files and self.cur not in self.dir_children:
            self.cur = ""
        self.refilter()

    def rec_files(self, key: str) -> list[FoundFile]:
        """All files under folder ``key`` that pass the current filters."""
        r = self._rec.get(key)
        if r is None:
            r = [f for f in self.dir_files.get(key, []) if self.pred(f)]
            for c in self.dir_children.get(key, ()):
                r.extend(self.rec_files(c))
            self._rec[key] = r
        return r

    def files_of(self, rows) -> list[FoundFile]:
        out = []
        for r in rows:
            out.extend(self.rec_files(r.key) if isinstance(r, FolderRow) else [r])
        return out

    # ------------------------------------------------------------ Qt model
    def rowCount(self, p=QModelIndex()):
        return 0 if p.isValid() else len(self.view)

    def columnCount(self, p=QModelIndex()):
        return len(self.COLS)

    def headerData(self, s, o, role=Qt.DisplayRole):
        if o == Qt.Horizontal and role == Qt.DisplayRole:
            return self.COLS[s]
        return None

    def flags(self, idx):
        fl = Qt.ItemIsEnabled | Qt.ItemIsSelectable
        if idx.column() == 0:
            fl |= Qt.ItemIsUserCheckable
        return fl

    def _folder_state(self, row: FolderRow):
        files = self.rec_files(row.key)
        if not files:
            return Qt.Unchecked
        n = sum(1 for f in files if f.id in self.checked)
        return Qt.Checked if n == len(files) else Qt.PartiallyChecked if n else Qt.Unchecked

    def data(self, idx, role=Qt.DisplayRole):
        if not idx.isValid() or idx.row() >= len(self.view):
            return None
        f = self.view[idx.row()]
        col = idx.column()
        if isinstance(f, FolderRow):
            if role == Qt.DisplayRole:
                if col == 0:
                    return f.name
                files = self.rec_files(f.key)
                if col == 1:
                    return human_size(sum(x.size for x in files))
                if col == 2:
                    return "Folder"
                if col == 4:
                    return f.key or "/"
                if col == 5:
                    return f"{len(files):,} files"
                return ""
            if role == Qt.CheckStateRole and col == 0:
                return self._folder_state(f)
            if role == Qt.DecorationRole and col == 0:
                return folder_icon(f.key)
            if role == Qt.ForegroundRole and col > 0:
                return QColor(theme.c("muted"))
            if role == self.FileRole:
                return f
            if role == Qt.ToolTipRole:
                return f"{f.key}\nDouble-click to open"
            if role == Qt.FontRole and col == 0:
                fo = QFont()
                fo.setWeight(QFont.Medium)
                return fo
            return None
        if role == Qt.DisplayRole:
            if col == 0:
                return f.name
            if col == 1:
                return human_size(f.size)
            if col == 2:
                return (f.ext.upper() or "File")
            if col == 3:
                return fmt_time(f.mtime)
            if col == 4:
                return tree_path(f)
            if col == 5:
                return "✓ Recovered" if f.id in self.recovered else f.quality
        elif role == Qt.CheckStateRole and col == 0:
            return Qt.Checked if f.id in self.checked else Qt.Unchecked
        elif role == Qt.DecorationRole and col == 0:
            return theme.cat_icon(f.category)
        elif role == Qt.ForegroundRole and col == 5:
            if f.id in self.recovered:
                return QColor(theme.c("ok"))
            return QColor(theme.c(QUALITY_COLOR.get(f.quality, "muted")))
        elif role == Qt.ForegroundRole and col == 0 and f.quality == Q_ERASED:
            return QColor(theme.c("faint"))
        elif role == Qt.ForegroundRole and col in (1, 2, 3, 4):
            return QColor(theme.c("muted"))
        elif role == Qt.ToolTipRole:
            t = f"{f.full_path}\n{human_size(f.size)} · {ORIGIN_LABEL.get(f.origin, f.origin)}"
            return t + (f"\n{f.note}" if f.note else "")
        elif role == self.FileRole:
            return f
        elif role == self.ThumbRole:
            return self.thumbs.get(f.id)
        return None

    def setData(self, idx, value, role=Qt.EditRole):
        if role == Qt.CheckStateRole and idx.column() == 0:
            row = self.view[idx.row()]
            if isinstance(row, FolderRow):
                on = self._folder_state(row) != Qt.Checked
                self.set_checked(self.rec_files(row.key), on)
                return True
            if Qt.CheckState(value) == Qt.Checked:
                self.checked.add(row.id)
            else:
                self.checked.discard(row.id)
            self.dataChanged.emit(idx, idx, [Qt.CheckStateRole])
            self.checkedChanged.emit()
            return True
        return False

    # ------------------------------------------------------ data management
    def add(self, files: list[FoundFile]):
        self.all.extend(files)
        self._index(files)
        self._rec = {}
        if self.browse:
            cur = self.cur
            if any(folder_key(f) == cur or folder_key(f).startswith(cur + "/") or not cur
                   for f in files):
                self.dirty = True          # refreshed by the page timer, not on every batch
            return
        new = [f for f in files if self.pred(f)]
        if new:
            if self._sort[0] is not None:
                self.refilter()
                return
            n = len(self.view)
            self.beginInsertRows(QModelIndex(), n, n + len(new) - 1)
            self.view.extend(new)
            self.endInsertRows()

    def set_predicate(self, pred):
        self.pred = pred
        self.refilter()

    def refilter(self):
        self.dirty = False
        self._rec = {}
        self.beginResetModel()
        if self.browse:
            folders = [FolderRow(k) for k in self.dir_children.get(self.cur, ())]
            folders = [r for r in folders if self.rec_files(r.key)]
            files = [f for f in self.dir_files.get(self.cur, []) if self.pred(f)]
            self.view = folders + files
        else:
            self.view = [f for f in self.all if self.pred(f)]
        self._apply_sort()
        self.endResetModel()

    def sort(self, column, order=Qt.AscendingOrder):
        self._sort = (column, order)
        self.layoutAboutToBeChanged.emit()
        self._apply_sort()
        self.layoutChanged.emit()

    def _apply_sort(self):
        col, order = self._sort
        rev = order == Qt.DescendingOrder
        folders = [r for r in self.view if isinstance(r, FolderRow)]
        files = [r for r in self.view if not isinstance(r, FolderRow)]
        special = {"/Deleted from Recycle Bin": 0, "/Still in Recycle Bin": 1}
        folders.sort(key=lambda r: (special.get(r.key, 2), r.name.lower()))
        if col is not None:
            keys = {0: lambda f: f.name.lower(), 1: lambda f: f.size, 2: lambda f: f.ext,
                    3: lambda f: f.mtime or 0, 4: lambda f: tree_path(f).lower(),
                    5: lambda f: {Q_EXCELLENT: 0, Q_GOOD: 1, Q_ERASED: 4}.get(f.quality, 2)}
            files.sort(key=keys.get(col, keys[0]), reverse=rev)
            if col == 0 and rev:
                folders.reverse()
        else:
            files.sort(key=lambda f: f.name.lower())
        self.view = folders + files

    def set_checked(self, files, on: bool):
        ids = {f.id for f in files}
        if on:
            self.checked |= ids
        else:
            self.checked -= ids
        if self.view:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.view) - 1, 0),
                                  [Qt.CheckStateRole])
        self.checkedChanged.emit()

    def checked_files(self):
        return [f for f in self.all if f.id in self.checked]

    def set_thumb(self, fid, pm):
        self.thumbs[fid] = pm
        for r, f in enumerate(self.view):
            if getattr(f, "id", None) == fid:
                i = self.index(r, 0)
                self.dataChanged.emit(i, i, [self.ThumbRole])
                break


_FOLDER_ICONS = {}


def folder_icon(key: str = "", size=None):
    special = {"/Deleted from Recycle Bin": ("delete-restore", "accent"),
               "/Still in Recycle Bin": ("delete-outline", "muted"),
               "/Lost Files (deep scan)": ("magnify-scan", "accent"),
               "/Before format or damage": ("folder-clock-outline", "accent"),
               "/$Lost Files": ("folder-alert", "warn")}
    name, col = special.get(key, ("folder", None))
    ck = (name, col, theme.current())
    if ck not in _FOLDER_ICONS:
        _FOLDER_ICONS[ck] = theme.icon(name, theme.c(col) if col else "#F2B430")
    return _FOLDER_ICONS[ck]


# ============================================================ thumbnails
class _ThumbSignals(QObject):
    done = Signal(int, QImage)
    failed = Signal(int)            # the data is really damaged, not just an unknown format


class ThumbJob(QRunnable):
    def __init__(self, f, src_path, sig):
        super().__init__()
        self.f, self.src_path, self.sig = f, src_path, sig

    def run(self):
        try:
            path = self.f.src or self.src_path
            src = BlockSource(path) if self.f.extents and path else None
            video = self.f.ext in VIDEO_EXTS
            limit = min(self.f.size, VIDEO_HEAD if video else 60 << 20)
            try:
                data = self._frame(src, limit) if video else read_head(self.f, src, limit)
            finally:
                if src:
                    src.close()
            img = QImage()
            if data is None or not img.loadFromData(data):
                if limit == self.f.size and (self.f.ext in CHECKED_EXTS or
                                             video and ffmpeg_path()):
                    self.sig.failed.emit(self.f.id)
            else:
                img = img.scaled(220, 220, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                self.sig.done.emit(self.f.id, img)
        except Exception:
            pass

    def _frame(self, src, limit):
        """Copy the start of a video to a temporary file and take one frame from it."""
        fd, path = tempfile.mkstemp(suffix="." + self.f.ext, prefix="retriva-thumb-")
        try:
            with os.fdopen(fd, "wb") as fh:
                for chunk in iter_file_data(self.f, src, limit=limit):
                    fh.write(chunk)
            return video_frame(path)
        finally:
            os.remove(path)


class GridDelegate(QStyledItemDelegate):
    CELL = QSize(168, 178)
    BIG = QSize(232, 226)
    gallery = False

    def __init__(self, model, request_thumb):
        super().__init__()
        self.model = model
        self.request_thumb = request_thumb

    def sizeHint(self, opt, idx):
        return self.BIG if self.gallery else self.CELL

    def paint(self, p: QPainter, opt, idx):
        f: FoundFile = idx.data(FilesModel.FileRole)
        if f is None:
            return
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        r = opt.rect.adjusted(5, 5, -5, -5)
        from PySide6.QtWidgets import QStyle
        sel = bool(opt.state & QStyle.StateFlag.State_Selected)
        hover = bool(opt.state & QStyle.StateFlag.State_MouseOver)
        p.setPen(QColor(theme.c("accent") if sel else theme.c("border")))
        p.setBrush(QColor(theme.c("sel_row") if sel else theme.c("hover") if hover else theme.c("surface")))
        p.drawRoundedRect(r, 10, 10)
        img_r = QRect(r.x() + 8, r.y() + 8, r.width() - 16, r.height() - 58)
        if isinstance(f, FolderRow):
            state = self.model._folder_state(f)
            ic = folder_icon(f.key).pixmap(84, 84)
            p.drawPixmap(img_r.center().x() - 42, img_r.center().y() - 42, ic)
            self._check(p, r, state == Qt.Checked, state == Qt.PartiallyChecked)
            self._texts(p, r, f.name, f"{len(self.model.rec_files(f.key)):,} files")
            p.restore()
            return
        pm = idx.data(FilesModel.ThumbRole)
        if pm is None and (f.ext in IMAGE_EXTS or f.ext in VIDEO_EXTS):
            self.request_thumb(f)
        if pm is not None:
            spm = pm.scaled(img_r.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
            x = img_r.x() + (img_r.width() - spm.width()) // 2
            y = img_r.y() + (img_r.height() - spm.height()) // 2
            p.drawPixmap(x, y, spm)
            if f.category == "Video":                 # play mark
                c = img_r.center()
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(0, 0, 0, 150))
                p.drawEllipse(c, 19, 19)
                p.setBrush(QColor("white"))
                p.drawPolygon([QPoint(c.x() - 6, c.y() - 9), QPoint(c.x() - 6, c.y() + 9),
                               QPoint(c.x() + 10, c.y())])
        else:
            ic = theme.cat_icon(f.category).pixmap(56, 56)
            p.drawPixmap(img_r.center().x() - 28, img_r.center().y() - 28, ic)
        self._check(p, r, f.id in self.model.checked)
        self._texts(p, r, f.name, ("✓ Recovered · " if f.id in self.model.recovered else "") +
                    human_size(f.size))
        p.restore()

    def _check(self, p, r, checked, partial=False):
        cb = QRect(r.x() + 8, r.y() + 8, 18, 18)
        on = checked or partial
        p.setPen(QColor(theme.c("accent") if on else theme.c("faint")))
        p.setBrush(QColor(theme.c("accent") if on else theme.c("surface")))
        p.drawRoundedRect(cb, 4, 4)
        if on:
            p.setPen(QColor("white"))
            f2 = p.font()
            f2.setBold(True)
            p.setFont(f2)
            p.drawText(cb, Qt.AlignCenter, "✓" if checked else "–")

    def _texts(self, p, r, name, sub):
        p.setPen(QColor(theme.c("text")))
        fn = p.font()
        fn.setBold(False)
        fn.setPointSizeF(max(8.0, fn.pointSizeF() - 0.5))
        p.setFont(fn)
        name_r = QRect(r.x() + 8, r.bottom() - 46, r.width() - 16, 20)
        p.drawText(name_r, Qt.AlignCenter, p.fontMetrics().elidedText(name, Qt.ElideMiddle, name_r.width()))
        p.setPen(QColor(theme.c("muted")))
        p.drawText(QRect(r.x() + 8, r.bottom() - 26, r.width() - 16, 18), Qt.AlignCenter, sub)

    def editorEvent(self, ev, model, opt, idx):
        if ev.type() == ev.Type.MouseButtonRelease:
            r = opt.rect.adjusted(5, 5, -5, -5)
            if QRect(r.x() + 4, r.y() + 4, 28, 28).contains(ev.position().toPoint()):
                f = idx.data(FilesModel.FileRole)
                on = (self.model._folder_state(f) != Qt.Checked) if isinstance(f, FolderRow) \
                    else f.id not in self.model.checked
                self.model.setData(idx.siblingAtColumn(0), Qt.Checked if on else Qt.Unchecked,
                                   Qt.CheckStateRole)
                return True
        return False


# =============================================================== preview
class PreviewPanel(QFrame):
    def __init__(self, page):
        super().__init__()
        self.page = page
        self.setObjectName("Panel")
        self.setMinimumWidth(200)
        self.setMaximumWidth(380)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(10)
        self.stack = QStackedWidget()
        self.stack.setObjectName("PreviewBox")
        self.stack.setMinimumHeight(110)
        self.img = QLabel()
        self.img.setAlignment(Qt.AlignCenter)
        self.img.setObjectName("PreviewBox")
        from PySide6.QtWidgets import QSizePolicy as _SP
        self.img.setSizePolicy(_SP.Ignored, _SP.Ignored)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.stack.addWidget(self.img)
        self.stack.addWidget(self.text)
        self.player = None
        self.video_widget = None
        lay.addWidget(self.stack, 3)
        row = QHBoxLayout()
        self.btn_preview = button("Preview", "", "eye-outline")
        self.btn_preview.clicked.connect(self.preview_full)
        self.btn_open = button("Open", "", "open-in-new", tip="Open a temporary copy in its default app")
        self.btn_open.clicked.connect(self.open_external)
        row.addWidget(self.btn_preview)
        row.addWidget(self.btn_open)
        lay.addLayout(row)
        self.name = label("", "H2", wrap=True)
        lay.addWidget(self.name)
        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.setTextFormat(Qt.RichText)
        self.info.setAlignment(Qt.AlignTop)
        lay.addWidget(self.info, 2)
        self.f = None
        self.show_file(None)

    def _row(self, k, v):
        return (f"<tr><td style='color:{theme.c('faint')};padding:3px 10px 3px 0'>{k}</td>"
                f"<td style='padding:3px 0'>{v}</td></tr>")

    def show_file(self, f: FoundFile | None):
        self.f = f
        self._stop_media()
        self.stack.setCurrentWidget(self.img)
        if f is None:
            self.img.setPixmap(theme.icon("file-search-outline", theme.c("faint")).pixmap(72, 72))
            self.name.setText("")
            self.info.setText(f"<span style='color:{theme.c('muted')}'>Select a file to see its "
                              "details and a preview.</span>")
            self.btn_preview.setEnabled(False)
            self.btn_open.setEnabled(False)
            return
        if isinstance(f, FolderRow):
            files = self.page.model.rec_files(f.key)
            self.img.setPixmap(folder_icon(f.key).pixmap(110, 110))
            self.name.setText(f.name)
            cats = {}
            for x in files:
                cats[x.category] = cats.get(x.category, 0) + 1
            rows = [self._row("Files", f"{len(files):,}"),
                    self._row("Size", human_size(sum(x.size for x in files))),
                    self._row("Path", f.key or "/")]
            rows += [self._row(c, f"{n:,}") for c, n in sorted(cats.items(), key=lambda t: -t[1])[:5]]
            self.info.setText("<table>" + "".join(rows) + "</table>")
            self.btn_preview.setEnabled(False)
            self.btn_open.setEnabled(True)
            self.btn_open.setText("Open folder")
            return
        self.btn_open.setText("Open")
        self.btn_preview.setEnabled(True)
        self.btn_open.setEnabled(f.size > 0)
        self.name.setText(f.name)
        qc = theme.c(QUALITY_COLOR.get(f.quality, "muted"))
        rows = [self._row("Size", human_size(f.size)), self._row("Path", tree_path(f)),
                self._row("Modified", fmt_time(f.mtime))]
        if f.captured:
            rows.append(self._row("Captured", fmt_time(f.captured)))
        if f.camera:
            rows.append(self._row("Camera", f.camera))
        if f.deleted_time:
            rows.append(self._row("Deleted", fmt_time(f.deleted_time)))
        rows.append(self._row("Found by", ORIGIN_LABEL.get(f.origin, f.origin)))
        rows.append(self._row("Recoverability", f"<b style='color:{qc}'>● {f.quality}</b>"))
        if f.note:
            rows.append(self._row("Note", f.note))
        self.info.setText("<table>" + "".join(rows) + "</table>")
        if f.ext in IMAGE_EXTS:
            pm = self.page.model.thumbs.get(f.id)
            if pm:
                self._set_pixmap(pm)
            else:
                self.img.setPixmap(theme.cat_icon(f.category).pixmap(80, 80))
                self.page.request_thumb(f, priority=True)
        else:
            self.img.setPixmap(theme.cat_icon(f.category).pixmap(80, 80))

    def _set_pixmap(self, pm: QPixmap):
        size = self.img.size() - QSize(16, 16)
        self.img.setPixmap(pm.scaled(size, Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def thumb_ready(self, fid):
        if self.f and getattr(self.f, "id", None) == fid and self.stack.currentWidget() is self.img:
            self._set_pixmap(self.page.model.thumbs[fid])

    def _stop_media(self):
        if self.player:
            self.player.stop()

    def _temp_copy(self, limit=None) -> str | None:
        f = self.f
        d = os.path.join(tempfile.gettempdir(), "retriva-preview")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, f"{f.id}_{f.name}")
        if os.path.exists(path):
            return path
        src = self.page.open_source(f)
        try:
            with open(path, "wb") as fh:
                for chunk in iter_file_data(f, src, limit=limit):
                    fh.write(chunk)
        except Exception as e:
            QMessageBox.warning(self, "Preview", f"Could not read this file:\n{e}")
            return None
        return path

    def preview_full(self):
        f = self.f
        if not f:
            return
        if f.ext in IMAGE_EXTS:
            data = read_head(f, self.page.open_source(f), min(f.size, 64 << 20))
            img = QImage()
            if img.loadFromData(data):
                self._set_pixmap(QPixmap.fromImage(img))
                return
        if f.ext in MEDIA_EXTS:
            if self._play(f):
                return
        if f.ext in TEXT_EXTS or f.ext in ("pdf",) and False:
            data = read_head(f, self.page.open_source(f), 256 * 1024)
            self.text.setPlainText(data.decode("utf-8", "replace"))
            self.stack.setCurrentWidget(self.text)
            return
        data = read_head(f, self.page.open_source(f), 4096)
        lines = []
        for i in range(0, len(data), 16):
            chunk = data[i:i + 16]
            hx = " ".join(f"{b:02x}" for b in chunk)
            asc = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
            lines.append(f"{i:08x}  {hx:<48}  {asc}")
        self.text.setPlainText("Hex preview (first 4 KB). Use Open to view the file in its app.\n\n"
                               + "\n".join(lines))
        self.stack.setCurrentWidget(self.text)

    def _play(self, f) -> bool:
        try:
            from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
            from PySide6.QtMultimediaWidgets import QVideoWidget
        except Exception:
            return False
        path = self._temp_copy(limit=1 << 30)
        if not path:
            return True
        if self.player is None:
            self.player = QMediaPlayer(self)
            self.audio = QAudioOutput(self)
            self.player.setAudioOutput(self.audio)
            self.video_widget = QVideoWidget()
            self.stack.addWidget(self.video_widget)
            self.player.setVideoOutput(self.video_widget)
        self.stack.setCurrentWidget(self.video_widget)
        self.player.setSource(QUrl.fromLocalFile(path))
        self.player.play()
        return True

    def open_external(self):
        if not self.f:
            return
        if isinstance(self.f, FolderRow):
            self.page.open_folder(self.f.key)
            return
        path = self._temp_copy()
        if path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))


# ================================================================ bridge
class Bridge(QObject):
    found = Signal(list)
    done = Signal(object)
    error = Signal(str)


class RecoverWorker(QThread):
    progress = Signal(int, int, str)
    finished_ok = Signal(object)
    stage = Signal(str)

    def __init__(self, files, raw, dest, keep):
        super().__init__()
        self.files, self.raw, self.dest, self.keep = files, raw, dest, keep
        self.cancel = False
        self.repair = settings().repair_after_recovery

    def run(self):
        r = recover_files(self.files, self.raw, self.dest, self.keep,
                          progress=lambda d, t, n: self.progress.emit(int(d / max(t, 1) * 1000), 0, n),
                          cancelled=lambda: self.cancel)
        r.repair = None
        if self.repair and r.saved and not self.cancel:
            self.stage.emit("Checking photos and videos")
            r.repair = repair_recovered(
                [p for _, p in r.saved], os.path.join(self.dest, "Repaired copies"),
                progress=lambda i, n, name: self.progress.emit(int(i * 1000 / max(n, 1)), 0, name),
                cancelled=lambda: self.cancel)
        self.finished_ok.emit(r)


class RecoverDialog(QDialog):
    def __init__(self, parent, files, raw, dest, keep):
        super().__init__(parent)
        self.setWindowTitle("Recovering files")
        self.setMinimumWidth(460)
        self.dest = dest
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 22, 24, 20)
        lay.setSpacing(12)
        self.title = label(f"Recovering {len(files):,} files ({human_size(sum(f.size for f in files))})", "H2")
        lay.addWidget(self.title)
        self.cur = label("", "Muted")
        lay.addWidget(self.cur)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        lay.addWidget(self.bar)
        self.saved = []
        self.chk_repair = QCheckBox("Also check photos and videos, and repair damaged ones (as copies)")
        self.chk_repair.setChecked(settings().repair_after_recovery)
        self.chk_repair.toggled.connect(self._set_repair)
        lay.addWidget(self.chk_repair)
        row = QHBoxLayout()
        row.addStretch()
        self.btn_open = button("Open folder", "Primary", "folder-open-outline")
        self.btn_open.hide()
        self.btn_open.clicked.connect(lambda: open_folder(self.dest))
        self.btn = button("Cancel")
        self.btn.clicked.connect(self._cancel)
        row.addWidget(self.btn)
        row.addWidget(self.btn_open)
        lay.addLayout(row)
        self.w = RecoverWorker(files, raw, dest, keep)
        self.w.progress.connect(lambda v, _, n: (self.bar.setValue(v), self.cur.setText(n)))
        self.w.finished_ok.connect(self._done)
        self.w.stage.connect(self._stage)
        self.w.start()

    def _set_repair(self, on):
        self.w.repair = on
        st = settings()
        st.repair_after_recovery = on
        st.save()

    def _stage(self, text):
        self.title.setText(text)
        self.chk_repair.setEnabled(False)

    def _cancel(self):
        if self.w.isRunning():
            self.w.cancel = True
        else:
            self.accept()

    def _done(self, r):
        self.saved = r.saved
        self.chk_repair.hide()
        self.bar.setValue(1000)
        if r.cancelled:
            self.title.setText(f"Recovery cancelled - {r.ok:,} files saved")
        else:
            self.title.setText(f"✓ Recovered {r.ok:,} files ({human_size(r.bytes)})")
        msg = f"Saved to {self.dest}"
        if r.failed:
            msg += f"\n{len(r.failed)} files could not be written: " + "; ".join(
                f"{p} ({e})" for p, e in r.failed[:3])
        if r.repair is not None:
            rp = r.repair
            msg += f"\nChecked {rp['checked']:,} photos and videos: "
            msg += ("no damage found" if not rp["damaged"] else
                    f"{rp['damaged']:,} damaged, {len(rp['repaired']):,} repaired copies saved in "
                    "“Repaired copies”")
        self.cur.setText(msg)
        self.cur.setWordWrap(True)
        self.btn.setText("Close")
        self.btn_open.show()

    def closeEvent(self, e):
        if self.w.isRunning():
            self.w.cancel = True
            self.w.wait(3000)
        super().closeEvent(e)


# ================================================================== page
class ResultsPage(QWidget):
    back = Signal()
    deep_scan_requested = Signal(object)

    def __init__(self):
        super().__init__()
        self.session: ScanSession | None = None
        self.scanner: Scanner | None = None
        self.device = None
        self._srcs = {}
        self.bridge = Bridge()
        self.bridge.found.connect(self._on_found)
        self.bridge.done.connect(self._on_done)
        self.bridge.error.connect(self._on_error)
        self.pool = QThreadPool()
        self.pool.setMaxThreadCount(2)
        self.thumb_sig = _ThumbSignals()
        self.thumb_sig.done.connect(self._thumb_done)
        self.thumb_sig.failed.connect(self._thumb_failed)
        self.refresh_timer = QTimer(self)               # damaged previews drop out in batches
        self.refresh_timer.setSingleShot(True)
        self.refresh_timer.timeout.connect(self._filters_changed)
        self._thumb_pending: set[int] = set()
        self.tree_dirty = False
        self.node_filter = None
        self.filters = self._no_filters()
        self.hidden_groups = set(settings().hidden_groups)
        self.hidden_exts: set[str] = set()
        self.own_groups = False
        self._build()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.tree_timer = QTimer(self)
        self.tree_timer.timeout.connect(self._rebuild_trees_if_dirty)

    # ---------------------------------------------------------------- ui
    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        # top bar
        top = QHBoxLayout()
        top.setContentsMargins(20, 14, 20, 10)
        top.setSpacing(10)
        self.btn_back = button("Home", "", "home-outline")
        self.btn_back.clicked.connect(self._go_back)
        top.addWidget(self.btn_back)
        self.btn_up = QToolButton()
        self.btn_up.setIcon(theme.icon("arrow-up", None, "text"))
        self.btn_up.setToolTip("Up one folder (Backspace)")
        self.btn_up.clicked.connect(self._go_up)
        top.addWidget(self.btn_up)
        self.loc_icon = QLabel()
        top.addWidget(self.loc_icon)
        self.title = QWidget()                       # breadcrumb path bar
        self.crumbs = QHBoxLayout(self.title)
        self.crumbs.setContentsMargins(0, 0, 0, 0)
        self.crumbs.setSpacing(0)
        top.addWidget(self.title, 1)
        self.scan_title = ""
        seg = QFrame()
        seg.setObjectName("Segment")
        sl = QHBoxLayout(seg)
        sl.setContentsMargins(3, 3, 3, 3)
        sl.setSpacing(2)
        self.btn_list = QToolButton()
        self.btn_list.setIcon(theme.icon("view-list"))
        self.btn_list.setCheckable(True)
        self.btn_list.setChecked(True)
        self.btn_list.setToolTip("List view")
        self.btn_grid = QToolButton()
        self.btn_grid.setIcon(theme.icon("view-grid-outline"))
        self.btn_grid.setCheckable(True)
        self.btn_grid.setToolTip("Thumbnail view")
        self.btn_gallery = QToolButton()
        self.btn_gallery.setIcon(theme.icon("image-multiple-outline"))
        self.btn_gallery.setText(" Gallery")
        self.btn_gallery.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.btn_gallery.setCheckable(True)
        self.btn_gallery.setToolTip("Previews of all recoverable photos and videos")
        g = QButtonGroup(self)
        g.addButton(self.btn_list)
        g.addButton(self.btn_grid)
        g.addButton(self.btn_gallery)
        self.btn_list.clicked.connect(lambda: self._set_view("list"))
        self.btn_grid.clicked.connect(lambda: self._set_view("grid"))
        self.btn_gallery.clicked.connect(lambda: self._set_view("gallery"))
        sl.addWidget(self.btn_list)
        sl.addWidget(self.btn_grid)
        sl.addWidget(self.btn_gallery)
        top.addWidget(seg)
        self.btn_filter = button("Filter", "", "filter-variant")
        self.btn_filter.clicked.connect(self._filter_menu)
        top.addWidget(self.btn_filter)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search… e.g. “photos from last summer > 2 MB”")
        self.search.addAction(theme.icon("magnify"), QLineEdit.LeadingPosition)
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(150)
        self.search.setMaximumWidth(380)
        from PySide6.QtWidgets import QSizePolicy as _SP
        self.search.setSizePolicy(_SP.Expanding, _SP.Fixed)
        self.search.textChanged.connect(lambda: self.search_timer.start(250))
        self.search_timer = QTimer(self)
        self.search_timer.setSingleShot(True)
        self.search_timer.timeout.connect(self._apply_filters)
        top.addWidget(self.search)
        root.addLayout(top)
        self.query_hint = label("", "Faint")
        self.query_hint.setContentsMargins(24, 0, 20, 4)
        self.query_hint.hide()
        root.addWidget(self.query_hint)

        # which files to show: types, damaged ones, recovered in this session
        tw = QWidget()
        chips = FlowLayout(tw, spacing=8)
        self.chips: dict[str, QCheckBox] = {}

        def chip(text, on, slot, tip=""):
            c = QCheckBox(text)
            c.setObjectName("TypeChip")
            c.setChecked(on)
            c.setToolTip(tip)
            c.toggled.connect(slot)
            chips.addWidget(c)
            return c
        for grp in GROUPS:
            self.chips[grp] = chip(GROUP_LABEL[grp], grp not in self.hidden_groups,
                                   lambda on, k=grp: self._toggle_group(k, on))
        self.btn_all = button("Tick all", "Link")
        self.btn_all.clicked.connect(self._all_groups)
        chips.addWidget(self.btn_all)
        self.chk_damaged = chip("Damaged files too", False, lambda _: self._filters_changed(),
                                "Also list files that were partly or fully overwritten. "
                                "They usually can't be opened.")
        self.chk_recovered = chip("Recovered now", False, lambda _: self._filters_changed(),
                                  "Only the files you have recovered in this session")
        self.chk_recovered.hide()
        wrap = QHBoxLayout()
        wrap.setContentsMargins(20, 0, 20, 10)
        wrap.addWidget(tw)
        root.addLayout(wrap)

        # body
        split = QSplitter()
        split.setContentsMargins(16, 0, 16, 0)
        split.setHandleWidth(10)
        # left: trees
        left = QFrame()
        left.setObjectName("Panel")
        ll = QVBoxLayout(left)
        ll.setContentsMargins(8, 8, 8, 8)
        self.tabs = QTabWidget()
        self.tabs.setObjectName("TabHolder")
        self.tree_path = self._mk_tree()
        self.tree_type = self._mk_tree()
        self.tree_date = self._mk_tree()
        self.tabs.addTab(self.tree_path, "Location")
        self.tabs.addTab(self.tree_type, "File Type")
        self.tabs.addTab(self.tree_date, "Date")
        self.tabs.currentChanged.connect(lambda _: self._tree_selected())
        ll.addWidget(self.tabs)
        left.setMinimumWidth(160)
        self.left = left
        split.addWidget(left)
        # center
        center = QFrame()
        center.setObjectName("Panel")
        cl = QVBoxLayout(center)
        cl.setContentsMargins(6, 6, 6, 6)
        cl.setSpacing(4)
        bar = QHBoxLayout()
        bar.setContentsMargins(8, 2, 8, 2)
        self.chk_all = QCheckBox("Select all")
        self.chk_all.clicked.connect(self._select_all)
        bar.addWidget(self.chk_all)
        bar.addStretch()
        self.count_lbl = label("", "Faint")
        bar.addWidget(self.count_lbl)
        cl.addLayout(bar)
        self.model = FilesModel()
        self.model.checkedChanged.connect(self._update_selection)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(36)
        self.table.setShowGrid(False)
        self.table.setSortingEnabled(True)
        self.table.horizontalHeader().setSortIndicatorShown(True)
        self.table.horizontalHeader().setSortIndicator(-1, Qt.AscendingOrder)
        hh = self.table.horizontalHeader()
        for i, w in ((0, 280), (1, 90), (2, 64), (3, 140), (4, 220), (5, 110)):
            hh.setSectionResizeMode(i, QHeaderView.Interactive)
            self.table.setColumnWidth(i, w)
        hh.setSectionResizeMode(4, QHeaderView.Stretch)
        hh.setMinimumSectionSize(60)
        hh.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.table.setIconSize(QSize(20, 20))
        self.table.selectionModel().currentRowChanged.connect(self._current_changed)
        self.table.doubleClicked.connect(self._open_row)
        self.table.activated.connect(self._open_row)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context_menu)
        self.grid = QListView()
        self.grid.setObjectName("Grid")
        self.grid.setModel(self.model)
        self.grid.setViewMode(QListView.IconMode)
        self.grid.setResizeMode(QListView.Adjust)
        self.grid.setUniformItemSizes(True)
        self.grid.setMovement(QListView.Static)
        self.grid.setSpacing(2)
        self.grid.setMouseTracking(True)
        self.grid.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.grid_delegate = GridDelegate(self.model, self.request_thumb)
        self.grid.setItemDelegate(self.grid_delegate)
        self.grid.selectionModel().currentChanged.connect(self._current_changed)
        self.grid.doubleClicked.connect(self._open_row)
        QShortcut(QKeySequence(Qt.Key_Backspace), self, self._go_up)
        QShortcut(QKeySequence("Alt+Up"), self, self._go_up)
        self.views = QStackedWidget()
        self.views.addWidget(self.table)
        self.views.addWidget(self.grid)
        cl.addWidget(self.views)
        self.no_match = label("No files match the current search or filters.", "Muted", wrap=True)
        self.no_match.setAlignment(Qt.AlignCenter)
        self.no_match.hide()
        cl.addWidget(self.no_match)
        split.addWidget(center)
        self.preview = PreviewPanel(self)
        split.addWidget(self.preview)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setStretchFactor(2, 0)
        split.setSizes([250, 700, 300])
        root.addWidget(split, 1)
        root.addSpacing(12)

        # bottom bar
        bottom = QFrame()
        bottom.setObjectName("BottomBar")
        bl = QHBoxLayout(bottom)
        bl.setContentsMargins(22, 12, 22, 12)
        bl.setSpacing(14)
        self.state_icon = QLabel()
        bl.addWidget(self.state_icon)
        col = QVBoxLayout()
        col.setSpacing(4)
        self.state_lbl = QLabel()
        self.state_lbl.setTextFormat(Qt.RichText)
        self.state_lbl.setObjectName("H2")
        col.addWidget(self.state_lbl)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setFixedHeight(6)
        self.progress.setMaximumWidth(520)
        col.addWidget(self.progress)
        sub = QHBoxLayout()
        self.sub_lbl = label("", "Faint")
        sub.addWidget(self.sub_lbl)
        self.btn_deep = button("Run a deep scan of the whole drive", "Link")
        self.btn_deep.clicked.connect(self._deep_click)
        self.btn_deep.hide()
        sub.addWidget(self.btn_deep)
        sub.addStretch()
        col.addLayout(sub)
        bl.addLayout(col, 1)
        self.btn_pause = button("Pause", "", "pause")
        self.btn_pause.clicked.connect(self._pause)
        self.btn_stop = button("Stop", "", "stop")
        self.btn_stop.clicked.connect(self._stop)
        bl.addWidget(self.btn_pause)
        bl.addWidget(self.btn_stop)
        self.sel_lbl = label("", "Muted")
        bl.addWidget(self.sel_lbl)
        self.btn_recover = button("Recover", "Primary", "file-restore-outline")
        self.btn_recover.setObjectName("Primary")
        self.btn_recover.setProperty("class", "Big")
        self.btn_recover.setMinimumWidth(150)
        self.btn_recover.setMinimumHeight(42)
        self.btn_recover.clicked.connect(self._recover)
        bl.addWidget(self.btn_recover)
        root.addWidget(bottom)
        from PySide6.QtWidgets import QSizePolicy as _SP
        for w in (self.title, self.state_lbl, self.sub_lbl):
            w.setSizePolicy(_SP.Expanding, _SP.Preferred)
            w.setMinimumWidth(40)
        for w in (self.sel_lbl, self.count_lbl):
            w.setMinimumWidth(40)

    def _mk_tree(self):
        t = QTreeWidget()
        t.setHeaderHidden(True)
        t.setColumnCount(2)
        t.header().setStretchLastSection(False)
        t.header().setSectionResizeMode(0, QHeaderView.Stretch)
        t.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        t.setIndentation(14)
        t.setIconSize(QSize(18, 18))
        t.itemSelectionChanged.connect(self._tree_selected)
        t.itemChanged.connect(self._tree_checked)
        return t

    # ----------------------------------------------------------- session
    def start(self, session: ScanSession, device=None, resume=False):
        self.stop_scan(wait=True)
        self.session = session
        self.device = device
        self._close_source()
        self.model.clear()
        self.chk_recovered.setChecked(False)
        self.hidden_exts.clear()
        self.model.browse = True
        self.node_filter = None
        self.tabs.setCurrentIndex(0)
        self._thumb_pending.clear()
        self.search.clear()
        # Scan for certain types: show those, without changing the saved choice.
        want = session.target.groups
        self.own_groups = bool(want)
        self.hidden_groups = {g for g in GROUPS if g not in want} if want \
            else set(settings().hidden_groups)
        for g, c in self.chips.items():
            c.blockSignals(True)
            c.setChecked(g not in self.hidden_groups)
            c.blockSignals(False)
        self._apply_filters()                 # hidden file types apply from the first result
        t = session.target
        icon = {"trash": "delete-restore", "folder": "folder-search-outline", "image": "disc",
                "disk": "harddisk-plus", "phone": "cellphone"}.get(t.kind, "harddisk")
        self.loc_icon.setPixmap(theme.icon(icon, theme.c("accent")).pixmap(22, 22))
        self.scan_title = t.title + ("  ·  Photos & videos" if t.media_only else "")
        self._update_crumbs()
        self.preview.show_file(None)
        self._rebuild_trees()
        self.t0 = time.time()
        self.btn_deep.hide()
        if session.phase == "done" and not resume:
            self._on_found(list(session.found))
            self._finished_ui()
            return
        if resume and session.found:
            pass
        self.scanner = Scanner(session, on_found=self.bridge.found.emit,
                               on_done=self.bridge.done.emit, on_error=self.bridge.error.emit)
        self.btn_pause.show()
        self.btn_stop.show()
        self.btn_pause.setText("Pause")
        self.progress.show()
        self.state_icon.setPixmap(theme.icon("radar", theme.c("accent")).pixmap(34, 34))
        self.scanner.start()
        self.timer.start(400)
        self.tree_timer.start(1500)
        self._tick()

    def scanning(self) -> bool:
        return self.scanner is not None and self.scanner.is_alive()

    def stop_scan(self, wait=False):
        if self.scanning():
            self.scanner.ctl.stop()
            if wait:
                self.scanner.join(5)

    def open_source(self, f=None):
        path = (f.src if f is not None and f.src else "") or (
            self.session.target.raw_path if self.session else "")
        if not path:
            return None
        if path not in self._srcs:
            try:
                self._srcs[path] = BlockSource(path)
            except Exception:
                return None
        return self._srcs[path]

    def _close_source(self):
        for s in self._srcs.values():
            s.close()
        self._srcs = {}

    # --------------------------------------------------------- callbacks
    def _on_found(self, files):
        self.model.add(files)
        self.tree_dirty = True
        self._update_counts()

    def _on_done(self, session):
        self.timer.stop()
        if self.scanner and self.scanner.renamed:
            self.model.reindex()
        self._refresh_view_if_dirty()
        self._rebuild_trees()
        self._finished_ui()

    def _on_error(self, msg):
        QMessageBox.warning(self, "Scan problem", msg)

    def _finished_ui(self):
        s = self.session
        self.timer.stop()
        self.tree_timer.stop()
        self.btn_pause.hide()
        self.btn_stop.hide()
        self.progress.hide()
        ok = self._base_pred()
        shown = [f for f in self.model.all if ok(f)]
        total = sum(f.size for f in shown)
        stopped = s.phase in ("stopped", "deep", "quick", "lost") and s.phase != "done"
        if self.scanner and self.scanner.error:
            self.state_icon.setPixmap(theme.icon("alert-circle", theme.c("bad")).pixmap(34, 34))
            head = "Scan failed"
        elif stopped:
            self.state_icon.setPixmap(theme.icon("pause-circle", theme.c("warn")).pixmap(34, 34))
            head = "Scan stopped"
        else:
            self.state_icon.setPixmap(theme.icon("check-circle", theme.c("ok")).pixmap(34, 34))
            head = "Scan completed"
        self.state_lbl.setText(f"{head} · Recoverable files: <span style='color:{theme.c('accent')}'>"
                               f"{len(shown):,}</span> "
                               f"<span style='color:{theme.c('muted')};font-weight:400'>({human_size(total)})</span>")
        mins, secs = divmod(int(s.elapsed), 60)
        extra = f"Took {mins}m {secs:02d}s"
        off = sum(1 for f in self.model.all if f.group in self.hidden_groups
                  and f.quality not in BAD_QUALITY)
        if s.target.groups:
            extra += " · Searched only for " + ", ".join(
                GROUP_LABEL[g].replace("&&", "&").lower() for g in s.target.groups)
        elif off:
            extra += f" · {off:,} more in the file types that are switched off"
        if s.message and s.target.kind == "phone":
            extra = s.message
        if s.bad_bytes:
            extra += f" · {human_size(s.bad_bytes)} of unreadable sectors were skipped"
        if stopped and s.carve_pos:
            extra += " · You can resume this scan later from Saved Scans"
        n_erased = sum(1 for f in self.model.all if f.quality == Q_ERASED)
        if n_erased:
            extra += (f" · {n_erased:,} deleted files were already erased by the SSD (TRIM) and "
                      "can't be recovered")
        if self.scanner and self.scanner.error:
            extra = self.scanner.error
        self.sub_lbl.setText(extra)
        self.btn_deep.setText("Run a deep scan of the whole drive")
        self.btn_deep.setVisible(s.target.kind == "folder" and bool(s.target.raw_path))
        if s.target.kind == "trash":
            import sys as _sys
            drive = "drive C:" if _sys.platform == "win32" else "a drive"
            self.btn_deep.setText(f"Missing files? Scan {drive} for all deleted files")
            self.btn_deep.setToolTip("Files removed with Shift+Delete, from USB drives or by "
                                     "programs never go to the Recycle Bin.")
            self.btn_deep.show()

    def _tick(self):
        if not self.scanner:
            return
        ctl = self.scanner.ctl
        frac = ctl.fraction
        self.progress.setValue(int(frac * 1000))
        phase = {"trash": "Checking Recycle Bin", "quick": "Quick scanning",
                 "deep": "Deep scanning", "lost": "Searching lost partitions",
                 "names": "Restoring names and folders",
                 "pending": "Starting"}.get(ctl.phase, "Scanning")
        if ctl.paused:
            phase = "Paused"
        total = sum(f.size for f in self.model.all) if len(self.model.all) < 300000 else 0
        self.state_lbl.setText(f"{phase} · Files found: <span style='color:{theme.c('accent')}'>"
                               f"{len(self.model.all):,}</span> "
                               f"<span style='color:{theme.c('muted')};font-weight:400'>({human_size(total)})</span>")
        el = time.time() - self.t0
        eta = ""
        if 0.03 < frac < 1 and el > 5 and not ctl.paused:
            rem = el * (1 - frac) / frac
            eta = f" · about {int(rem // 60)}m {int(rem % 60):02d}s left"
        self.sub_lbl.setText(f"{frac * 100:.1f}%{eta}" + (f" · {ctl.status}" if ctl.status else ""))

    def _pause(self):
        if not self.scanner:
            return
        if self.scanner.ctl.paused:
            self.scanner.ctl.resume()
            self.btn_pause.setText("Pause")
            self.btn_pause.setIcon(theme.icon("pause", None, "text"))
        else:
            self.scanner.ctl.pause()
            self.btn_pause.setText("Resume")
            self.btn_pause.setIcon(theme.icon("play", None, "text"))
        self._tick()

    def _stop(self):
        if self.scanning():
            r = QMessageBox.question(self, "Stop scan", "Stop scanning? Files found so far stay "
                                     "available, and you can resume the scan later from Saved Scans.")
            if r == QMessageBox.Yes:
                self.scanner.ctl.stop()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        # Small windows: give the file list the room, hide the preview panel.
        self.preview.setVisible(self.width() >= 820)

    def _deep_click(self):
        t = self.session.target
        if t.kind == "trash":
            import sys as _sys
            if _sys.platform == "win32":
                from ..core.scanner import ScanTarget
                self.deep_scan_requested.emit(ScanTarget(kind="volume", title="Local Disk (C:)",
                                                         raw_path="\\\\.\\C:", mount="C:\\", fs="NTFS"))
            else:
                self.back.emit()
            return
        self.deep_scan_requested.emit(t)

    def _go_back(self):
        if self.scanning():
            r = QMessageBox.question(self, "Leave results", "A scan is still running. Stop it and "
                                     "go back? (It is saved and can be resumed later.)")
            if r != QMessageBox.Yes:
                return
            self.stop_scan(wait=True)
        self._close_source()
        self.back.emit()

    # ------------------------------------------------------------ trees
    def _refresh_view_if_dirty(self):
        """New results arrived in the folder being viewed: refresh, keep the selection."""
        if not self.model.dirty:
            return
        cur = self.table.currentIndex()
        row = cur.data(FilesModel.FileRole) if cur.isValid() else None
        key = row.key if isinstance(row, FolderRow) else getattr(row, "id", None)
        vpos = self.table.verticalScrollBar().value()
        self.model.refilter()
        self._update_counts()
        if key is not None:
            for i, r in enumerate(self.model.view):
                if (isinstance(r, FolderRow) and r.key == key) or getattr(r, "id", -1) == key:
                    self.table.selectionModel().blockSignals(True)
                    self.table.setCurrentIndex(self.model.index(i, 0))
                    self.table.selectionModel().blockSignals(False)
                    break
        self.table.verticalScrollBar().setValue(vpos)

    def _rebuild_trees_if_dirty(self):
        self._refresh_view_if_dirty()
        if self.tree_dirty:
            self._rebuild_trees()

    def _rebuild_trees(self):
        self.tree_dirty = False
        ok = self._base_pred()
        files = [f for f in self.model.all if ok(f)]
        self._update_chips()
        cur = self.node_filter
        # path tree
        counts: dict[str, int] = {}
        for f in files:
            p = tree_path(f)
            parts = [x for x in p.split("/") if x]
            acc = ""
            for part in parts:
                acc += "/" + part
                counts[acc] = counts.get(acc, 0) + 1
        self._fill(self.tree_path, "All files", len(files), counts, ("path", ""),
                   ("path", self.model.cur) if self.model.cur else None)
        # type tree
        tc: dict[str, int] = {}
        for f in files:
            tc["/" + f.category] = tc.get("/" + f.category, 0) + 1
            k = f"/{f.category}/{(f.ext or 'no extension').upper()}"
            tc[k] = tc.get(k, 0) + 1
        self._fill(self.tree_type, "All types", len(files), tc, ("type", ""), cur,
                   order=CATEGORIES)
        # date tree
        dc: dict[str, int] = {}
        import datetime as _dt
        for f in files:
            t = f.captured or f.mtime
            if not t:
                k = "/Unknown date"
                dc[k] = dc.get(k, 0) + 1
                continue
            try:
                d = _dt.datetime.fromtimestamp(t)
            except (OSError, OverflowError, ValueError):
                continue
            y = f"/{d.year}"
            dc[y] = dc.get(y, 0) + 1
            m = f"{y}/{d.strftime('%m %B')}"
            dc[m] = dc.get(m, 0) + 1
        self._fill(self.tree_date, "All dates", len(files), dc, ("date", ""), cur, reverse=True)

    def _fill(self, tree, root_name, total, counts, key, cur, order=None, reverse=False):
        expanded = set()
        it = tree.invisibleRootItem()
        stack = [it]
        while stack:
            n = stack.pop()
            for i in range(n.childCount()):
                ch = n.child(i)
                if ch.isExpanded():
                    expanded.add(ch.data(0, Qt.UserRole)[1])
                stack.append(ch)
        tree.blockSignals(True)
        tree.clear()
        root = QTreeWidgetItem([root_name, f"{total:,}"])
        root.setData(0, Qt.UserRole, key)
        root.setIcon(0, theme.icon({"path": "harddisk", "type": "shape-outline",
                                    "date": "calendar-month-outline"}[key[0]], theme.c("accent")))
        root.setFlags(root.flags() | Qt.ItemIsUserCheckable)
        root.setCheckState(0, Qt.Unchecked)
        tree.addTopLevelItem(root)
        items = {"": root}
        keys = sorted(counts, key=lambda k: (k.count("/"), k))
        if order:
            rank = {f"/{c}": i for i, c in enumerate(order)}
            keys.sort(key=lambda k: (k.count("/"), rank.get("/" + k.split("/")[1], 99), k))
        if reverse:
            keys.sort(key=lambda k: (k.count("/"), [-ord(ch) for ch in k] if k[1:5].isdigit() else [0]))
        for k in keys:
            parent_key = k.rsplit("/", 1)[0]
            parent = items.get(parent_key, root)
            name = k.rsplit("/", 1)[1]
            if key[0] == "date" and k.count("/") == 2:
                name = name[3:]
            item = QTreeWidgetItem([name, f"{counts[k]:,}"])
            item.setData(0, Qt.UserRole, (key[0], k))
            item.setForeground(1, QColor(theme.c("faint")))
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(0, Qt.Unchecked)
            if key[0] == "type" and k.count("/") == 1:
                item.setIcon(0, theme.cat_icon(name))
            elif key[0] == "path":
                special = {"/Still in Recycle Bin": "delete-outline",
                           "/Deleted from Recycle Bin": "delete-restore", "/Lost Files (deep scan)": "magnify-scan",
                           "/$Lost Files": "folder-alert-outline",
                           "/Before format or damage": "folder-clock-outline"}
                item.setIcon(0, theme.icon(special.get(k, "folder-outline"),
                                           theme.c("accent") if k in special else "#E2A00B"))
            elif key[0] == "date":
                item.setIcon(0, theme.icon("calendar-month-outline"))
            parent.addChild(item)
            items[k] = item
            if k in expanded:
                item.setExpanded(True)
            if cur and cur == (key[0], k):
                item.setSelected(True)
        root.setExpanded(True)
        tree.blockSignals(False)

    def _tree_selected(self):
        tree = self.tabs.currentWidget()
        sel = tree.selectedItems() if tree else []
        node = sel[0].data(0, Qt.UserRole) if sel else None
        if self.tabs.currentIndex() == 0:
            # Location: browse folders like File Explorer
            self.node_filter = None
            self.model.cur = node[1] if node else self.model.cur
        else:
            self.node_filter = node if node and node[1] != "" else None
        self._apply_filters()

    # -------------------------------------------------------- browsing
    def open_folder(self, key: str):
        if self.tabs.currentIndex() != 0:
            self.tabs.blockSignals(True)
            self.tabs.setCurrentIndex(0)
            self.tabs.blockSignals(False)
        if self.search.text():
            self.search.blockSignals(True)
            self.search.clear()
            self.search.blockSignals(False)
        self.model.cur = key
        self._sync_tree()
        self._apply_filters()

    def _go_up(self):
        if self.model.browse and self.model.cur:
            self.open_folder(self.model.cur.rsplit("/", 1)[0])

    def _open_row(self, idx):
        row = idx.data(FilesModel.FileRole) if idx.isValid() else None
        if isinstance(row, FolderRow):
            self.open_folder(row.key)
        elif row is not None:
            self.preview.show_file(row)
            self.preview.preview_full()

    def _sync_tree(self):
        """Select the current folder in the Location tree (without re-filtering)."""
        t = self.tree_path
        t.blockSignals(True)
        t.clearSelection()
        stack = [t.invisibleRootItem()]
        while stack:
            n = stack.pop()
            for i in range(n.childCount()):
                ch = n.child(i)
                if ch.data(0, Qt.UserRole)[1] == self.model.cur:
                    ch.setSelected(True)
                    p = ch.parent()
                    while p:
                        p.setExpanded(True)
                        p = p.parent()
                    t.scrollToItem(ch)
                    stack = []
                    break
                stack.append(ch)
        t.blockSignals(False)

    def _update_crumbs(self):
        while self.crumbs.count():
            it = self.crumbs.takeAt(0)
            w = it.widget()
            if w:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        browse = self.model.browse
        parts = [p for p in self.model.cur.split("/") if p] if browse else []
        items = [(self.scan_title or "Results", "")]
        acc = ""
        for p in parts:
            acc += "/" + p
            items.append((p, acc))
        if len(items) > 4:                            # keep it short: first … last two
            items = [items[0], ("…", items[-3][1])] + items[-2:]
        for i, (name, key) in enumerate(items):
            if i:
                sep = QLabel("›")
                sep.setObjectName("Faint")
                sep.setContentsMargins(4, 0, 4, 0)
                self.crumbs.addWidget(sep)
            last = i == len(items) - 1
            b = QPushButton(name)
            b.setObjectName("Crumb")
            b.setCursor(Qt.PointingHandCursor)
            b.setToolTip(key or "/")
            b.setProperty("current", last)
            b.clicked.connect(lambda _=False, k=key: self.open_folder(k))
            fm = b.fontMetrics()
            b.setText(fm.elidedText(name, Qt.ElideMiddle, 220))
            self.crumbs.addWidget(b)
        if not browse:
            sep = QLabel("›")
            sep.setObjectName("Faint")
            sep.setContentsMargins(4, 0, 4, 0)
            self.crumbs.addWidget(sep)
            what = "Search results" if self.search.text().strip() else "Recovered in this session" \
                if self.chk_recovered.isChecked() else "Gallery" if self.grid_delegate.gallery else (
                ("File type" if self.tabs.currentIndex() == 1 else "Date") +
                (f": {self.node_filter[1].strip('/').replace('/', ' › ')}" if self.node_filter else ""))
            lb = QLabel(what)
            lb.setObjectName("H2")
            self.crumbs.addWidget(lb)
        self.crumbs.addStretch()
        self.btn_up.setEnabled(browse and bool(self.model.cur))

    def _node_pred(self, node):
        if not node:
            return lambda f: True
        kind, k = node
        if kind == "path":
            return lambda f: (tree_path(f) + "/").startswith(k + "/")
        if kind == "type":
            parts = k.strip("/").split("/")
            if len(parts) == 1:
                return lambda f: f.category == parts[0]
            ext = parts[1].lower()
            ext = "" if ext == "no extension" else ext
            return lambda f: f.category == parts[0] and f.ext == ext
        if kind == "date":
            import datetime as _dt
            parts = k.strip("/").split("/")
            if parts[0] == "Unknown date":
                return lambda f: not (f.captured or f.mtime)
            y = int(parts[0])
            mo = int(parts[1][:2]) if len(parts) > 1 else None

            def p(f):
                t = f.captured or f.mtime
                if not t:
                    return False
                try:
                    d = _dt.datetime.fromtimestamp(t)
                except (OSError, OverflowError, ValueError):
                    return False
                return d.year == y and (mo is None or d.month == mo)
            return p
        return lambda f: True

    def _tree_checked(self, item, col):
        node = item.data(0, Qt.UserRole)
        pred = self._node_pred(None if node[1] == "" else node)
        base = self._filter_pred(include_node=False)
        files = [f for f in self.model.all if pred(f) and base(f)]
        self.model.set_checked(files, item.checkState(0) == Qt.Checked)

    # ------------------------------------------------------------ filters
    def _filter_menu(self):
        m = QMenu(self)
        exts: dict[str, int] = {}
        for f in self.model.all:
            if f.group not in self.hidden_groups:
                exts[f.ext] = exts.get(f.ext, 0) + 1
        sub = m.addMenu("File extensions")
        for e, n in sorted(exts.items(), key=lambda x: -x[1])[:40]:
            a = sub.addAction(f"{('.' + e) if e else 'No extension'}  ({n:,})")
            a.setCheckable(True)
            a.setChecked(e not in self.hidden_exts)
            a.toggled.connect(lambda on, x=e: self._toggle_ext(x, on))
        sub.setEnabled(bool(exts))
        m.addSection("File size")
        for key, text in ((None, "Any size"), ("s", "Under 1 MB"), ("m", "1 MB – 100 MB"),
                          ("l", "100 MB – 1 GB"), ("xl", "Over 1 GB")):
            a = m.addAction(text)
            a.setCheckable(True)
            a.setChecked(self.filters["size"] == key)
            a.triggered.connect(lambda _=False, k=key: self._set_filter("size", k))
        m.addSection("Date modified")
        for key, text in ((None, "Any time"), (7, "Last 7 days"), (30, "Last 30 days"),
                          (365, "Last 12 months")):
            a = m.addAction(text)
            a.setCheckable(True)
            a.setChecked(self.filters["date"] == key)
            a.triggered.connect(lambda _=False, k=key: self._set_filter("date", k))
        m.addSection("Found by")
        for key, text in (("trash", "Recycle Bin / Trash"), ("filesystem", "File system (with names)"),
                          ("leftover", "Before a format or damage"),
                          ("carved", "Deep scan (raw)"), ("lost-partition", "Lost partitions"),
                          ("restore-point", "Windows restore points")):
            a = m.addAction(text)
            a.setCheckable(True)
            a.setChecked(key in self.filters["origins"])
            a.toggled.connect(lambda on, k=key: self._toggle_set("origins", k, on))
        m.addSection("Recoverability")
        for key, text in ((None, "Any"), ("best", "Excellent only")):
            a = m.addAction(text)
            a.setCheckable(True)
            a.setChecked(self.filters["quality"] == key)
            a.triggered.connect(lambda _=False, k=key: self._set_filter("quality", k))
        m.addSeparator()
        m.addAction("Clear all filters", self._clear_filters)
        m.exec(self.btn_filter.mapToGlobal(self.btn_filter.rect().bottomLeft()))

    def _toggle_set(self, key, v, on):
        (self.filters[key].add if on else self.filters[key].discard)(v)
        self._apply_filters()

    def _set_filter(self, key, v):
        self.filters[key] = v
        self._apply_filters()

    def _clear_filters(self):
        self.filters = self._no_filters()
        self.hidden_exts.clear()
        self._filters_changed()

    @staticmethod
    def _no_filters():
        return {"size": None, "date": None, "origins": set(), "quality": None}

    def _base_pred(self):
        """What this window is for: files that can be recovered (or were, this session),
        of the types that are switched on."""
        done, groups, exts = self.model.recovered, self.hidden_groups, self.hidden_exts
        if self.chk_recovered.isChecked():
            return lambda f: f.id in done
        damaged = self.chk_damaged.isChecked()
        return lambda f: f.group not in groups and f.ext not in exts and (
            damaged or f.quality not in BAD_QUALITY or f.id in done)

    def _filters_changed(self):
        """Other files are shown now: hidden ones must not stay ticked for recovery."""
        ok = self._base_pred()
        self.model.checked = {f.id for f in self.model.checked_files() if ok(f)}
        self._rebuild_trees()
        self._apply_filters()
        self._update_selection()
        if self.session and not self.scanning():
            self._finished_ui()

    def _toggle_group(self, grp, on):
        (self.hidden_groups.discard if on else self.hidden_groups.add)(grp)
        self._save_groups()

    def _all_groups(self):
        on = bool(self.hidden_groups)                   # tick all, or untick all
        for c in self.chips.values():
            c.blockSignals(True)
            c.setChecked(on)
            c.blockSignals(False)
        self.hidden_groups = set() if on else set(GROUPS)
        self._save_groups()

    def _save_groups(self):
        if not self.own_groups:
            st = settings()
            st.hidden_groups = sorted(self.hidden_groups)
            st.save()
        self._filters_changed()

    def _toggle_ext(self, ext, on):
        (self.hidden_exts.discard if on else self.hidden_exts.add)(ext)
        self._filters_changed()

    def _update_chips(self):
        n: dict[str, int] = {}
        bad = 0
        damaged = self.chk_damaged.isChecked()
        for f in self.model.all:
            poor = f.quality in BAD_QUALITY
            bad += poor
            if damaged or not poor:
                n[f.group] = n.get(f.group, 0) + 1
        for grp, c in self.chips.items():
            c.setText(GROUP_LABEL[grp] + (f"  {n[grp]:,}" if n.get(grp) else ""))
        self.btn_all.setText("Tick all" if self.hidden_groups else "Untick all")
        self.chk_damaged.setText("Damaged files too" + (f"  {bad:,}" if bad else ""))
        done = len(self.model.recovered)
        self.chk_recovered.setText(f"Recovered now  {done:,}")
        self.chk_recovered.setVisible(done > 0)

    def _set_view(self, mode):
        self.grid_delegate.gallery = mode == "gallery"
        self.views.setCurrentIndex(0 if mode == "list" else 1)
        self.left.setVisible(mode != "gallery")          # more room for the pictures
        self._apply_filters()
        self.grid.doItemsLayout()

    def _filter_pred(self, include_node=True):
        fl = self.filters
        preds = [self._base_pred()]
        if self.grid_delegate.gallery:
            preds.append(lambda f: f.category in ("Photo", "Video"))
        if include_node and self.node_filter:
            preds.append(self._node_pred(self.node_filter))
        if fl["size"]:
            lo, hi = {"s": (0, 1 << 20), "m": (1 << 20, 100 << 20), "l": (100 << 20, 1 << 30),
                      "xl": (1 << 30, 1 << 62)}[fl["size"]]
            preds.append(lambda f: lo <= f.size < hi)
        if fl["date"]:
            since = time.time() - fl["date"] * 86400
            preds.append(lambda f: (f.mtime or 0) >= since)
        if fl["origins"]:
            o = set(fl["origins"])
            preds.append(lambda f: f.origin in o)
        if fl["quality"]:
            preds.append(lambda f: f.quality == Q_EXCELLENT)
        text = self.search.text().strip()
        if text:
            q = parse(text)
            if q.smart:
                self.query_hint.setText("Smart search: " + q.describe())
                self.query_hint.show()
                preds.append(lambda f: matches(f, q))
            else:
                self.query_hint.hide()
                low = text.lower()
                preds.append(lambda f: low in f.name.lower() or low in f.path.lower())
        else:
            self.query_hint.hide()
        active = sum(1 for k in ("origins",) if fl[k]) + bool(self.hidden_exts) + sum(
            1 for k in ("size", "date", "quality") if fl[k])
        self.btn_filter.setText(f"Filter ({active})" if active else "Filter")
        return lambda f: all(p(f) for p in preds)

    def _apply_filters(self):
        browse = self.tabs.currentIndex() == 0 and not self.search.text().strip() \
            and not self.grid_delegate.gallery and not self.chk_recovered.isChecked()
        self.model.browse = browse
        self.table.setColumnHidden(4, browse)
        self.model.set_predicate(self._filter_pred())
        self._update_crumbs()
        self._update_counts()
        if self.preview.f is not None and self.preview.f not in self.model.view:
            self.preview.show_file(None)

    def _update_counts(self):
        shown = len(self.model.view)
        self.no_match.setVisible(shown == 0 and len(self.model.all) > 0)
        self.no_match.setText("No recoverable files with the types and filters you have on. "
                              "Tick more file types above to see others.")
        if self.model.browse:
            nf = sum(1 for r in self.model.view if isinstance(r, FolderRow))
            parts = []
            if nf:
                parts.append(f"{nf:,} folder{'s' if nf != 1 else ''}")
            if shown - nf:
                parts.append(f"{shown - nf:,} file{'s' if shown - nf != 1 else ''}")
            self.count_lbl.setText(" · ".join(parts))
        else:
            self.count_lbl.setText(f"{shown:,} files")

    # ---------------------------------------------------------- selection
    def _select_all(self, on):
        self.model.set_checked(self.model.files_of(self.model.view), on)

    def _update_selection(self):
        files = self.model.checked_files()
        n = len(files)
        self.sel_lbl.setText(f"{n:,} selected · {human_size(sum(f.size for f in files))}" if n else "")
        self.btn_recover.setEnabled(n > 0)
        self.btn_recover.setText(f"Recover ({n:,})" if n else "Recover")
        if self.grid.isVisible():
            self.grid.viewport().update()

    def _current_changed(self, cur, prev=None):
        f = cur.data(FilesModel.FileRole) if cur.isValid() else None
        self.preview.show_file(f)

    def _context_menu(self, pos):
        idx = self.table.indexAt(pos)
        rows = {i.row() for i in self.table.selectionModel().selectedRows()}
        if idx.isValid():
            rows.add(idx.row())
        rows_ = [self.model.view[r] for r in rows if r < len(self.model.view)]
        files = self.model.files_of(rows_)
        m = QMenu(self)
        if len(rows_) == 1 and isinstance(rows_[0], FolderRow):
            m.addAction(folder_icon(), "Open", lambda: self.open_folder(rows_[0].key))
        saved = self.model.recovered.get(getattr(rows_[0], "id", None)) if len(rows_) == 1 else None
        if saved:
            m.addAction(theme.icon("folder-open-outline"), "Show recovered copy",
                        lambda: open_folder(os.path.dirname(saved)))
        if files:
            m.addAction(theme.icon("checkbox-marked-outline"), f"Check {len(files)} selected",
                        lambda: self.model.set_checked(files, True))
            m.addAction(theme.icon("checkbox-blank-outline"), "Uncheck selected",
                        lambda: self.model.set_checked(files, False))
            m.addSeparator()
            m.addAction(theme.icon("file-restore-outline"), "Recover selected…",
                        lambda: self._recover(files))
        m.exec(self.table.viewport().mapToGlobal(pos))

    # -------------------------------------------------------- thumbnails
    def request_thumb(self, f, priority=False):
        if f.id in self._thumb_pending or f.id in self.model.thumbs:
            return
        if f.size == 0 or (f.size > (60 << 20) and f.ext not in VIDEO_EXTS):
            return
        self._thumb_pending.add(f.id)
        job = ThumbJob(f, self.session.target.raw_path if self.session else "", self.thumb_sig)
        self.pool.start(job, 10 if priority else 0)

    def _thumb_done(self, fid, img):
        self.model.set_thumb(fid, QPixmap.fromImage(img))
        self.preview.thumb_ready(fid)

    def _thumb_failed(self, fid):
        """The complete data was read and does not decode: it is not really recoverable."""
        f = next((x for x in self.model.all if x.id == fid), None)
        if f is not None and f.quality not in BAD_QUALITY and fid not in self.model.recovered:
            f.quality = Q_POOR
            f.note = (f.note + "; " if f.note else "") + "the preview shows that its data is damaged"
            self.refresh_timer.start(1500)

    # ------------------------------------------------------------ recover
    def hidden_program_files(self, files) -> list[FoundFile]:
        """Switched-off files that belong to a program whose folder is being recovered.
        Without its DLLs and other parts, a recovered program does not start."""
        if self.own_groups or self.chk_recovered.isChecked():
            return []
        ok, picked = self._base_pred(), {f.id for f in files}
        by_dir = self.model.dir_files
        whole = set()                     # folders of which every visible file was picked
        for k in {folder_key(f) for f in files}:
            if k and all(f.id in picked for f in by_dir[k] if ok(f)):
                whole.add(k)

        def program(k):
            return any(f.ext in ("exe", "dll", "so") for f in by_dir[k])
        roots = {k for k in whole if program(k)}
        out = []
        for k, inside in by_dir.items():
            if any(k == r or k.startswith(r + "/") for r in roots):
                out += [f for f in inside if f.id not in picked and not ok(f)
                        and f.quality not in BAD_QUALITY]
        return out

    def _with_program_files(self, files):
        extra = self.hidden_program_files(files)
        if not extra:
            return files
        m = QMessageBox(QMessageBox.Question, "Hidden program files",
                        f"You are recovering a program, but {len(extra):,} of its files are hidden "
                        "by the file type switches (such as DLLs). Without them the program will "
                        "probably not start.\n\nInclude them?", parent=self)
        yes = m.addButton("Include them", QMessageBox.AcceptRole)
        m.addButton("Only what I ticked", QMessageBox.DestructiveRole)
        cancel = m.addButton(QMessageBox.Cancel)
        m.setDefaultButton(yes)
        m.exec()
        if m.clickedButton() is cancel:
            return None
        return files + extra if m.clickedButton() is yes else files

    def _recover(self, files=None):
        files = files if isinstance(files, list) else self.model.checked_files()
        if not files:
            QMessageBox.information(self, "Recover", "Tick the files or folders you want to recover first.")
            return
        files = self._with_program_files(files)
        if files is None:
            return
        st = settings()
        dest = QFileDialog.getExistingDirectory(self, "Choose where to save recovered files",
                                                st.last_recover_dir or os.path.expanduser("~"))
        if not dest:
            return
        dev = self.device
        t = self.session.target
        same = False
        if dev is not None:
            same = devices.same_device(dest, dev)
        elif t.mount:
            same = devices.same_device(dest, devices.Device(id="", name="", raw_path="", mount=t.mount))
        if t.kind in ("disk",) and dev is not None:
            same = any(devices.same_device(dest, v) for v in dev.children)
        for s in {f.src for f in files if f.src}:     # e.g. emptied Recycle Bin on C:
            if s.startswith("\\\\.\\") and s.endswith(":") and \
                    os.path.abspath(dest)[:2].upper() == s[-2:].upper():
                same = True
        erased = [f for f in files if f.quality == Q_ERASED]
        if erased:
            r = QMessageBox.question(
                self, "Erased files",
                f"{len(erased):,} of the selected files were already erased by the drive "
                "(SSD TRIM) - their contents are gone and would be recovered as empty files.\n\n"
                "Skip them and recover the rest?", QMessageBox.Yes | QMessageBox.No)
            if r == QMessageBox.Yes:
                files = [f for f in files if f.quality != Q_ERASED]
                if not files:
                    return
        only_trash = all(f.origin == ORIGIN_TRASH for f in files)
        if same and not only_trash:
            r = QMessageBox.warning(
                self, "Same drive",
                "You are about to save recovered files to the same drive you are recovering from.\n\n"
                "This can overwrite the very data you are trying to rescue. Choose a different "
                "drive (for example a USB stick or external disk) unless you are sure.",
                QMessageBox.Cancel | QMessageBox.Ignore, QMessageBox.Cancel)
            if r != QMessageBox.Ignore:
                return
        st.last_recover_dir = dest
        st.save()
        sub = os.path.join(dest, f"Retriva Recovered {time.strftime('%Y-%m-%d %H-%M')}")
        dlg = RecoverDialog(self, files, t.raw_path, sub, st.keep_folder_structure)
        dlg.exec()
        if dlg.saved:
            self.model.recovered.update({f.id: p for f, p in dlg.saved})
            self.model.checked -= {f.id for f, _ in dlg.saved}
            self._filters_changed()
