"""Cases, alarms, channels, setup, ServiceNow, pause and history in a real browser.

The answers come from fake_desk.py (the HTTP API of the contract), so these tests say what the
screens do with every answer: good, refused, late, failed, or changed by somebody else.
"""

import re

import pytest
from fake_desk import ARN, COLLEAGUE, ME, FakeDesk, case
from playwright.sync_api import expect
from test_crew_room import add_agent, button, fits, poll_quickly, wait_for_polls

PROJECTS = ("orders-service", "web-storefront", "platform-infra")


@pytest.fixture
def desk(page):
    for name in PROJECTS:
        page.request.post(page.url + "api/repos", data={"name": name})
    fake = FakeDesk()
    fake.attach(page)
    page.reload()
    expect(page.get_by_role("navigation", name="Screens")).to_be_visible()
    return fake


def default_channel(page):
    """On Setup: the first thing on the card Channels, which opens the sheet of that channel."""
    return page.locator('[data-keep="thing-messages-0"]')


def visit(page, address):
    page.evaluate("to => { location.hash = to; }", address)


def heading(page, name):
    return page.get_by_role("heading", name=name, exact=True)


def rows(page):
    return page.locator(".case-row")


def open_case(page, desk, number):
    visit(page, f"cases/{desk.cases[number]['id']}")
    expect(page.get_by_role("heading", level=2, name=desk.cases[number]["title"])).to_be_visible()


def names_of_buttons_that_do_not_fit(page) -> list[str]:
    return page.evaluate("""() => [...document.querySelectorAll(".btn, .filter, .nav a, .link-btn")].filter((el) => el.offsetParent
      && (el.scrollWidth > el.clientWidth + 1 || el.getBoundingClientRect().right > innerWidth || getComputedStyle(el).whiteSpace !== "nowrap" && !el.closest(".found")))
      .map((el) => el.textContent)""")


# --- cases --------------------------------------------------------------------------------

def test_every_case_is_one_line_with_its_state_and_reason(page, desk):
    page.get_by_role("link", name="Cases 4 waiting for you").click()
    expect(rows(page)).to_have_count(8)
    expect(rows(page).nth(0)).to_contain_text("Waiting for you")
    expect(rows(page).nth(0)).to_contain_text("The agent may only look and tell here, so it did not change the code.")
    expect(rows(page).nth(0)).to_contain_text("Went off 7 times")
    expect(rows(page).nth(1)).to_contain_text("The agent is finding out what is wrong.")  # an open case has no reason yet
    expect(rows(page).nth(2)).to_contain_text("Nobody was reached")
    expect(rows(page).nth(3)).to_contain_text("A fix is ready. Review it and merge it.")
    expect(rows(page).nth(5)).to_contain_text(f"{COLLEAGUE} has it")
    summary = page.get_by_role("region", name="cases in the last 30 days")
    for words in ("64", "23 Fixed", "5 Waiting for you", "2 Working on it", "34 Closed", "14 min", "1 case"):
        expect(summary).to_contain_text(words)
    assert page.title() == "Cases · Crew Room"
    assert fits(page)


def test_filters_show_their_cases_or_say_there_are_none(page, desk):
    visit(page, "cases")
    button(page, "Finished").click()
    expect(rows(page)).to_have_count(2)
    expect(button(page, "Finished")).to_have_attribute("aria-pressed", "true")
    expect(button(page, "Finished")).to_be_focused()
    desk.cases = [c for c in desk.cases if c["shown"] != "Working on it"]
    button(page, "Working on it").click()
    expect(page.get_by_text("The agent is not working on anything")).to_be_visible()


def test_a_page_without_cases_still_leads_to_older_ones(page, desk):
    desk.blank_page = True
    visit(page, "cases")
    button(page, "Show older cases").click()
    expect(rows(page)).to_have_count(8)
    expect(button(page, "Show older cases")).to_have_count(0)


def test_a_new_crew_room_says_what_will_appear(page, desk):
    desk.cases, desk.summary = [], {"total": 0, "fixed": 0, "waiting": 0, "working": 0, "closed": 0, "nobodyReached": 0, "medianMinutesToAnswer": None}
    visit(page, "cases")
    expect(page.get_by_text("No cases yet")).to_be_visible()
    expect(page.locator(".summary")).to_have_count(0)
    page.get_by_role("link", name="See what is set up").click()
    expect(heading(page, "Setup")).to_be_focused()


def test_a_case_tells_its_story_and_a_link_in_the_findings_stays_text(page, desk):
    desk.cases[0]["links"].append(["Odd", "javascript:alert(1)"])
    open_case(page, desk, 0)
    for name in ("What to do next", "What the agent found", "What was done", "What happened"):
        expect(heading(page, name)).to_be_visible()
    expect(page.locator(".case")).to_contain_text("https://attacker.example/login")
    expect(page.locator(".case-body a")).to_have_text(["Alarm in CloudWatch", "Investigation"])
    assert page.locator(".case-body a").first.get_attribute("rel") == "noopener noreferrer"
    expect(page.get_by_role("complementary", name="About this case")).to_contain_text("orders-latency-p95")
    assert fits(page)


def test_what_can_be_pressed_depends_on_the_case(page, desk):
    actions = page.locator(".case-actions .btn")
    open_case(page, desk, 2)
    expect(actions).to_have_text(["Choose its project", "I've got it", "Done", "Investigate again"])
    expect(page.get_by_role("alert")).to_contain_text("Nobody was reached.")
    open_case(page, desk, 1)
    expect(actions).to_have_count(0)  # the agent has it
    open_case(page, desk, 3)
    expect(actions).to_have_text(["Review the fix"])
    assert actions.first.get_attribute("href").endswith("/pull/41")
    open_case(page, desk, 5)
    expect(actions).to_have_text(["Take it over", "Done", "Investigate again"])
    open_case(page, desk, 6)  # joined: handled in the other case
    expect(actions).to_have_text(["Investigate again"])
    page.get_by_role("link", name="Open the case it is handled with").click()
    expect(page.get_by_role("heading", level=2, name="orders-queue-age-high")).to_be_focused()


@pytest.mark.parametrize("reason, label", [("fix-waiting", "Review the fix"), ("no-github-access", "Review the fix"), ("fix-closed", "Open the fix")])
def test_a_fix_that_came_back_to_a_person_keeps_its_button(page, desk, reason, label):
    desk.cases[3].update(state="HANDED_OVER", reason=reason, reasonText="Said by the server.")
    open_case(page, desk, 3)
    actions = page.locator(".case-actions .btn")
    expect(actions).to_have_text([label, "I've got it", "Done", "Investigate again"])
    expect(page.locator(".case-actions .btn.go")).to_have_text([label])  # one main button
    assert actions.first.get_attribute("href").endswith("/pull/41")
    desk.cases[3].update(reason="needs-human")
    page.reload()
    expect(actions).to_have_text(["I've got it", "Done", "Investigate again"])  # an old fix is not pushed


def test_a_case_with_a_person_says_if_the_alarm_is_back_to_normal(page, desk):
    open_case(page, desk, 0)
    expect(page.locator(".facts")).to_contain_text("We have not heard that it is back to normal.")
    desk.cases[0]["okAt"] = 1766480000
    page.reload()
    expect(page.locator(".facts")).to_contain_text("Back to normal since")
    open_case(page, desk, 4)
    expect(page.locator(".facts")).not_to_contain_text("ack to normal")


def test_a_bigger_disk_still_shows_what_to_change_in_the_code(page, desk):
    desk.cases[4]["todo"] = ["Set the new size, 120 GB, in Terraform."]
    open_case(page, desk, 4)
    expect(heading(page, "What to do next")).to_be_visible()
    expect(page.locator(".next-steps")).to_contain_text("Set the new size, 120 GB, in Terraform.")


