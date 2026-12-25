"""Help in a real browser: the panel, files, the picture editor, Show me and what happens when it can't answer.

Help is the real backend with a pretend Claude behind it (real_help.py); the cases, channels and settings
around it come from fake_desk.py.
"""

import base64
import re
import time

import pytest
from fake_desk import ME, FakeDesk
from playwright.sync_api import expect
from real_help import CONTRACT, LIMITS, PLACES, Help
from test_crew_room import add_agent, button, fits, poll_quickly, wait_for_polls
from test_desk_screens import PROJECTS, open_case, until, visit

HELP = True  # conftest.py: Help is on in this crew room
LIMIT_WORDS = "20 pictures. 5 documents, up to 4.5 MB each. 14 MB together."
STEPS = ("You can fix this here.\n\n1. Open **ServiceNow**. [[go:setup.servicenow]]\n2. Type the address.\n"
         "3. Pause the agent. [[go:setup.pause]]\n\n[[guide:servicenow-tickets-preview]]")


@pytest.fixture
def desk(page):
    for name in PROJECTS:
        page.request.post(page.url + "api/repos", data={"name": name})
    return FakeDesk()


@pytest.fixture
def helper(page, desk):
    desk.attach(page)
    desk.help = {"state": "ok", "help": ""}
    page.reload()
    expect(button(page, "Help")).to_be_visible()
    real = Help(page)
    yield real
    assert not real.wrong


def phone(page) -> bool:
    return page.viewport_size["width"] < 500


def box(page):
    return page.get_by_role("textbox", name="Your question to Help")


def panel(page):
    return page.locator(".help-panel")


def open_help(page):
    button(page, "Help").click()
    expect(panel(page)).to_be_visible()
    expect(box(page)).to_be_visible()


def ask(page, text):
    box(page).fill(text)
    button(page, "Send").click()


def give(page, *files):
    page.set_input_files(".help-foot input[type=file]", [{"name": n, "mimeType": t, "buffer": b} for n, t, b in files])


def picture(page, width=40, height=20, kind="image/png") -> bytes:
    """Left half white, right half red."""
    url = page.evaluate("""([w, h, kind]) => { const c = document.createElement("canvas"); c.width = w; c.height = h; const p = c.getContext("2d");
      p.fillStyle = "#fff"; p.fillRect(0, 0, w, h); p.fillStyle = "#f00"; p.fillRect(w / 2, 0, w / 2, h); return c.toDataURL(kind); }""", [width, height, kind])
    return base64.b64decode(url.split(",")[1])


def pixels(page, data: bytes) -> dict:
    """The size of a picture, and its colours at 10 % and 90 % of the width."""
    return page.evaluate("""async (b64) => { const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0)); const b = await createImageBitmap(new Blob([bytes]));
      const c = document.createElement("canvas"); c.width = b.width; c.height = b.height; const p = c.getContext("2d"); p.drawImage(b, 0, 0);
      const at = (x) => [...p.getImageData(Math.floor(b.width * x), Math.floor(b.height / 2), 1, 1).data].slice(0, 3);
      return { size: [b.width, b.height], left: at(0.1), right: at(0.9) }; }""", base64.b64encode(data).decode())


def drag(page, selector, kind, names=("a.txt",)):
    """One drag event with files in it, on the first element of `selector`."""
    page.evaluate("""([selector, kind, names]) => { const data = new DataTransfer(); for (const n of names) data.items.add(new File(["hello " + n], n, { type: "text/plain" }));
      document.querySelector(selector).dispatchEvent(new DragEvent(kind, { bubbles: true, cancelable: true, dataTransfer: data })); }""", [selector, kind, list(names)])


def with_sign_in(page):
    """This crew room asks for an e-mail address and a password, and takes any."""
    page.context.route("**/api/config", lambda route: route.fulfill(json={**route.fetch().json(), "dev": False}))
    page.context.route("https://cognito-idp.*/**", lambda route: route.fulfill(json={"AuthenticationResult": {"AccessToken": "again", "RefreshToken": "r2"}}))
    page.reload()


def sign_in(page, email):
    page.locator("input[type=email]").fill(email)
    page.locator("input[type=password]").fill("made-up-for-this-test")
    page.keyboard.press("Enter")
    expect(button(page, "Help").or_(panel(page)).first).to_be_visible(timeout=10000)


# ------------------------------------------------------------------ the panel


def test_a_question_is_answered_with_steps_places_and_sources(page, helper):
    helper.will({"use": "setup"}, STEPS)
    visit(page, "setup")
    open_help(page)
    expect(panel(page).get_by_text("Looking at: Setup", exact=True)).to_be_visible()
    page.evaluate("""window.seen = []; new MutationObserver(() => seen.push(document.querySelector('.help-body').innerText)).observe(document.querySelector('.help-body'), { childList: true, subtree: true })""")
    ask(page, "What is left to do?")
    expect(box(page)).to_have_value("")
    expect(button(page, "Stop")).to_be_visible()
    expect(button(page, "Show me: Setup, ServiceNow")).to_be_visible()
    expect(button(page, "Stop")).to_have_count(0)
    assert not [x for x in page.evaluate("seen") if "[[" in x]  # a half marker is never shown
    assert helper.asked[0]["about"] == {"screen": "setup", "item": "", "tab": "", "dialog": "", "place": ""}
    assert "recent" not in helper.asked[0]
    assert fits(page)
    source = panel(page).locator(".help-sources button")
    expect(source).to_have_text("12.1 ServiceNow tickets (Preview)")
    source.click()
    expect(panel(page).get_by_role("heading", name="12.1 ServiceNow tickets (Preview)").first).to_be_focused()
    expect(panel(page).locator(".help-part")).to_contain_text("SERVICENOW_MODE")
    assert fits(page) and "](" not in panel(page).inner_text() and "| ---" not in panel(page).inner_text()
    button(page, "Back").click()
    expect(button(page, "Show me: Setup, ServiceNow")).to_be_visible()


def test_it_says_where_it_is_looking(page, helper):
    helper.will({"use": "alarms", "first": "I look at your alarms first, so that the answer fits this crew room. " * 3}, "Two alarms need a project.")
    open_help(page)
    ask(page, "Why did nobody get my alarm?")
    expect(panel(page).get_by_text("Thinking", exact=True).or_(panel(page).get_by_text("I look at your alarms")).first).to_be_visible()
    expect(panel(page).get_by_text("Two alarms need a project.")).to_be_visible()


def test_an_agent_can_be_shown(page, helper):
    add_agent(page)
    agent = page.request.get(page.url.split("#")[0] + "api/board").json()["agents"][0]
    helper.will(f"Scout knows that project. Ask it under Chat.\n\n1. Open Scout. [[go:agent.{agent['id']}]] [[go:agent.nobody]]")
    visit(page, "setup")
    open_help(page)
    ask(page, "Which server costs the most?")
    expect(panel(page).get_by_role("button", name="Show me")).to_have_count(1)
    button(page, "Show me: Agents, Scout").click()
    card = page.locator(".agent-card", has_text="Scout")
    expect(card).to_have_css("outline-width", "4px")
    expect(card).to_be_in_viewport()


