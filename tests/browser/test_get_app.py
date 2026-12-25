"""Get the app: the right way for the device in front of the person, and gone once they use the app."""

import re

import pytest
from playwright.sync_api import expect

BLINK = "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0"
SAFARI = "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.0"
MAC = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"
PHONE, TABLET, COMPUTER = (390, 844), (820, 1180), (1280, 720)
DEVICES = {
    "iphone": (f"Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) {SAFARI} Mobile/15E148 Safari/604.1", PHONE),
    "iphone-chrome": ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/148.0.0.0 Mobile/15E148 Safari/604.1", PHONE),
    "iphone-in-an-app": ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148", PHONE),
    "ipad": (f"{MAC} {SAFARI} Safari/605.1.15", TABLET),
    "android": (f"Mozilla/5.0 (Linux; Android 10; K) {BLINK} Mobile Safari/537.36", PHONE),
    "mac": (f"{MAC} {SAFARI} Safari/605.1.15", COMPUTER),
    "windows": (f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) {BLINK} Safari/537.36 Edg/148.0.0.0", COMPUTER),
    "linux": ("Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0", COMPUTER),
    "chromebook": (f"Mozilla/5.0 (X11; CrOS x86_64 14541.0.0) {BLINK} Safari/537.36", COMPUTER),
}
# The tests decide when the browser offers to install; Chrome's own offer stays out of the way.
NO_OFFER = "window.addEventListener('beforeinstallprompt', (e) => { if (e.isTrusted) e.stopImmediatePropagation(); }, true);"
OFFER = """(outcome) => {
  const e = new Event("beforeinstallprompt", { cancelable: true });
  e.prompt = async () => { window.asked = (window.asked || 0) + 1; };
  e.userChoice = Promise.resolve({ outcome });
  window.dispatchEvent(e);
  return e.defaultPrevented;
}"""


@pytest.fixture
def visit(browser, address):
    """Opens the crew room as one of DEVICES. Nothing may go wrong in the page."""
    contexts, problems = [], []

    def go(device="mac", agent="", script=""):
        ua, (width, height) = DEVICES[device]
        touch = (width, height) != COMPUTER
        context = browser.new_context(viewport={"width": width, "height": height}, user_agent=ua + agent, has_touch=touch, is_mobile=touch)
        contexts.append(context)
        context.add_init_script(NO_OFFER)
        if device == "ipad":  # what tells an iPad from a Mac
            context.add_init_script("Object.defineProperty(navigator, 'maxTouchPoints', { get: () => 5 });")
        if script:
            context.add_init_script(script)
        page = context.new_page()
        page.set_default_timeout(5000)
        page.expected = []
        page.on("pageerror", lambda error: problems.append(str(error)))
        page.on("console", lambda m: problems.append(m.text) if m.type == "error" and not any(e in m.text for e in page.expected) else None)
        page.goto(address)
        expect(page.get_by_role("navigation", name="Screens")).to_be_visible(timeout=15000)
        return page

    yield go
    for context in contexts:
        context.close()
    assert not problems


def entry(page):
    return page.get_by_role("button", name="Get the app")


def dialog(page):
    return page.get_by_role("dialog", name="Get the app")


def open_it(page):
    entry(page).click()
    expect(dialog(page).locator(".app-part").first).to_be_visible()
    return dialog(page)


def fits(page) -> bool:
    return page.evaluate("document.documentElement.scrollWidth <= window.innerWidth && [...document.querySelectorAll('.app-dialog .drawer-body')].every((el) => el.scrollWidth <= el.clientWidth)")


def without_installers(page):
    page.route("**/api/app", lambda route: route.fulfill(json={"version": "", "files": []}))


@pytest.mark.parametrize("device, download, words", [
    ("mac", "Crew-Room.dmg", ["drag Crew Room into Applications", "Privacy & Security", "Open Anyway", "type the password of your Mac", "no paid Apple certificate", "Add to Dock"]),
    ("windows", "Crew-Room-Setup.exe", ["Keep anyway", "More info", "Run anyway", "no paid Windows certificate", "Leave that protection on", "Install this site as an app"]),
    ("linux", "Crew-Room.deb", ["press Install", "Install page as app"]),
])
def test_a_computer_gets_its_own_download_first_and_the_browser_as_a_choice(visit, address, device, download, words):
    page = visit(device)
    box = open_it(page)
    first = box.get_by_role("link").first
    expect(first).to_have_attribute("href", f"https://github.com/example/crew-room/releases/download/v1.3.0/{download}")
    expect(box).to_contain_text("Version 1.3.0")
    for text in words:
        expect(box).to_contain_text(text)
    expect(box.locator(".app-part h3")).to_have_text(["Download the app", "Or install it from your browser"])
    expect(box.get_by_text(address, exact=True).first).to_be_visible()  # what the app asks for
    assert fits(page)