def test_a_note_that_was_not_sent_is_red_in_the_list_and_on_the_case(page, desk):
    desk.cases[1]["ticketDelivery"] = "failed"
    visit(page, "cases")
    expect(rows(page).nth(1).locator(".case-marks .bad")).to_have_text("Note on the ticket not sent")
    open_case(page, desk, 1)
    expect(page.get_by_role("alert")).to_contain_text("The note on the ServiceNow ticket could not be sent.")


def test_taking_finishing_and_investigating_again(page, desk):
    open_case(page, desk, 0)
    button(page, "I've got it").focus()
    page.keyboard.press("Enter")
    expect(page.locator(".facts")).to_contain_text("You, just now")
    expect(button(page, "I've got it")).to_have_count(0)
    expect(page.get_by_role("heading", level=2)).to_be_focused()  # not lost with the button
    button(page, "Done").click()
    expect(page.locator(".case-head")).to_contain_text("A person closed it.")
    expect(page.locator(".nav .count")).to_contain_text("3")
    button(page, "Investigate again").click()
    expect(page.locator(".case-head")).to_contain_text("Working on it")
    assert [path.rsplit("/", 1)[1] for _, path, _ in desk.sent] == ["take", "done", "investigate"]


def test_somebody_else_was_faster(page, desk):
    open_case(page, desk, 0)
    desk.cases[0].update(takenBy=COLLEAGUE, takenAt=1766480000)
    button(page, "I've got it").click()
    expect(page.locator(".toast")).to_contain_text(f"{COLLEAGUE} already has this case.")
    expect(page.locator(".facts")).to_contain_text(COLLEAGUE)
    expect(button(page, "I've got it")).to_have_count(0)


def test_a_double_click_sends_one_request(page, desk):
    open_case(page, desk, 0)
    path = f"POST /api/cases/{desk.cases[0]['id']}/done"
    desk.hold.add(path)
    button(page, "Done").click()
    expect(button(page, "Closing…")).to_be_visible()
    button(page, "Closing…").click(force=True)
    desk.release()
    expect(page.locator(".case-head")).to_contain_text("A person closed it.")
    assert len(desk.sent) == 1


def test_what_somebody_else_closes_leaves_the_list_also_on_older_pages(page, desk):
    desk.page_size = 3
    poll_quickly(page)
    visit(page, "cases")
    expect(rows(page)).to_have_count(3)
    button(page, "Show older cases").click()
    expect(rows(page)).to_have_count(6)
    expect(rows(page).nth(3)).to_be_focused()
    del desk.cases[4]
    expect(rows(page).nth(4)).to_contain_text("checkout-5xx")
    expect(rows(page)).to_have_count(6)
    button(page, "Show older cases").click()
    expect(rows(page)).to_have_count(7)
    expect(button(page, "Show older cases")).to_have_count(0)


def test_a_failed_load_can_be_tried_again_and_a_failed_refresh_keeps_the_page(page, desk):
    page.expected += ["500", "Failed to load resource"]
    poll_quickly(page)
    desk.fail["GET /api/cases"] = (500, "something broke; see the logs")
    visit(page, "cases")
    expect(page.get_by_role("alert")).to_contain_text("We couldn't load this")
    expect(page.locator(".summary")).to_be_visible()  # one failure does not take the other part along
    desk.fail.clear()
    button(page, "Try again").click()
    expect(rows(page)).to_have_count(8)
    desk.fail["GET /api/cases"] = (0, "")  # the network is gone
    expect(page.get_by_text("This may be out of date.", exact=False)).to_be_visible()
    expect(rows(page)).to_have_count(8)
    desk.fail.clear()
    expect(page.get_by_text("This may be out of date.", exact=False)).to_have_count(0)


def until(page, done):
    """Waits for what has to happen, however slow the computer is."""
    for _ in range(500):
        if done():
            return
        page.wait_for_timeout(20)
    raise AssertionError("it did not happen within 10 seconds")


def test_a_slow_answer_shows_waiting_and_never_replaces_a_newer_one(page, desk):
    desk.hold.add("GET /api/cases")
    visit(page, "cases")
    expect(page.locator(".bones")).to_be_visible()
    button(page, "Finished").click()  # while the first answer is still on its way
    until(page, lambda: len(desk.held) == 2)
    all_cases, finished = desk.held
    desk.hold.clear()
    finished()
    expect(rows(page)).to_have_count(2)
    all_cases()
    page.wait_for_timeout(200)
    expect(rows(page)).to_have_count(2)


def test_the_address_opens_a_case_and_back_returns_to_its_line(page, desk):
    page.goto(page.url.split("#")[0] + f"#cases/{desk.cases[4]['id']}")
    page.reload()
    expect(page.get_by_role("heading", level=2, name="data-disk-almost-full")).to_be_visible()
    expect(page.locator(".case-main")).to_contain_text("The disk went from 100 to 120 GB")
    page.get_by_role("link", name="All cases").click()
    expect(rows(page)).to_have_count(8)
    rows(page).nth(3).click()
    expect(page.get_by_role("heading", level=2, name="api-memory-high")).to_be_focused()
    page.go_back()
    expect(rows(page).nth(3)).to_be_focused()


def test_a_case_that_is_gone_says_so(page, desk):
    page.expected += ["404"]
    visit(page, "cases/20200101T000000Z-a-000000000000")
    expect(page.get_by_role("alert")).to_contain_text("This case is gone.")
    page.get_by_role("link", name="All cases").click()
    expect(rows(page)).to_have_count(8)


def test_an_ended_session_leads_to_sign_in_and_back_to_the_same_screen(page, desk):
    page.expected += ["401"]
    desk.fail["GET /api/cases"] = (401, "sign in")
    visit(page, "cases")
    expect(page.get_by_text("Your session ended. Sign in again.")).to_be_visible()
    desk.fail.clear()
    page.reload()
    expect(rows(page)).to_have_count(8)


def test_the_keyboard_is_enough_for_a_case(page, desk):
    visit(page, "cases")
    expect(rows(page)).to_have_count(8)
    seen = []
    for _ in range(40):
        page.keyboard.press("Tab")
        seen.append(page.evaluate("document.activeElement.dataset.keep || ''"))
        if seen[-1].startswith("case-"):
            break
    assert "filter-waiting" in seen
    page.keyboard.press("Enter")
    expect(page.get_by_role("heading", level=2, name="orders-queue-age-high")).to_be_focused()
    page.keyboard.press("Tab")
    expect(button(page, "I've got it")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator(".facts")).to_contain_text("You, just now")


# --- alarms -------------------------------------------------------------------------------

def alarm_card(page, name):
    return page.locator(".card", has=page.get_by_role("heading", name=name, exact=True))


def test_an_alarm_gets_its_project_and_is_investigated(page, desk):
    visit(page, "alarms")
    expect(page.get_by_text("38 of 41 alarms have a project.")).to_be_visible()
    expect(page.locator(".card")).to_have_count(3)  # also the one only the check found
    card = alarm_card(page, "billing-worker-errors")
    expect(card.get_by_role("combobox")).to_have_value("orders-service")  # the only likely one is offered
    card.get_by_role("combobox").select_option("platform-infra")
    button(page, "Save the project of billing-worker-errors").click()
    expect(card).to_contain_text("Belongs to platform-infra from now on.")
    expect(card.get_by_role("button", name="Undo")).to_be_focused()
    assert desk.sent[-1] == ("POST", "/api/alarms/decide", {"arn": ARN + "billing-worker-errors", "name": "billing-worker-errors", "repo": "platform-infra"})
    button(page, "Investigate billing-worker-errors now").click()
    expect(page.get_by_role("heading", level=2, name="billing-worker-errors")).to_be_visible()
    expect(page.locator(".case-head")).to_contain_text("Working on it")


