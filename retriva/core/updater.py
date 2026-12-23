"""Optional update checker / installer.

Privacy:
  * Disabled until the user explicitly enables it (first-run prompt or Settings).
  * The only request made is an anonymous HTTPS GET to the public GitHub
    Releases API of the project repository (config.GITHUB_REPO). No IDs,
    no system information, no cookies - just a generic User-Agent.
  * Downloads are verified against the SHA-256 checksums published with the
    release (SHA256SUMS.txt) before anything is installed.
  * Retriva works fully offline; a failed check is silent.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.request
from dataclasses import dataclass

from .. import __version__
from ..config import GITHUB_REPO, settings

IS_WIN = sys.platform == "win32"
API = "https://api.github.com/repos/{repo}/releases/latest"
UA = "Retriva-Updater"     # deliberately generic: no version/OS/user identifiers


@dataclass
class UpdateInfo:
    version: str
    notes: str
    page_url: str
    asset_name: str = ""
    asset_url: str = ""
    sums_url: str = ""


def _ver(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3]) or (0,)


def _get(url: str, timeout=15) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA,
                                               "Accept": "application/vnd.github+json"})
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
        return r.read()


def install_kind() -> str:
    """How Retriva is installed: 'appimage', 'win-installer', 'win-portable', 'mac', 'flatpak' or 'source'."""
    if os.environ.get("FLATPAK_ID"):
        return "flatpak"          # has no internet access; updated by installing a new file
    if os.environ.get("APPIMAGE"):
        return "appimage"
    if getattr(sys, "frozen", False) and IS_WIN:
        exe_dir = os.path.dirname(sys.executable)
        return "win-installer" if os.path.exists(os.path.join(exe_dir, "unins000.exe")) \
            else "win-portable"
    if getattr(sys, "frozen", False) and sys.platform == "darwin":
        return "mac"              # shown as a link to the download page
    return "source"


def _asset_pattern() -> str | None:
    k = install_kind()
    arch = "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x64"
    return {"appimage": rf"Retriva-.*-linux-{arch}\.AppImage$",
            "win-installer": rf"Retriva-Setup-.*-windows-{arch}\.exe$",
            "win-portable": rf"Retriva-.*-windows-{arch}-portable\.zip$"}.get(k)


def check(force=False) -> UpdateInfo | None:
    """Return UpdateInfo if a newer release exists. Never raises."""
    st = settings()
    if not force and not st.check_for_updates:
        return None
    if "YOUR-GITHUB-USER" in GITHUB_REPO:
        return None
    try:
        data = json.loads(_get(API.format(repo=GITHUB_REPO)))
    except Exception:
        return None
    st.last_update_check = time.time()
    st.save()
    tag = data.get("tag_name", "")
    if not tag or _ver(tag) <= _ver(__version__) or data.get("draft") or data.get("prerelease"):
        return None
    if not force and tag == st.skipped_version:
        return None
    info = UpdateInfo(version=tag.lstrip("v"), notes=data.get("body") or "",
                      page_url=data.get("html_url") or f"https://github.com/{GITHUB_REPO}/releases")
    pat = _asset_pattern()
    for a in data.get("assets", []):
        n = a.get("name", "")
        if n == "SHA256SUMS.txt":
            info.sums_url = a.get("browser_download_url", "")
        elif pat and re.search(pat, n):
            info.asset_name, info.asset_url = n, a.get("browser_download_url", "")
    return info


def due() -> bool:
    st = settings()
    return install_kind() != "flatpak" and bool(st.check_for_updates) and time.time() - st.last_update_check > 20 * 3600


def download(info: UpdateInfo, progress=None, cancelled=None) -> str:
    """Download and verify the release asset. Returns the local file path."""
    if not info.asset_url or not info.sums_url:
        raise RuntimeError("This release has no package for your system.")
    sums = _get(info.sums_url).decode("utf-8", "ignore")
    expected = None
    for line in sums.splitlines():
        parts = line.strip().split()
        if len(parts) == 2 and parts[1].lstrip("*") == info.asset_name:
            expected = parts[0].lower()
    if not expected:
        raise RuntimeError("Release checksum missing - update not installed.")
    dest = os.path.join(tempfile.gettempdir(), info.asset_name)
    req = urllib.request.Request(info.asset_url, headers={"User-Agent": UA})
    h = hashlib.sha256()
    with urllib.request.urlopen(req, timeout=30, context=ssl.create_default_context()) as r, \
            open(dest + ".part", "wb") as fh:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            if cancelled and cancelled():
                raise RuntimeError("Cancelled")
            b = r.read(1 << 16)
            if not b:
                break
            fh.write(b)
            h.update(b)
            done += len(b)
            if progress:
                progress(done, total)
    if h.hexdigest() != expected:
        os.remove(dest + ".part")
        raise RuntimeError("Downloaded file failed verification - update not installed.")
    os.replace(dest + ".part", dest)
    return dest


def apply(path: str) -> bool:
    """Install a downloaded update and restart. The caller should quit Retriva
    right after this returns True."""
    k = install_kind()
    if k == "win-installer":
        subprocess.Popen([path, "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART"],
                         creationflags=0x00000008)          # DETACHED_PROCESS
        return True
    if k == "win-portable":
        app_dir = os.path.dirname(sys.executable)
        script = os.path.join(tempfile.gettempdir(), "retriva-update.ps1")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write(f"""
Wait-Process -Id {os.getpid()} -ErrorAction SilentlyContinue
$tmp = Join-Path $env:TEMP 'retriva-update'
Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
Expand-Archive -Path '{path}' -DestinationPath $tmp -Force
$inner = Get-ChildItem $tmp | Select-Object -First 1
Copy-Item -Path (Join-Path $inner.FullName '*') -Destination '{app_dir}' -Recurse -Force
Start-Process '{sys.executable}'
""")
        subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script],
                         creationflags=0x08000000)
        return True
    if k == "appimage":
        target = os.environ["APPIMAGE"]
        os.chmod(path, 0o755)
        try:
            os.replace(path, target)
        except OSError:
            import shutil
            shutil.copy2(path, target + ".new")
            os.replace(target + ".new", target)
        subprocess.Popen([target], start_new_session=True)
        return True
    return False