def test_the_admin_gets_the_technical_steps_to_copy(page, helper):
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    helper.will("Your admin has to fix this.\n\n**Copy for your admin**\n\n1. Set `ALERT_EMAILS`.\n2. Merge.\n\nNothing else is left for you.")
    open_help(page)
    ask(page, "Why is this open?")
    button(page, "Copy for your admin").click()
    until(page, lambda: page.evaluate("navigator.clipboard.readText()") == "1. Set `ALERT_EMAILS`.\n2. Merge.")
    expect(panel(page).get_by_text("Nothing else is left for you.")).to_be_visible()


def test_the_chip_can_be_taken_away_and_nothing_typed_is_ever_sent(page, helper, desk):
    open_case(page, desk, 0)
    open_help(page)
    ask(page, "One")
    until(page, lambda: len(helper.asked) == 1)
    assert helper.asked[0]["about"]["item"] == desk.cases[0]["id"]
    expect(button(page, "Stop")).to_have_count(0)
    button(page, "Don't send where I am").click()
    ask(page, "Two")
    until(page, lambda: len(helper.asked) == 2)
    assert helper.asked[1]["about"] == {"screen": "cases", "item": "", "tab": "", "dialog": "", "place": ""}


def test_help_works_next_to_an_open_dialog(page, helper):
    poll_quickly(page)
    button(page, "Add a project").first.click()
    name = page.get_by_role("dialog").get_by_role("textbox").last
    name.fill("half a na")
    expect(page.get_by_role("dialog")).to_have_attribute("aria-modal", "true")
    open_help(page)
    expect(page.locator(".drawer")).not_to_have_attribute("aria-modal", "true")
    box(page).fill("What do I type")
    wait_for_polls(page)
    expect(box(page)).to_have_value("What do I type")
    expect(name).to_have_value("half a na")
    box(page).focus()
    for _ in range(2):  # Tab stays with the browser, it does not jump into the dialog
        page.keyboard.press("Tab")
        assert page.evaluate("document.activeElement.closest('#help') !== null")
    if not phone(page):  # there Help covers the dialog
        page.keyboard.press("F6")
        assert page.evaluate("document.activeElement.closest('.drawer') !== null")
        page.keyboard.press("F6")
        expect(box(page)).to_be_focused()
    page.keyboard.press("Escape")
    expect(panel(page)).to_be_hidden()
    expect(page.get_by_role("dialog")).to_be_visible()  # Esc closed only Help
    expect(button(page, "Help")).to_be_focused()
    page.locator(".drawer header button").focus()
    page.keyboard.press("Escape")
    expect(page.get_by_role("dialog")).to_have_count(0)
    open_help(page)
    expect(box(page)).to_have_value("What do I type")


COVERED = """() => { const help = document.querySelector(".help-button").getBoundingClientRect();
  const bar = document.querySelector(".hud"), under = getComputedStyle(bar).position === "sticky" && bar.getBoundingClientRect().bottom >= help.bottom;
  return [...document.querySelectorAll(under ? ".hud button, .hud a" : "#app button, #app a")].filter((el) => { const at = el.getBoundingClientRect(); if (!at.width) return false;
    const x = Math.min(at.right, help.right) - Math.max(at.left, help.left), y = Math.min(at.bottom, help.bottom) - Math.max(at.top, help.top);
    return x > 0 && y > 0 && document.querySelector(".help-button").contains(document.elementFromPoint(Math.max(at.left, help.left) + x / 2, Math.max(at.top, help.top) + y / 2)); }).map((el) => el.textContent); }"""


def test_the_button_covers_no_other_button(page, helper):
    add_agent(page)
    button(page, "Scout, ", exact=False).first.click()
    expect(button(page, "Remove").first).to_be_attached()
    for where in ("agents", "setup", "cases"):
        if where != "agents":
            visit(page, where)
        page.evaluate("scrollTo(0, 0)")
        page.wait_for_timeout(400)
        assert page.evaluate(COVERED) == []  # at the top, before anything is scrolled
        assert fits(page)
        if not phone(page):
            page.evaluate("scrollTo(0, 400)")
            page.wait_for_timeout(100)
            assert page.evaluate(COVERED) == []
    if phone(page):  # further down it stands in a bar of its own, like the bar of any app
        page.evaluate("scrollTo(0, 200)")
        expect(page.locator(".help-top")).to_be_visible()


def test_every_place_is_on_its_screen_once_and_is_only_pointed_at(page, helper, desk):
    add_agent(page)
    page.evaluate("window.clicked = []; document.addEventListener('click', (e) => { if (!e.target.closest('#help')) window.clicked.push(e.target.textContent); }, true)")
    helper.had("Where?", "\n".join(f"1. Look here. [[go:{place}]]" for place in PLACES))
    needs = {"agents.start": "agent", "agents.talk": "agent", "agents.playbooks": "agent", "cases.investigate": "case", "cases.take": "case"}
    for place, (label, address) in PLACES.items():
        visit(page, address)
        if needs.get(place) == "agent":
            if not page.locator(".sheet").count():
                button(page, "Scout, ", exact=False).first.click()
        elif needs.get(place) == "case":
            open_case(page, desk, 0)
        target = page.locator(f'[data-place="{place}"]')
        expect(target).to_have_count(1)
        page.evaluate("window.clicked = []")
        open_help(page)
        button(page, f"Show me: {label}").click()
        expect(target).to_have_css("outline-width", "4px")
        expect(target).to_be_in_viewport()
        assert page.evaluate("window.clicked") == [], place
        if phone(page):
            button(page, "Back to Help").click()
        button(page, "Close").click()
        expect(target).not_to_have_css("outline-width", "4px")


def test_show_me_leaves_the_target_free_and_walks_through_the_steps(page, helper):
    helper.will(STEPS)
    open_help(page)
    ask(page, "How do I connect ServiceNow?")
    button(page, "Show me: Setup, ServiceNow").click()
    target = page.locator('[data-place="setup.servicenow"]')
    expect(target).to_have_css("outline-width", "4px")
    if not phone(page):
        expect(panel(page)).to_be_visible()  # there is room for both
        page.locator("#content h2").first.click()
        expect(target).not_to_have_css("outline-width", "4px")  # gone with the next click
        return
    strip = page.locator(".help-strip")
    expect(panel(page)).to_be_hidden()
    expect(strip.get_by_text("1. Open ServiceNow.")).to_be_visible()
    page.wait_for_timeout(300)
    assert page.evaluate("document.activeElement !== document.body")
    free = lambda t: page.evaluate("""(el) => { const at = el.getBoundingClientRect(); return at.top >= 64 && at.bottom <= document.querySelector(".help-strip").getBoundingClientRect().top; }""", t.element_handle())  # noqa: E731
    assert free(target)
    button(page, "Next step").click()
    expect(strip.get_by_text("2. Type the address.")).to_be_visible()
    button(page, "Next step").click()
    expect(page.locator('[data-place="setup.pause"]')).to_have_css("outline-width", "4px")
    page.wait_for_timeout(300)
    assert free(page.locator('[data-place="setup.pause"]'))
    expect(button(page, "Next step")).to_have_count(0)
    assert page.evaluate("document.activeElement !== document.body")
    button(page, "Back to Help").click()
    expect(panel(page).get_by_text("How do I connect ServiceNow?")).to_be_visible()