def test_not_ours_can_be_undone(page, desk):
    visit(page, "alarms")
    button(page, "mail-bounces is not ours").click()
    expect(alarm_card(page, "mail-bounces")).to_contain_text("It is ignored from now on.")
    button(page, "Undo for mail-bounces").click()
    expect(alarm_card(page, "mail-bounces").get_by_role("combobox")).to_be_visible()
    page.get_by_text("Not ours (2)").click()
    button(page, "Undo for old-lab").click()
    expect(alarm_card(page, "old-lab")).to_be_visible()
    expect(button(page, "Undo for TargetTracking-orders")).to_have_count(0)  # nobody decided that
    assert fits(page)


def test_save_without_a_project_says_what_is_missing(page, desk):
    visit(page, "alarms")
    card = alarm_card(page, "shared-cache-evictions")
    card.get_by_role("button", name="Save the project of shared-cache-evictions").click(force=True)
    expect(page.locator(".toast")).to_have_text("Choose a project first.")
    expect(card.get_by_role("combobox")).to_be_focused()
    assert desk.sent == []


def test_a_choice_that_is_refused_stays_chosen(page, desk):
    page.expected += ["400"]
    visit(page, "alarms")
    desk.fail["POST /api/alarms/decide"] = (400, "That project is not in the crew room any more.")
    card = alarm_card(page, "shared-cache-evictions")
    expect(button(page, "Save the project of shared-cache-evictions")).to_have_attribute("aria-disabled", "true")
    card.get_by_role("combobox").select_option("web-storefront")
    button(page, "Save the project of shared-cache-evictions").click()
    expect(page.locator(".toast.bad")).to_contain_text("not in the crew room any more")
    expect(card.get_by_role("combobox")).to_have_value("web-storefront")


def test_checking_the_alarms_waits_for_the_result(page, desk):
    visit(page, "alarms")
    button(page, "Check my alarms").click()
    expect(button(page, "Checking…")).to_have_attribute("aria-disabled", "true")
    expect(page.get_by_text("Checking your alarms.", exact=False)).to_be_visible()
    desk.check.update(state="done", placed=41, unplaced=[])
    expect(page.get_by_text("41 of 41 alarms have a project.")).to_be_visible(timeout=8000)
    expect(alarm_card(page, "mail-bounces")).to_have_count(0)


def test_every_alarm_has_its_place(page, desk):
    desk.needs, desk.ignored, desk.decided = [], [], []
    desk.check.update(placed=41, unplaced=[])
    visit(page, "alarms")
    expect(page.get_by_text("Every alarm we know has its place")).to_be_visible()


def test_alarms_without_an_agent_at_work_are_named(page, desk):
    desk.needs, desk.ignored, desk.decided = [], [], []
    desk.check.update(total=41, placed=41, unplaced=[], ignored=2, noAgent=[{"name": "web-storefront", "count": 4}])
    visit(page, "alarms")
    expect(page.get_by_text("41 of 41 alarms have a project. 2 more are left alone.")).to_be_visible()
    expect(page.get_by_text("4 alarms belong to a project without an agent at work: web-storefront. Start one on Agents.")).to_be_visible()
    expect(page.get_by_text("Every alarm we know has its place")).to_have_count(0)


def test_todays_investigations_are_on_agents_and_on_cases(page, desk):
    said = page.get_by_text("3 of 20 investigations used today").locator("visible=true")
    expect(said).to_have_count(1)
    visit(page, "cases")
    expect(rows(page).first).to_be_visible()
    expect(said).to_have_count(1)


def test_no_good_news_before_every_alarm_was_looked_at(page, desk):
    desk.needs, desk.ignored, desk.decided, desk.check = [], [], [], {}
    visit(page, "alarms")
    expect(page.get_by_text("Your alarms have not been checked yet.")).to_be_visible()
    expect(heading(page, "We have not looked at all your alarms yet")).to_be_visible()
    expect(page.get_by_text("Every alarm we know has its place")).to_have_count(0)
    button(page, "Check my alarms").click()
    expect(heading(page, "Checking your alarms")).to_be_visible()
    desk.check = {"state": "failed", "at": 1766480000}
    expect(heading(page, "We have not looked at all your alarms yet")).to_be_visible(timeout=8000)


# --- what the agent may do, and who hears about it ----------------------------------------

def test_a_project_gets_its_limits(page, desk):
    opener = button(page, "Change what the agent may do on orders-service")
    opener.click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_role("radio", name="Suggest a fix")).to_be_checked()  # no choice: what the admin allows
    expect(dialog.get_by_role("radio", name="Fix by itself after your checks pass")).to_be_disabled()
    expect(dialog).to_contain_text("Your admin has not turned this on.")
    expect(dialog).to_contain_text("Fixes that start from a ticket always wait for a person.")
    dialog.get_by_role("radio", name="Look and tell only").check()
    button(page, "Save").click()
    expect(dialog).to_have_count(0)
    expect(opener).to_be_focused()
    expect(page.get_by_role("article", name="Project orders-service")).to_contain_text("Look and tell only")
    assert desk.sent == [("PUT", "/api/repos/orders-service/policy", {"policy": "look"})]


def test_a_refused_limit_keeps_the_dialog_open(page, desk):
    desk.fail["PUT /api/repos/orders-service/policy"] = (409, "Your admin allows less than that.")
    button(page, "Change what the agent may do on orders-service").click()
    button(page, "Save").click()
    expect(page.get_by_role("dialog").get_by_role("alert")).to_have_text("Your admin allows less than that.")
    page.keyboard.press("Escape")
    expect(page.get_by_role("dialog")).to_have_count(0)


def test_a_full_disk_is_said_when_nothing_was_chosen(page, desk):
    desk.ceiling = "look"
    page.reload()
    button(page, "Change what the agent may do on orders-service").click()
    expect(page.get_by_role("dialog")).to_contain_text("a full disk that your admin opted in is still made bigger")


def test_a_card_says_that_a_full_disk_is_still_made_bigger(page, desk):
    """Code fixes were turned off later: the card says "Look and tell only", but nobody saved that."""
    desk.ceiling, desk.policy = "look", {"orders-service": "suggest", "web-storefront": "look"}
    page.reload()
    project = page.get_by_role("article", name="Project orders-service")
    expect(project).to_contain_text("A full disk that your admin opted in is still made bigger.")
    expect(page.get_by_role("article", name="Project web-storefront")).not_to_contain_text("full disk")
    assert fits(page)
    button(page, "Change what the agent may do on orders-service").click()
    expect(page.get_by_role("dialog")).to_contain_text("Look and tell only is not saved for this project yet")
    button(page, "Save").click()
    expect(project).not_to_contain_text("full disk")
    assert desk.sent == [("PUT", "/api/repos/orders-service/policy", {"policy": "look"})]


def test_a_project_hears_in_slack_and_teams_with_a_test_of_each(page, desk):
    slack = desk.channel("#orders", default=False, confirmed=0, ident="slack-C0123ABCD9")
    desk.channel("Orders on call", "teams", default=False, confirmed=0, ident="teams-1")
    button(page, "Choose who hears about orders-service").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("Messages go to the alert e-mail.")
    for name in ("#orders", "Orders on call"):
        dialog.locator(".cartridge", has_text=name).click()
    button(page, "Tag someone: #orders").click()
    page.keyboard.type("somebody")
    page.keyboard.press("Enter")
    expect(dialog.get_by_role("alert")).to_contain_text("A member ID starts with U")
    dialog.locator(".ask input").fill("u0456efgh7")
    page.keyboard.press("Enter")
    expect(button(page, "Change who is tagged: #orders")).to_be_focused()
    assert fits(page) and not desk.sent  # nothing is stored before Save
    button(page, "Save").click()
    expect(dialog).to_have_count(0)
    assert desk.sent == [("PUT", "/api/repos/orders-service/owner", {"channels": ["slack-C0123ABCD9", "teams-1"], "mentions": {"slack-C0123ABCD9": "U0456EFGH7"}})]
    card = page.get_by_role("article", name="Project orders-service")
    expect(card).to_contain_text("#orders and Teams: Orders on call, not confirmed")
    expect(button(page, "Change who hears about orders-service")).to_be_focused()

    visit(page, "setup")
    button(page, "#orders, not confirmed").click()
    expect(dialog).to_contain_text("Used by orders-service.")
    button(page, "Send a test").click()
    button(page, "Yes, it arrived").click()
    expect(dialog).to_contain_text("Messages arrive here.")
    assert slack["confirmedAt"]
    expect(button(page, "Send a test")).to_be_visible()
    page.keyboard.press("Escape")
    button(page, "Teams: Orders on call, not confirmed").click()
    button(page, "Send a test").click()
    button(page, "No").click()
    expect(dialog).to_contain_text("@Amazon Q is not in the channel.")
    expect(dialog).to_contain_text("Nobody has confirmed that messages arrive here.")
    assert fits(page)
    button(page, "Remove").click()
    expect(button(page, "Keep it")).to_be_focused()  # asked first
    dialog.get_by_role("button", name="Remove", exact=True).click()
    expect(dialog).to_have_count(0)
    assert [c["name"] for c in desk.rows] == ["#orders"]  # Slack is not touched


