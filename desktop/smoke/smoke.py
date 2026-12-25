#!/usr/bin/env python3
"""Starts the built app against a small pretend crew room and checks what arrives there.

    python3 smoke.py --shots <folder> -- <the app and its arguments>

Needs a desktop with nothing else in front: CI runs it on macOS, Windows and Linux (under Xvfb,
with openbox and xdotool). Only the Python standard library is used. It removes the app's saved
address first, so don't run it on a computer where you use the app.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

APP_ID = "app.crewroom.desktop"
MAC, WINDOWS = sys.platform == "darwin", sys.platform == "win32"
if WINDOWS:
    HOME = Path(os.environ["APPDATA"])
elif MAC:
    HOME = Path.home() / "Library/Application Support"
else:
    HOME = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
SAVED = HOME / APP_ID / "address.txt"

# What the pretend crew room does in the window, one step after the other.
PAGE_JS = """
const say = (what, value) => fetch("/report", { method: "POST", body: JSON.stringify({ what, value }) });
const wait = (ms) => new Promise((done) => setTimeout(done, ms));
// Waits for the test to press Enter on it: browsers open windows only after a real press.
const press = async (name, tag, attrs) => {
  const it = Object.assign(document.createElement(tag), { textContent: name, ...attrs });
  document.body.append(it);
  it.focus();
  const pressed = new Promise((done) => it.addEventListener("click", done, { once: true }));
  await say(`press ${name}`, true);
  await pressed;
  await wait(1500);
};
const blank = { target: "_blank", rel: "noopener noreferrer" };
const outside = document.documentElement.dataset.outside;

addEventListener("resize", () => say("width", innerWidth));
await say("width", innerWidth);

if (location.pathname === "/second") {
  await say("second page", navigator.userAgent);
} else {
  await say("agent", navigator.userAgent);
  const kept = sessionStorage.getItem("crew.refresh");
  await say("kept", [kept, localStorage.getItem("crew.sound")]);
  sessionStorage.setItem("crew.refresh", "token-1");
  localStorage.setItem("crew.sound", "off");

  const reached = [];
  const tauri = window.__TAURI_INTERNALS__;
  for (const cmd of ["start_view", "open_room", "plugin:event|listen", "plugin:window|close", "plugin:app|version", "plugin:webview|create_webview_window"]) {
    const args = { address: "http://localhost:1", agent: "x", event: "x", target: { kind: "Any" }, handler: 1, label: "start" };
    try {
      if (!tauri) throw new Error("no way in");
      await Promise.race([tauri.invoke(cmd, args), wait(3000).then(() => { throw new Error("no answer"); })]);
      reached.push(cmd);
    } catch { /* refused, as it must be */ }
  }
  await say("commands", reached);

  if (!kept) {
    let copied;
    await press("copy", "button", { onclick: () => { copied = navigator.clipboard.writeText("copied in the crew room").then(() => "ok", String); } });
    await say("copied", await copied);
    // Elsewhere the system asks the person first, with a button this test would have to press.
    if (navigator.platform.startsWith("Linux")) {
      let read;
      await press("paste", "button", { onclick: () => {
        const box = document.body.appendChild(document.createElement("textarea"));
        box.focus();
        document.execCommand("paste");
        read = Promise.race([navigator.clipboard.readText().catch(() => ""), wait(3000).then(() => "")]).then((text) => box.value + text);
      } });
      await say("read", await read);
    }
    await press("blank", "a", { href: `${outside}/blank`, ...blank });
    await press("open", "button", { onclick: () => window.open(`${outside}/open`, "_blank") });
    await press("here", "a", { href: `${outside}/here` });
    location.href = "crew-room-test:nothing"; await wait(1500);
    await say("still here", [location.origin, window.length]);
    await press("second", "a", { href: "/second", ...blank });
  }
}
"""

# Another site: says in which program it was shown.
OUTSIDE_JS = 'fetch("/report", { method: "POST", body: JSON.stringify({ what: location.pathname, value: navigator.userAgent }) });'


class Site(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int = 0, outside: str = ""):
        super().__init__(("127.0.0.1", port), Handler)
        self.outside = outside
        self.seen: list[tuple[str, str]] = []  # path, user agent
        self.reports: dict[str, object] = {}
        self.address = f"http://localhost:{self.server_address[1]}"
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def server_bind(self) -> None:
        # HTTPServer looks up this computer's name here, and macOS then asks about the local network.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "localhost", self.server_address[1]

    def stop(self) -> None:
        self.shutdown()
        self.server_close()


class Handler(BaseHTTPRequestHandler):
    def answer(self, kind: str, body: str) -> None:
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        # What the crew room sends (security_headers in crew/app.py).
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; "
                         "font-src 'self'; img-src 'self' data:; connect-src 'self' https://cognito-idp.eu-north-1.amazonaws.com; "
                         "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        self.server.seen.append((self.path, self.headers.get("User-Agent", "")))
        if self.path == "/api/config":
            self.answer("application/json", json.dumps({"region": "eu-north-1", "clientId": "smoke", "project": "smoke"}))
        elif self.path == "/page.js":
            self.answer("text/javascript", PAGE_JS if self.server.outside else OUTSIDE_JS)
        else:
            self.answer("text/html", f'<!doctype html><html data-outside="{self.server.outside}"><title>Crew Room</title>'
                        '<h1>The pretend crew room</h1><script type="module" src="/page.js"></script></html>')

    def do_POST(self) -> None:
        report = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        print("  page says:", report, flush=True)
        self.server.reports[report["what"]] = report["value"]
        self.answer("application/json", "{}")

    def log_message(self, *_args) -> None:
        pass


# --- the keyboard and the screen of each system ---------------------------------------------------


def run(*args: str, **more) -> subprocess.CompletedProcess:
    done = subprocess.run(args, capture_output=True, text=True, timeout=60, **more)
    if done.returncode:
        print(f"  {args[0]} said: {(done.stderr or done.stdout).strip()}", flush=True)
    return done


def powershell(script: str) -> None:
    run("powershell", "-NoProfile", "-Command", script)


def paste_and_enter(text: str) -> None:
    """Pastes with the keyboard, which on a Mac works only through the app's Edit menu."""
    if MAC:
        run("pbcopy", input=text)
        run("osascript", "-e", 'tell application "System Events" to keystroke "v" using command down')
    elif WINDOWS:
        powershell(f"Set-Clipboard '{text}'; (New-Object -ComObject WScript.Shell).SendKeys('^v')")
    else:
        xclip(text)
        run("xdotool", "key", "ctrl+v")
    time.sleep(1)
    enter()


