"""Application settings.

Settings are a small JSON file in the user's config directory. Nothing in here
is ever transmitted anywhere. The only network feature in Retriva is the
optional update check (see core/updater.py), which is controlled by
``check_for_updates`` and asked about on first launch.
"""
from __future__ import annotations

import json
import os
import sys
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import APP_ID

# Change this to your GitHub "owner/repo" after creating the repository.
# It is the only remote location Retriva ever contacts, and only when the user
# has enabled update checks.
GITHUB_REPO = "laur23212/RestoreX-File-Recovery"


def config_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    # When elevated with sudo/pkexec keep using the invoking user's config.
    for var in ("SUDO_USER", "PKEXEC_UID"):
        if sys.platform != "win32" and os.environ.get(var) and os.geteuid() == 0:
            try:
                import pwd
                v = os.environ[var]
                home = pwd.getpwuid(int(v)).pw_dir if v.isdigit() else pwd.getpwnam(v).pw_dir
                base = Path(home) / ".config"
            except Exception:
                pass
            break
    d = base / APP_ID
    d.mkdir(parents=True, exist_ok=True)
    return d


def data_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        d = base / APP_ID
    else:
        d = config_dir().parent.parent / ".local" / "share" / APP_ID
        xdg = os.environ.get("XDG_DATA_HOME")
        if xdg and not os.environ.get("SUDO_USER"):
            d = Path(xdg) / APP_ID
    d.mkdir(parents=True, exist_ok=True)
    return d


def sessions_dir() -> Path:
    d = data_dir() / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    return d


@dataclass
class Settings:
    theme: str = "system"                 # system | light | dark
    language: str = "en"
    # Updates. None = user has not been asked yet (first-run dialog).
    check_for_updates: bool | None = None
    auto_download_updates: bool = False
    skipped_version: str = ""
    last_update_check: float = 0.0
    # Scanning
    deep_scan: bool = True
    align_carving_to_sectors: bool = True
    read_retries: int = 2
    carve_types: list[str] = field(default_factory=list)   # empty = all
    show_existing_trash_items: bool = True
    # Recovery
    keep_folder_structure: bool = True
    last_recover_dir: str = ""

    _lock = threading.Lock()

    @classmethod
    def path(cls) -> Path:
        return config_dir() / "settings.json"

    @classmethod
    def load(cls) -> "Settings":
        s = cls()
        try:
            data = json.loads(cls.path().read_text(encoding="utf-8"))
            for k, v in data.items():
                if k in s.__dataclass_fields__ and not k.startswith("_"):
                    setattr(s, k, v)
        except FileNotFoundError:
            pass
        except Exception:
            pass
        return s

    def save(self) -> None:
        with self._lock:
            data = {k: v for k, v in asdict(self).items() if not k.startswith("_")}
            tmp = self.path().with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
            os.replace(tmp, self.path())


_settings: Settings | None = None


def settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings.load()
    return _settings