def test_show_me_asks_before_a_window_with_typed_text_closes(page, helper):
    helper.had("Where?", STEPS)
    button(page, "Add a project").first.click()
    page.get_by_role("dialog").get_by_role("textbox").last.fill("orders")
    open_help(page)
    button(page, "Show me: Setup, ServiceNow").click()
    expect(panel(page).get_by_text("This closes the open window. Your text there is lost.")).to_be_visible()
    button(page, "Stay here").click()
    expect(page.locator(".drawer")).to_be_attached()
    button(page, "Show me: Setup, ServiceNow").click()
    button(page, "Show me anyway").click()
    expect(page.locator(".drawer")).to_have_count(0)
    expect(page.locator('[data-place="setup.servicenow"]')).to_have_css("outline-width", "4px")


def test_the_next_step_asks_before_a_window_with_typed_text_closes(page, helper):
    if not phone(page):
        return  # there is room for both: Help does not fold, so there is no strip
    helper.had("Where?", STEPS)
    open_help(page)
    button(page, "Show me: Setup, ServiceNow").click()
    expect(page.locator('[data-place="setup.servicenow"]')).to_have_css("outline-width", "4px")
    visit(page, "agents")
    button(page, "Add a project").first.click()
    typed = page.locator(".drawer").get_by_role("textbox").last
    typed.fill("orders")
    button(page, "Next step").click()
    button(page, "Next step").click()
    asks = panel(page).get_by_text("This closes the open window. Your text there is lost.")
    expect(asks).to_be_visible()
    button(page, "Stay here").click()
    expect(typed).to_have_value("orders")
    button(page, "Show me: Setup, ServiceNow").click()  # and from the start once more
    expect(asks).to_be_visible()
    button(page, "Stay here").click()
    button(page, "Show me: Setup, Pause the agent").click()
    button(page, "Show me anyway").click()
    expect(page.locator(".drawer")).to_have_count(0)
    expect(page.locator('[data-place="setup.pause"]')).to_have_css("outline-width", "4px")
    expect(page.locator(".help-strip").get_by_text("3. Pause the agent.")).to_be_visible()


# ------------------------------------------------------------- ask about this


def test_an_error_waits_for_a_question_and_help_offers_the_last_one(page, helper, desk):
    page.expected.append("500")
    visit(page, "setup")
    desk.fail["PUT /api/pause"] = (500, "Something went wrong on our side. Try again in a minute.")
    button(page, "Pause the agent").click()
    page.locator('[data-keep="pause-now"]').click()
    notice = page.locator(".toast.bad")
    expect(notice).to_be_visible()
    shown = notice.locator("span").first.inner_text()
    page.wait_for_timeout(8500)  # other notices are gone by now
    expect(notice).to_be_visible()
    notice.get_by_role("button", name="Close").click()
    expect(notice).to_have_count(0)
    open_help(page)
    button(page, f"Ask about the last error: {shown}").click()
    expect(box(page)).to_have_value("What does this mean, and what should I do?")
    assert not helper.asked  # the person presses Send
    button(page, "Send").click()
    until(page, lambda: helper.asked)
    error = helper.asked[0]["about"]["error"]
    assert (error["shown"], error["method"], error["path"], error["status"]) == (shown, "PUT", "/api/pause", 500)
    assert helper.asked[0]["recent"][-1]["path"] == "/api/pause"


def test_an_error_asked_about_while_a_question_waits_stays(page, helper, desk):
    page.expected += ["429", "500"]
    helper.will("The first answer.", "The second answer.")
    visit(page, "setup")
    helper.dev(full=True)
    open_help(page)
    ask(page, "First")
    expect(panel(page).get_by_text("Help is answering others.", exact=False)).to_be_visible()
    if phone(page):
        button(page, "Close").click()
    desk.fail["PUT /api/pause"] = (500, "Something went wrong on our side. Try again in a minute.")
    button(page, "Pause the agent").click()
    page.locator('[data-keep="pause-now"]').click()
    page.locator(".toast.bad").get_by_role("button", name="Ask about this").click()
    chip = page.locator(".help-chip")
    expect(chip).to_contain_text("“")
    helper.dev(full=False)
    expect(panel(page).get_by_text("The first answer.")).to_be_visible(timeout=12000)
    expect(chip).to_contain_text("“")
    expect(box(page)).to_have_value("What does this mean, and what should I do?")
    button(page, "Send").click()
    expect(panel(page).get_by_text("The second answer.")).to_be_visible()
    assert helper.asked[-1]["about"]["error"]["path"] == "/api/pause"
    expect(chip).not_to_contain_text("“")


def test_a_failed_screen_and_an_open_step_can_be_asked_about(page, helper, desk):
    page.expected.append("500")
    desk.fail["GET /api/history"] = (500, "internal error")
    visit(page, "history")
    page.locator("#content").get_by_role("button", name="Ask about this").click()
    expect(page.locator(".help-chip")).to_contain_text("Looking at: History. “")
    button(page, "Close").click()
    expect(page.locator("#content").get_by_role("button", name="Ask about this")).to_be_focused()
    desk.ready_at = 0
    desk.step("messages", state="todo", proof="")
    visit(page, "setup")
    row = page.locator('[data-place="setup.messages"]')
    row.get_by_role("button", name="Ask about this").click()
    expect(box(page)).to_have_value("How do I get “Where your team hears it” done?")
    button(page, "Send").click()
    until(page, lambda: helper.asked)
    assert helper.asked[0]["about"]["place"] == "setup.messages"


def test_a_crew_room_that_does_not_open_can_be_asked_about(page, helper, desk):
    page.expected.append("500")
    desk.fail["GET /api/board"] = (500, "Something went wrong on our side.")
    page.reload()
    page.locator(".boot-error").get_by_role("button", name="Ask about this").click()
    button(page, "Send").click()
    until(page, lambda: helper.asked)
    assert helper.asked[0]["about"]["screen"] == "start"
    assert helper.asked[0]["about"]["error"]["path"] == "/api/board"


def test_sign_in_help_needs_no_session_and_no_help(page, helper):
    page.wait_for_function("window.crewDev")
    page.evaluate("crewDev.signin.step = 'signin'; sessionStorage.clear(); crewDev.renderStart()")
    button(page, "Trouble signing in?").click()
    expect(panel(page).get_by_text("“This account is turned off”")).to_be_visible()
    expect(page.locator(".help-foot")).to_be_hidden()
    assert fits(page)
    page.keyboard.press("Escape")
    expect(button(page, "Trouble signing in?")).to_be_focused()