def xclip(text: str) -> None:
    # It stays running to serve the clipboard: give it no pipe to hold open.
    subprocess.run(["xclip", "-selection", "clipboard"], input=text.encode(), stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=30, check=True)


def enter() -> None:
    if MAC:
        run("osascript", "-e", 'tell application "System Events" to key code 36')
    elif WINDOWS:
        powershell("(New-Object -ComObject WScript.Shell).SendKeys('{ENTER}')")
    else:
        run("xdotool", "key", "Return")


def press_reload() -> None:
    if MAC:
        run("osascript", "-e", 'tell application "System Events" to keystroke "r" using command down')
    elif WINDOWS:
        powershell("(New-Object -ComObject WScript.Shell).SendKeys('^r')")
    else:
        run("xdotool", "key", "ctrl+r")


def press_size(key: str) -> None:
    """Command or Ctrl with + or 0."""
    if MAC:
        run("osascript", "-e", f'tell application "System Events" to keystroke "{key}" using command down')
    elif WINDOWS:
        powershell(f"(New-Object -ComObject WScript.Shell).SendKeys('^{{{key}}}')")
    else:
        run("xdotool", "key", "ctrl+" + {"+": "plus"}.get(key, key))


def choose_change_address() -> None:
    """The second item of the menu, on Windows with the keyboard and on Linux with the mouse."""
    if MAC:
        run("osascript", "-e", 'tell application "System Events" to tell process "Crew Room" to click menu item "Change address…" '
            'of menu "Crew Room" of menu bar item "Crew Room" of menu bar 1')
    elif WINDOWS:
        powershell("$keys = New-Object -ComObject WScript.Shell; "
                   "foreach ($key in '{F10}', '{DOWN}', '{DOWN}', '{ENTER}') { $keys.SendKeys($key); Start-Sleep 1 }")
    else:
        window = run("xdotool", "getactivewindow").stdout.strip()
        for x, y in ((30, 12), (60, 68)):  # the menu, then its second item
            run("xdotool", "mousemove", "--window", window, str(x), str(y))
            time.sleep(1)
            run("xdotool", "click", "1")
            time.sleep(1)


