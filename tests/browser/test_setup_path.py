"""The setup path as a new user meets it: nothing is connected yet, on the real backend (scripts/crew_dev.py).
At the end of the file: what only a changed answer shows, with fake_desk.py."""

import re

import pytest
from fake_desk import FakeDesk
from playwright.sync_api import expect
from test_crew_room import button, fits, poll_quickly

EMPTY = "all"  # conftest.py: GitHub, Slack and ServiceNow are not connected


@pytest.fixture
def room(page):
    if page.viewport_size["width"] < 500:
        page.set_viewport_size({"width": 375, "height": 740})
    return page


@pytest.fixture
def desk(room):
    fake = FakeDesk()
    fake.attach(room)
    room.reload()
    return fake


def visit(page, address):
    page.evaluate("to => { location.hash = to; }", address)


def opened(page, step):
    """This step is the open one, on the screen, with one main button at most."""
    line = page.locator(f"#setup-{step}")
    expect(line).to_have_attribute("aria-current", "step", timeout=15000)
    expect(line.locator("h3")).to_be_in_viewport()
    expect(page.locator("[aria-current=step]")).to_have_count(1)
    assert page.locator(".btn.go").count() <= 1
    assert fits(page)
    return line


def press_main(page):
    """With the keyboard only: on to the main button from where the focus is, then Enter."""
    for _ in range(25):
        if page.evaluate("document.activeElement.classList.contains('main')"):
            page.keyboard.press("Enter")
            return
        page.keyboard.press("Tab")
    raise AssertionError("the main button is not reached with Tab")


def next_is(page, step, title):
    line = opened(page, step)
    expect(line.locator("h3")).to_be_focused()
    expect(page.locator("#say")).to_have_text(f"Done. Next: {title}.")


def test_a_new_user_walks_the_whole_path_with_the_keyboard(room):
    page = room
    page.get_by_role("link", name="Open Setup").focus()
    page.keyboard.press("Enter")
    github = opened(page, "github")
    expect(github).to_contain_text("Not connected yet.")
    expect(github.locator(".btn.main")).to_have_attribute("target", "_blank")
    expect(github.locator(".btn.main")).to_be_in_viewport()
    expect(page.locator(".pictures")).to_contain_text("Pick acme-ab")
    page.request.post(page.url.split("#")[0] + "api/dev/github", data={})  # the owner presses Install
    button(page, "Look again").focus()
    page.keyboard.press("Enter")

    next_is(page, "project", "Your first project")
    press_main(page)
    button(page, "Add orders-service").focus()
    page.keyboard.press("Enter")

    next_is(page, "agent", "Your first agent")
    expect(page.locator("#setup-agent h3")).to_contain_text("Give orders-service an agent")
    press_main(page)
    expect(page.locator("#agent-name")).to_be_focused()  # filled in, so one press starts it
    expect(page.locator("#sheet-foot")).to_contain_text("orders-service")
    button(page, "Start agent").focus()
    page.keyboard.press("Enter")
    expect(page.locator("#setup-agent")).to_contain_text("is getting ready")

    next_is(page, "messages", "Where your team hears it")
    button(page, "Slack").focus()
    page.keyboard.press("Enter")
    expect(page.locator("#guide-title")).to_be_focused()
    expect(page.get_by_text("Slack, 1 of 4")).to_be_visible()
    button(page, "It is already connected").focus()
    page.keyboard.press("Enter")
    press_main(page)
    page.keyboard.type("https://acme.slack.com/archives/C0456EFGH1")
    page.keyboard.press("Tab")
    page.keyboard.type("#shop-oncall")
    page.expected += ["400"]
    page.keyboard.press("Enter")
    expect(page.locator("[name=team]")).to_be_focused()  # the link does not name the workspace
    expect(page.locator("[name=link]")).to_have_value("https://acme.slack.com/archives/C0456EFGH1")
    page.keyboard.type("T0123ABCD9")
    page.keyboard.press("Enter")
    expect(button(page, "Yes, it arrived")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator("#guide-title")).to_have_text("Who should Slack tag when a person is needed?")
    opened(page, "messages")
    button(page, "Not now").focus()
    page.keyboard.press("Enter")

    next_is(page, "alarms", "Your alarms")
    press_main(page)
    next_is(page, "try", "Try it")
    expect(page.locator("#setup-try")).to_contain_text("your team gets a message marked Test")
    press_main(page)
    expect(page.locator("#setup-try .live li.ok").first).to_contain_text("We saw it")
    expect(page.get_by_text("You are ready. The rest is optional.").first).to_be_visible(timeout=60000)
    expect(page.locator("#content h2").first).to_be_focused()
    expect(page.locator(".conn")).to_have_count(7)
    assert fits(page)
    page.reload()  # the server remembers, so a colleague sees the cards too
    expect(page.locator("#setup-messages")).to_contain_text("#shop-oncall")
    button(page, "Go through the steps again").click()
    expect(page.locator(".path-step.done")).to_have_count(7)
    button(page, "Back to what is connected").click()
    expect(page.locator(".conn")).to_have_count(7)


