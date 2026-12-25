#!/usr/bin/env bash
# Installs the .deb of out/ and starts it, then starts the AppImage, each on a virtual screen.
set -euo pipefail
cd "$(dirname "$0")/.."
(cd out && sha256sum -c ./*.sha256)
sudo apt-get install -yq ./out/Crew-Room.deb
chmod +x out/Crew-Room.AppImage

# The licence page of the app says that the licences of the libraries inside are there.
image=$PWD/out/Crew-Room.AppImage
(cd "$(mktemp -d)" && "$image" --appimage-extract 'usr/share/doc/*' >/dev/null && ls squashfs-root/usr/share/doc | wc -l \
  && ls squashfs-root/usr/share/doc/libwebkit2gtk-4.1-0/copyright squashfs-root/usr/share/doc/libgtk-3-0/copyright)

for app in /usr/bin/crew-room "$PWD/out/Crew-Room.AppImage"; do
  echo "== $app"
  # With a session bus, as on every desktop: without one GTK waits 25 seconds for it.
  # shellcheck disable=SC2016 # $1 is for the inner shell
  xvfb-run -a -s "-screen 0 1400x1000x24" dbus-run-session -- bash -c 'openbox & sleep 1; exec python3 smoke/smoke.py --shots "shots/$(basename "$1")" -- "$1"' _ "$app"
done