def to_front() -> None:
    if MAC:
        run("osascript", "-e", 'tell application "Crew Room" to activate')
    elif WINDOWS:
        powershell("$shell = New-Object -ComObject WScript.Shell; "
                   "foreach ($try in 1..10) { if ($shell.AppActivate('Crew Room')) { break }; Start-Sleep 1 }")
    else:
        run("xdotool", "search", "--sync", "--onlyvisible", "--name", "^Crew Room$", "windowactivate", "--sync")
    time.sleep(1)


def quit_app(process: subprocess.Popen) -> None:
    """As a person does it."""
    time.sleep(3)
    if MAC:
        run("osascript", "-e", 'tell application "Crew Room" to quit')
    elif WINDOWS:
        close_browser()
        to_front()
        powershell("(New-Object -ComObject WScript.Shell).SendKeys('^q')")
    else:
        to_front()
        run("xdotool", "key", "ctrl+q")
    process.wait(timeout=30)


def close_browser() -> None:
    """The system's browser, with its welcome screen, would stay in front of the app."""
    if MAC:
        subprocess.run(["killall", "Safari"], stderr=subprocess.DEVNULL)
    elif WINDOWS:
        # The app's own pages run in msedgewebview2.exe.
        subprocess.run(["taskkill", "/F", "/IM", "msedge.exe"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def picture(folder: Path, name: str) -> None:
    file = folder / f"{name}.png"
    if MAC:
        run("screencapture", "-x", str(file))
    elif WINDOWS:
        powershell("Add-Type -AssemblyName System.Windows.Forms,System.Drawing; $b=[Windows.Forms.Screen]::PrimaryScreen.Bounds; "
                   "$i=New-Object Drawing.Bitmap $b.Width,$b.Height; [Drawing.Graphics]::FromImage($i).CopyFromScreen(0,0,0,0,$i.Size); "
                   f"$i.Save('{file}')")
    else:
        run("import", "-window", "root", str(file))


# --- the checks -----------------------------------------------------------------------------------


def until(what: str, true, seconds: int = 60) -> None:
    end = time.monotonic() + seconds
    while not true():
        if time.monotonic() > end:
            raise AssertionError(f"waited {seconds} seconds, but not: {what}")
        time.sleep(0.25)
    print("ok:", what, flush=True)


def check(what: str, true: bool, detail: object = "") -> None:
    if not true:
        raise AssertionError(f"not true: {what} {detail}")
    print("ok:", what, flush=True)


def smoke(command: list[str], shots: Path) -> None:
    outside = Site()
    room = Site(outside=outside.address)
    env = dict(os.environ)
    if not (MAC or WINDOWS):
        # The "browser" of this system: it only visits the address.
        tools = Path(tempfile.mkdtemp())
        (tools / "xdg-open").write_text('#!/bin/sh\nexec curl -s -o /dev/null -A "the browser" "$1"\n')
        (tools / "xdg-open").chmod(0o755)
        env["PATH"] = f"{tools}:{env['PATH']}"
    shutil.rmtree(SAVED.parent, ignore_errors=True)
    start = lambda: subprocess.Popen(command, env=env)  # noqa: E731

    print("# First start: it asks for the address", flush=True)
    app = start()
    time.sleep(12)
    to_front()
    picture(shots, "1-first-start")
    check("nothing is asked before there is an address", not room.seen, room.seen)
    paste_and_enter(f"  {room.address}/some/page  ")
    until("the page of the crew room is loaded", lambda: "agent" in room.reports)
    picture(shots, "2-crew-room")
    check("the address was checked before the page was opened", [p for p, _ in room.seen][:2] == ["/api/config", "/"], room.seen)
    agent = str(room.reports["agent"])
    check("the browser name ends with the app's", re.fullmatch(r"Mozilla/5\.0 .+ CrewRoomApp/\d+\.\d+\.\d+", agent) is not None, agent)
    check("the server sees the same name", ("/", agent) in room.seen, room.seen)
    until("the app remembers the address", lambda: SAVED.is_file() and SAVED.read_text() == f"{room.address}/")

    def press(name: str, what: str, true) -> None:
        until(f"the page waits for a press on {name}", lambda: f"press {name}" in room.reports)
        close_browser()
        to_front()
        enter()
        until(what, true)

    def in_browser(path: str) -> bool:
        return any(p == path and "CrewRoomApp" not in a for p, a in outside.seen)

    press("copy", "the page can copy text", lambda: room.reports.get("copied") == "ok")
    if not (MAC or WINDOWS):
        # From another program: what the page itself copied, it may paste.
        until("the page is ready to paste", lambda: "press paste" in room.reports)
        xclip("a password from another program")
        press("paste", "the page tried to read what was copied", lambda: "read" in room.reports)
        check("the page can't read what another program copied", room.reports["read"] == "", room.reports["read"])
    press("blank", "a link that opens a new window opens in the system's browser", lambda: in_browser("/blank"))
    press("open", "window.open opens in the system's browser", lambda: in_browser("/open"))
    press("here", "a link to another site opens in the system's browser", lambda: in_browser("/here"))
    press("second", "a link to the crew room in a new window opens in the same window", lambda: "second page" in room.reports)
    check("the page reaches no command of the app", room.reports["commands"] == [], room.reports["commands"])
    check("links to other sites leave the page where it is", room.reports["still here"][0] == room.address, room.reports)
    # Windows may ask the other site for the page before the app says no. It is never shown.
    check("no other site was shown in the app", not [a for a in outside.reports.values() if "CrewRoomApp" in str(a)], outside.reports)
    check("a first start is signed out", room.reports["kept"] == [None, None], room.reports["kept"])
    time.sleep(3)
    quit_app(app)

    print("# Second start: it opens by itself, still signed in", flush=True)
    room.reports.clear()
    app = start()
    until("the page is loaded without a question", lambda: "kept" in room.reports)
    check("the sign-in and the settings are kept", room.reports["kept"] == ["token-1", "off"], room.reports["kept"])
    until("the page is done", lambda: "commands" in room.reports)
    normal = room.reports["width"]
    time.sleep(3)  # until the start page has closed: it has the same title
    to_front()
    press_size("+")
    until("the text gets larger, so less fits in the window", lambda: room.reports["width"] < normal)
    larger = room.reports["width"]
    quit_app(app)

    print("# The crew room does not answer", flush=True)
    port = room.server_address[1]
    room.stop()
    close_browser()
    app = start()
    time.sleep(12)
    to_front()
    picture(shots, "3-no-answer")
    check("the app is still open", app.poll() is None)
    room = Site(port, outside.address)
    enter()  # "Try again" has the focus
    until("Try again opens the crew room", lambda: "commands" in room.reports)
    until("the text is still larger", lambda: room.reports["width"] == larger)
    to_front()
    press_size("0")
    until("the text has its normal size again", lambda: room.reports["width"] == normal)

    print("# Reload, with and without an answer", flush=True)
    room.reports.clear()
    to_front()
    press_reload()
    until("Reload loads the page again", lambda: "commands" in room.reports)
    room.stop()
    press_reload()
    time.sleep(8)
    picture(shots, "4-reload-without-answer")
    room = Site(port, outside.address)
    to_front()
    enter()
    until("the app offered to try again instead of a blank window", lambda: "commands" in room.reports)

    print("# Change address", flush=True)
    other = Site(outside=outside.address)
    to_front()
    choose_change_address()
    time.sleep(5)
    picture(shots, "5-change-address")
    paste_and_enter(other.address)
    until("the other crew room is opened", lambda: "commands" in other.reports)
    check("it gets nothing of the first one", other.reports["kept"] == [None, None], other.reports["kept"])
    until("the app remembers the new address", lambda: SAVED.read_text() == f"{other.address}/")
    room.reports.clear()
    to_front()
    choose_change_address()
    time.sleep(5)
    paste_and_enter(room.address)
    until("the first crew room is opened again", lambda: "commands" in room.reports)
    check("its sign-in was removed when the address changed", room.reports["kept"] == [None, None], room.reports["kept"])
    quit_app(app)
    print("All good.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--shots", type=Path, required=True)
    parser.add_argument("command", nargs="+")
    options = parser.parse_args()
    options.shots.mkdir(parents=True, exist_ok=True)
    try:
        smoke(options.command, options.shots.resolve())
    except BaseException:
        picture(options.shots.resolve(), "failed")
        raise