# --------------------------------------------------------- when it can't answer


def test_not_turned_on_in_aws_gives_the_admin_the_steps(page, helper):
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    helper.will("not-ready", "starting", "Ready now.")
    open_help(page)
    ask(page, "Hello?")
    expect(panel(page).get_by_text("Help is not turned on yet. Ask your admin.")).to_be_visible()
    button(page, "Copy for your admin").click()
    until(page, lambda: "make bootstrap" in page.evaluate("navigator.clipboard.readText()"))
    copied = page.evaluate("navigator.clipboard.readText()")
    assert "Claude Sonnet 5.5" in copied and "AWS Sales" in copied
    panel(page).get_by_text("Open the guide").click()
    panel(page).locator(".help-guide li button").first.click()
    expect(panel(page).locator(".help-part")).to_be_visible()
    button(page, "Back").click()
    button(page, "Try again").click()  # this asks AWS again
    expect(panel(page).get_by_text("AWS is still turning this on. It can take 15 minutes.")).to_be_visible()
    button(page, "Try again").click()
    expect(box(page)).to_be_visible()


def test_the_daily_limit_says_when_it_ends_and_shows_the_guide(page, helper, desk):
    page.expected.append("429")
    desk.pause = {"on": True, "by": ME, "at": int(time.time())}
    page.reload()
    helper.dev(used=4.2)
    open_help(page)
    expect(page.locator(".help-note")).to_have_text("About 0.80 of 5 USD left today.")
    helper.dev(used=4.9)  # colleagues asked meanwhile
    ask(page, "What now?")
    at = page.evaluate("at => new Date(at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })", helper.state()["budget"]["resetsAt"])
    expect(panel(page).get_by_text(f"Help has reached today's limit of 5 USD. It works again at {at}.")).to_be_visible()
    expect(panel(page).get_by_text("Open the guide")).to_be_visible()
    expect(box(page)).to_have_value("What now?")
    expect(button(page, "Send")).to_have_attribute("aria-disabled", "true")
    helper.dev(used=0)  # the next day
    button(page, "Close").click()
    open_help(page)
    expect(button(page, "Send")).to_have_attribute("aria-disabled", "false")


def test_no_connection_keeps_the_question(page, helper):
    page.expected += ["ERR_INTERNET_DISCONNECTED"]
    helper.will("Here is the answer.")
    open_help(page)
    page.context.set_offline(True)
    ask(page, "Are you there?")
    expect(panel(page).get_by_text("No connection. Your question is kept. Try again when you are online.").first).to_be_visible()
    expect(box(page)).to_have_value("Are you there?")
    page.context.set_offline(False)
    panel(page).get_by_role("button", name="Try again").first.click()
    expect(panel(page).get_by_text("Here is the answer.")).to_be_visible()
    expect(box(page)).to_have_value("")
    assert len([m for m in helper.state()["messages"] if m["role"] == "person"]) == 1


def test_try_again_sends_what_is_in_the_box_now(page, helper):
    page.expected += ["ERR_INTERNET_DISCONNECTED"]
    helper.will("Here is the answer.", "And another one.")
    open_help(page)
    for first, then, sent in (("Old words", "Corrected words", "Corrected words"), ("Only these", "", "Only these")):  # the second time the box is empty
        page.context.set_offline(True)
        ask(page, first)
        expect(button(page, "Try again").first).to_be_visible()
        box(page).fill(then)
        page.context.set_offline(False)
        page.locator('[data-keep="help-again"]').click()
        expect(box(page)).to_have_value("")
        until(page, lambda: [m["text"] for m in helper.state()["messages"] if m["role"] == "person"][-1:] == [sent])  # noqa: B023
        expect(button(page, "Stop")).to_have_count(0, timeout=15000)
    assert helper.asked[-1]["text"] == "Only these"


def test_try_again_never_sends_a_file_that_is_still_asked_about(page, helper):
    page.expected += ["ERR_INTERNET_DISCONNECTED"]
    helper.will("I read it.")
    open_help(page)
    page.context.set_offline(True)
    ask(page, "What is wrong here?")
    expect(button(page, "Try again").first).to_be_visible()
    page.context.set_offline(False)
    give(page, ("app.log", "text/plain", b"password=not-a-real-one"))
    question = panel(page).get_by_text("This looks like it has a password in it. Remove it, or send it anyway?")
    expect(question).to_be_visible()
    asked = len(helper.asked)
    page.locator('[data-keep="help-again"]').click()
    page.wait_for_timeout(500)
    assert helper.in_bucket() == 0 and len(helper.asked) == asked
    expect(question).to_be_visible()
    expect(box(page)).to_have_value("What is wrong here?")
    button(page, "Send it anyway").click()
    button(page, "Send").click()
    expect(panel(page).get_by_text("I read it.")).to_be_visible()
    assert [f["name"] for f in helper.sent_files()] == ["app.log"]


def test_try_again_pressed_twice_asks_once(page, helper):
    helper.will("failed", "Now it works.")
    open_help(page)
    ask(page, "Hello?")
    again = page.locator('[data-keep="help-again"]')
    expect(again).to_be_visible()
    held, stops = [], []
    page.on("request", lambda r: stops.append(r.url) if r.url.endswith("/api/assistant/stop") else None)
    page.route("**/api/assistant/messages", lambda route: held.append(route))
    again.evaluate("(el) => { el.click(); el.click(); }")
    until(page, lambda: held)
    page.wait_for_timeout(200)
    expect(again).to_have_count(0)
    for route in held:
        route.fallback()
    expect(panel(page).get_by_text("Now it works.")).to_be_visible()
    assert len(helper.asked) == 2 and not stops


def test_a_question_after_one_that_was_taken_back_on_its_way_is_sent(page, helper):
    helper.will("The first answer takes its time. " + "word " * 600, "The second answer.")
    open_help(page)
    held = []
    page.route("**/api/assistant/messages", lambda route: held.append(route))
    ask(page, "First")
    until(page, lambda: len(held) == 1)
    answer = held[0].fetch()  # the server has it, the page does not know yet
    button(page, "Stop").click()
    ask(page, "Second")
    until(page, lambda: len(held) == 2)
    with page.expect_response("**/api/assistant/stop"):
        held[0].fulfill(response=answer)
    until(page, lambda: not helper.state()["busy"])
    held[1].fallback()
    expect(panel(page).get_by_text("The second answer.")).to_be_visible(timeout=10000)
    expect(box(page)).to_have_value("")


