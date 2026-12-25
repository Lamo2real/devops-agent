#!/usr/bin/env bash
# Builds the installers of this computer's system into desktop/out, under the names people download.
#
#     ./build.sh 1.2.3
#
# Signs them when the signing secrets are in the environment (README.md), and says so when not.
set -euo pipefail
cd "$(dirname "$0")"
version=${1:?the version, like 1.2.3}
[[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "not a version: $version" >&2; exit 1; }
config=$(printf '{"version":"%s"}' "$version")
target=src-tauri/target
rm -rf out && mkdir out

unsigned() { echo "::notice::$1 is NOT signed: the signing secrets are not set (desktop/README.md)"; }

case $(uname -s) in
  Darwin)
    if [ -n "${APPLE_CERTIFICATE:-}" ]; then
      key=$(mktemp -d)/key.p8
      trap 'rm -f "$key"' EXIT
      printf '%s' "$APPLE_API_KEY_P8" > "$key"
      export APPLE_API_KEY_PATH=$key
    else
      # Empty is not the same as not set for the Tauri command line.
      unset APPLE_CERTIFICATE APPLE_CERTIFICATE_PASSWORD APPLE_SIGNING_IDENTITY APPLE_API_ISSUER APPLE_API_KEY
      unsigned Crew-Room.dmg
    fi
    unset APPLE_API_KEY_P8
    npx tauri build --target universal-apple-darwin --bundles app,dmg --config "$config" -- --locked
    cp "$target"/universal-apple-darwin/release/bundle/dmg/*.dmg out/Crew-Room.dmg
    ;;
  Linux)
    tools=$(./linux-tools.sh)
    export LDAI_RUNTIME_FILE=$tools/runtime-x86_64
    log=$(mktemp)
    npx tauri build --bundles appimage,deb --config "$config" -- --locked 2>&1 | tee "$log"
    if grep -F 'Downloading https://' "$log"; then
      echo "Tauri fetched a tool without a checksum: add it to linux-tools.sh" >&2
      exit 1
    fi
    cp "$target"/release/bundle/appimage/*.AppImage out/Crew-Room.AppImage
    # The commit that the known runtime names is in the file too: it was really used.
    grep -aqF "$(grep -aoE 'type2-runtime/commit/[0-9a-f]+' "$LDAI_RUNTIME_FILE")" out/Crew-Room.AppImage
    cp "$target"/release/bundle/deb/*.deb out/Crew-Room.deb
    ;;
  MINGW* | MSYS*)
    signing=()
    if [ -n "${AZURE_CLIENT_SECRET:-}" ]; then
      pwsh -NoProfile -Command 'Install-Module ArtifactSigning -RequiredVersion 0.1.24 -Scope CurrentUser -Force'
      script=$(cygpath -m "$PWD/sign-windows.ps1")
      signing=(--config "{\"bundle\":{\"windows\":{\"signCommand\":{\"cmd\":\"pwsh\",\"args\":[\"-NoProfile\",\"-File\",\"$script\",\"%1\"]}}}}")
    else
      unsigned Crew-Room-Setup.exe
    fi
    npx tauri build --bundles nsis --config "$config" "${signing[@]}" -- --locked
    cp "$target"/release/bundle/nsis/*-setup.exe out/Crew-Room-Setup.exe
    ;;
  *) echo "no installers for $(uname -s)" >&2; exit 1 ;;
esac

cd out
for file in *; do
  if command -v sha256sum >/dev/null; then sha256sum "$file"; else shasum -a 256 "$file"; fi | sed 's/ \*/  /' > "$file.sha256"
done
cat ./*.sha256