def test_the_address_for_the_app_can_be_copied(visit, address):
    page = visit("mac")
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    open_it(page).get_by_role("button", name="Copy the address of your crew room").click()
    expect(page.get_by_text("Copied", exact=True)).to_be_visible()
    assert page.evaluate("navigator.clipboard.readText()") == address


def test_other_linux_gets_the_other_file(visit):
    box = open_it(visit("linux"))
    other = box.get_by_role("link", name="Download for other Linux")
    expect(other).to_be_hidden()
    box.get_by_text("Not Ubuntu or Debian?").click()
    expect(other).to_have_attribute("href", re.compile(r"/Crew-Room\.AppImage$"))
    expect(box).to_contain_text("Executable as Program")


@pytest.mark.parametrize("device", ["mac", "windows", "linux", "chromebook"])
@pytest.mark.parametrize("trouble", ["none", "error"])
def test_without_a_download_the_browser_comes_first_and_no_link_is_dead(visit, device, trouble):
    page = visit(device)
    if trouble == "none":
        without_installers(page)
    else:
        page.expected.append("500")
        page.route("**/api/app", lambda route: route.fulfill(status=500, json={"error": "x"}))
    box = open_it(page)
    expect(box.locator(".app-part h3")).to_have_text(["Put it on your computer"])
    expect(box.get_by_role("link")).to_have_count(0)
    expect(box).not_to_contain_text("Download")


@pytest.mark.parametrize("device, words", [
    ("iphone", ["Look at the bottom of the screen", "Tap Share", "Add to Home Screen", "Open as Web App", "Go to your Home Screen"]),
    ("iphone-chrome", ["to the right of the address", "Add to Home Screen"]),
    ("ipad", ["at the top right", "View More", "Add to Home Screen", "Open as Web App"]),
    ("android", ["Install and create shortcut"]),
])
def test_a_phone_or_tablet_gets_the_steps_for_its_home_screen(visit, device, words):
    page = visit(device)
    box = open_it(page)
    for text in words:
        expect(box).to_contain_text(text)
    expect(box).to_contain_text("You sign in again the next time.")
    expect(box.locator(".qr")).to_have_count(0)  # it is already on the phone
    expect(box).not_to_contain_text("Download")
    assert fits(page)


def test_a_computer_shows_the_way_for_every_other_device(visit, address):
    page = visit("mac")
    box = open_it(page)
    for name, words, phone in (("iPhone", "Open as Web App", True), ("Android phone or tablet", "Install and create shortcut", True), ("Windows", "Run anyway", False),
                               ("Linux", "Download for Ubuntu", False), ("Chromebook", "Install page as app", False), ("iPad", "at the top right", True), ("Mac", "Open Anyway", False)):
        choice = box.get_by_role("button", name=name, exact=True)
        if not choice.is_visible():
            box.get_by_text("Other devices").click()
        choice.click()
        expect(page.locator("#app-device")).to_contain_text(name)
        expect(page.locator("#app-device")).to_be_focused()
        expect(box).to_contain_text(words)
        expect(box.get_by_role("img", name="Picture with the address")).to_have_count(1 if phone else 0)
        assert fits(page)


@pytest.mark.parametrize("device", ["android", "windows"])
def test_the_browsers_own_offer_is_one_press(visit, device):
    page = visit(device)
    assert page.evaluate(OFFER, "dismissed")  # the browser shows no bar of its own
    box = open_it(page)
    box.get_by_role("button", name="Install", exact=True).click()
    expect(box.get_by_role("button", name="Install", exact=True)).to_have_count(0)  # an offer works once; now the steps
    expect(box.locator(".app-steps").last).to_contain_text("three dots")
    assert page.evaluate("window.asked") == 1
    expect(entry(page)).to_have_count(1)


def test_an_offer_that_comes_while_the_dialog_is_open_shows_at_once(visit):
    page = visit("android")
    box = open_it(page)
    page.evaluate(OFFER, "accepted")
    expect(box.get_by_role("button", name="Install", exact=True)).to_be_visible()


# The long waits of the page, made short.
HURRY = "const wait = window.setTimeout; window.setTimeout = (run, ms, ...more) => wait(run, [30000, 6000].includes(ms) ? 700 : ms, ...more);"


def test_after_yes_the_browser_gets_the_time_to_install(visit):
    page = visit("android")
    page.evaluate(OFFER, "accepted")
    box = open_it(page)
    box.get_by_role("button", name="Install", exact=True).click()
    expect(box).to_contain_text("Your browser is installing it.")
    expect(box.get_by_role("button", name="Installing…")).to_be_focused()
    page.wait_for_timeout(1000)
    expect(box.locator(".app-steps")).to_have_count(0)  # nothing to do by hand
    page.evaluate("window.dispatchEvent(new Event('appinstalled'))")
    expect(box).to_have_count(0)
    expect(entry(page)).to_have_count(0)


