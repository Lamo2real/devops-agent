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
    again(room)
    return fake


def again(page):
    """Load the page again, and wait until it is there."""
    page.reload()
    expect(page.get_by_role("navigation", name="Screens")).to_be_visible(timeout=15000)


MAIN = "#app .btn.go, .btn.go:visible"  # orange buttons; those in the closed panel of Help are not on the screen


def visit(page, address):
    page.evaluate("to => { location.hash = to; }", address)


def opened(page, step):
    """This step is the open one, on the screen, with one main button at most."""
    line = page.locator(f"#setup-{step}")
    expect(line).to_have_attribute("aria-current", "step", timeout=15000)
    expect(line.locator("h3")).to_be_in_viewport()
    expect(page.locator("[aria-current=step]")).to_have_count(1)
    assert page.locator(MAIN).count() <= 1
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
    expect(page.locator(".pictures li")).to_contain_text(["Capability providers", "press Register", "App registration and Organization", "Read and write", "Press Submit", "Pick acme-ab and press Install"])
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
    expect(page.locator(".conn")).to_have_count(9)
    expect(page.locator(".ready")).to_contain_text(re.compile(r"alarms of your projects.*\d+ of \d+ alarms have no project yet"))
    assert fits(page)
    page.reload()  # the server remembers, so a colleague sees the cards too
    expect(page.locator("#setup-messages")).to_contain_text("#shop-oncall")
    button(page, "Go through the steps again").click()
    expect(page.locator(".path-step.done")).to_have_count(7)
    page.locator("#setup-try button").click()
    button(page, "Start another test case").click()  # too soon: it says so
    expect(page.locator(".toast")).to_contain_text(re.compile("You can start another one in (9|10) minutes"))
    # A step that is put away closes here too, where the address does not change.
    button(page, "Show the optional steps").click()
    page.locator("#setup-code-fixes button").click()
    button(page, "Skip for now").click()
    expect(page.locator("[data-keep=setup-line-code-fixes]")).to_be_focused()
    expect(page.locator("[aria-current=step]")).to_have_count(0)
    button(page, "Back to what is connected").click()
    expect(page.locator(".conn")).to_have_count(9)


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
    assert not desk.sent
    page.locator("[name=link]").fill("https://app.slack.com/client/T0123ABCD9/C0456EFGH1")
    page.keyboard.press("Enter")
    button(page, "Yes, it arrived").wait_for()  # this link names the workspace, so it is not asked for
    assert ("POST", "/api/channels", {"kind": "slack", "address": "https://app.slack.com/client/T0123ABCD9/C0456EFGH1", "name": "#ops", "default": True}) in desk.sent
    button(page, "No").click()
    expect(page.locator(".causes li")).to_have_count(2)
    button(page, "Send again").click()
    expect(button(page, "Yes, it arrived")).to_be_visible()


def test_the_workspace_id_is_kept_where_aws_shows_it_and_can_be_corrected(room, desk):
    page = room
    desk.new_room("github", "project", "agent")
    desk.need_team = True
    visit(page, "setup")
    button(page, "Slack").click()
    team = page.locator("[name=team]")
    team.fill("acme")
    page.keyboard.press("Enter")
    expect(page.get_by_role("alert").filter(has_text="starts with T")).to_be_visible()
    team.fill("T0123ABCD9")
    button(page, "Next").click()
    button(page, "I have done that").click()
    expect(team).to_have_count(0)
    page.locator("[name=link]").fill("https://acme.slack.com/archives/C0456EFGH1")
    page.locator("[name=name]").fill("#ops")
    button(page, "Send a test message").click()
    button(page, "No").click()
    assert desk.sent[0][2] == {"kind": "slack", "address": "https://acme.slack.com/archives/C0456EFGH1", "name": "#ops", "slackTeamId": "T0123ABCD9", "default": True}
    button(page, "Paste another link").click()
    expect(team).to_have_value("T0123ABCD9")
    expect(page.locator("[name=name]")).to_have_value("#ops")
    team.fill("T0456EFGH1")
    page.locator("[name=link]").fill("C0456EFGH1")
    button(page, "Send a test message").click()
    button(page, "Yes, it arrived").wait_for()
    assert [body["slackTeamId"] for _, path, body in desk.sent if path == "/api/channels"] == ["T0123ABCD9", "T0456EFGH1"]