@pytest.mark.parametrize("code,words", [("busy", "AWS is busy. Try again in a minute."), ("refused", "I can't help with that one."), ("failed", "That didn't work. Try again in a moment.")])
def test_what_went_wrong_has_its_own_sentence(page, helper, code, words):
    helper.will(code, "Now it works.")
    open_help(page)
    ask(page, "Hello?")
    expect(panel(page).get_by_text(words)).to_be_visible()
    if code == "refused":
        expect(panel(page).get_by_role("button", name="Try again")).to_have_count(0)
        return
    panel(page).get_by_role("button", name="Try again").click()
    expect(panel(page).get_by_text("Now it works.")).to_be_visible()
    assert [q["text"] for q in helper.asked] == ["Hello?", "Hello?"]


def test_a_full_house_sends_the_question_by_itself_and_stop_takes_it_back(page, helper):
    page.expected.append("429")
    waits = panel(page).get_by_text("Help is answering others. Your question is sent as soon as it can.")
    helper.will("Your turn.")
    helper.dev(full=True)
    open_help(page)
    ask(page, "First")
    expect(waits).to_be_visible()
    helper.dev(full=False)
    expect(panel(page).get_by_text("Your turn.")).to_be_visible(timeout=12000)
    expect(button(page, "Stop")).to_have_count(0)
    helper.dev(full=True)
    ask(page, "Second")
    expect(waits).to_be_visible()
    button(page, "Stop").click()
    expect(box(page)).to_have_value("Second")
    asked = len(helper.asked)
    page.wait_for_timeout(3500)
    assert len(helper.asked) == asked


def test_an_answer_can_be_stopped_and_a_cut_one_goes_on(page, helper):
    helper.will("Well, this one takes its time. " + "word " * 600, "cut", "The rest.")
    open_help(page)
    ask(page, "Long one")
    expect(panel(page).get_by_text("Well, this one")).to_be_visible()
    button(page, "Stop").click()
    expect(button(page, "Stop")).to_have_count(0)
    ask(page, "Again")
    expect(panel(page).get_by_text("This answer was cut off.").last).to_be_visible()
    button(page, "Go on").click()
    expect(panel(page).get_by_text("The rest.")).to_be_visible()


def test_an_answer_that_was_lost_on_its_way_is_found_and_not_paid_twice(page, helper):
    page.expected += ["ERR_FAILED", "ERR_INTERNET_DISCONNECTED"]
    helper.will("The first answer.", "A second answer.")
    lost = []

    def lose(route):
        if route.request.method != "POST":
            route.fallback()
            return
        lost.append(route.fetch().status)  # the server has it, the browser never hears of it
        route.abort()
    page.route("**/api/assistant/messages", lose)
    open_help(page)
    give(page, ("notes.txt", "text/plain", b"notes"))
    expect(page.locator(".help-file")).to_contain_text("Ready")
    ask(page, "A costly question")
    expect(panel(page).get_by_text("The first answer.")).to_be_visible(timeout=10000)
    expect(box(page)).to_have_value("")
    expect(page.locator(".help-file")).to_have_count(0)
    expect(panel(page).get_by_text("No connection.")).to_have_count(0)
    assert lost == [202]
    # Pressed again before the page could look: the same question has the same number.
    page.route(re.compile(r"/api/assistant(\?.*)?$"), lambda route: route.abort())
    ask(page, "Another one")
    expect(panel(page).get_by_text("No connection.").first).to_be_visible()
    page.unroute("**/api/assistant/messages")
    button(page, "Try again").click()
    until(page, lambda: len(helper.asked) == 3)
    page.unroute(re.compile(r"/api/assistant(\?.*)?$"))
    expect(panel(page).get_by_text("A second answer.")).to_be_visible(timeout=10000)
    assert helper.asked[1]["ask"] == helper.asked[2]["ask"] != helper.asked[0]["ask"]
    assert [m["text"] for m in helper.state()["messages"] if m["role"] == "person"] == ["A costly question", "Another one"]


def test_files_added_or_taken_away_while_a_question_waits(page, helper):
    page.expected.append("429")
    helper.will("I read it.")
    helper.dev(full=True)
    open_help(page)
    give(page, ("a.txt", "text/plain", b"a"), ("b.txt", "text/plain", b"b"))
    expect(page.locator(".help-file").nth(1)).to_contain_text("Ready")
    ask(page, "Read this")
    expect(panel(page).get_by_text("Help is answering others.", exact=False)).to_be_visible()
    give(page, ("later.txt", "text/plain", b"later"))
    expect(page.locator(".help-file").nth(2)).to_contain_text("Ready")
    button(page, "Remove a.txt").click()
    helper.dev(full=False)
    expect(panel(page).get_by_text("I read it.")).to_be_visible(timeout=12000)
    expect(page.locator(".help-file")).to_have_count(1)
    expect(page.locator(".help-file")).to_contain_text("later.txt")
    assert [f["name"] for f in helper.sent_files()] == ["b.txt"]


def test_go_on_leaves_the_next_question_and_its_files_alone(page, helper):
    helper.will("cut", "The rest.")
    open_help(page)
    ask(page, "Long one")
    expect(button(page, "Go on")).to_be_visible()
    box(page).fill("my own next question")
    give(page, ("notes.txt", "text/plain", b"notes"))
    expect(page.locator(".help-file")).to_contain_text("Ready")
    button(page, "Go on").click()
    expect(panel(page).get_by_text("The rest.")).to_be_visible()
    assert helper.asked[1]["files"] == []
    expect(page.locator(".help-file")).to_contain_text("notes.txt")
    expect(box(page)).to_have_value("my own next question")


def test_a_document_over_the_limit_of_a_day_is_refused_without_a_price(page, helper):
    page.expected.append("413")
    helper.will("Yes, it does.")
    open_help(page)
    give(page, ("book.pdf", "application/pdf", b"%PDF-1.7\n" + b"<< /Type /Page >>\n" * 200 + b"%%EOF"))
    expect(page.locator(".help-file")).to_contain_text("Ready")
    ask(page, "Read this")
    expect(panel(page).get_by_text("This is too long for the limit of 5 USD a day", exact=False)).to_be_visible()
    expect(panel(page).get_by_text("Help has reached today's limit", exact=False)).to_have_count(0)
    button(page, "Remove book.pdf").click()
    button(page, "Send").click()
    expect(panel(page).get_by_text("Yes, it does.")).to_be_visible()


def test_the_first_time_help_opens_the_box_takes_the_words(page, helper):
    page.route(re.compile(r"/api/assistant$"), lambda route: (time.sleep(0.4), route.fallback()))
    open_help(page)
    if phone(page):  # the keyboard would cover what is there to read
        expect(page.locator("#help-title")).to_be_focused()
        return
    expect(box(page)).to_be_focused()
    page.keyboard.type("hello")
    expect(box(page)).to_have_value("hello")


def test_the_open_guide_stays_open(page, helper):
    helper.will("failed")
    open_help(page)
    ask(page, "Hello?")
    panel(page).get_by_text("Open the guide").click()
    part = panel(page).locator(".help-guide li button").first
    expect(part).to_be_visible()
    page.evaluate("import('/ui.js').then((m) => { m.failures.push({ at: Date.now(), shown: 'x' }); })")
    give(page, ("a.txt", "text/plain", b"a"))
    expect(page.locator(".help-file")).to_contain_text("Ready")
    expect(part).to_be_visible()