def test_an_install_that_never_finishes_ends_in_the_steps(visit):
    page = visit("android", script=HURRY)
    page.evaluate(OFFER, "accepted")
    box = open_it(page)
    box.get_by_role("button", name="Install", exact=True).click()
    expect(box).to_contain_text("If it is not there, do this:")
    expect(box.locator(".app-steps")).to_contain_text("three dots")
    expect(box.get_by_role("button", name="Close")).to_be_focused()


@pytest.mark.parametrize("script", ["", HURRY], ids=["waiting", "too-late"])
def test_a_slow_answer_never_hides_the_way_through_the_browser(visit, script):
    page = visit("windows", script=script)
    page.route("**/api/app", lambda route: None)  # no answer
    box = open_it(page)
    expect(box).to_contain_text("Install this site as an app")
    if script:
        expect(box.locator(".app-part h3")).to_have_text(["Put it on your computer"])
        expect(page.get_by_role("status").filter(has_text="There is no download right now.")).to_have_count(1)
    else:
        expect(box.locator(".app-part h3")).to_have_text(["Download the app", "Or install it from your browser"])
        expect(box).to_contain_text("Looking for the newest version")


def test_a_screen_reader_hears_that_the_download_is_there(visit):
    page = visit("mac")
    page.evaluate("window.region = [...document.querySelectorAll('p[role=status]')].at(-1)")
    open_it(page)
    expect(page.get_by_role("status").filter(has_text="The download is ready.")).to_have_count(1)
    assert page.evaluate("region.isConnected && region.textContent") == "The download is ready."  # the same element all along


def test_installed_from_this_browser_the_button_goes_and_comes_back_when_the_app_is_removed(visit):
    page = visit("android")
    page.evaluate(OFFER, "accepted")
    open_it(page).get_by_role("button", name="Install", exact=True).click()
    page.evaluate("window.dispatchEvent(new Event('appinstalled'))")
    expect(dialog(page)).to_have_count(0)
    expect(entry(page)).to_have_count(0)
    expect(page.get_by_text("Crew Room is installed.", exact=False)).to_be_visible()
    page.reload()
    expect(page.get_by_role("navigation", name="Screens")).to_be_visible(timeout=15000)
    expect(entry(page)).to_have_count(0)
    page.evaluate(OFFER, "dismissed")  # the browser offers installing again: the app is gone
    expect(entry(page)).to_be_visible()


@pytest.mark.parametrize("device, agent, script", [
    ("mac", " CrewRoomApp/1.3.0", ""),
    ("windows", " CrewRoomApp/1.3.0", ""),
    ("iphone", "", "Object.defineProperty(navigator, 'standalone', { get: () => true });"),
], ids=["mac-app", "windows-app", "iphone-home-screen"])
def test_in_the_app_there_is_nothing_to_get(visit, device, agent, script):
    page = visit(device, agent, script)
    for screen in ("Agents", "Cases", "Setup"):
        page.get_by_role("link", name=screen).click()
        expect(page.get_by_role("link", name=screen)).to_have_attribute("aria-current", "page")
        expect(entry(page)).to_have_count(0)


# Playwright cannot say that a page runs in an app window, so the question is answered here.
# The mode is kept for the next load, as the window would keep it.
MOVABLE = """
const real = window.matchMedia.bind(window), windows = [];
let mode = window.name || "browser";
window.matchMedia = (query) => {
  const asked = /^\\(display-mode: (.+)\\)$/.exec(query)?.[1];
  if (!asked) return real(query);
  const list = Object.defineProperty(new EventTarget(), "matches", { get: () => mode === asked });
  windows.push([asked, list]);
  return list;
};
window.showAs = (next) => {
  const old = mode;
  window.name = mode = next;
  for (const [asked, list] of windows) if (asked === old || asked === next) list.dispatchEvent(new Event("change"));
};
"""


def test_the_button_goes_when_the_page_moves_into_a_window_of_its_own(visit):
    page = visit("windows", script=MOVABLE)
    open_it(page)
    page.evaluate("showAs('standalone')")
    expect(entry(page)).to_have_count(0)
    expect(dialog(page)).to_have_count(0)
    page.evaluate("showAs('browser')")
    expect(entry(page)).to_be_visible()  # opened in a tab again


