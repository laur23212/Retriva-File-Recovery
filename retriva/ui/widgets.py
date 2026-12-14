"""Reusable widgets: cards, flow layout, logo, helpers."""
from __future__ import annotations

import datetime as _dt

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (QColor, QIcon, QLinearGradient, QPainter, QPainterPath, QPen,
                           QPixmap)
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QLayout, QProgressBar, QPushButton,
                               QSizePolicy, QVBoxLayout, QWidget)

from . import theme


def human_size(n: float | None) -> str:
    if n is None:
        return "--"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.2f} {unit}".replace(".00 ", " ")
        n /= 1024
    return f"{n:.1f} PB"


def fmt_time(t: float | None) -> str:
    if not t:
        return "--"
    try:
        return _dt.datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M")
    except (OSError, OverflowError, ValueError):
        return "--"


def label(text="", obj="", wrap=False) -> QLabel:
    l = QLabel(text)
    if obj:
        l.setObjectName(obj)
    l.setWordWrap(wrap)
    return l


def button(text, obj="", icon_name=None, icon_color=None, tip="") -> QPushButton:
    b = QPushButton(text)
    if obj:
        b.setObjectName(obj)
    if icon_name:
        b.setIcon(theme.icon(icon_name, icon_color or (theme.c("accent_text") if obj == "Primary"
                                                       else None), "text"))
    if tip:
        b.setToolTip(tip)
    b.setCursor(Qt.PointingHandCursor)
    return b


# ------------------------------------------------------------------- logo
def logo_pixmap(size=64) -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    s = size
    g = QLinearGradient(0, 0, s, s)
    g.setColorAt(0, QColor("#4C6EF5"))
    g.setColorAt(1, QColor("#8A5CF6"))
    p.setBrush(g)
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(QRectF(0, 0, s, s), s * 0.26, s * 0.26)
    # circular "revive" arrow
    pen = QPen(QColor("white"), s * 0.085, Qt.SolidLine, Qt.RoundCap)
    p.setPen(pen)
    r = QRectF(s * 0.2, s * 0.2, s * 0.6, s * 0.6)
    p.drawArc(r, 60 * 16, 290 * 16)
    # arrow head at the arc start
    path = QPainterPath()
    tip = QPointF(s * 0.66, s * 0.17)
    path.moveTo(tip + QPointF(s * 0.10, s * 0.03))
    path.lineTo(tip + QPointF(-s * 0.05, s * 0.11))
    path.lineTo(tip + QPointF(-s * 0.01, -s * 0.07))
    path.closeSubpath()
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("white"))
    p.drawPath(path)
    # small document in the middle
    p.setBrush(QColor(255, 255, 255, 235))
    doc = QRectF(s * 0.41, s * 0.37, s * 0.19, s * 0.25)
    p.drawRoundedRect(doc, s * 0.03, s * 0.03)
    p.setPen(QPen(QColor("#6A63F4"), max(1.0, s * 0.025)))
    for k in range(3):
        y = s * (0.44 + k * 0.055)
        p.drawLine(QPointF(s * 0.45, y), QPointF(s * 0.56, y))
    p.end()
    return pm


def app_icon() -> QIcon:
    ic = QIcon()
    for sz in (16, 24, 32, 48, 64, 128, 256):
        ic.addPixmap(logo_pixmap(sz))
    return ic