def test_a_low_window_leaves_room_to_read_and_reaches_every_button(page, helper):
    helper.had("Where?", STEPS)
    for width, height in ((640, 360), (844, 390)):
        page.set_viewport_size({"width": width, "height": height})
        if not panel(page).is_visible():
            open_help(page)
        room = lambda: page.locator(".help-body").bounding_box()["height"]  # noqa: E731
        assert room() >= 100, (width, height)
        if not page.locator(".help-file").count():
            give(page, ("a.txt", "text/plain", b"a"), ("b.txt", "text/plain", b"b"))
        expect(page.locator(".help-file").nth(1)).to_contain_text("Ready")
        assert room() >= 90 and page.locator(".help-foot").bounding_box()["y"] + page.locator(".help-foot").bounding_box()["height"] <= height
        button(page, "Add").click()
        send = page.locator(".help-send")
        send.scroll_into_view_if_needed()
        at = send.bounding_box()
        assert at["y"] >= 0 and at["y"] + at["height"] <= height and room() >= 90
        page.keyboard.press("Escape")
        assert fits(page)


def test_a_costly_file_is_sent_only_after_a_yes(page, helper):
    helper.will("I read it.")
    open_help(page)
    give(page, ("report.pdf", "application/pdf", b"%PDF-1.7\n" + b"<< /Type /Page >>\n" * 60 + b"%%EOF"))
    expect(page.locator(".help-file")).to_contain_text("Ready")
    ask(page, "Read this")
    question = panel(page).get_by_text(re.compile(r"This is a long document\. Reading it costs about 0\.\d\d of today's 5 USD\. Send it\?"))
    expect(question).to_be_visible()
    button(page, "Don't send").click()
    expect(question).to_have_count(0)
    expect(box(page)).to_have_value("Read this")
    button(page, "Send").click()
    button(page, "Send it").click()
    expect(panel(page).get_by_text("I read it.")).to_be_visible()
    assert [q["confirm"] for q in helper.asked] == [False, False, True]


def test_a_file_that_is_gone_goes_up_again(page, helper):
    page.expected.append("400")
    helper.will("I read it.")
    open_help(page)
    with page.expect_response(lambda answer: answer.url.endswith("/api/assistant/files")) as made:
        give(page, ("notes.txt", "text/plain", b"notes"))
    expect(page.locator(".help-file")).to_contain_text("Ready")
    page.request.delete(f"{helper.home}api/assistant/files/{made.value.json()['id']}")  # as after a day
    ask(page, "Read this")
    expect(panel(page).get_by_text("A file is no longer here. Add it again.")).to_be_visible()
    button(page, "Try again").click()
    expect(panel(page).get_by_text("I read it.")).to_be_visible()
    assert [f["data"] for f in helper.sent_files()] == [b"notes"]


def test_a_refused_question_does_not_answer_for_a_file_added_meanwhile(page, helper):
    page.expected.append("400")
    open_help(page)
    with page.expect_response(lambda answer: answer.url.endswith("/api/assistant/files")) as made:
        give(page, ("notes.txt", "text/plain", b"notes"))
    expect(page.locator(".help-file")).to_contain_text("Ready")
    page.request.delete(f"{helper.home}api/assistant/files/{made.value.json()['id']}")  # as after a day
    held = []
    page.route("**/api/assistant/messages", lambda route: held.append(route))
    ask(page, "Read this")
    until(page, lambda: held)
    give(page, ("app.log", "text/plain", b"password=not-a-real-one"))
    question = panel(page).get_by_text("This looks like it has a password in it. Remove it, or send it anyway?")
    expect(question).to_be_visible()
    held[0].fallback()
    expect(panel(page).get_by_text("A file is no longer here. Add it again.")).to_be_visible()
    expect(question).to_be_visible()
    button(page, "Try again").click()
    page.wait_for_timeout(300)
    assert helper.in_bucket() == 0


def test_a_session_that_ends_keeps_the_question_only_for_the_same_person(page, helper, desk):
    page.expected.append("401")
    with_sign_in(page)
    for who, kept in ((ME.upper(), True), ("somebody.else@example.com", False)):
        if not panel(page).is_visible():
            open_help(page)
        box(page).fill("My half question")
        page.evaluate("sessionStorage.removeItem('crew.refresh')")
        helper.refuse("POST", "/api/assistant/messages", 401)
        button(page, "Send").click()
        expect(page.get_by_text("Your session ended. Sign in again. Your question is kept.")).to_be_visible()
        expect(panel(page)).to_be_hidden()
        assert "My half question" not in page.content()
        helper.well("/api/assistant/messages")
        desk.me = who.lower()
        sign_in(page, who)
        if kept:
            expect(box(page)).to_have_value("My half question")
        else:
            expect(button(page, "Help")).to_be_visible()
            open_help(page)
            expect(box(page)).to_have_value("")


def test_a_session_that_ends_for_two_requests_at_once_keeps_the_question(page, helper, desk):
    page.expected.append("401")
    with_sign_in(page)
    poll_quickly(page)
    visit(page, "cases")
    expect(page.locator(".case-row").first).to_be_visible()
    open_help(page)
    box(page).fill("My half question")
    page.evaluate("sessionStorage.removeItem('crew.refresh')")
    desk.fail.update({"GET /api/board": (401, "sign in"), "GET /api/cases": (401, "sign in")})
    expect(page.get_by_text("Your session ended. Sign in again.")).to_be_visible(timeout=10000)
    page.wait_for_timeout(300)  # the second refusal
    expect(page.get_by_text("Your session ended. Sign in again. Your question is kept.")).to_be_visible()
    desk.fail.clear()
    sign_in(page, ME)
    expect(box(page)).to_have_value("My half question")


def test_signing_out_leaves_nothing_on_the_page(page, helper):
    open_help(page)
    held = []
    page.route(re.compile(r"/api/assistant/files/\w+/0$"), lambda route: held.append(route))
    give(page, ("notes.txt", "text/plain", b"private notes"))
    expect(panel(page).get_by_text("Sending,", exact=False)).to_be_visible()
    box(page).fill("private question")
    if phone(page):
        button(page, "Close").click()
    button(page, "Sign out").click()
    expect(page.locator(".start")).to_be_visible()
    for route in held:
        route.abort()
    page.wait_for_timeout(200)
    assert "private" not in page.content() and "notes.txt" not in page.content()
    assert page.evaluate("document.querySelector('#help-text').value") == ""
    expect(button(page, "Help")).to_be_hidden()


