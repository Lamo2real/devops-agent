"""The downloaded app (desktop/): what its own tests can't see. It is built and started only in
.github/workflows/desktop.yml, so these read the files it is made from."""

import json
import plistlib
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TAURI = ROOT / "desktop/src-tauri"
AUDIO = "com.apple.security.device.audio-input"


def rust(name: str) -> str:
    """One function of main.rs."""
    return re.search(rf"^(?:async )?fn {name}\(.*?^}}", (TAURI / "src/main.rs").read_text(), re.M | re.S)[0]


def test_a_file_can_be_dropped_on_help():
    # Without this Tauri takes every dropped file, and the page never hears of it.
    assert ".disable_drag_drop_handler()" in rust("show_room")


def test_a_mac_can_ask_for_the_microphone():
    # The build puts src-tauri/Info.plist into the app by itself. Without the text macOS refuses unasked.
    assert plistlib.loads((TAURI / "Info.plist").read_bytes())["NSMicrophoneUsageDescription"]
    # The app is signed with the hardened runtime, which needs this as well.
    mac = json.loads((TAURI / "tauri.conf.json").read_text())["bundle"]["macOS"]
    assert plistlib.loads((TAURI / mac["entitlements"]).read_bytes()) == {AUDIO: True}
    built = (ROOT / ".github/workflows/desktop.yml").read_text()
    assert "plutil -extract NSMicrophoneUsageDescription" in built and AUDIO in built


def test_a_blocked_microphone_names_the_place_in_the_mac_app():
    copy = (ROOT / "src/devops_agent_lambdas/crew/web/copy.js").read_text()
    guide = (ROOT / "docs/START-HERE.md").read_text()
    for text in (copy, guide):
        line = next(line for line in text.splitlines() if "The microphone is blocked" in line)
        assert "System Settings, Privacy & Security, Microphone" in line.replace("*", "")


def test_an_opening_that_is_no_longer_wanted_changes_nothing():
    # What begin and is_newest do is tested in main.rs.
    assert ".begin()" in rust("show_start")
    opening = rust("open_room")
    begin, checked, asked, forgets = (opening.index(part) for part in (".begin()", "check::check(", ".is_newest(", "forget("))
    assert begin < checked < asked < forgets


def test_a_room_that_fails_late_leaves_a_newer_one_and_the_start_page_alone():
    back = rust("back_to_start")
    # Only its own window goes, and only if it is still there.
    assert "get_webview_window(label) else { return }" in back and "rooms(app)" not in back
    # Change address opened the start page already: showing it again would lose what is typed there.
    assert back.index("get_webview_window(START).is_none()") < back.index("show_start(") < back.index("destroy()")


def test_reload_on_the_start_page_stops_the_opening_that_still_runs():
    reload = rust("reload")
    assert reload.index(".begin()") < reload.index("start.reload()")
