#!/usr/bin/env bash
# Install the built Flatpak and recover files from a freshly formatted drive (a loop device),
# as a normal user: the drive is handed over by UDisks2, not opened as root.
set -euo pipefail
cd "$(dirname "$0")/../.."
ID=io.github.laur23212.Retriva
flatpak install --user -y --noninteractive dist/*.flatpak
echo "tools inside:"; flatpak run --command=sh $ID -c 'which ffmpeg ffprobe || echo "no ffmpeg"'
# stand-in for typing the password
echo 'polkit.addRule(function(a, s) { if (a.id.indexOf("org.freedesktop.udisks2.open-device") == 0) return polkit.Result.YES; });' |
  sudo tee /etc/polkit-1/rules.d/00-test.rules >/dev/null
sudo systemctl restart polkit udisks2
T=$HOME/retriva-test; rm -rf "$T"; mkdir -p "$T/in"
python3 - "$T/in" <<'P'
import io, random, sys
from PIL import Image
for i in range(40):
    Image.frombytes("RGB", (200, 150), random.Random(i).randbytes(90000)).save(f"{sys.argv[1]}/Holiday {i:02}.jpg", "JPEG")
P
truncate -s 400M "$T/usb.img"
mkfs.vfat -F 32 -s 8 "$T/usb.img" >/dev/null
export MTOOLS_SKIP_CHECK=1
mmd -i "$T/usb.img" ::DCIM; mcopy -i "$T/usb.img" "$T"/in/*.jpg ::DCIM/
mkfs.vfat -F 32 -s 8 "$T/usb.img" >/dev/null           # quick format
LOOP=$(sudo losetup -f --show "$T/usb.img"); sudo udevadm settle; sleep 2
test ! -r "$LOOP" && echo "normal user cannot open $LOOP directly"
flatpak run $ID list | tee "$T/list.txt"; grep -q "$LOOP" "$T/list.txt"
flatpak run $ID scan "$LOOP" --out "$T/out"
n=0; for f in "$T"/in/*.jpg; do
  g=$(find "$T/out" -name "$(basename "$f")" | head -1); [ -n "$g" ] && cmp -s "$f" "$g" && n=$((n+1)); done
echo "recovered with name, byte-identical: $n/40"; test $n -eq 40
python3 tests/test_packaged.py flatpak run $ID        # FFmpeg inside the Flatpak works
# the window opens and stays open
timeout 25 xvfb-run -a flatpak run $ID && r=0 || r=$?; test $r -eq 124 && echo "window OK"
