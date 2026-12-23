"""The crew room in a real browser, against the simulated AWS (scripts/crew_dev.py).

These cover what the other tests cannot see: that a button can really be pressed, that
the keyboard is enough, and that nothing sticks out on a phone. Run: make test-browser
"""

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parent.parent.parent
PROJECT = "orders-service"


@pytest.fixture(scope="session")
def browser():
    with sync_playwright() as p:
        chrome = p.chromium.launch(channel="chrome")
        yield chrome
        chrome.close()


@pytest.fixture
def address():
    """A crew room of its own for every test."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = subprocess.Popen([sys.executable, ROOT / "scripts" / "crew_dev.py"], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, env={**os.environ, "PORT": str(port)})
    for _ in range(400):  # a cold start on a busy machine takes a few seconds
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
    tab.on("console", lambda message: problems.append(message.text) if message.type == "error" else None)
    tab.goto(address)
    yield tab
    context.close()
    assert not problems


def button(page, name, exact=True):
    return page.get_by_role("button", name=name, exact=exact)


def fits(page) -> bool:
    return page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def add_agent(page, name="Scout"):
    button(page, "Add an agent").first.click()
    page.keyboard.type(name)
    page.keyboard.press("Enter")
    expect(button(page, f"{name}, ", exact=False)).to_be_visible()


def add_project(page, name=PROJECT):
    button(page, "Add a project").first.click()
    button(page, f"Add {name}").click()
    expect(page.get_by_role("article", name=f"Project {name}")).to_be_attached()
    button(page, "Done").click()


def start_agent(page):
    """Add, assign and start an agent without waiting for any message to go away."""
    add_agent(page)
    add_project(page)
    button(page, "Scout, ", exact=False).first.click()
    button(page, "Send Scout here").click()
    button(page, "Start agent").click()
    expect(page.get_by_text("Scout is ready to help", exact=False)).to_be_visible()


def test_an_agent_can_be_started_and_answers(page):
    start_agent(page)
    assert fits(page)
    page.get_by_role("tab", name="Chat").click()
    page.get_by_role("textbox", name="Scout", exact=False).last.fill("What needs attention?")
    button(page, "Send to Scout").click()
    expect(page.get_by_text("What needs attention?")).to_be_visible()
    expect(button(page, "Send to Scout")).to_be_visible(timeout=15000)
    assert fits(page)


def test_dialogs_fit_and_close_with_escape(page):
    for opener in ("Add a project", "Connect GitHub Actions"):
        button(page, opener).first.click()
        dialog = page.get_by_role("dialog")
        expect(dialog).to_be_in_viewport(ratio=1)  # all of it, not just a part
        assert fits(page)
        page.keyboard.press("Escape")
        expect(dialog).to_have_count(0)
        expect(button(page, opener).first).to_be_focused()


def test_the_keyboard_is_enough(page):
    add_agent(page)
    add_project(page)
    card = button(page, "Scout, ", exact=False).first
    card.focus()
    page.keyboard.press("Enter")
    for name in ("Send Scout here", "Start agent"):
        button(page, name).focus()
        page.keyboard.press("Enter")
    expect(page.get_by_text("Scout is ready to help", exact=False)).to_be_visible()


def test_a_removed_project_can_be_undone(page):
    add_project(page)
    button(page, f"Remove {PROJECT}").click()
    project = page.get_by_role("article", name=f"Project {PROJECT}")
    expect(project).to_have_count(0)
    button(page, "Undo").click()
    expect(project).to_be_visible()
