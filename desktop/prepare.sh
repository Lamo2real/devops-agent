#!/usr/bin/env bash
# Fills in the files the app shares with the rest of the repository: icon, fonts and licences.
# Needs npm (npm ci), cargo, and cargo-about on the PATH.
set -euo pipefail
cd "$(dirname "$0")"
web=../src/devops_agent_lambdas/crew/web

mkdir -p ui/fonts
cp "$web"/fonts/{inter-latin.woff2,silkscreen-700-latin.woff2} ui/fonts/
cp "$web/icons/logo.svg" ui/logo.svg
npx tauri icon ui/logo.svg --output src-tauri/icons

(cd src-tauri && cargo about generate --locked --fail about.hbs) > ui/licences.html
{
  for font in Inter Silkscreen; do
    printf '<h3>%s</h3>\n<pre>' "$font"
    sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' "$web/fonts/OFL-$font.txt"
    echo '</pre>'
  done
  echo '</body></html>'
} >> ui/licences.html