def test_a_new_teams_link_that_is_wrong_and_a_failed_test_say_why(page, desk):
    page.expected += ["400", "502"]
    desk.channel("Orders on call", "teams", ident="teams-1")
    visit(page, "setup")
    default_channel(page).click()
    dialog = page.get_by_role("dialog", name="Teams: Orders on call")
    button(page, "Use another link").click()
    link = dialog.locator('[data-keep="channel-link"]')
    expect(link).to_be_focused()
    link.fill("https://hooks.example.com/x")
    desk.fail["PUT /api/channels/teams-1"] = (400, "That is not a link from Teams: hooks.example.com is not one of its addresses.")
    button(page, "Save").click()
    expect(dialog.get_by_role("alert")).to_contain_text("hooks.example.com is not one of its addresses")
    expect(link).to_have_value("https://hooks.example.com/x")
    desk.fail = {"POST /api/channels/teams-1/test": (502, "Teams refused the message: the workflow is turned off.")}
    link.fill("https://prod.eu.api.powerplatform.com/secret-part")
    button(page, "Save").click()
    expect(link).to_have_count(0)
    expect(dialog).to_contain_text("Nobody has confirmed that messages arrive here.")
    assert "secret-part" not in page.content()
    button(page, "Send a test").click()
    expect(dialog.get_by_role("alert")).to_contain_text("the workflow is turned off")
    expect(dialog.get_by_text("Did it arrive?")).to_have_count(0)


def every_project(page):
    return button(page, "For every project: Channels")


def test_the_choice_for_every_project_keeps_what_was_ticked(page, desk):
    poll_quickly(page)
    platform = desk.channel("#platform", confirmed=0, ident="slack-C0DEFAULT1")
    desk.channel("Operations", "teams", default=False, ident="teams-1")
    visit(page, "setup")
    every_project(page).click()
    dialog = page.get_by_role("dialog")
    always = dialog.get_by_role("checkbox", name="Always e-mail what needs a person")
    expect(always).to_be_disabled()  # no channel that is ticked was proven
    platform["confirmedAt"] = 1766480000
    dialog.locator(".cartridge", has_text="Operations").click()
    expect(always).to_be_enabled()
    always.uncheck()
    desk.pause = {"on": True, "by": COLLEAGUE, "at": 1766480000}  # the page is drawn again behind the dialog
    expect(page.locator(".paused")).to_have_count(1)
    expect(always).not_to_be_checked()
    expect(dialog.get_by_role("checkbox", name="Operations")).to_be_checked()
    button(page, "Save").click()
    expect(dialog).to_have_count(0)
    assert desk.sent[-1] == ("PUT", "/api/settings/notify", {"channels": ["slack-C0DEFAULT1", "teams-1"], "mentions": {}, "alwaysEmail": False})
    expect(every_project(page)).to_be_focused()


def test_channels_that_cannot_be_read_can_be_tried_again(page, desk):
    page.expected += ["500"]
    desk.channel("#platform")
    desk.fail["GET /api/channels"] = (500, "something broke")
    visit(page, "agents")
    button(page, "Choose who hears about orders-service").click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_role("alert")).to_be_visible()
    expect(button(page, "Save")).to_have_count(0)  # nothing to save over
    desk.fail.clear()
    dialog.get_by_role("button", name="Try again").click()
    expect(dialog.get_by_role("checkbox", name="#platform")).to_be_visible()


# --- setup and pause ----------------------------------------------------------------------

def test_the_alert_email_is_tested_and_confirmed(page, desk):
    visit(page, "setup")
    button(page, "E-mail, not confirmed").click()
    button(page, "Send a test e-mail").focus()
    page.keyboard.press("Enter")
    button(page, "Yes, it arrived").click()
    expect(page.get_by_role("region", name="E-mail")).to_contain_text("Works")
    assert [(path, body) for _, path, body in desk.sent] == [("/api/settings/notify/test", {}), ("/api/settings/notify/confirm", {"arrived": True})]


def test_pausing_is_asked_said_everywhere_and_undone(page, desk):
    visit(page, "setup")
    button(page, "Pause the agent").click()
    expect(button(page, "Keep it working")).to_be_focused()
    page.keyboard.press("Escape")
    expect(button(page, "Pause the agent")).to_be_focused()
    page.keyboard.press("Enter")
    page.get_by_role("alertdialog").get_by_role("button", name="Pause the agent").click()
    note = page.locator(".paused")
    expect(note).to_contain_text("You paused it just now.")
    expect(note).to_contain_text("no new investigation starts and no fix is made")  # one that runs goes on
    for screen in ("agents", "alarms", "history"):
        visit(page, screen)
        expect(note).to_be_visible()
    open_case(page, desk, 0)
    again = button(page, "Investigate again")
    expect(again).to_have_attribute("aria-disabled", "true")
    again.click(force=True)
    expect(page.locator(".toast")).to_contain_text("so nothing is investigated now")
    note.get_by_role("button", name="Resume").click()
    expect(note).to_have_count(0)
    assert [body for _, _, body in desk.sent] == [{"on": True}, {"on": False}]


def test_a_pause_by_somebody_else_shows_up_and_a_failed_resume_says_so(page, desk):
    page.expected += ["500"]
    poll_quickly(page)
    desk.pause = {"on": True, "by": COLLEAGUE, "at": 1766480000}
    expect(page.locator(".paused")).to_contain_text(f"{COLLEAGUE} paused it")
    desk.fail["PUT /api/pause"] = (500, "The setting could not be stored. Try again.")
    button(page, "Resume").click()
    expect(page.locator(".toast.bad")).to_contain_text("could not be stored")
    expect(page.locator(".paused")).to_be_visible()


# --- ServiceNow ---------------------------------------------------------------------------

def test_signing_in_to_servicenow_needs_all_three_and_keeps_no_secret(page, desk):
    page.expected += ["400"]
    desk.sn.update(connected=False, groups=[], routes=[])
    visit(page, "setup/servicenow")
    page.locator("[name=instanceUrl]").fill("https://example.service-now.com")
    button(page, "Save").click()
    expect(page.get_by_role("alert")).to_have_text("Fill in all three.")
    expect(page.locator("[name=clientId]")).to_be_focused()
    page.locator("[name=clientId]").fill("client-1")
    page.locator("[name=clientSecret]").fill("not-a-real-secret")
    desk.fail["PUT /api/servicenow"] = (400, "ServiceNow did not accept this client ID and secret.")
    button(page, "Save").click()
    expect(page.get_by_role("alert")).to_contain_text("did not accept")
    expect(page.locator("[name=clientSecret]")).to_have_value("not-a-real-secret")  # nothing to type again
    desk.fail.clear()
    page.keyboard.press("Tab")
    button(page, "Save").click()
    expect(page.get_by_text("Signed in to https://example.service-now.com")).to_be_visible()
    expect(page.get_by_label("Find a group")).to_be_focused()
    button(page, "Change sign-in").click()
    expect(page.locator("[name=clientSecret]")).to_have_value("")