def test_a_channel_that_does_not_work_is_put_away_for_e_mail(room, desk):
    page = room
    desk.new_room("github", "project", "agent")
    visit(page, "setup")

    def slack_fails():
        button(page, "Slack").click()
        button(page, "It is already connected").click()
        button(page, "I have done that").click()
        page.locator("[name=link]").fill("C0456EFGH1")
        page.locator("[name=name]").fill("#ops")
        button(page, "Send a test message").click()
        button(page, "No").click()
    slack_fails()
    button(page, "Do not use this channel").click()
    expect(page.locator(".picks")).to_be_visible()
    assert desk.rows == []

    slack_fails()
    button(page, "Back").click()
    while not page.locator(".picks").count():
        button(page, "Back").click()
    button(page, "E-mail").click()
    button(page, "Send a test").click()
    button(page, "Yes, it arrived").click()
    expect(page.locator("#guide-title")).to_have_text("Stop using #ops?")
    expect(page.locator("#guide-title")).to_be_focused()
    assert page.locator(MAIN).count() == 1 and fits(page)
    desk.step("messages", state="done", proof="E-mail")
    button(page, "Stop using #ops").click()
    next_is(page, "alarms", "Your alarms")
    assert desk.rows == []


FAILED = "The last message could not be sent: the channel is gone. Send a test message."


def test_a_channel_that_stopped_working_is_tested_or_replaced_on_the_path(room, desk):
    page = room
    desk.new_room("github", "project", "agent")
    desk.channel("#oncall", problem=FAILED)
    desk.step("messages", state="problem", help=FAILED)
    visit(page, "setup")
    page.locator('[data-keep="pick-slack"]').click()
    expect(page.locator(".guide")).to_contain_text(FAILED)
    expect(button(page, "Send a test message")).to_be_visible()
    expect(button(page, "Do not use this channel")).to_be_visible()
    assert fits(page)
    button(page, "Connect another channel").click()
    button(page, "I have done that").click()
    page.locator("[name=link]").fill("C0456EFGH1")
    page.locator("[name=name]").fill("#two")
    button(page, "Send a test message").click()
    button(page, "Yes, it arrived").wait_for()
    assert desk.sent[0][2]["default"] is True


def test_a_broken_channel_does_not_keep_e_mail_from_being_used(room, desk):
    page = room
    desk.new_room("github", "project", "agent")
    desk.channel("#oncall", problem=FAILED)
    visit(page, "setup")
    button(page, "E-mail").click()
    button(page, "Send a test").click()
    button(page, "Yes, it arrived").click()
    expect(page.locator("#guide-title")).to_have_text("Stop using #oncall?")


def test_a_broken_teams_channel_gets_its_new_link_and_stays_the_same_one(room, desk):
    page = room
    desk.new_room("github", "project", "agent")
    old = desk.channel("Ops", "teams", problem=FAILED)
    visit(page, "setup")
    page.locator('[data-keep="pick-teams"]').click()
    button(page, "Paste another link").click()
    page.locator("[name=link]").fill("https://prod.eu.api.powerplatform.com/new-part")
    button(page, "Send a test message").click()
    button(page, "Yes, it arrived").wait_for()
    assert ("PUT", f"/api/channels/{old['id']}") in [(method, path) for method, path, _ in desk.sent] and len(desk.rows) == 1


def test_do_not_use_this_channel_takes_it_off_its_project_too(room, desk):
    page = room
    desk.new_room("github", "project", "agent")
    desk.channel("#pay", default=False, repos=("orders-service",), confirmed=0)
    visit(page, "setup")
    page.locator('[data-keep="pick-slack"]').click()
    button(page, "Send a test message").click()
    button(page, "No").click()
    expect(page.locator(".guide")).to_contain_text("Used by orders-service. It is taken off there too.")
    button(page, "Do not use this channel").click()
    expect(page.locator(".toast")).to_contain_text("#pay is not used any more.")
    assert desk.rows == [] and desk.sent[-1][0] == "DELETE"


def test_e_mail_instead_of_a_channel_leaves_the_channel_of_a_project(room, desk):
    page = room
    desk.new_room("github", "project", "agent")
    pay = desk.channel("#pay", repos=("orders-service",), confirmed=0)
    visit(page, "setup")
    button(page, "E-mail").click()
    button(page, "Send a test").click()
    button(page, "Yes, it arrived").click()
    button(page, "Stop using #pay").click()
    expect(page.locator(".toast")).to_contain_text("#pay is not used for every project any more.")
    assert desk.rows == [pay] and pay["usedBy"] == ["orders-service"] and not pay["default"]


