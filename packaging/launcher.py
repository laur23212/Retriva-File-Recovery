"""Entry point used by the frozen (PyInstaller) build."""
import os
import sys

if sys.platform.startswith("linux"):
    # The app starts with a library path that points to its own copies. Programs of the system
    # (FFmpeg, adb, pkexec...) must not get those: they are often older and then do not start.
    # Libraries of this process are not affected, the loader has read the path already.
    old = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
    if old:
        os.environ["LD_LIBRARY_PATH"] = old
    else:
        os.environ.pop("LD_LIBRARY_PATH", None)

from retriva.app import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
