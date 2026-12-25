#!/usr/bin/env bash
# Build Retriva-<ver>-linux-x64.flatpak from dist/Retriva (made by build_appimage.sh).
set -euo pipefail
cd "$(dirname "$0")/../.."
VER=$(python3 -c "import retriva; print(retriva.__version__)")
ID=io.github.laur23212.Retriva
[ -d dist/Retriva ] || tar -C dist -xf dist/retriva-linux.tar
F=packaging/flatpak/files; mkdir -p $F
python3 -c "import PIL" 2>/dev/null || python3 -m pip install -q --break-system-packages Pillow
python3 -c "from PIL import Image; Image.open('assets/retriva.png').resize((256, 256), Image.LANCZOS).save('$F/retriva-256.png')"
sed -e "s/^Icon=.*/Icon=$ID/" packaging/linux/retriva.desktop > $F/$ID.desktop
sed -e "s/@VERSION@/$VER/" -e "s/@DATE@/$(date +%F)/" packaging/flatpak/$ID.metainfo.xml > $F/$ID.metainfo.xml
flatpak remote-add --user --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo
flatpak-builder --user --install-deps-from=flathub --disable-rofiles-fuse --force-clean \
  --repo=build/flatpak-repo build/flatpak packaging/flatpak/$ID.yml
# No --gpg-keys here: a bundle file cannot carry a signature, so Flatpak would refuse to install
# it. Updates come from the signed repository (Retriva.flatpakref, see build_site.sh).
flatpak build-bundle --runtime-repo=https://dl.flathub.org/repo/flathub.flatpakrepo \
  build/flatpak-repo "dist/Retriva-$VER-linux-x64.flatpak" $ID