def test_a_channel_of_a_colleague_is_never_replaced_without_asking(room, desk):
    page = room
    desk.new_room("github", "project", "agent")
    desk.channel("#ops", "slack", confirmed=0, ident="slack-C0000000001")
    desk.channel("#web", "slack", confirmed=0, ident="slack-C0000000002")
    visit(page, "setup")
    page.locator('[data-keep="pick-slack"]').click()
    expect(page.locator("#guide-title")).to_have_text("Which channel?")
    button(page, "Test #web").click()
    expect(page.locator(".guide")).to_contain_text("Then we know that #web works.")
    assert fits(page)
    button(page, "Back").click()
    button(page, "Connect another channel").click()
    button(page, "It is already connected").click()
    button(page, "I have done that").click()
    expect(page.locator("#guide-title")).to_have_text("Paste the channel's link")
    page.locator("[name=link]").fill("C0456EFGH1")
    page.locator("[name=name]").fill("#new")
    button(page, "Send a test message").click()
    button(page, "Yes, it arrived").wait_for()
    assert [c["name"] for c in desk.rows] == ["#ops", "#web", "#new"]

    page.reload()
    page.locator('[data-keep="pick-slack"]').click()
    button(page, "Test #web").click()
    button(page, "Paste another link").click()
    expect(page.locator("#guide-title")).to_have_text("Paste another link for #web")  # the one that goes is named
    page.locator("[name=link]").fill("C0456EFGH2")
    page.locator("[name=name]").fill("#shop")
    button(page, "Send a test message").click()
    button(page, "Yes, it arrived").wait_for()
    assert [c["name"] for c in desk.rows] == ["#ops", "#new", "#shop"]


def test_a_test_nobody_heard_shows_the_way_to_the_repair(room, desk):
    page = room
    desk.new_room("github", "project", "agent", "messages", "alarms")
    desk.step("try", state="problem", help="We could not reach your team.", data={**desk.step("try")["data"], "caseId": desk.cases[1]["id"], "seen": True, "looked": True, "lost": "messages"})
    visit(page, "setup")
    opened(page, "try")
    button(page, "Send a test message").click()
    opened(page, "messages")
    page.locator("#setup-messages .path-line, #setup-try .path-line").last.click()
    opened(page, "try")
    button(page, "Try again").click()  # the answer names a new case, and the page follows it
    expect(page.locator("#setup-try .working")).to_contain_text("The test is running.")
    expect(page.locator(".toast")).to_have_count(0)


def test_agents_says_that_setup_is_not_finished(room, desk):
    page = room
    page.request.post(page.url.split("#")[0] + "api/repos", data={"name": "orders-service"})
    desk.new_room("github", "project")
    page.reload()
    note = page.get_by_role("note").filter(has_text="Setup is not finished yet.")
    expect(note).to_be_visible()
    assert fits(page)
    desk.ready_at = 1766480000
    page.reload()
    expect(page.get_by_role("heading", name="Your projects")).to_be_visible()
    expect(note).to_have_count(0)
    desk.ready_at = 0
    page.reload()
    note.get_by_role("link", name="Go on with Setup").click()
    opened(page, "agent")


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
    desk.channel("Operations", "teams")
    desk.channel("#ops", problem="The last message could not be sent.")
    desk.email["confirmedAt"] = 1766480000
    visit(page, "setup")
    cards = page.locator(".conn")
    expect(cards.nth(0)).to_contain_text("Channels")
    expect(cards.nth(0)).to_contain_text("The last message could not be sent.")
    expect(cards.nth(1)).to_contain_text("2 alarms have no project.")
    expect(cards.nth(2)).not_to_have_class(re.compile("problem"))
    expect(page.get_by_text("2 things need a look")).to_be_visible()
    assert fits(page)
    cards.nth(0).get_by_role("button", name="Fix this").click()
    dialog = page.get_by_role("dialog", name="#ops")  # the channel that has the problem
    expect(dialog).to_contain_text("The last message could not be sent.")
    expect(button(page, "Send a test")).to_be_visible()
    page.keyboard.press("Escape")
    expect(cards.nth(0).get_by_role("button", name="Fix this")).to_be_focused()
    cards.nth(1).get_by_role("button", name="Choose for 2 alarms").click()
    expect(page.get_by_role("heading", level=2, name="Alarms")).to_be_focused()


def test_what_setup_needs_and_is_gone_is_a_problem_on_its_card(room, desk):
    page = room
    desk.step("github", state="todo", proof="", help="Not connected yet.")
    visit(page, "setup")
    first = page.locator(".conn").first
    expect(page.get_by_text("1 thing needs a look")).to_be_visible()
    expect(first).to_contain_text("Not connected yet.")
    expect(first.get_by_role("button", name="Copy a message for them")).to_be_visible()
    assert fits(page)
    first.get_by_role("button", name="Show the steps").click()
    opened(page, "github")

    desk.step("github", state="done", proof="Connected to acme-ab", help="")
    desk.step("agent", state="todo", proof="", data={"id": "", "name": "", "repo": ""})
    again(page)
    expect(page.locator("#setup-github")).to_be_visible()
    visit(page, "setup")
    expect(first).to_contain_text("No agent is at work, so nobody looks into your alarms.")
    expect(first.get_by_role("button", name="Open Agents")).to_be_visible()
    desk.step("project", state="todo", proof="", data={"name": "", "privateVisible": True})
    again(page)
    expect(page.get_by_text("2 things need a look")).to_be_visible()
    expect(page.locator("#setup-github")).to_contain_text("There is no project yet.")
    expect(page.locator("#setup-github").get_by_role("button", name="Add a project")).to_be_visible()