@pytest.mark.parametrize("last", [0, 1_700_000_000])  # never, and with the sign-in before
def test_a_saved_sign_in_is_not_called_a_working_one(page, desk, last):
    desk.sn.update(lastGoodPoll=last, signedIn=False)
    visit(page, "setup/servicenow")
    expect(page.locator(".signed-in")).to_contain_text("Sign-in saved for https://example.service-now.com")
    expect(page.locator(".signed-in .notice")).to_have_count(0)


def test_another_servicenow_address_says_what_it_removes(page, desk):
    visit(page, "setup/servicenow")
    button(page, "Change sign-in").click()
    expect(page.locator(".sn-form")).to_contain_text("Your groups and project rules belong to https://example.service-now.com. When you save another address, they are removed")
    desk.sn.update(groups=[], routes=[])
    page.reload()
    button(page, "Change sign-in").click()
    expect(page.locator(".sn-form")).not_to_contain_text("belong to")


def test_groups_and_projects_are_added_to_what_somebody_else_saved(page, desk):
    visit(page, "setup/servicenow")
    page.get_by_label("Add another group").fill("operations")
    expect(button(page, "Choose E-commerce operations")).to_have_count(0)  # already there
    desk.sn["groups"] = [*desk.sn["groups"], {"sysId": "g9", "name": "Added by a colleague"}]
    button(page, "Choose Payments operations").click()
    expect(page.locator(".sn-block .chip")).to_have_text(["E-commerce operations", "Platform", "Added by a colleague", "Payments operations"])
    page.get_by_role("combobox", name="Project for E-commerce operations").select_option("web-storefront")
    button(page, "Save the project for E-commerce operations").click()
    expect(button(page, "Save the project for E-commerce operations")).to_have_count(0)
    expect(page.get_by_role("combobox", name="Project for E-commerce operations")).to_have_value("web-storefront")
    assert {"kind": "group", "sysId": "g1", "name": "E-commerce operations", "repo": "web-storefront"} in desk.sn["routes"]
    button(page, "Take out Platform").click()
    expect(page.locator(".sn-block .chip")).to_have_count(3)
    assert not any(r["sysId"] == "g2" for r in desk.sn["routes"])  # its project goes with it
    assert fits(page)


def test_a_rule_for_a_configuration_item(page, desk):
    visit(page, "setup/servicenow")
    page.get_by_role("combobox", name="Kind").select_option("ci")
    page.get_by_label("Find a configuration item").fill("ord")
    button(page, "Choose Orders (ci)").click()
    expect(page.get_by_role("combobox", name="Project for Orders (ci)")).to_be_focused()
    page.get_by_role("combobox", name="Project for Orders (ci)").select_option("orders-service")
    button(page, "Add the rule").click()
    expect(button(page, "Remove the rule for Orders (ci)")).to_be_visible()
    assert desk.sn["routes"][-1] == {"kind": "ci", "sysId": "ci-9", "name": "Orders (ci)", "repo": "orders-service"}
    button(page, "Remove the rule for Checkout").click()
    expect(button(page, "Remove the rule for Checkout")).to_have_count(0)


def test_the_check_names_the_step_that_fails(page, desk):
    visit(page, "setup/servicenow")
    page.get_by_label("Ticket number").fill(" INC0010001 ")
    page.get_by_role("checkbox", name="Also write a test work note").check()
    button(page, "Check connection").click()
    checks = page.locator(".checks li")
    expect(checks).to_have_count(3)
    expect(checks.nth(2)).to_contain_text("(does not work)")
    expect(checks.nth(2)).to_contain_text("sn_incident_write")
    assert desk.sent[-1][2] == {"ticket": "INC0010001", "writeTest": True}


def test_servicenow_that_is_not_read_says_so(page, desk):
    desk.sn["late"] = True
    visit(page, "setup/servicenow")
    expect(page.get_by_role("alert")).to_contain_text("No tickets were read in the last 15 minutes. Press Check connection below. The last good read was")


def test_servicenow_problems_and_leaving(page, desk):
    desk.sn["lastError"] = "ServiceNow did not answer."
    visit(page, "setup/servicenow")
    expect(page.get_by_role("alert")).to_contain_text("The last read did not work. ServiceNow did not answer.")
    button(page, "Disconnect").click()
    expect(button(page, "Stay connected")).to_be_focused()
    expect(page.locator(".ask")).to_contain_text("Your groups and projects are kept for this address.")
    button(page, "Disconnect").click()
    expect(page.locator("[name=clientSecret]")).to_be_visible()
    desk.sn["mode"] = "off"
    visit(page, "setup")
    visit(page, "setup/servicenow")
    expect(page.get_by_text("ServiceNow is turned off.", exact=False)).to_be_visible()


# --- history, and all screens at every width ----------------------------------------------

def test_history_says_who_changed_what(page, desk):
    desk.page_size = 3
    visit(page, "history")
    lines = page.locator(".history li")
    expect(lines).to_have_count(3)
    expect(lines.nth(0)).to_contain_text("Look and tell only")
    expect(lines.nth(0)).to_contain_text("You")
    expect(lines.nth(2)).to_contain_text(f"Channels: #shop-oncall{COLLEAGUE}")
    button(page, "Show older changes").click()
    expect(lines).to_have_count(4)


def test_the_skip_link_leaves_the_screen_open(page, desk):
    visit(page, "history")
    expect(heading(page, "History")).to_be_focused()
    page.locator(".skip-link").focus()
    page.keyboard.press("Enter")
    expect(page.locator("#content")).to_be_focused()
    assert page.url.endswith("#history")


@pytest.mark.parametrize("width", [320, 768, 1100, 1440])
def test_nothing_is_cut_off_or_wrapped_at_any_width(page, desk, width):
    if page.viewport_size["width"] > 500 and width == 320 or page.viewport_size["width"] < 500 and width > 768:
        pytest.skip("not a size of this device")
    desk.cases[0].update(title="arn-like-name-without-any-space-" * 6, repo="a-project-with-quite-a-long-name-for-a-small-screen", takenBy=ME)
    desk.cases[2]["takenBy"] = "another.very.long.address.of.a.person@subsidiary.example.com"
    desk.sn["groups"].append({"sysId": "g8", "name": "GLOBAL_DATABASE_PLATFORM_SUPPORT_TIER2_EMEA"})
    desk.sn["routes"].append({"kind": "ci", "sysId": "c8", "name": "GLOBAL_DATABASE_PLATFORM_CLUSTER_PRIMARY_EMEA", "repo": "a_removed_project_with_quite_a_long_name_for_a_screen"})
    desk.pause = {"on": True, "by": "a.very.long.address.of.a.person@subsidiary.example.com", "at": 1766480000}
    page.set_viewport_size({"width": width, "height": 800})
    page.reload()
    for screen in ("agents", "cases", f"cases/{desk.cases[0]['id']}", f"cases/{desk.cases[2]['id']}", "alarms", "setup", "setup/servicenow", "history"):
        visit(page, screen)
        page.wait_for_load_state("networkidle")
        expect(page.locator(".bones")).to_have_count(0)
        assert fits(page), screen
        assert names_of_buttons_that_do_not_fit(page) == [], screen


