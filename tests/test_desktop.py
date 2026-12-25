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
