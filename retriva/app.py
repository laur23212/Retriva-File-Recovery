"""GUI entry point."""
from __future__ import annotations

import os
import sys


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("cli", "scan", "list", "image", "repair", "--help-cli"):
        if sys.platform == "win32" and getattr(sys, "frozen", False):
            # The packaged .exe is a windowed app: attach to the calling terminal for output.
            try:
                import ctypes
                if ctypes.windll.kernel32.AttachConsole(-1):
                    sys.stdout = open("CONOUT$", "w", buffering=1)
                    sys.stderr = open("CONOUT$", "w", buffering=1)
            except Exception:
                pass
        from .cli import main as cli_main
        return cli_main(argv[1:] if argv[0] == "cli" else argv)

    if sys.platform == "win32":
        try:   # proper taskbar icon & DPI awareness
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Retriva.Recovery")
        except Exception:
            pass
    os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")
    from .config import settings as _settings
    scale = _settings().ui_scale
    if scale and abs(scale - 1.0) > 0.01:
        os.environ["QT_SCALE_FACTOR"] = f"{scale:.2f}"
    from PySide6.QtWidgets import QApplication

    from . import APP_NAME
    from .config import settings
    from .ui import theme
    from .ui.main_window import MainWindow
    from .ui.widgets import app_icon

    app = QApplication(sys.argv[:1])
    app.setApplicationName(APP_NAME)
    from . import DISPLAY_NAME
    app.setApplicationDisplayName(DISPLAY_NAME)
    app.setDesktopFileName(os.environ.get("FLATPAK_ID") or "retriva")
    app.setOrganizationName(APP_NAME)
    app.setWindowIcon(app_icon())
    app.setStyle("Fusion")
    from PySide6.QtGui import QFont
    f = QFont()
    f.setFamilies([".AppleSystemUIFont"] if sys.platform == "darwin" else ["Segoe UI Variable Text", "Segoe UI", "Inter", "Cantarell", "Noto Sans",
                   "Ubuntu", "DejaVu Sans"])
    f.setPointSizeF({"win32": 9.5, "darwin": 13}.get(sys.platform, 10))
    app.setFont(f)
    theme.apply(app, settings().theme)
    w = MainWindow()
    w.show()
    # "Scan with Retriva" from the file manager's context menu
    if "--scan-folder" in argv:
        i = argv.index("--scan-folder")
        if i + 1 < len(argv):
            from .ui.pages import folder_target
            w.start_scan(folder_target(argv[i + 1]))
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
