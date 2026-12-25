"""The sound of a press: a tap, or the double buzz when it fails. One sound for one press, and none when sound is off."""

import re

import pytest
from playwright.sync_api import expect

# Writes down the first note of everything the page plays, instead of listening to it.
LISTEN = """
window.heard = [];
const start = OscillatorNode.prototype.start;
OscillatorNode.prototype.start = function (at) { heard.push(Math.round(this.frequency.value)); return start.call(this, at); };
const set = AudioParam.prototype.setValueAtTime;
AudioParam.prototype.setValueAtTime = function (v, t) { if (v > 20) this.value = v; return set.call(this, v, t); };
"""
TAP, BUZZ = [1200], [150, 150]


@pytest.fixture
def room(page):
    page.add_init_script(LISTEN)
    page.reload()
    expect(page.locator(".sound-toggle")).to_be_visible()
    return page


def heard(page):
    page.wait_for_timeout(150)
    return page.evaluate("heard.splice(0)")


def add_a_project(page):
    page.get_by_role("button", name=re.compile("^Add (a|your first) project")).first.click()
    expect(page.get_by_role("dialog")).to_be_visible()


def test_a_press_taps_once(room):
    add_a_project(room)
    assert heard(room) == TAP
    room.keyboard.press("Escape")
    assert heard(room) == []  # not a press
    room.get_by_role("link", name=re.compile("^Cases")).click()
    assert heard(room) == TAP
    room.locator("main").click(position={"x": 2, "y": 2})
    assert heard(room) == []  # nothing to press there


def test_sound_off_is_remembered(room):
    toggle = room.locator(".sound-toggle")
    toggle.click()
    expect(toggle).to_have_attribute("aria-pressed", "false")
    room.reload()
    expect(toggle).to_have_attribute("aria-pressed", "false")
    add_a_project(room)
    assert heard(room) == []
    room.keyboard.press("Escape")
    toggle.click()
    assert heard(room) == TAP  # on again: you hear that it is


def test_the_sound_button_leaves_the_sign_in_form_alone(room):
    room.evaluate("""() => { crewDev.signin.step = "signin"; crewDev.renderStart(); }""")
    room.get_by_label("Email").fill("ann@example.com")
    room.get_by_label("Password", exact=True).fill("made-up-for-this-test")
    toggle = room.locator(".start-corner .sound-toggle")
    for pressed in ("false", "true"):
        toggle.click()
        expect(toggle).to_have_attribute("aria-pressed", pressed)
        expect(room.get_by_label("Email")).to_have_value("ann@example.com")
        expect(room.get_by_label("Password", exact=True)).to_have_value("made-up-for-this-test")
        expect(toggle).to_be_focused()


def test_a_refused_request_buzzes_once(room):
    room.expected.append("503")
    room.route("**/api/agents", lambda route: route.fulfill(status=503, json={"error": "Try again in a minute."}))
    form = room.get_by_role("textbox", name="Agent name")
    if not form.is_visible():
        room.get_by_role("button", name=re.compile("^Add an agent")).first.click()
    form.fill("Nova")
    heard(room)
    form.press("Enter")
    expect(room.locator(".toast.bad")).to_be_visible()
    notes = heard(room)
    assert notes[-2:] == BUZZ and notes.count(150) == 2


@pytest.mark.parametrize("off", ["disabled", "aria-disabled"])
def test_a_control_that_is_off_only_buzzes(room, off):
    room.evaluate("""(off) => { const b = document.createElement("button"); b.id = "off"; b.innerHTML = "<span>Off</span>"; b.setAttribute(off, "true");
      b.style.cssText = "position:fixed;left:0;top:0;z-index:9999;width:80px;height:40px"; document.body.append(b); }""", off)
    room.mouse.click(40, 20)
    assert heard(room) == BUZZ


def test_a_form_that_is_refused_at_once_only_buzzes(room):
    room.evaluate("""() => { const f = document.createElement("form"); f.id = "f"; f.noValidate = true; f.innerHTML = "<input><button>Save</button>";
      f.style.cssText = "position:fixed;left:0;top:0;z-index:9999"; document.body.append(f);
      f.onsubmit = (e) => { e.preventDefault(); f.insertAdjacentHTML("beforeend", "<p class='error-text' role='alert'>Give it a name.</p>"); }; }""")
    room.locator("#f button").click()
    assert heard(room) == BUZZ
    room.wait_for_timeout(400)
    room.locator("#f button").click()  # the same problem is still there, and nothing new
    assert heard(room) == TAP


def test_a_press_with_a_tune_of_its_own_has_no_tap(page):
    page.add_init_script(LISTEN)
    page.reload()
    expect(page.locator(".sound-toggle")).to_be_visible()
    page.evaluate("""async () => { const fx = await import("/fx.js"); const b = document.createElement("button"); b.id = "tune"; b.textContent = "Tune";
      b.style.cssText = "position:fixed;left:0;top:0;z-index:9999"; b.onclick = () => fx.sound("pick"); document.body.append(b); }""")
    page.locator("#tune").click()
    assert heard(page) == [660]
