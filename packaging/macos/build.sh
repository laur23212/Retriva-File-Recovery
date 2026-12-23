#!/usr/bin/env bash
# Build Retriva-<ver>-macos-<arch>.dmg on a Mac. Usage: build.sh arm64|x64
set -euo pipefail
cd "$(dirname "$0")/../.."
VER=$(python3 -c "import retriva; print(retriva.__version__)")
python3 -m pip install -q -r requirements.txt pyinstaller
mkdir -p build
python3 -c "from PIL import Image; Image.open('assets/retriva.png').convert('RGBA').resize((1024, 1024), Image.LANCZOS).save('build/retriva.icns')"
python3 -m PyInstaller packaging/retriva.spec --noconfirm --distpath dist --workpath build
rm -rf build/dmg; mkdir build/dmg
cp -R dist/Retriva.app build/dmg/
ln -s /Applications build/dmg/Applications
for i in 1 2 3; do   # "Resource busy" happens now and then
  hdiutil create -volname "Retriva" -srcfolder build/dmg -ov -format UDZO "dist/Retriva-$VER-macos-$1.dmg" && break
  sleep 5
done
test -f "dist/Retriva-$VER-macos-$1.dmg"