def test_every_control_can_be_pressed_with_a_thumb(room):
    page = room
    if page.viewport_size["width"] > 500:
        pytest.skip("on a phone")
    visit(page, "setup")
    opened(page, "github")
    button(page, "Show the optional steps").click()
    small = page.locator("#content").evaluate(
        "el => [...el.querySelectorAll('button, a, summary, input')].filter((x) => x.offsetParent && x.getBoundingClientRect().height < 44).map((x) => x.textContent)")
    assert small == []


# --- what only a changed answer shows --------------------------------------------------------

def test_when_private_projects_are_hidden_the_name_comes_first(room):
    page = room
    page.route("**/api/github/repos", lambda route: route.fulfill(json={"repos": [{"name": "site", "description": "", "language": "", "private": False, "imported": False}], "privateVisible": False}))
    visit(page, "setup/project")
    page.locator("#setup-project .btn.main").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("Private projects are not listed. Type the name.")
    name, first = dialog.get_by_label("Project name"), button(page, "Add site")
    assert name.bounding_box()["y"] < first.bounding_box()["y"]
    expect(dialog.get_by_label("Project number")).to_have_count(0)
    expect(dialog).not_to_contain_text("gh api")


def test_what_is_typed_stays_while_the_page_looks_again(room, desk):
    page = room
    poll_quickly(page)
    desk.new_room("github", "project", "agent")
    visit(page, "setup")
    opened(page, "messages")
    button(page, "Slack").click()
    button(page, "It is already connected").click()
    button(page, "I have done that").click()
    page.locator("[name=link]").fill("https://app.slack.com/client/T0123ABCD9/D0456EFGH1")
    page.locator("[name=name]").fill("#ops")
    desk.step("alarms", state="done", proof="1 of 1 have a project")  # a colleague worked on another step
    expect(page.locator("#path-progress")).to_have_text("5 of 7 done")
    expect(page.locator("[name=name]")).to_have_value("#ops")
    expect(page.locator("[name=name]")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.get_by_role("alert").filter(has_text="direct message")).to_be_visible()  # said without asking the server
    expect(page.locator("[name=link]")).to_be_focused()
    assert not [s for s in desk.sent if s[0] == "PUT"]
    page.locator("[name=link]").fill("https://app.slack.com/client/T0123ABCD9/C0456EFGH1")
    page.keyboard.press("Enter")
    button(page, "Yes, it arrived").wait_for()  # this link names the workspace, so it is not asked for
    assert ("PUT", "/api/settings/notify", {"slackChannel": "https://app.slack.com/client/T0123ABCD9/C0456EFGH1", "slackLabel": "#ops"}) in desk.sent
    button(page, "No").click()
    expect(page.locator(".causes li")).to_have_count(2)
    button(page, "Send again").click()
    expect(button(page, "Yes, it arrived")).to_be_visible()


def test_teams_is_connected_with_a_link_that_is_not_shown_again(room, desk):
    page = room
    desk.new_room("github", "project", "agent")
    visit(page, "setup")
    button(page, "Microsoft Teams").click()
    button(page, "I see Workflows").click()
    button(page, "I have the link").click()
    page.locator("[name=link]").fill("https://prod.eu.api.powerplatform.com/secret-part")
    button(page, "Send a test message").click()
    expect(page.get_by_role("alert").filter(has_text="Give the channel a name")).to_be_visible()
    page.locator("[name=name]").fill("Operations")
    button(page, "Send a test message").click()
    desk.step("messages", state="done", proof="Operations")
    button(page, "Yes, it arrived").click()
    expect(page.locator(".guide")).to_contain_text("Add a colleague as co-owner")
    assert "secret-part" not in page.content() + page.url
    button(page, "Continue").click()
    next_is(page, "alarms", "Your alarms")


