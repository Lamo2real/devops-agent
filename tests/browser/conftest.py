"""A crew room of its own for every browser test, on a desktop and on a phone."""

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent.parent


@pytest.fixture(scope="session")
def browser():
    with sync_playwright() as p:
        chrome = p.chromium.launch(channel="chrome")
        yield chrome
        chrome.close()


@pytest.fixture
def address(request):
    """A crew room of its own for every test: a new one, one with nothing connected (EMPTY = "all" in the test
    file), or with the sample cases (EMPTY = False). Help is off, as for a new customer, unless the file says HELP = True.
    The choice of a model is off as well, unless it says MODELS = True."""
    empty = getattr(request.module, "EMPTY", True)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = subprocess.Popen([sys.executable, str(ROOT / "scripts" / "crew_dev.py")], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, env={**os.environ, "PORT": str(port), "CREW_DEV_EMPTY": empty if isinstance(empty, str) else "1" if empty else "0",
                                                                 "CREW_DEV_HELP": "1" if getattr(request.module, "HELP", False) else "0",
                                                                 "CREW_DEV_MODELS": "1" if getattr(request.module, "MODELS", False) else "0"})
    for _ in range(1200):  # a cold start on a busy machine can take long
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                break
        time.sleep(0.05)
    yield f"http://localhost:{port}/"
    server.terminate()
    server.wait()


@pytest.fixture(params=[(1280, 720), (390, 844)], ids=["desktop", "phone"])
def page(request, browser, address):
    width, height = request.param
    context = browser.new_context(viewport={"width": width, "height": height}, has_touch=width < 500)
    tab = context.new_page()
    tab.set_default_timeout(5000)
    problems: list[str] = []
    tab.on("pageerror", lambda error: problems.append(str(error)))
    # A 409 is the server refusing something, which the page then explains. A test that makes
    # requests fail adds what the browser says about it.
    tab.expected = ["409"]
    tab.on("console", lambda message: problems.append(message.text) if message.type == "error" and not any(e in message.text for e in tab.expected) else None)
    tab.goto(address)
    yield tab
    seen = list(problems)  # what is asked after this goes to a server that does not know the answers
    tab.unroute_all(behavior="ignoreErrors")
    context.close()
    assert not seen
