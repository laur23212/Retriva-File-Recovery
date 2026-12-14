# Local Windows build: portable folder + installer.
# Requires: Python 3.11+, Inno Setup 6 (iscc on PATH) for the installer.
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..\..")
$ver = (python -c "import retriva; print(retriva.__version__)").Trim()
python -m pip install -r requirements.txt pyinstaller
python -m PyInstaller packaging/retriva.spec --noconfirm --distpath dist --workpath build
# Optional: bundle FFmpeg (LGPL build) for video repair
if (-not (Test-Path dist\Retriva\ffmpeg\ffmpeg.exe)) {
  $url = "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-lgpl.zip"
  Invoke-WebRequest $url -OutFile build\ffmpeg.zip
  Expand-Archive build\ffmpeg.zip build\ffmpeg -Force
  New-Item -ItemType Directory -Force dist\Retriva\ffmpeg | Out-Null
  Get-ChildItem build\ffmpeg -Recurse -Include ffmpeg.exe,ffprobe.exe,LICENSE.txt | Copy-Item -Destination dist\Retriva\ffmpeg
}
Compress-Archive -Path dist\Retriva -DestinationPath "dist\Retriva-$ver-windows-x64-portable.zip" -Force
iscc /DAppVersion=$ver packaging\windows\retriva.iss
Write-Host "Done: dist\Retriva-Setup-$ver-windows-x64.exe and portable zip"
