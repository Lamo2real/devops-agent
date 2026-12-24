#!/usr/bin/env bash
# Installs the .deb of out/ and starts it, then starts the AppImage, each on a virtual screen.
set -euo pipefail
cd "$(dirname "$0")/.."
(cd out && sha256sum -c ./*.sha256)
sudo apt-get install -yq ./out/Crew-Room.deb
chmod +x out/Crew-Room.AppImage
for app in /usr/bin/crew-room "$PWD/out/Crew-Room.AppImage"; do
  echo "== $app"
  # shellcheck disable=SC2016 # $@ is for the inner shell
  xvfb-run -a -s "-screen 0 1400x1000x24" bash -c 'openbox & sleep 1; exec python3 smoke/smoke.py --shots "shots/$(basename "$1")" -- "$1"' _ "$app"
done
