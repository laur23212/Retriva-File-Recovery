"""Light and dark themes (Qt style sheets) and icon helpers."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication, QPalette

PALETTES = {
    "light": dict(
        bg="#F3F6FB", surface="#FFFFFF", surface2="#F7F9FD", hover="#EEF2FB",
        border="#E2E7F0", text="#18202E", muted="#687389", faint="#9AA4B6",
        accent="#3D63F5", accent_hover="#3456DD", accent_soft="#E8EEFF", accent_text="#FFFFFF",
        side="#FFFFFF", side_sel="#EAF0FF", ok="#16A36A", warn="#E2900B", bad="#E0484E",
        banner="qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #4C6EF5,stop:1 #7B61F0)",
        bar_bg="#E6EBF4", sel_row="#E3EAFF",
    ),
    "dark": dict(
        bg="#101318", surface="#181C23", surface2="#1E232C", hover="#232935",
        border="#2A303C", text="#E7EBF2", muted="#929CAF", faint="#646E80",
        accent="#6683FF", accent_hover="#7891FF", accent_soft="#232C47", accent_text="#FFFFFF",
        side="#14171D", side_sel="#222B44", ok="#2FC287", warn="#F2A93B", bad="#F06A6F",
        banner="qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #3A54C9,stop:1 #5E47C2)",
        bar_bg="#2A303C", sel_row="#25304F",
    ),
}

_current = "light"


def resolve(mode: str) -> str:
    if mode in ("light", "dark"):
        return mode
    try:
        scheme = QGuiApplication.styleHints().colorScheme()
        return "dark" if scheme == Qt.ColorScheme.Dark else "light"
    except Exception:
        return "light"


def current() -> str:
    return _current


def c(key: str) -> str:
    return PALETTES[_current][key]


QSS = """
* {{ font-size: 13px; color: {text}; }}
QMainWindow, #Root {{ background: {bg}; }}
QToolTip {{ background: {surface}; color: {text}; border: 1px solid {border}; padding: 4px 6px; }}

/* Sidebar */
#Sidebar {{ background: {side}; border-right: 1px solid {border}; }}
#Brand {{ font-size: 19px; font-weight: 700; }}
#SideSection {{ color: {faint}; font-size: 11px; font-weight: 600;
               padding: 14px 18px 6px 18px; }}
QPushButton#NavButton {{ text-align: left; padding: 9px 14px; border: none; border-radius: 9px;
                        background: transparent; font-weight: 500; margin: 1px 10px; }}
QPushButton#NavButton:hover {{ background: {hover}; }}
QPushButton#NavButton:checked {{ background: {side_sel}; color: {accent}; font-weight: 600; }}

/* Typography */
#H1 {{ font-size: 26px; font-weight: 700; }}
#H2 {{ font-size: 15px; font-weight: 600; }}
#Muted {{ color: {muted}; }}
#Faint {{ color: {faint}; font-size: 12px; }}
#SectionTitle {{ font-size: 14px; font-weight: 600; color: {muted}; }}

/* Cards */
#Card {{ background: {surface}; border: 1px solid {border}; border-radius: 14px; }}
#Card[hover="true"] {{ border: 1px solid {accent}; background: {surface}; }}
#CardTitle {{ font-weight: 600; font-size: 14px; }}
#Badge {{ background: {accent_soft}; color: {accent}; border-radius: 6px; padding: 1px 7px;
         font-size: 11px; font-weight: 600; }}
#ScanPill {{ background: {accent}; color: {accent_text}; border-radius: 11px; padding: 3px 12px;
            font-weight: 600; font-size: 12px; }}
#Banner {{ background: {banner}; border-radius: 16px; }}
#Banner QLabel {{ color: white; }}
#InfoBar {{ background: {accent_soft}; border-radius: 10px; }}
#WarnBar {{ background: rgba(226,144,11,0.14); border: 1px solid rgba(226,144,11,0.35); border-radius: 10px; }}

/* Buttons */
QPushButton {{ background: {surface}; border: 1px solid {border}; border-radius: 8px;
              padding: 7px 14px; }}
QPushButton:hover {{ background: {hover}; }}
QPushButton:disabled {{ color: {faint}; }}
QPushButton#Primary {{ background: {accent}; color: {accent_text}; border: none; font-weight: 600;
                      padding: 9px 22px; }}
QPushButton#Primary:hover {{ background: {accent_hover}; }}
QPushButton#Primary:disabled {{ background: {bar_bg}; color: {faint}; }}
QPushButton#Big {{ padding: 12px 34px; font-size: 14px; border-radius: 10px; }}
QPushButton#Ghost {{ background: transparent; border: none; padding: 6px 8px; }}
QPushButton#Ghost:hover {{ background: {hover}; }}
QPushButton#Link {{ background: transparent; border: none; color: {accent}; padding: 0; }}
QPushButton#Crumb {{ background: transparent; border: none; padding: 5px 7px; border-radius: 7px;
                    color: {muted}; font-size: 14px; }}
