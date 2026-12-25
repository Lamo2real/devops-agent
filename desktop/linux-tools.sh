#!/usr/bin/env bash
# The programs that make the AppImage, in known versions with the checksums of linux-tools.sha256.
# Tauri would fetch them itself and check nothing, one of them from a release that keeps changing.
# It leaves a file alone that is in its folder already. The names are those of the Tauri version in
# package.json; build.sh stops when Tauri still fetches something, so look here after an update.
#
#     ./linux-tools.sh        prints the folder
set -euo pipefail
cd "$(dirname "$0")"
sums=$PWD/linux-tools.sha256
tools=${XDG_CACHE_HOME:-$HOME/.cache}/tauri
mkdir -p "$tools" && cd "$tools"

fetch() {
  mkdir -p "$(dirname "$1")"
  curl -fsSL --retry 3 -o "$1" "https://github.com/$2"
}
fetch AppRun-x86_64 tauri-apps/binary-releases/releases/download/apprun-old/AppRun-x86_64
fetch linuxdeploy-07333c6-x86_64/linuxdeploy-07333c6-x86_64.AppImage \
  tauri-apps/binary-releases/releases/download/linuxdeploy-07333c6/linuxdeploy-x86_64.AppImage
fetch linuxdeploy-plugin-appimage-x86_64/linuxdeploy-plugin-appimage.AppImage \
  linuxdeploy/linuxdeploy-plugin-appimage/releases/download/1-alpha-20250213-1/linuxdeploy-plugin-appimage-x86_64.AppImage
# The first part of every AppImage, which starts the rest.
fetch runtime-x86_64 AppImage/type2-runtime/releases/download/20251108/runtime-x86_64

sha256sum -c "$sums" >&2
chmod +x AppRun-x86_64 linuxdeploy-*/*.AppImage
echo "$tools"