# ----------------------------------------------------------- flow layout
class FlowLayout(QLayout):
    def __init__(self, parent=None, spacing=14):
        super().__init__(parent)
        self._items = []
        self._sp = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, i):
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientations(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, w):
        return self._do(QRect(0, 0, w, 0), True)

    def setGeometry(self, r):
        super().setGeometry(r)
        self._do(r, False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        s = QSize()
        for it in self._items:
            s = s.expandedTo(it.minimumSize())
        return s

    def clear(self):
        while self._items:
            it = self._items.pop()
            if it.widget():
                it.widget().deleteLater()

    def _do(self, rect, test):
        x, y, line_h = rect.x(), rect.y(), 0
        for it in self._items:
            hint = it.sizeHint()
            nx = x + hint.width() + self._sp
            if nx - self._sp > rect.right() and line_h > 0:
                x, y = rect.x(), y + line_h + self._sp
                nx = x + hint.width() + self._sp
                line_h = 0
            if not test:
                it.setGeometry(QRect(QPoint(x, y), hint))
            x = nx
            line_h = max(line_h, hint.height())
        return y + line_h - rect.y()


# ------------------------------------------------------------------ cards
class Card(QFrame):
    clicked = Signal()

    def __init__(self, parent=None, w=260, h=96):
        super().__init__(parent)
        self.setObjectName("Card")
        self.setFixedSize(w, h)
        self.setCursor(Qt.PointingHandCursor)
        self.setProperty("hover", False)

    def enterEvent(self, e):
        self.setProperty("hover", True)
        self.style().unpolish(self)
        self.style().polish(self)
        self._hover(True)

    def leaveEvent(self, e):
        self.setProperty("hover", False)
        self.style().unpolish(self)
        self.style().polish(self)
        self._hover(False)

    def _hover(self, on):
        pass

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit()


class DriveCard(Card):
    def __init__(self, title, size, used, fs="", icon_name="harddisk", sub="", w=262):
        super().__init__(w=w, h=100)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 12, 14, 12)
        lay.setSpacing(14)
        ic = QLabel()
        ic.setPixmap(theme.icon(icon_name, theme.c("accent")).pixmap(38, 38))
        ic.setFixedWidth(40)
        lay.addWidget(ic)
        col = QVBoxLayout()
        col.setSpacing(5)
        top = QHBoxLayout()
        t = label(title, "CardTitle")
        t.setToolTip(title)
        top.addWidget(t, 1)
        self.pill = label("Scan", "ScanPill")
        self.pill.hide()
        top.addWidget(self.pill)
        col.addLayout(top)
        bar = QProgressBar()
        bar.setObjectName("Usage")
        bar.setTextVisible(False)
        bar.setRange(0, 1000)
        bar.setValue(int(1000 * used / size) if used is not None and size else 0)
        bar.setVisible(used is not None)
        col.addWidget(bar)
        info = f"{human_size(used)} / {human_size(size)}" if used is not None else human_size(size)
        bottom = QHBoxLayout()
        bottom.addWidget(label(info + (f"  ·  {sub}" if sub else ""), "Faint"), 1)
        if fs:
            bottom.addWidget(label(fs, "Badge"))
        col.addLayout(bottom)
        lay.addLayout(col, 1)

    def _hover(self, on):
        self.pill.setVisible(on)


class QuickCard(Card):
    def __init__(self, title, sub, icon_name, color=None, w=262, h=84):
        super().__init__(w=w, h=h)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 10, 14, 10)
        lay.setSpacing(14)
        ic = QLabel()
        ic.setPixmap(theme.icon(icon_name, color or theme.c("accent")).pixmap(34, 34))
        lay.addWidget(ic)
        col = QVBoxLayout()
        col.setSpacing(2)
        col.addStretch()
        col.addWidget(label(title, "CardTitle"))
        if sub:
            s = label(sub, "Faint", wrap=True)
            col.addWidget(s)
        col.addStretch()
        lay.addLayout(col, 1)
        self.pill = label("Scan", "ScanPill")
        self.pill.hide()
        lay.addWidget(self.pill)

    def _hover(self, on):
        self.pill.setVisible(on)


class FeatureRow(QWidget):
    def __init__(self, icon_name, title, text):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 4, 0, 4)
        lay.setSpacing(14)
        ic = QLabel()
        ic.setPixmap(theme.icon(icon_name, theme.c("accent")).pixmap(30, 30))
        ic.setAlignment(Qt.AlignTop)
        lay.addWidget(ic)
        col = QVBoxLayout()
        col.setSpacing(2)
        col.addWidget(label(title, "H2"))
        col.addWidget(label(text, "Muted", wrap=True))
        lay.addLayout(col, 1)


def section(title: str) -> QLabel:
    l = label(title, "SectionTitle")
    l.setContentsMargins(0, 10, 0, 2)
    return l


def hsep():
    f = QFrame()
    f.setFixedHeight(1)
    f.setStyleSheet(f"background:{theme.c('border')};")
    return f


def expanding():
    w = QWidget()
    w.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
    return w