def test_a_problem_on_the_way_says_who_can_help(room, desk):
    page = room
    desk.new_room("github", "project")
    desk.step("agent", state="problem", who=["github-owner"], help="AWS cannot see orders-service on GitHub. Ask your GitHub owner to add it to the AWS app.",
              adminText=[{"who": "github-owner", "text": "Hi. Please let AWS read orders-service."}])
    visit(page, "setup")
    step = opened(page, "agent")
    expect(step).to_contain_text("AWS cannot see orders-service on GitHub.")
    expect(button(page, "Copy a message for them")).to_be_visible()
    step.get_by_text("Read the message").click()
    expect(step).to_contain_text("Please let AWS read orders-service.")


def test_an_optional_step_is_skipped_and_taken_up_again(room, desk):
    page = room
    desk.new_room()
    visit(page, "setup")
    button(page, "Show the optional steps").click()
    page.locator("#setup-code-fixes button").click()
    opened(page, "code-fixes")
    button(page, "Skip for now").click()
    expect(opened(page, "github").locator("h3")).to_be_focused()  # the button is gone, the place is not
    expect(page.locator("#setup-code-fixes")).to_contain_text("Set up")
    page.locator("#setup-code-fixes button").click()
    opened(page, "code-fixes")
    assert [body["skip"] for _, path, body in desk.sent if path == "/api/setup/skip"] == [True, False]


def test_steps_that_are_done_fold_on_a_phone(room, desk):
    page = room
    desk.new_room("github", "project", "agent")
    visit(page, "setup")
    opened(page, "messages")
    phone = page.viewport_size["width"] < 500
    expect(page.locator("#setup-github")).to_be_visible(visible=not phone)
    if phone:
        page.get_by_role("button", name=re.compile("^4 done")).click()
        expect(page.locator("#setup-github")).to_be_visible()


def test_nothing_moves_for_who_asked_for_less_motion(room, desk):
    page = room
    page.emulate_media(reduced_motion="reduce")
    desk.new_room()
    desk.step("alarms", state="waiting", help="We are looking at your alarms.")
    visit(page, "setup/alarms")
    opened(page, "alarms")
    moving = page.evaluate("document.getAnimations().filter((a) => a.playState === 'running' && (a.effect.getTiming().iterations === Infinity || a.effect.getTiming().duration > 50)).length")
    assert moving == 0


def test_the_card_with_a_problem_comes_first(room, desk):
    page = room
    desk.step("alarms", data={"total": 41, "placed": 39, "unplaced": 2}, proof="39 of 41 have a project")
    desk.step("messages", state="problem", help="The last message could not be sent.")
    desk.notify.update(slackChannel="C0DEFAULT", channels=[{"kind": "slack", "label": "#ops", "confirmedAt": 1766480000, "problem": "The last message could not be sent."},
                                                         {"kind": "teams", "label": "Operations", "confirmedAt": 1766480000, "problem": ""}], emailConfirmedAt=1766480000)
    visit(page, "setup")
    cards = page.locator(".conn")
    expect(cards.nth(0)).to_contain_text("Channels")
    expect(cards.nth(0)).to_contain_text("The last message could not be sent.")
    expect(cards.nth(1)).to_contain_text("2 alarms have no project.")
    expect(cards.nth(2)).not_to_have_class(re.compile("problem"))
    expect(page.get_by_text("2 things need a look")).to_be_visible()
    assert fits(page)
    cards.nth(0).get_by_role("button", name="Fix this").click()
    expect(page.get_by_role("dialog").get_by_role("region", name="Slack")).to_contain_text("The last message could not be sent.")
    page.keyboard.press("Escape")
    expect(cards.nth(0).get_by_role("button", name="Fix this")).to_be_focused()
    cards.nth(1).get_by_role("button", name="Choose for 2 alarms").click()
    expect(page.get_by_role("heading", level=2, name="Alarms")).to_be_focused()
