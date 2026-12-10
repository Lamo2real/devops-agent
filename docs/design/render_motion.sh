#!/usr/bin/env bash
# Render room-dimensions-motion.html to room-dimensions-motion.mp4 (1920x1080, 30 fps).
# Needs ffmpeg and a headless Chrome; set CHROME to its binary if it is not found.
#
#   docs/design/render_motion.sh
set -euo pipefail
cd "$(dirname "$0")"
FPS="${FPS:-30}"
SECONDS_TOTAL="${SECONDS_TOTAL:-10.4}"   # 9.35 s film + 1 s hold
CHROME="${CHROME:-$(ls -d "$HOME"/Library/Caches/ms-playwright/chromium_headless_shell-*/*/chrome-headless-shell 2>/dev/null | tail -1)}"
[[ -x "$CHROME" ]] || { echo "set CHROME to a headless Chrome binary" >&2; exit 1; }
command -v ffmpeg >/dev/null || { echo "ffmpeg is needed" >&2; exit 1; }

frames="$(mktemp -d)"
port=8799
python3 -m http.server "$port" --bind 127.0.0.1 >/dev/null 2>&1 & server=$!
trap 'kill $server 2>/dev/null; rm -rf "$frames"' EXIT
sleep 1

count="$(python3 -c "print(round($SECONDS_TOTAL * $FPS))")"
shot() {
  local i="$1" t
  t="$(python3 -c "print($i / $FPS)")"
  "$CHROME" --headless --hide-scrollbars --force-device-scale-factor=1 --window-size=1920,1080 \
    --screenshot="$frames/$(printf %05d "$i").png" "http://127.0.0.1:$port/room-dimensions-motion.html?t=$t" >/dev/null 2>&1
}
for ((i = 0; i < count; i++)); do
  shot "$i" &
  (( (i + 1) % 8 == 0 )) && wait
done
wait
ffmpeg -loglevel error -y -framerate "$FPS" -i "$frames/%05d.png" -c:v libx264 -pix_fmt yuv420p -crf 18 \
  -movflags +faststart room-dimensions-motion.mp4
echo "wrote room-dimensions-motion.mp4 ($count frames)"
