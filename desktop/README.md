# The Crew Room as an app

One small app for every customer, made with [Tauri 2](https://v2.tauri.app). It asks for the
address of the Crew Room once, remembers it, and opens it in its own window. Everything a person
sees after that comes from the customer's own AWS, so a new release of the web app needs no new
app. There is no automatic update.

**The `.AppImage` gets old.** The other files use the browser engine of the system, which the system
keeps up to date. The `.AppImage` has its own inside, from the day it was built. Download it again with
each new release, or better take the `.deb` or install from the browser where that is possible.

| System | File in a release | Needs |
| --- | --- | --- |
| Mac | `Crew-Room.dmg` | macOS 13 or newer, Apple or Intel |
| Windows | `Crew-Room-Setup.exe` | Windows 10 or 11, 64-bit Intel or AMD. No administrator |
| Ubuntu, Debian | `Crew-Room.deb` | Ubuntu 22.04 or Debian 12, or newer, 64-bit Intel or AMD |
| Other Linux | `Crew-Room.AppImage` | as new as Ubuntu 22.04, 64-bit Intel or AMD |

Each has a `.sha256` file next to it.

## Installing

**The apps are not signed with an Apple or Windows certificate yet.** The computer therefore warns
the first time. Only continue with a file from the release page of this repository, and don't turn
any protection off. A company computer may not allow it at all: ask IT, or install the Crew Room
from the browser instead, which needs none of this.

**Mac** (steps from [Apple's guide](https://support.apple.com/guide/mac-help/mh40616/mac))

1. Open `Crew-Room.dmg` and drag Crew Room to Applications.
2. Open Crew Room from Applications. The Mac says that it can't check the app. Close that message
   without moving the app to the Trash.
3. Open the Apple menu, System Settings, Privacy & Security. Scroll down to Security and press
   **Open Anyway**. The button is there for about an hour after step 2.
4. Confirm, and enter your Mac password. From now on it opens like any other app.

**Windows** (see [Microsoft's page](https://learn.microsoft.com/windows/apps/package-and-deploy/smartscreen-reputation))

1. Open `Crew-Room-Setup.exe`.
2. If Windows shows "Windows protected your PC", press **More info**, then **Run anyway**.
3. Follow the installer.

Windows 11 with Smart App Control on can block an unsigned app, with no button to continue. Leave
it on and install the Crew Room from the browser.

**Ubuntu and Debian**: open `Crew-Room.deb` with the software app and press Install.

**Other Linux**: in the file's properties allow it to run as a program, then open it. If nothing
happens, the system lacks FUSE, which such files need.

## What the app does and does not do

- The address must be `https://`; only `http://localhost` is allowed too, for development. Before it
  opens a window, the app reads `/api/config` there to see that it is a Crew Room.
- The page from the internet can call nothing in the app (`src-tauri/capabilities/start.json`; the
  tests in `src/main.rs` and the smoke test try it). Links to other sites open in the browser.
- The browser name (user agent) gets ` CrewRoomApp/<version>` at the end.
- The web app keeps a sign-in for one browser tab. The app keeps a copy with its own data, so that a
  person stays signed in after closing it (`src/session.js`). Signing out removes it, and Cognito
  ends it after 7 days in any case (`refresh_token_validity` in `terraform/main/crew.tf`). Like a
  browser's own data, it is protected by the person's account on the computer and is not encrypted.
- **Change address** removes everything the app kept for the address before, also the sign-in. It
  does not end that sign-in at Cognito; **Sign out** does.
- The page can copy text after a press, but on Linux can't read what another program copied (the smoke
  test tries it). On a Mac and Windows the system decides about reading.
- On a Mac the app asks for the microphone when a person first uses their voice in Help
  (`src-tauri/Info.plist` and `src-tauri/Entitlements.plist`; macOS needs both). CI checks that they
  are in the app, but can't answer the question: try **Dictate** by hand after changing them.
- Larger and smaller text are in the menu, with the usual keys, and remembered (`src/size.rs`).
- Proxy settings of the system are used, but not a proxy script (PAC file) for the address check.

## Building

Only GitHub Actions builds the apps: `.github/workflows/desktop.yml` for pull requests that touch
this folder, and for every release, before the release is made. If one app can't be built, nothing
is published. On your own computer, with Rust, Node and `cargo-about`:

```bash
npm ci && ./prepare.sh          # icon, fonts and licences from the rest of the repository
npx tauri dev                   # or ./build.sh 0.0.0 for the installers
(cd src-tauri && cargo test)
```

`smoke/smoke.py` starts the built app against a pretend Crew Room: it types an address, looks at
what the page can reach, follows links, closes the app and starts it again.

## Signing

Without these secrets the apps are built unsigned and the log says so. Only the tag of a release on
`main` gets them, not a pull request or a dry run. **Signing has not been tried yet**, because there
are no certificates.

**Before you add them:** the build runs the code of many libraries, and they could read what is in its
environment. Make a GitHub environment that only tags `v*` may use, keep the secrets there and not in
the repository, and name it in the `build` job of `desktop.yml`. Best is a separate signing step after
the build.

| Secret | What |
| --- | --- |
| `APPLE_CERTIFICATE` | "Developer ID Application" certificate with its key, a `.p12` file as base64 |
| `APPLE_CERTIFICATE_PASSWORD` | Password of the `.p12` file |
| `APPLE_SIGNING_IDENTITY` | Name of the certificate, `Developer ID Application: … (TEAMID)` |
| `APPLE_API_ISSUER`, `APPLE_API_KEY` | Issuer ID and key ID of an App Store Connect API key, to notarize |
| `APPLE_API_KEY_P8` | The text of that key's `.p8` file |
| `AZURE_TENANT_ID`, `AZURE_CLIENT_ID`, `AZURE_CLIENT_SECRET` | An Azure app that may sign with Azure Artifact Signing |
| `AZURE_SIGNING_ENDPOINT` | The address for the account's region, `https://….codesigning.azure.net` |
| `AZURE_SIGNING_ACCOUNT`, `AZURE_SIGNING_PROFILE` | Name of the signing account and of the certificate profile |

Set all of a system's secrets or none. Once a release is signed, take the warnings out of
"Installing" above, of the guide and of the web app. A signed Windows app can still show the
SmartScreen warning until enough people have installed it.
