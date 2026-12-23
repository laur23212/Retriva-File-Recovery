# Privacy

Retriva is built to be trustworthy software you can run on a disk full of private data.

* **No account or login.** Every feature is available without signing in.
* **No telemetry, analytics, crash reporting, ads or tracking** of any kind.
* **Works completely offline.** Scanning, previewing, recovery, imaging and repair never use the network.
* **Read-only scanning.** Retriva never writes to the drive or image it scans.
* **Local data only.** Settings and saved scans stay on your computer:
  * Windows: `%APPDATA%\retriva\settings.json`, `%LOCALAPPDATA%\retriva\sessions\`
  * Linux: `~/.config/retriva/settings.json`, `~/.local/share/retriva/sessions/`
  * Previews of files are written to your system temp folder (`retriva-preview`).

## The only online feature: optional update checks

* **Off by default.** You are asked once on first launch; change it any time in *Settings → Updates*.
* When enabled, Retriva makes **one HTTPS request at most once a day** to the public GitHub API:
  `GET https://api.github.com/repos/<owner>/retriva/releases/latest`
  with a generic `User-Agent: Retriva-Updater` header. No version, OS, hardware, user or file information is sent, and no cookies are used.
* Downloads only happen if you click *Download & install* (or enable automatic install), come only from the project's GitHub Releases, and are **verified against the SHA-256 checksums** published with the release before installation.
* If the network is unavailable, the check silently does nothing.

You can audit all of this in [`retriva/core/updater.py`](retriva/core/updater.py). It is the only module that opens a network connection.

## Phones

If the `adb` program is installed, Retriva uses it to list and read an Android phone over the USB cable. `adb` runs its own small helper on this computer (`localhost` only). Nothing is sent to the internet, and nothing is written to the phone.