def test_a_question_that_failed_is_gone_for_the_next_person(page, helper, desk):
    page.expected += ["ERR_INTERNET_DISCONNECTED"]
    with_sign_in(page)
    open_help(page)
    page.context.set_offline(True)
    ask(page, "private question")
    expect(panel(page).get_by_text("No connection.", exact=False).first).to_be_visible()
    page.context.set_offline(False)
    if phone(page):
        button(page, "Close").click()
    button(page, "Sign out").click()
    button(page, "Get started").click()
    asked = len(helper.asked)
    desk.me = "somebody.else@example.com"
    sign_in(page, desk.me)
    open_help(page)
    expect(panel(page).get_by_text("Knows this app.", exact=False)).to_be_visible()
    expect(panel(page).get_by_text("No connection.", exact=False)).to_have_count(0)
    expect(button(page, "Try again")).to_have_count(0)
    assert len(helper.asked) == asked


def test_a_new_conversation_and_what_is_kept(page, helper):
    helper.had("Old question", "Old answer")
    open_help(page)
    expect(panel(page).get_by_text("Old answer")).to_be_visible()
    button(page, "New conversation").click()
    expect(panel(page).get_by_text("Knows this app. Your agents know your projects.")).to_be_visible()
    expect(panel(page).get_by_text("Old answer")).to_have_count(0)
    button(page, "What is kept").click()
    expect(panel(page).get_by_text("The conversation is only yours", exact=False)).to_be_visible()
    page.keyboard.press("Escape")
    expect(box(page)).to_be_visible()


def test_the_switch_on_setup_turns_help_off_for_everybody(page, helper, desk):
    visit(page, "setup")
    switch = page.get_by_role("checkbox", name="Help for everybody")
    expect(switch).to_be_checked()
    switch.click()
    expect(button(page, "Help")).to_be_hidden()
    expect(switch).not_to_be_checked()
    expect(page.locator(".ask-help")).to_have_count(0)
    switch.click()
    expect(button(page, "Help")).to_be_visible()


def test_help_switched_off_by_somebody_else_keeps_what_is_typed(page, helper):
    poll_quickly(page)
    open_help(page)
    box(page).fill("a long question I am writing")
    page.request.put(helper.home + "api/assistant/switch", data={"on": False})
    expect(panel(page)).to_be_hidden(timeout=15000)
    expect(page.locator(".toast")).to_contain_text("Help was switched off for everybody. Your question is kept")
    assert page.evaluate("document.activeElement.id") == "content"
    assert "a long question" not in page.content()
    page.request.put(helper.home + "api/assistant/switch", data={"on": True})
    expect(button(page, "Help")).to_be_visible(timeout=15000)
    open_help(page)
    expect(box(page)).to_have_value("a long question I am writing")


def test_help_is_checked_from_setup(page, helper, desk):
    helper.will("starting", "Ready now.")
    desk.help.update(state="warn", help="Press Check Help to see if it works.")
    visit(page, "setup")
    check = button(page, "Check Help")
    check.click()
    expect(page.locator(".toast.bad")).to_contain_text("AWS is still turning this on.")
    expect(check).to_be_visible()
    check.click()
    expect(page.locator(".toast.good")).to_contain_text("Help works.")
    assert helper.state()["state"] == "on"


# ---------------------------------------------------------------------- files


def test_files_have_a_card_each_and_one_bad_one_does_not_stop_the_others(page, helper):
    page.expected.append("415")
    open_help(page)
    button(page, "Add").click()
    menu = page.locator(".help-menu")
    expect(menu.get_by_text(LIMIT_WORDS)).to_be_visible()
    expect(menu.get_by_text("Doesn't work: zip files, programs, files with macros.")).to_be_visible()
    page.keyboard.press("Escape")
    expect(menu).to_be_hidden()
    big = b"%PDF-1.7\n<< /Type /Page >>\n" + b"x" * LIMITS["partBytes"] + b"\n%%EOF"
    helper.will("Here is the answer.")
    give(page, ("screen.png", "image/png", picture(page)), ("report.pdf", "application/pdf", big), ("locked.pdf", "application/pdf", b"%PDF-1.7\ntrailer << /Encrypt 5 0 R >>\n%%EOF"),
         ("tools.zip", "application/zip", b"PK\x03\x04"), ("app.log", "text/plain", b"all is well here\n" * 8000))
    cards = page.locator(".help-file")
    expect(cards).to_have_count(5)
    expect(cards.nth(1)).to_contain_text("Ready")
    expect(cards.nth(2)).to_contain_text("This file has a password. Save a copy without it and add that.")
    expect(cards.nth(3)).to_contain_text("This kind of file can't be added.")
    expect(cards.nth(4)).to_contain_text("Long file. Help reads the start, the end and the lines around errors.")
    assert helper.in_bucket() == 2  # a picture stays here until it is sent
    expect(page.locator("#help .sr[role=status]")).to_contain_text("4 files added. 1 could not be added.")
    ask(page, "What is in these?")
    expect(panel(page).get_by_text("Here is the answer.")).to_be_visible()
    sent = helper.sent_files()
    assert [(f["name"], f["kind"]) for f in sent] == [("screen.png", "picture"), ("report.pdf", "document"), ("app.log", "text")]
    assert sent[1]["data"] == big
    expect(cards).to_have_count(0)
    expect(panel(page).locator(".help-names li")).to_have_text(["screen.png", "report.pdf", "app.log"])


def test_removing_a_file_makes_room_and_a_lost_upload_can_be_tried_again(page, helper):
    page.expected += ["500", "ERR_FAILED"]
    open_help(page)
    give(page, *[(f"{n}.csv", "text/csv", b"a,b") for n in range(6)])
    cards = page.locator(".help-file")
    expect(cards.nth(5)).to_contain_text("5 documents is the most for one message.")
    button(page, "Remove 0.csv").click()
    expect(cards).to_have_count(5)
    expect(cards.last).to_contain_text("Ready")
    until(page, lambda: helper.in_bucket() == 5)
    helper.refuse("POST", "/api/assistant/files", 500)
    give(page, ("a.log", "text/plain", b"a"))
    expect(cards.last).to_contain_text("The connection was lost.")
    helper.well("/api/assistant/files")
    cards.last.get_by_role("button", name="Try again").click()
    expect(cards.last).to_contain_text("Ready")


def test_a_likely_password_is_asked_about_before_it_leaves(page, helper):
    open_help(page)
    give(page, ("app.log", "text/plain", b"password=not-a-real-one"))
    expect(panel(page).get_by_text("This looks like it has a password in it. Remove it, or send it anyway?")).to_be_visible()
    assert helper.in_bucket() == 0
    box(page).fill("Look")
    expect(button(page, "Send")).to_have_attribute("aria-disabled", "true")
    button(page, "Send it anyway").click()
    until(page, lambda: helper.in_bucket() == 1)


def test_an_empty_file_and_one_in_other_letters_say_what_is_wrong(page, helper):
    open_help(page)
    give(page, ("a.log", "text/plain", b""), ("export.csv", "text/csv", b"Namn;\xc5r\r\n"))
    cards = page.locator(".help-file")
    expect(cards.nth(0)).to_contain_text("This file is empty.")
    expect(cards.nth(1)).to_contain_text("The letters in this file can't be read. Save it as UTF-8 and add the new one. In Excel, choose CSV UTF-8.")
    assert helper.in_bucket() == 0