def test_full_screen_does_not_bring_the_button_back_in_the_app(visit):
    page = visit("windows", script=MOVABLE)
    page.evaluate("showAs('standalone')")
    page.evaluate("showAs('fullscreen')")
    expect(entry(page)).to_have_count(0)
    page.reload()
    expect(page.get_by_role("navigation", name="Screens")).to_be_visible(timeout=15000)
    expect(entry(page)).to_have_count(0)


def test_a_browser_in_full_screen_keeps_the_button(visit):
    page = visit("windows", script=MOVABLE)
    page.evaluate("showAs('fullscreen')")
    expect(entry(page)).to_be_visible()
    page.evaluate("showAs('standalone')")
    page.evaluate("showAs('browser')")  # moved back to a tab
    page.evaluate("showAs('fullscreen')")
    expect(entry(page)).to_be_visible()


@pytest.mark.parametrize("device, count", [("iphone", 5), ("iphone-chrome", 4), ("ipad", 5), ("android", 4)])
def test_every_step_on_a_phone_has_a_picture_of_what_to_tap(visit, device, count):
    lines = open_it(visit(device)).locator(".app-steps > li")
    expect(lines).to_have_count(count)
    expect(lines.locator(".app-pic")).to_have_count(count)


@pytest.mark.parametrize("device", ["iphone", "ipad", "android"])
def test_once_it_is_on_the_phone_the_button_is_gone(visit, device):
    page = visit(device)
    box = open_it(page)
    box.get_by_role("button", name="Yes, it is there").click()
    expect(box).to_have_count(0)
    expect(entry(page)).to_have_count(0)
    page.reload()
    expect(page.get_by_role("navigation", name="Screens")).to_be_visible(timeout=15000)
    expect(entry(page)).to_have_count(0)
    page.get_by_role("link", name="Setup", exact=True).click()
    page.get_by_role("button", name="Not there any more?").click()  # a mistake, or the app was removed
    expect(dialog(page)).to_be_visible()
    dialog(page).get_by_role("button", name="Close").click()
    expect(entry(page)).to_be_visible()
    expect(page.get_by_role("button", name="Not there any more?")).to_have_count(0)


def test_on_a_computer_a_mistaken_press_can_be_undone(visit):
    page = visit("windows")
    expect(open_it(page).get_by_role("button", name="Yes, it is there")).to_have_count(0)  # nobody said that it was installed
    dialog(page).get_by_role("button", name="Close").click()
    page.evaluate("window.dispatchEvent(new Event('appinstalled'))")
    expect(entry(page)).to_have_count(0)
    page.get_by_role("link", name="Setup", exact=True).click()
    page.get_by_role("button", name="Not there any more?").click()
    dialog(page).get_by_role("button", name="Close").click()
    page.reload()  # the way back is still there later
    box = open_it(page)
    expect(box).to_contain_text("Is Crew Room with your other apps?")
    box.get_by_role("button", name="Yes, it is there").click()
    expect(entry(page)).to_have_count(0)
    page.reload()
    expect(page.get_by_role("navigation", name="Screens")).to_be_visible(timeout=15000)
    expect(entry(page)).to_have_count(0)


def test_inside_another_app_an_iphone_is_sent_to_safari_first(visit):
    box = open_it(visit("iphone-in-an-app"))
    expect(box).to_contain_text("Open Safari, paste the address")
    expect(box.get_by_role("button", name="Copy the address of your crew room")).to_be_visible()
    expect(box.get_by_role("button", name="Yes, it is there")).to_have_count(0)


@pytest.mark.parametrize("device", ["android", "mac"])
def test_the_button_is_on_every_screen(visit, device):
    page = visit(device)
    for screen in ("Agents", "Cases", "Alarms", "Setup", "History"):
        page.get_by_role("link", name=screen).click()
        expect(page.get_by_role("link", name=screen)).to_have_attribute("aria-current", "page")
        expect(entry(page)).to_be_in_viewport(ratio=1)
        assert fits(page)


@pytest.mark.parametrize("unfolded", [False, True], ids=["folded", "unfolded"])
def test_the_focus_stays_in_the_dialog(visit, unfolded):
    page = visit("mac")
    box = open_it(page)
    expect(box.get_by_role("link", name="Download for Mac")).to_be_visible()
    first, last = box.get_by_role("button", name="Close"), box.get_by_text("Other devices")
    if unfolded:
        last.click()
        last = box.get_by_role("button", name="Chromebook")
    first.focus()
    page.keyboard.press("Shift+Tab")
    expect(last).to_be_focused()
    page.keyboard.press("Tab")
    expect(first).to_be_focused()


def test_the_keyboard_is_enough(visit):
    page = visit("mac")
    entry(page).focus()
    page.keyboard.press("Enter")
    expect(dialog(page).get_by_role("button", name="Close")).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog(page)).to_have_count(0)
    expect(entry(page)).to_be_focused()