QPushButton#Crumb:hover {{ background: {hover}; color: {text}; }}
QPushButton#Crumb[current="true"] {{ color: {text}; font-weight: 600; }}
QToolButton {{ background: transparent; border: none; border-radius: 7px; padding: 5px; }}
QToolButton:hover {{ background: {hover}; }}
QToolButton:checked {{ background: {accent_soft}; }}
#Segment {{ background: {surface2}; border: 1px solid {border}; border-radius: 9px; }}

/* Inputs */
QLineEdit, QComboBox, QSpinBox {{ background: {surface}; border: 1px solid {border}; border-radius: 8px;
                                 padding: 6px 10px; selection-background-color: {accent}; }}
QLineEdit:focus, QComboBox:focus {{ border: 1px solid {accent}; }}
QComboBox {{ padding-right: 28px; min-width: 120px; }}
QComboBox::drop-down {{ border: none; width: 26px; subcontrol-origin: padding;
                       subcontrol-position: center right; }}
QComboBox::down-arrow {{ image: url(:/chev.svg); width: 12px; height: 12px; }}
QSpinBox {{ padding-right: 22px; min-width: 60px; }}
QSpinBox::up-button, QSpinBox::down-button {{ border: none; width: 20px; background: transparent; }}
QSpinBox::up-arrow {{ image: url(:/chevup.svg); width: 10px; height: 10px; }}
QSpinBox::down-arrow {{ image: url(:/chev.svg); width: 10px; height: 10px; }}
QComboBox QAbstractItemView {{ background: {surface}; border: 1px solid {border};
                              selection-background-color: {accent_soft}; selection-color: {text}; }}
QCheckBox {{ spacing: 8px; }}
QCheckBox::indicator, QTreeView::indicator, QTableView::indicator, QListView::indicator {{
    width: 16px; height: 16px; border-radius: 4px; border: 1.5px solid {faint}; background: {surface}; }}
QCheckBox::indicator:checked, QTreeView::indicator:checked, QTableView::indicator:checked,
QListView::indicator:checked {{ background: {accent}; border-color: {accent};
    image: url(:/check.svg); }}
QCheckBox::indicator:indeterminate, QTreeView::indicator:indeterminate,
QTableView::indicator:indeterminate, QListView::indicator:indeterminate {{
    background: {accent}; border-color: {accent}; image: url(:/dash.svg); }}
QCheckBox#TypeChip {{ background: {surface}; border: 1px solid {border}; border-radius: 9px;
                     padding: 5px 10px; spacing: 6px; }}
QCheckBox#TypeChip:hover {{ background: {hover}; }}
QCheckBox#TypeChip:checked {{ background: {accent_soft}; }}
QRadioButton {{ spacing: 7px; }}
QRadioButton::indicator {{ width: 14px; height: 14px; border-radius: 8px; border: 1.5px solid {faint};
                          background: {surface}; }}
QRadioButton::indicator:checked {{ border: 5px solid {accent}; background: {surface};
                                  width: 6px; height: 6px; }}

/* Views */
QTreeView, QTableView, QListView {{ background: {surface}; border: none; outline: 0;
    alternate-background-color: {surface2}; }}
QTreeView::item, QTableView::item {{ padding: 5px 4px; border: none; }}
QTreeView::item:hover, QTableView::item:hover, QListView::item:hover {{ background: {hover}; }}
QTreeView::item:selected, QTableView::item:selected, QListView::item:selected {{
    background: {sel_row}; color: {text}; }}
QHeaderView::section {{ background: {surface}; color: {muted}; border: none;
    border-bottom: 1px solid {border}; padding: 8px 6px; font-weight: 500; }}
QListView#Grid::item {{ border-radius: 10px; padding: 6px; margin: 4px; }}
#Panel {{ background: {surface}; border: 1px solid {border}; border-radius: 12px; }}
#PreviewBox {{ background: {surface2}; border-radius: 10px; }}
#BottomBar {{ background: {surface}; border-top: 1px solid {border}; }}
QTabBar::tab {{ background: transparent; padding: 7px 12px; border: none; color: {muted};
               border-radius: 7px; margin: 2px; }}
QTabBar::tab:selected {{ background: {surface}; color: {accent}; font-weight: 600; }}
QTabWidget::pane {{ border: none; }}
#TabHolder QTabBar {{ background: {surface2}; border-radius: 9px; }}