def test_an_agent_that_waits_for_the_github_owner_can_be_opened_from_its_card(room, desk):
    page = room
    agent = page.request.get(page.url.split("#")[0] + "api/board").json()["agents"]
    if not agent:  # the crew room of this file starts empty
        page.request.post(page.url.split("#")[0] + "api/agents", data={"name": "Scout"})
        again(page)
        agent = page.request.get(page.url.split("#")[0] + "api/board").json()["agents"]
    desk.step("agent", state="problem", who=["github-owner"], help="AWS cannot see shop on GitHub.", data={"id": agent[0]["id"], "name": agent[0]["name"], "repo": "shop"},
              adminText=[{"who": "github-owner", "text": "Hi. Please let AWS read shop."}])
    visit(page, "setup")
    card = page.locator("#setup-agent")
    expect(card.get_by_role("button", name="Copy a message for them")).to_be_visible()
    card.get_by_role("button", name=f"Open {agent[0]['name']}").click()
    expect(page.locator("#sheet-foot")).to_be_visible()


def test_a_card_without_its_sign_in_has_a_message_for_the_admin(room, desk):
    page = room
    step = desk.step("servicenow", state="problem", who=["admin"], proof="", details=[], help="The ServiceNow sign-in could not be read.",
                     adminText=[{"who": "admin", "text": "Hi. Please check the ServiceNow sign-in."}])
    visit(page, "setup")
    card = page.locator("#setup-servicenow")
    expect(card.get_by_role("button", name="Copy a message for them")).to_be_visible()
    step["adminText"] = []  # never a card without a button
    again(page)
    expect(card.get_by_role("button", name="Fix this")).to_be_visible()


@pytest.mark.parametrize("name, data", [("tools", {"names": []}), ("jira", {"site": "", "routes": []}), ("accounts", {"accounts": []})])
def test_a_step_that_cannot_look_leaves_the_other_cards(room, desk, name, data):
    desk.step(name, state="problem", who=["you"], proof="", details=[], adminText=[], help="We could not look just now. Try again.", data=data)
    visit(room, "setup")
    expect(room.locator(".conn")).to_have_count(9)
    expect(room.locator("#setup-aws" if name == "accounts" else f"#setup-{name}")).to_contain_text("We could not look just now. Try again.")


def test_a_step_that_waits_for_an_admin_cannot_be_skipped(room, desk):
    desk.new_room()
    desk.step("accounts", state="waiting", help="Waiting for your AWS admin to link an agent.", adminText=[{"who": "aws-admin", "text": "aws ..."}])
    visit(room, "setup")
    button(room, "Show the optional steps").click()
    room.locator("#setup-accounts button").click()
    opened(room, "accounts")
    expect(button(room, "Skip for now")).to_have_count(0)


def test_e_mail_goes_on_by_itself_when_the_confirmed_channel_is_unticked(room, desk):
    page = room
    desk.channel("#ops")
    desk.channel("#new", default=False, confirmed=0)
    visit(page, "setup")
    button(page, "For every project", exact=False).click()
    dialog = page.get_by_role("dialog")
    dialog.locator('[data-keep="always-email"]').uncheck()
    dialog.locator(".cartridge", has_text="#ops").click()
    dialog.locator(".cartridge", has_text="#new").click()
    expect(dialog.locator('[data-keep="always-email"]')).to_be_checked()
    dialog.locator('[data-keep="channels-save"]').click()
    expect(dialog).to_have_count(0)
    [body] = [body for method, path, body in desk.sent if (method, path) == ("PUT", "/api/settings/notify")]
    assert body["channels"] == [desk.rows[1]["id"]] and "alwaysEmail" not in body


def test_linking_the_agent_sends_no_channels(room, desk):
    page = room
    desk.channel("#shop", default=False, repos=("orders-service",))
    visit(page, "setup")
    button(page, "#shop").click()
    page.get_by_text("Let the agent post its findings here").click()
    button(page, "Link the agent").click()
    expect(button(page, "Link the agent")).to_be_enabled()
    assert [body for method, path, body in desk.sent if path == "/api/repos/orders-service/owner"] == [{"link": True}]