def test_every_control_has_a_name(page, desk):
    for screen in ("agents", "cases", f"cases/{desk.cases[0]['id']}", "alarms", "setup", "setup/servicenow", "history"):
        visit(page, screen)
        page.wait_for_load_state("networkidle")
        tree = page.locator("body").aria_snapshot()
        assert not re.search(r"^\s*- (button|link|combobox|textbox|searchbox|checkbox|radio)(:| \[|$)", tree, re.M), (screen, tree)
        repeated = page.evaluate("""() => { const all = [...document.querySelectorAll("[data-keep]")].map((el) => el.dataset.keep);
          return all.filter((k, i) => all.indexOf(k) !== i); }""")
        assert repeated == [], screen  # two controls with one key would swap the focus


def test_a_case_of_a_kind_we_do_not_know_yet_is_still_shown(page, desk):
    desk.cases.insert(0, {**case(99, "odd-one", "Something new", "SOMETHING"), "timeline": None, "links": None, "todo": None})
    visit(page, "cases")
    expect(rows(page).first).to_contain_text("Something new")
    rows(page).first.click()
    expect(page.get_by_role("heading", level=2, name="odd-one")).to_be_visible()


# --- two people, slow answers, the keyboard and other languages -----------------------------

def test_what_went_off_is_said_until_there_are_findings(page, desk):
    visit(page, "cases")
    expect(rows(page).nth(2)).to_contain_text("billing-worker-errors is at 97, past the limit of 90.")
    expect(rows(page).nth(0)).not_to_contain_text("past the limit")  # the findings say more
    open_case(page, desk, 2)
    expect(page.locator(".case-main section").first).to_contain_text("What went offbilling-worker-errors is at 97, past the limit of 90.")
    open_case(page, desk, 1)
    expect(heading(page, "What went off")).to_have_count(0)  # a ticket


def test_a_case_whose_alarm_got_a_project_says_what_to_press(page, desk):
    open_case(page, desk, 2)
    page.get_by_role("link", name="Choose its project").click()
    alarm_card(page, "billing-worker-errors").get_by_role("combobox").select_option("platform-infra")
    button(page, "Save the project of billing-worker-errors").click()
    expect(alarm_card(page, "billing-worker-errors")).to_contain_text("Belongs to platform-infra from now on.")
    open_case(page, desk, 2)
    head = page.locator(".case-head")
    expect(head).to_contain_text("It belongs to platform-infra now. Press Investigate again to have it looked at.")
    expect(page.locator(".case-actions .btn")).to_have_text(["Investigate again", "I've got it", "Done"])
    expect(page.locator(".case-actions .btn.go")).to_have_text(["Investigate again"])
    expect(heading(page, "What to do next")).to_have_count(0)
    expect(page.locator(".facts")).to_contain_text("platform-infra")
    button(page, "Investigate again").click()
    expect(head).to_contain_text("The agent starts in a moment.")


def test_a_ticket_without_a_project_leads_to_where_it_is_chosen(page, desk):
    desk.cases[1].update(state="HANDED_OVER", shown="Waiting for you", reason="no-project", reasonText="We do not know which project this belongs to.", repo="")
    open_case(page, desk, 1)
    expect(page.locator(".case-actions .btn.go")).to_have_text(["Choose its project"])
    page.get_by_role("link", name="Choose its project").click()
    expect(heading(page, "ServiceNow")).to_be_focused()


def test_a_colleagues_case_says_so_and_is_closed_only_after_a_question(page, desk):
    open_case(page, desk, 5)
    expect(page.locator(".case-head")).to_contain_text(f"{COLLEAGUE} has it, taken yesterday.")
    expect(page.locator(".case-actions .btn.go")).to_have_count(0)
    button(page, "Done").click()
    expect(page.locator(".case-actions")).to_contain_text(f"{COLLEAGUE} has this case. Close it anyway?")
    expect(button(page, "Leave it open")).to_be_focused()
    page.keyboard.press("Enter")
    expect(button(page, "Done")).to_be_focused()
    assert desk.sent == []
    button(page, "Done").click()
    button(page, "Close the case").click()
    expect(page.locator(".case-head")).to_contain_text("A person closed it.")
    assert [path.rsplit("/", 1)[1] for _, path, _ in desk.sent] == ["done"]


def test_a_case_is_taken_over_only_from_the_person_shown(page, desk):
    open_case(page, desk, 5)
    desk.cases[5]["takenBy"] = "third@example.com"
    button(page, "Take it over").click()
    expect(page.locator(".toast")).to_contain_text("third@example.com already has this case.")
    expect(page.locator(".case-owner")).to_contain_text("third@example.com has it")
    button(page, "Take it over").click()
    expect(page.locator(".case-owner")).to_contain_text("You have it, taken just now.")
    expect(page.locator(".case-actions .btn.go")).to_have_text(["Done"])
    assert [body for _, _, body in desk.sent] == [{"from": COLLEAGUE}, {"from": "third@example.com"}]


def test_an_ended_case_has_nothing_to_do_next(page, desk):
    open_case(page, desk, 0)
    button(page, "Done").click()
    expect(page.locator(".case-head")).to_contain_text("A person closed it.")
    expect(heading(page, "What to do next")).to_have_count(0)


def test_an_answer_about_one_case_is_not_said_about_another(page, desk):
    open_case(page, desk, 0)
    desk.hold.add(f"POST /api/cases/{desk.cases[0]['id']}/done")
    button(page, "Done").click()
    expect(button(page, "Closing…")).to_be_visible()
    open_case(page, desk, 2)
    expect(page.locator(".case-actions .btn")).to_have_text(["Choose its project", "I've got it", "Done", "Investigate again"])
    expect(button(page, "I've got it")).not_to_have_attribute("aria-disabled", "true")
    desk.release()
    expect(page.locator(".toast")).to_have_text("orders-queue-age-high: Closed.")
    expect(page.locator(".case-head")).to_contain_text("Waiting for you")


def many(desk, count):
    desk.cases = [case(1000 + n, f"alarm-{n:04d}", "Waiting for you" if n % 2 else "Closed", "HANDED_OVER" if n % 2 else "SETTLED", ago=60 * (n + 1)) for n in range(count)]


def lists_read(desk):
    return [url for url in desk.asked if url.startswith("/api/cases?")]


def test_older_cases_cost_one_request_a_page_and_a_refresh_two(page, desk):
    many(desk, 40)
    desk.page_size = 5
    visit(page, "cases")
    expect(rows(page)).to_have_count(5)
    desk.asked.clear()
    for n in range(2, 7):
        button(page, "Show older cases").click()
        expect(rows(page)).to_have_count(5 * n)
        expect(rows(page).nth(5 * (n - 1))).to_be_focused()
    assert len(lists_read(desk)) == 5
    desk.asked.clear()
    desk.cases.insert(0, case(5000, "brand-new", "Working on it", "NEW", ago=0))
    visit(page, "setup")
    visit(page, "cases")
    expect(rows(page).first).to_contain_text("brand-new")
    expect(rows(page)).to_have_count(31)
    assert len(lists_read(desk)) == 2
    titles = page.locator(".case-what strong").all_text_contents()
    assert titles == ["brand-new", *[f"alarm-{n:04d}" for n in range(30)]]


def test_older_cases_and_another_filter_at_the_same_time(page, desk):
    page.expected += ["Failed to load resource"]
    many(desk, 40)
    desk.page_size = 5
    visit(page, "cases")
    expect(rows(page)).to_have_count(5)
    desk.hold.add("GET /api/cases")
    button(page, "Show older cases").click()
    expect(button(page, "Loading…")).to_be_visible()
    until(page, lambda: desk.held)
    desk.hold.clear()
    desk.fail["GET /api/cases"] = (0, "")
    page.get_by_role("button", name=re.compile("^Waiting for you")).click()
    expect(page.get_by_role("alert")).to_contain_text("We couldn't load this")
    desk.release()  # the older page of the other filter comes now
    desk.fail.clear()
    button(page, "Try again").click()
    expect(rows(page)).to_have_count(5)
    for i in range(5):
        expect(rows(page).nth(i)).to_contain_text("Waiting for you")