QProgressBar {{ background: {bar_bg}; border: none; border-radius: 4px; height: 8px;
               text-align: center; color: transparent; }}
QProgressBar::chunk {{ background: {accent}; border-radius: 4px; }}
QProgressBar#Usage {{ max-height: 6px; border-radius: 3px; }}
QProgressBar#Usage::chunk {{ border-radius: 3px; }}

QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {border}; border-radius: 4px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: {faint}; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {border}; border-radius: 4px; min-width: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QScrollArea {{ background: transparent; border: none; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
QSplitter::handle {{ background: transparent; }}
QMenu {{ background: {surface}; border: 1px solid {border}; border-radius: 8px; padding: 5px; }}
QMenu::item {{ padding: 6px 22px 6px 10px; border-radius: 5px; }}
QMenu::item:selected {{ background: {accent_soft}; color: {text}; }}
QMenu::separator {{ height: 1px; background: {border}; margin: 4px 6px; }}
QMenu::section {{ color: {faint}; }}
QDialog {{ background: {bg}; }}
QPlainTextEdit, QTextBrowser {{ background: {surface2}; border: 1px solid {border}; border-radius: 8px;
    font-family: "JetBrains Mono", "Cascadia Mono", Consolas, "DejaVu Sans Mono", monospace; font-size: 12px; }}
#DropZone {{ border: 2px dashed {border}; border-radius: 14px; background: {surface}; }}
#DropZone[active="true"] {{ border-color: {accent}; background: {accent_soft}; }}
"""

CHECK_SVG = b"""<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'>
<path d='M3.5 8.5l3 3 6-7' fill='none' stroke='white' stroke-width='2.2'
stroke-linecap='round' stroke-linejoin='round'/></svg>"""


def _register_check_resource(color="#687389"):
    """Write small SVGs used by the style sheet to a temp folder (no .qrc build step)."""
    import os
    import tempfile
    d = os.path.join(tempfile.gettempdir(), "retriva-res")
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, "check.svg")
    if not os.path.exists(p):
        with open(p, "wb") as fh:
            fh.write(CHECK_SVG)
    with open(os.path.join(d, "dash.svg"), "w") as fh:
        fh.write("<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'><path d='M4 8h8' "
                 "stroke='white' stroke-width='2.2' stroke-linecap='round'/></svg>")
    for name, path in (("chev", "M3 6l5 5 5-5"), ("chevup", "M3 10l5-5 5 5")):
        with open(os.path.join(d, f"{name}-{color[1:]}.svg"), "w") as fh:
            fh.write(f"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'><path d='{path}' "
                     f"fill='none' stroke='{color}' stroke-width='1.8' stroke-linecap='round' "
                     "stroke-linejoin='round'/></svg>")
    return p


def apply(app, mode: str):
    global _current
    _current = resolve(mode)
    p = PALETTES[_current]
    check = _register_check_resource(p["muted"]).replace("\\", "/")
    base = os.path.dirname(check)
    qss = (QSS.format(**p).replace(":/check.svg", check)
           .replace(":/chev.svg", f"{base}/chev-{p['muted'][1:]}.svg")
           .replace(":/chevup.svg", f"{base}/chevup-{p['muted'][1:]}.svg")
           .replace(":/dash.svg", f"{base}/dash.svg"))
    app.setStyleSheet(qss)
    pal = app.palette()
    for role, key in ((QPalette.Window, "bg"), (QPalette.Base, "surface"),
                      (QPalette.AlternateBase, "surface2"), (QPalette.Text, "text"),
                      (QPalette.WindowText, "text"), (QPalette.Button, "surface"),
                      (QPalette.ButtonText, "text"), (QPalette.Highlight, "accent"),
                      (QPalette.HighlightedText, "accent_text"), (QPalette.PlaceholderText, "faint")):
        pal.setColor(role, QColor(p[key]))
    app.setPalette(pal)


def icon(name: str, color: str | None = None, color_key: str = "muted"):
    import qtawesome as qta
    return qta.icon("mdi6." + name, color=color or c(color_key))


CAT_ICON = {"Photo": ("file-image-outline", "#3D9BF5"), "Video": ("file-video-outline", "#8E5CF0"),
            "Audio": ("file-music-outline", "#F0835C"), "Document": ("file-document-outline", "#3D63F5"),
            "Archive": ("folder-zip-outline", "#E2A00B"), "Email": ("email-outline", "#16A3A3"),
            "Database": ("database-outline", "#5C7A99"), "Program": ("application-outline", "#6B778C"),
            "Other": ("file-outline", "#8A94A6")}


def cat_icon(cat: str):
    n, col = CAT_ICON.get(cat, CAT_ICON["Other"])
    return icon(n, col)
