# PyInstaller spec - build with:  pyinstaller packaging/retriva.spec --noconfirm
import os
import sys

from PyInstaller.utils.hooks import collect_data_files

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

a = Analysis(
    [os.path.join(ROOT, "packaging", "launcher.py")],
    pathex=[ROOT],
    datas=collect_data_files("qtawesome") + [(os.path.join(ROOT, "assets"), "assets")],
    hiddenimports=(["jeepney", "jeepney.io.blocking"] if sys.platform == "linux" else []) +
                  ["PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets", "PySide6.QtSvg"],
    excludes=["tkinter", "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets",
              "PySide6.Qt3DCore", "PySide6.QtQuick3D", "PySide6.QtCharts",
              "PySide6.QtDataVisualization", "PySide6.QtPdf", "PySide6.QtDesigner",
              "matplotlib", "scipy", "pandas"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="Retriva",
    console=False,
    icon=os.path.join(ROOT, "assets", "retriva.ico") if IS_WIN else None,
    # Raw disk access needs administrator rights on Windows.
    uac_admin=IS_WIN,
    version=None,
)
coll = COLLECT(exe, a.binaries, a.datas, name="Retriva")
if IS_MAC:
    sys.path.insert(0, ROOT)
    import retriva
    app = BUNDLE(coll, name="Retriva.app", icon=os.path.join(ROOT, "build", "retriva.icns"),
                 bundle_identifier="io.github.laur23212.Retriva", version=retriva.__version__,
                 info_plist={"NSHighResolutionCapable": True,
                             "CFBundleDisplayName": "Retriva File Recovery",
                             "NSRemovableVolumesUsageDescription":
                                 "Retriva reads the drive you choose to look for deleted files."})
