"""Render the main screens offscreen to PNGs (for docs / visual checks).

  QT_QPA_PLATFORM=offscreen python tests/screenshot_ui.py demo.img out_dir
"""
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["XDG_CONFIG_HOME"] = tempfile.mkdtemp()   # never touch the real settings
os.environ["XDG_DATA_HOME"] = tempfile.mkdtemp()

from retriva.config import settings  # noqa

st = settings()
st.check_for_updates = False
st.save()

from PySide6.QtGui import QFont  # noqa
from PySide6.QtWidgets import QApplication  # noqa

from retriva.core.scanner import ScanTarget  # noqa
from retriva.ui import theme  # noqa
from retriva.ui.main_window import MainWindow  # noqa

image, out = sys.argv[1], sys.argv[2]
os.makedirs(out, exist_ok=True)
app = QApplication([])
app.setStyle("Fusion")
f = QFont()
f.setFamilies(["Inter", "DejaVu Sans"])
f.setPointSizeF(10)
app.setFont(f)
theme.apply(app, sys.argv[3] if len(sys.argv) > 3 else "light")
w = MainWindow()
w.resize(1400, 860)
w.show()


def pump(sec):
    end = time.time() + sec
    while time.time() < end:
        app.processEvents()
        time.sleep(0.02)


def shot(name):
    pump(0.4)
    w.grab().save(os.path.join(out, name + ".png"))
    print("saved", name)


pump(1.5)
mode = theme.current()
shot(f"{mode}-home")
w.go("media"); shot(f"{mode}-media")
w.go("vrepair"); shot(f"{mode}-video-repair")
w.go("prepair"); shot(f"{mode}-photo-repair")
w.go("frepair"); shot(f"{mode}-document-repair")
w.go("images"); shot(f"{mode}-disk-images")
w.go("settings"); shot(f"{mode}-settings")
w.start_scan(ScanTarget(kind="image", title="SD_CARD (demo.img)", raw_path=image))
pump(0.8)
shot(f"{mode}-scanning")
while w.results.scanning():
    pump(0.2)
pump(1.0)
r = w.results
r.model.set_checked([x for x in r.model.all if x.ext == "jpg"][:6], True)
r.table.selectRow(2)
shot(f"{mode}-results-list")
r.btn_grid.click()
r.tabs.setCurrentIndex(1)
pump(2.5)
r.grid.setCurrentIndex(r.model.index(1, 0))
pump(1.5)
shot(f"{mode}-results-grid")
r.search.setText("photos from spring 2024 larger than 17 kb")
pump(1.0)
shot(f"{mode}-smart-search")