def test_very_long_text_becomes_a_file_and_a_pasted_picture_a_card(page, helper):
    open_help(page)
    paste = """([text, files]) => { const data = new DataTransfer(); if (text) data.setData("text/plain", text); for (const f of files) data.items.add(new File(["GIF89a"], f, { type: "text/plain" }));
      document.getElementById("help-text").dispatchEvent(new ClipboardEvent("paste", { bubbles: true, cancelable: true, clipboardData: data })); }"""
    page.evaluate(paste, ["x" * 9000, []])
    expect(page.locator(".help-file")).to_contain_text("Pasted text.txt")
    expect(box(page)).to_have_value("")
    page.evaluate(paste, ["", ["notes.log"]])
    expect(page.locator(".help-file")).to_have_count(2)
    page.evaluate(paste, ["A1\tB1", ["cells.png"]])  # Excel sends a picture along with the text
    page.wait_for_timeout(200)
    expect(page.locator(".help-file")).to_have_count(2)


def test_only_the_edited_picture_leaves_the_device(page, helper):
    open_help(page)
    give(page, ("screen.png", "image/png", picture(page, 400, 200)))
    button(page, "Cut or cover").click()
    stage = page.locator(".edit-stage canvas")
    expect(stage).to_be_visible()
    for keys in ("Shift+Tab", "Shift+Tab", "Shift+Tab"):  # what is under the editor can't be reached
        page.keyboard.press(keys)
        assert page.evaluate("!document.activeElement.closest('#help') || document.activeElement.closest('.help-editor') !== null")
    at = stage.bounding_box()
    page.mouse.move(at["x"] + at["width"] * 0.7, at["y"] + 1)
    page.mouse.down()
    page.mouse.move(at["x"] + at["width"] - 1, at["y"] + at["height"] - 1, steps=4)
    page.mouse.up()
    button(page, "Cover this").click()
    page.locator(".edit-stage").focus()
    page.keyboard.press("ArrowLeft")  # the keyboard draws a box too
    expect(page.locator(".edit-box")).to_be_visible()
    button(page, "Use this picture").click()
    expect(page.locator(".help-editor")).to_have_count(0)
    assert page.evaluate("document.querySelectorAll('#help [inert]').length") == 0
    ask(page, "What is this?")
    until(page, lambda: helper.asked and not helper.state()["busy"])
    seen = pixels(page, helper.sent_files()[0]["data"])
    assert (seen["size"], seen["left"], seen["right"]) == ([400, 200], [255, 255, 255], [0, 0, 0])
    assert helper.in_bucket() == 1


def test_a_part_of_a_picture_can_be_kept_and_a_photo_loses_its_location(page, helper):
    open_help(page)
    photo = picture(page, 3000, 1000, "image/jpeg")
    where = b"Exif\x00\x00GPSLatitude 59.33"
    photo = photo[:2] + b"\xff\xe1" + (len(where) + 2).to_bytes(2, "big") + where + photo[2:]
    give(page, ("photo.jpg", "image/jpeg", photo), ("small.png", "image/png", picture(page, 400, 200)))
    expect(page.locator(".help-file")).to_have_count(2)
    page.locator(".help-file").nth(1).get_by_role("button", name="Cut or cover", exact=True).click()
    page.locator(".edit-stage").press("ArrowUp")
    button(page, "Keep only this").click()
    button(page, "Use this picture").click()
    ask(page, "And these?")
    until(page, lambda: helper.asked and not helper.state()["busy"])
    big, small = (f["data"] for f in helper.sent_files())
    assert b"GPSLatitude" in photo and b"GPSLatitude" not in big
    assert pixels(page, big)["size"] == [2576, 859]
    width, height = pixels(page, small)["size"]
    assert 155 <= width <= 165 and 75 <= height <= 85


def test_one_sign_shows_where_files_can_be_dropped(page, helper):
    sign = page.locator(".help-drop")
    page.evaluate("document.querySelector('#app').dispatchEvent(new DragEvent('dragover', { bubbles: true, dataTransfer: new DataTransfer() }))")
    assert "help-dragging" not in page.evaluate("document.documentElement.className")  # an agent, or text
    size = page.locator(".help-button").bounding_box()["height"]
    drag(page, "#app", "dragover")
    assert page.locator(".help-button").bounding_box()["height"] > size * 2  # closed: the button is the target
    drag(page, "#app", "drop")  # beside it: nothing happens, and the browser does not open the file
    expect(panel(page)).to_be_hidden()
    drag(page, ".help-button", "drop", ["a.txt", "b.txt"])
    expect(page.locator(".help-file")).to_have_count(2)
    expect(sign).to_be_hidden()
    drag(page, ".help-body", "dragover")
    expect(sign).to_be_visible()
    expect(sign).to_have_text("Drop files here")
    assert "help-over" in page.evaluate("document.documentElement.className")
    drag(page, ".help-body", "drop", ["c.txt"])
    expect(page.locator(".help-file")).to_have_count(3)
    expect(sign).to_be_hidden()


def test_a_picture_of_the_screen_or_how_to_take_one(page, helper):
    open_help(page)
    button(page, "Add").click()
    if phone(page):
        expect(button(page, "Take a picture of my screen")).to_have_count(0)
        button(page, "Hide Help").click()
        expect(button(page, "Back to Help")).to_be_focused()
        expect(page.locator(".help-strip")).to_contain_text("Take the picture with your phone's buttons.")
        button(page, "Back to Help").click()
        expect(panel(page)).to_be_visible()
        return
    page.evaluate("""navigator.mediaDevices.getDisplayMedia = async () => { const c = document.createElement("canvas"); c.width = 320; c.height = 200; const p = c.getContext("2d");
      setInterval(() => { p.fillStyle = "#00f"; p.fillRect(0, 0, 320, 200); }, 30); window.shared = c.captureStream(30); return window.shared; }""")
    button(page, "Take a picture of my screen").click()
    expect(page.locator(".help-editor")).to_be_visible()
    assert page.evaluate("window.shared.getTracks().every((t) => t.readyState === 'ended')")
    button(page, "Cancel").click()
    expect(page.locator(".help-file")).to_contain_text("Screen.png")


def test_the_contract_and_the_page_agree_on_the_limits(page, helper):
    given = page.evaluate("import('/help_files.js').then((m) => m.LIMITS)")
    assert given == CONTRACT["limits"]
    known = page.evaluate("import('/copy.js').then((m) => [Object.keys(m.HELP_SAYS), Object.keys(m.FILE_SAYS)])")
    codes = set(CONTRACT["enums"]["systemCode"]) - {"not-ready"}  # its problem picks the sentence
    assert codes <= set(known[0]) and set(CONTRACT["enums"]["problem"]) - {""} <= set(known[0])
    assert set(CONTRACT["enums"]["fileProblem"]) <= set(known[1])
