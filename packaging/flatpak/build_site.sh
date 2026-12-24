#!/usr/bin/env bash
# Turn a .flatpak file into the signed update repository served by GitHub Pages.
#   build_site.sh <file.flatpak> <output folder>
# Needs the private key that belongs to signing-key.gpg in the GnuPG keyring.
# SITE_URL can be set to test with a local folder (file:///...).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
. "$HERE/site.conf"
BUNDLE="$1"; OUT="$2"
URL="${SITE_URL:-$SITE_URL_DEFAULT}"
GPGDIR="${GNUPGHOME:-$HOME/.gnupg}"
KEY=$(gpg --show-keys --with-colons "$HERE/signing-key.gpg" | awk -F: '/^fpr/ {print $10; exit}')

mkdir -p "$OUT/repo"
ostree_init() { [ -f "$OUT/repo/config" ] || printf '[core]\nrepo_version=1\nmode=archive-z2\n' > "$OUT/repo/config"; mkdir -p "$OUT/repo"/{objects,refs/heads,refs/remotes,refs/mirror,tmp,state,extensions}; }
ostree_init
flatpak build-import-bundle --gpg-sign="$KEY" --gpg-homedir="$GPGDIR" "$OUT/repo" "$BUNDLE"
flatpak build-update-repo --title="$APP_NAME" --default-branch="$BRANCH" --generate-static-deltas \
  --gpg-sign="$KEY" --gpg-homedir="$GPGDIR" "$OUT/repo"
rm -rf "$OUT/repo/tmp" "$OUT/repo/state"

cat > "$OUT/$REF_FILE" <<REF
[Flatpak Ref]
Title=$APP_NAME
Name=$APP_ID
Branch=$BRANCH
Url=$URL/repo/
SuggestRemoteName=$REMOTE
Homepage=$HOMEPAGE
IsRuntime=false
RuntimeRepo=https://dl.flathub.org/repo/flathub.flatpakrepo
GPGKey=$(base64 -w0 "$HERE/signing-key.gpg")
REF

cat > "$OUT/index.html" <<HTML
<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>$APP_NAME for Linux (Flatpak)</title>
<style>
  body { font: 1rem/1.6 system-ui, sans-serif; max-width: 42rem; margin: 3rem auto; padding: 0 1rem; color-scheme: light dark; }
  pre { padding: .8rem 1rem; border: 1px solid #8886; border-radius: 6px; overflow-x: auto; }
</style>
<h1>$APP_NAME</h1>
<p>Install the Flatpak, with updates from this site:</p>
<pre>flatpak install --user $URL/$REF_FILE</pre>
<p>Or <a href="$REF_FILE">download $REF_FILE</a> and open it with your software manager.</p>
<p>New versions then arrive with your other Flatpak updates, or with <code>flatpak update</code>.</p>
<p><a href="$HOMEPAGE">Project page on GitHub</a></p>
</html>
HTML
