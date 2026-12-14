#!/usr/bin/env bash
# Build Retriva-<ver>-linux-x64.AppImage (run from the repo root on an older distro,
# e.g. Ubuntu 22.04, so the AppImage works on as many systems as possible).
set -euo pipefail
cd "$(dirname "$0")/../.."
VER=$(python3 -c "import retriva; print(retriva.__version__)")
python3 -m pip install -q -r requirements.txt pyinstaller ${PIP_EXTRA:-}
python3 -m PyInstaller packaging/retriva.spec --noconfirm --distpath dist --workpath build
APPDIR=build/AppDir
rm -rf "$APPDIR"; mkdir -p "$APPDIR/usr/bin" "$APPDIR/usr/share/icons/hicolor/512x512/apps"
cp -r dist/Retriva "$APPDIR/usr/bin/"
cp packaging/linux/AppRun "$APPDIR/AppRun"; chmod +x "$APPDIR/AppRun"
cp packaging/linux/retriva.desktop "$APPDIR/retriva.desktop"
cp assets/retriva.png "$APPDIR/retriva.png"
cp assets/retriva.png "$APPDIR/usr/share/icons/hicolor/512x512/apps/retriva.png"
if [ ! -x build/appimagetool ]; then
  curl -L -o build/appimagetool https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage
  chmod +x build/appimagetool
fi
ARCH=x86_64 build/appimagetool --appimage-extract-and-run "$APPDIR" "dist/Retriva-$VER-linux-x64.AppImage"
echo "Built dist/Retriva-$VER-linux-x64.AppImage"