def test_older_cases_that_cannot_be_read_say_so(page, desk):
    page.expected += ["Failed to load resource"]
    desk.page_size = 5
    visit(page, "cases")
    expect(rows(page)).to_have_count(5)
    desk.fail["GET /api/cases"] = (0, "")
    button(page, "Show older cases").click()
    expect(page.locator(".toast.bad")).to_be_visible()
    desk.fail.clear()
    button(page, "Show older cases").click()
    expect(rows(page)).to_have_count(8)


def test_older_history_is_read_once(page, desk):
    desk.lines = [{"id": f"{99 - n}", "at": 1766480000 - n, "by": ME, "what": f"change {n}", "old": "", "new": ""} for n in range(12)]
    desk.page_size = 4
    visit(page, "history")
    lines = page.locator(".history li")
    for n in (2, 3):
        button(page, "Show older changes").click()
        expect(lines).to_have_count(4 * n)
        expect(lines.nth(4 * (n - 1))).to_be_focused()
    assert len([url for url in desk.asked if url.startswith("/api/history")]) == 3


def test_a_placed_alarm_stays_where_it_was(page, desk):
    desk.needs = [{"arn": f"{ARN}svc-{n:03d}", "name": f"svc-{n:03d}", "why": "Nothing names a project.", "tag": "", "candidates": ["orders-service"], "caseId": "", "lastFiredAt": "", "firedCount": 0} for n in range(40)]
    desk.check = {"unplaced": []}
    visit(page, "alarms")
    where = lambda: page.evaluate("scrollY")  # noqa: E731
    names = lambda: page.locator(".cards h4").all_text_contents()  # noqa: E731
    for number, press in ((30, "Save the project of svc-030"), (20, "svc-020 is not ours"), (25, "Save the project of svc-025")):
        button(page, press).scroll_into_view_if_needed()
        before = where()
        assert before > 1000
        button(page, press).click()
        expect(button(page, f"Undo for svc-{number:03d}")).to_be_focused()
        assert abs(where() - before) < 5
        assert names() == [f"svc-{n:03d}" for n in range(40)]
    button(page, "Undo for svc-020").click()
    expect(page.get_by_role("combobox", name="Project of svc-020")).to_be_focused()


def test_two_alarms_can_be_placed_at_the_same_time(page, desk):
    visit(page, "alarms")
    desk.hold.add("POST /api/alarms/decide")
    button(page, "billing-worker-errors is not ours").click()
    button(page, "mail-bounces is not ours").click()
    until(page, lambda: len(desk.held) == 2)
    desk.release()
    expect(alarm_card(page, "billing-worker-errors")).to_contain_text("It is ignored from now on.")
    expect(alarm_card(page, "mail-bounces")).to_contain_text("It is ignored from now on.")


def test_servicenow_lists_are_stored_only_with_save(page, desk):
    visit(page, "setup/servicenow")
    project = page.get_by_role("combobox", name="Project for E-commerce operations")
    project.focus()
    project.select_option("orders-service")
    project.select_option("web-storefront")
    expect(project).to_be_focused()
    priority = page.get_by_role("combobox", name="Which priorities?")
    priority.focus()
    priority.select_option("4")
    expect(page.get_by_text("Tickets below this are left alone, and nobody is told.")).to_be_visible()
    assert desk.sent == []
    button(page, "Save the priorities").focus()
    page.keyboard.press("Enter")
    expect(button(page, "Save the priorities")).to_have_count(0)
    expect(priority).to_be_focused()
    expect(project).to_have_value("web-storefront")  # still waiting for its own button
    button(page, "Save the project for E-commerce operations").focus()
    page.keyboard.press("Enter")
    expect(button(page, "Save the project for E-commerce operations")).to_have_count(0)
    expect(project).to_be_focused()
    assert [sorted(body) for _, _, body in desk.sent] == [["minPriority"], ["routes"]]
    priority.select_option("3")
    priority.select_option("4")
    expect(button(page, "Save the priorities")).to_have_count(0)  # nothing differs any more


def test_a_rule_to_a_removed_project_says_so(page, desk):
    desk.sn["routes"] = [{"kind": "group", "sysId": "g1", "name": "E-commerce operations", "repo": "old-shop"}, {"kind": "ci", "sysId": "c1", "name": "db-1", "repo": "old-shop"}]
    visit(page, "setup/servicenow")
    expect(page.get_by_role("combobox", name="Project for E-commerce operations").locator("option:checked")).to_have_text("old-shop (removed)")
    expect(page.locator(".rule-to")).to_contain_text("to old-shop (removed)")
    button(page, "Remove the rule for db-1").focus()
    page.keyboard.press("Enter")
    expect(page.get_by_label("Find a service")).to_be_focused()


def test_the_test_note_needs_a_ticket(page, desk):
    page.expected += ["400"]
    visit(page, "setup/servicenow")
    page.get_by_role("checkbox", name="Also write a test work note").check()
    button(page, "Check connection").click()
    expect(page.get_by_role("alert")).to_have_text("Name a ticket for the test note.")


def test_text_typed_with_an_input_method_stays_whole(page, desk):
    poll_quickly(page)
    visit(page, "setup/servicenow")
    field = page.get_by_label("Add another group")
    field.focus()
    keys = page.context.new_cdp_session(page)
    desk.asked.clear()
    for part in ("k", "か", "かn", "漢"):
        keys.send("Input.imeSetComposition", {"text": part, "selectionStart": len(part), "selectionEnd": len(part)})
    desk.pause = {"on": True, "by": COLLEAGUE, "at": 1766480000}  # a refresh with news does not break it off
    wait_for_polls(page)
    expect(page.locator(".paused")).to_have_count(0)
    keys.send("Input.insertText", {"text": "漢"})
    expect(field).to_have_value("漢")
    expect(page.locator(".paused")).to_have_count(1)
    expect(field).to_be_focused()
    assert not [url for url in desk.asked if "/groups" in url]
    for part, done in (("´", "é"),):
        keys.send("Input.imeSetComposition", {"text": part, "selectionStart": 1, "selectionEnd": 1})
        keys.send("Input.insertText", {"text": done})
    expect(field).to_have_value("漢é")
    until(page, lambda: [url for url in desk.asked if "/groups" in url])
    page.wait_for_timeout(400)  # and no second search
    assert [url for url in desk.asked if "/groups" in url] == ["/api/servicenow/groups?q=%E6%BC%A2%C3%A9"]


def test_the_focus_stays_in_the_channels_dialog(page, desk):
    page.expected += ["500"]
    desk.channel("#platform", ident="slack-C0DEFAULT1")
    desk.channel("Operations", "teams", ident="teams-1")
    desk.fail["GET /api/channels"] = (500, "something broke")
    visit(page, "agents")
    button(page, "Choose who hears about orders-service").click()
    dialog = page.get_by_role("dialog")
    again = dialog.get_by_role("button", name="Try again")
    again.focus()
    page.keyboard.press("Enter")
    expect(again).to_be_focused()
    desk.fail.clear()
    page.keyboard.press("Enter")
    expect(dialog.get_by_role("checkbox", name="#platform")).to_be_visible()
    assert dialog.evaluate("el => el.contains(document.activeElement)")
    page.keyboard.press("Escape")
    visit(page, "setup")
    every_project(page).click()
    always = dialog.get_by_role("checkbox", name="Always e-mail what needs a person")
    always.focus()
    page.keyboard.press("Space")
    expect(always).not_to_be_checked()
    expect(always).to_be_focused()
    page.keyboard.press("Space")
    expect(always).to_be_checked()
    page.keyboard.press("Escape")
    default_channel(page).click()
    for key, back in (("Rename", "Cancel"), ("Remove", "Keep it")):
        button(page, key).focus()
        page.keyboard.press("Enter")
        assert dialog.evaluate("el => el.contains(document.activeElement)"), key
        button(page, back).focus()
        page.keyboard.press("Enter")
        expect(button(page, key)).to_be_focused()


