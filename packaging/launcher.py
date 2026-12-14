"""Entry point used by the frozen (PyInstaller) build."""
import sys

from retriva.app import main

if __name__ == "__main__":
    sys.exit(main())