@pytest.mark.parametrize("screen, path", [("history", "/api/history"), ("alarms", "/api/alarms"), ("cases", "/api/cases"), ("setup", "/api/setup"), ("setup/servicenow", "/api/servicenow")])
def test_try_again_keeps_the_focus(page, desk, screen, path):
    page.expected += ["503"]
    desk.fail[f"GET {path}"] = (503, "AWS is busy. Try again.")
    visit(page, screen)
    again = button(page, "Try again")
    again.focus()
    page.keyboard.press("Enter")
    expect(page.locator(".bones")).to_have_count(0)
    expect(again).to_be_focused()
    desk.fail.clear()
    page.keyboard.press("Enter")
    expect(again).to_have_count(0)
    expect(page.locator("#content h2").first).to_be_focused()


def test_a_channel_that_failed_says_why_until_a_new_test_arrives(page, desk):
    why = "The last message could not be sent: the channel does not exist any more. Send a test message."
    desk.channel("#platform", problem=why)
    desk.email["confirmedAt"] = 1766480000
    visit(page, "setup")
    default_channel(page).click()
    dialog = page.get_by_role("dialog", name="#platform")
    expect(dialog).to_contain_text(why)
    expect(dialog).not_to_contain_text("Messages arrive here.")
    button(page, "Send a test").click()
    button(page, "Yes, it arrived").click()
    expect(dialog).to_contain_text("Messages arrive here.")
    expect(dialog).not_to_contain_text("could not be sent")


def test_a_channel_a_colleague_removed_is_not_confirmed(page, desk):
    page.expected += ["404"]
    row = desk.channel("#platform", confirmed=0, ident="slack-C0DEFAULT1")
    visit(page, "setup")
    default_channel(page).click()
    button(page, "Send a test").click()
    expect(button(page, "Yes, it arrived")).to_be_visible()
    desk.fail["POST /api/channels/slack-C0DEFAULT1/confirm"] = (404, "This channel is not connected any more. Reload the page to see the latest.")
    button(page, "Yes, it arrived").click()
    expect(page.get_by_role("dialog").get_by_role("alert")).to_contain_text("not connected any more")
    assert not row["confirmedAt"]


@pytest.mark.parametrize("opener", ["Add a project", "Connect GitHub Actions", "Add your own playbook", "Remove Scout"], ids=["project", "actions", "playbook", "remove"])
def test_back_closes_an_open_dialog(page, desk, opener):
    visit(page, "cases")
    visit(page, "agents")
    if opener in ("Add your own playbook", "Remove Scout"):
        add_agent(page)
    (page.locator(".sheet .btn.danger") if opener == "Remove Scout" else button(page, opener)).click()
    expect(page.locator(".drawer")).to_have_count(1)
    page.go_back()
    expect(heading(page, "Cases")).to_be_focused()
    expect(page.locator(".drawer")).to_have_count(0)


def test_back_asks_about_a_playbook_that_is_not_saved(page, desk):
    visit(page, "cases")
    visit(page, "agents")
    add_agent(page)
    button(page, "Add your own playbook").click()
    page.get_by_role("dialog").locator("textarea[name=steps]").fill("Look at the queue first.")
    page.go_back()
    expect(button(page, "Keep writing")).to_be_focused()
    button(page, "Close without saving").click()
    expect(page.locator(".drawer")).to_have_count(0)
    expect(heading(page, "Cases")).to_be_focused()


def test_a_new_tab_borrows_the_sign_in_and_signing_out_counts_for_both(page, desk):
    context = page.context
    context.route("**/api/config", lambda route: route.fulfill(json={**route.fetch().json(), "dev": False}))
    context.route("https://cognito-idp.*/**", lambda route: route.fulfill(json={}))
    page.evaluate("sessionStorage.setItem('crew.refresh', 'refresh-1')")
    page.reload()
    second = context.new_page()
    desk.attach(second)
    second.goto(page.url.split("#")[0] + f"#cases/{desk.cases[0]['id']}")
    expect(second.get_by_role("heading", level=2, name="orders-queue-age-high")).to_be_visible()
    expect(second.locator(".who .email")).to_have_text(ME)
    second.get_by_role("button", name="Sign out").click()
    for tab in (second, page):
        expect(tab.get_by_role("button", name="Get started")).to_be_visible()
        assert tab.evaluate("sessionStorage.length") == 0
    second.close()
    third = context.new_page()  # nobody is signed in any more
    third.goto(page.url.split("#")[0])
    expect(third.get_by_role("button", name="Get started")).to_be_visible()


def test_text_from_right_to_left_keeps_its_order(page, desk):
    arabic = "تحذير: القرص orders-db (95%) ممتلئ"
    desk.cases[1].update(title=f"INC0010423: {arabic}", shown="Waiting for you", state="HANDED_OVER", reasonText=arabic, found=f"{arabic}\n\n- {arabic}", todo=[arabic])
    desk.cases[1]["timeline"].append({"at": 1766480000, "text": arabic})
    visit(page, "cases")
    expect(rows(page).nth(1).locator("bdi")).to_have_css("direction", "rtl")
    open_case(page, desk, 1)
    for part in (".case-head bdi", ".case-head > div > p", ".next-steps li", ".prose p", ".prose li", ".story li:last-child span[dir]"):
        expect(page.locator(part).first).to_have_css("direction", "rtl")
    expect(page.locator(".case-head h2")).to_have_text(f"INC0010423: {arabic}")
    assert fits(page)


def test_an_open_list_of_projects_is_not_closed_by_a_refresh(page, desk):
    visit(page, "alarms")
    choice = page.get_by_role("combobox").first
    expect(choice).to_be_visible()
    choice.evaluate("el => { el.dataset.same = 'yes'; }")
    choice.click()
    if not page.evaluate("Boolean(document.querySelector('select:open'))"):
        pytest.skip("this browser does not open the list in a test")
    page.evaluate("async () => (await import('/ui.js')).shell.render()")
    page.wait_for_timeout(400)
    assert page.evaluate("Boolean(document.querySelector('select:open')?.dataset.same)")
    page.keyboard.press("Escape")
    expect(page.locator("[data-same]")).to_have_count(0)  # what waited is drawn now


def test_your_own_case_is_yours_with_other_capitals_in_the_email(page, desk):
    desk.cases[5].update(takenBy=ME)
    page.evaluate("who => sessionStorage.setItem('crew.email', who)", ME.upper())  # as it was typed at sign-in
    page.reload()
    open_case(page, desk, 5)
    expect(page.locator(".case")).to_contain_text("You have it")
    expect(button(page, "Take it over")).to_have_count(0)


def test_a_save_keeps_the_channel_a_colleague_added_meanwhile(page, desk):
    desk.channel("#shop", default=False, repos=("orders-service",))
    desk.channel("#ops", default=False)
    oncall = desk.channel("#oncall", default=False)
    poll_quickly(page)
    add_agent(page)
    button(page, "Send Scout here").first.click()
    where = page.locator(".sees .cartridge")
    expect(where.filter(has_text="#shop").locator("input")).to_be_checked()
    where.filter(has_text="#ops").click()
    page.get_by_label("Special instructions").fill("Mine")  # the ticks follow also while somebody types
    oncall["usedBy"] = ["orders-service"]  # a colleague, in the channels dialog
    expect(where.filter(has_text="#oncall").locator("input")).to_be_checked()
    expect(page.get_by_label("Special instructions")).to_be_focused()
    with page.expect_request(lambda r: r.method == "PUT") as sent:
        button(page, "Start agent").click()
    assert sorted(sent.value.post_data_json["channels"]) == sorted(c["id"] for c in desk.rows)
    # The list it was chosen from goes along, so the server can refuse a save that missed a change.
    assert sent.value.post_data_json["heard"] == {"channels": [c["id"] for c in desk.rows if c["usedBy"]], "mentions": {}}
