"""The screens on the real backend, with the sample cases of `make crew-dev`. Nothing is answered for the
server here: what these tests press is stored by the same code as in AWS. test_desk_screens.py has what
this server does not do by itself: slow, failing and changed answers."""

import re

from playwright.sync_api import expect
from test_crew_room import button, fits, poll_quickly

EMPTY = False  # conftest.py: this crew room has projects, agents and cases


def get(page, path):
    return page.request.get(page.url.split("#")[0] + path).json()


def visit(page, address):
    page.evaluate("to => { location.hash = to; }", address)


def open_case(page, title):
    visit(page, "cases")
    page.locator(".case-row", has_text=title).first.click()
    expect(page.get_by_role("heading", level=2, name=title)).to_be_visible()


def test_a_person_takes_a_case_and_closes_it(page):
    waiting = get(page, "api/board")["waiting"]
    open_case(page, "platform-nat-port-errors")
    expect(page.locator(".case-head")).to_contain_text("The agent may only look and tell here, so it did not change the code.")
    expect(page.locator(".next-steps li").first).to_contain_text("secondary_allocation_ids")
    button(page, "I've got it").click()
    expect(page.locator(".facts")).to_contain_text("You, just now")
    button(page, "Done").click()
    expect(page.locator(".case-head")).to_contain_text("Closed")
    expect(page.locator(".nav .count")).to_contain_text(str(waiting - 1))
    visit(page, "history")
    expect(page.locator(".history li").first).to_contain_text("platform-nat-port-errors")
    visit(page, "cases")
    page.get_by_role("button", name=re.compile("^Waiting for you")).click()
    expect(page.locator(".case-row").first).to_be_visible()
    expect(page.locator(".case-row", has_text="platform-nat-port-errors")).to_have_count(0)
    assert fits(page)


def test_an_alarm_without_a_project_gets_one_and_is_investigated(page):
    poll_quickly(page)
    visit(page, "alarms")
    card = page.locator(".card", has=page.get_by_role("heading", name="legacy-ftp-cpu", exact=True))
    card.get_by_role("combobox").select_option("web-storefront")
    button(page, "Save the project of legacy-ftp-cpu").click()
    expect(card).to_contain_text("Belongs to web-storefront from now on.")
    button(page, "Investigate legacy-ftp-cpu now").click()
    expect(page.locator(".case-head")).to_contain_text("Working on it")
    expect(page.locator(".facts")).to_contain_text("web-storefront")
    visit(page, "alarms")
    page.reload()  # what the server stored, not what the page remembers
    expect(page.locator(".lines li", has_text="legacy-ftp-cpu")).to_contain_text("Belongs to web-storefront")


def test_a_colleagues_case_is_taken_over(page):
    open_case(page, "storefront-certificate-expiry")
    expect(page.locator(".case-owner")).to_contain_text("colleague@example.com has it")
    button(page, "Take it over").click()
    expect(page.locator(".case-owner")).to_contain_text("You have it, taken just now.")
    expect(page.locator(".story")).to_contain_text("A person took it over.")


def test_the_default_channel_is_tested_and_confirmed(page):
    visit(page, "setup")
    button(page, "Choose channels: Default channel").click()
    dialog = page.get_by_role("dialog")
    dialog.locator("[name=channel]").fill("C0NEWTEAM1")
    button(page, "Save").click()  # sends a test message
    button(page, "Yes, it arrived").click()
    expect(dialog.get_by_role("region", name="Slack")).to_contain_text("Works, confirmed")
    assert get(page, "api/settings/notify")["channels"][0]["confirmedAt"]


def test_checking_the_alarms_finds_those_without_a_project(page):
    visit(page, "alarms")
    button(page, "Check my alarms").click()
    expect(page.locator(".check-line")).to_contain_text("Checked", timeout=15000)
    assert get(page, "api/alarms")["lastCheck"]["state"] == "done"


def test_a_test_alarm_can_be_followed_to_its_end(page):
    poll_quickly(page)
    visit(page, "cases")
    button(page, "Send a test alarm").click()
    expect(page.locator(".case-head")).to_be_visible()
    expect(page.locator(".story")).to_contain_text("The alarm went off.")
    expect(page.locator(".case-state")).to_have_text(re.compile("Fixed|Waiting for you"), timeout=40000)


def test_a_test_ticket_becomes_a_case(page):
    visit(page, "cases")
    button(page, "Send a test ticket").click()
    expect(page.locator(".facts")).to_contain_text("ServiceNow ticket")


def test_pausing_stops_a_new_alarm_and_resuming_lets_it_go_on(page):
    poll_quickly(page)
    visit(page, "setup")
    button(page, "Pause the agent").click()
    page.get_by_role("alertdialog").get_by_role("button", name="Pause the agent").click()
    expect(page.locator(".paused")).to_contain_text("You paused it")
    visit(page, "cases")
    button(page, "Send a test alarm").click()
    expect(page.locator(".case-head")).to_contain_text("Waiting for you", timeout=15000)
    expect(page.locator(".case-head")).to_contain_text("paused")
    page.locator(".paused").get_by_role("button", name="Resume").click()
    expect(page.locator(".paused")).to_have_count(0)
    button(page, "Investigate again").click()
    expect(page.locator(".case-head")).to_contain_text("Working on it")


def test_servicenow_groups_get_a_project_and_the_sign_in_is_never_shown(page):
    visit(page, "setup/servicenow")
    page.get_by_label(re.compile("Find a group|Add another group")).fill("web")
    button(page, "Choose Web shop operations").click()
    expect(page.locator(".sn-block .chip")).to_have_text(["Web shop operations"])
    choice = page.get_by_role("combobox", name="Project for Web shop operations")
    choice.select_option("web-storefront")
    button(page, "Save the project for Web shop operations").click()
    expect(button(page, "Save the project for Web shop operations")).to_have_count(0)
    page.reload()
    expect(choice).to_have_value("web-storefront")
    button(page, "Check connection").click()
    expect(page.locator(".checks li").first).to_contain_text("(works)")
    assert "clientSecret" not in str(get(page, "api/servicenow"))


def test_history_has_what_was_changed_and_by_whom(page):
    visit(page, "history")
    line = page.locator(".history li", has_text="What the agent may do in platform-infra")
    expect(line).to_contain_text("Look and tell only")
    expect(line).to_contain_text("colleague@example.com")


def test_the_numbers_are_read_when_the_screen_opens_not_with_every_refresh(page):
    poll_quickly(page)
    asked = []
    page.on("request", lambda r: asked.append(r.url) if "/api/cases" in r.url else None)
    visit(page, "cases")
    expect(page.locator(".summary")).to_be_visible()
    for _ in range(2):
        with page.expect_response(lambda answer: "/api/cases?" in answer.url):
            pass
    assert sum("/summary" in url for url in asked) == 1 and sum("/api/cases?" in url for url in asked) > 1


def test_an_address_that_changes_while_the_room_loads_is_opened_once(page):
    asked = []
    page.on("request", lambda r: asked.append(r.url) if "/api/cases/summary" in r.url else None)
    page.add_init_script("""const answer = Response.prototype.json; Response.prototype.json = async function () {
      const data = await answer.call(this);
      if (this.url.endsWith("/api/board") && !window.moved) { window.moved = true; location.hash = "cases"; }
      return data;
    };""")  # after the answer, before the room starts: its event comes when the screen is open already
    page.reload()
    expect(page.locator(".summary")).to_be_visible()
    page.wait_for_timeout(300)
    assert len(asked) == 1


def test_without_help_there_is_no_trace_of_it(page):
    visit(page, "setup")
    step = page.locator('[data-place="setup.help"]')
    expect(step).to_contain_text("It adds cost and needs an AWS administrator. Part 12.2 of the guide has the steps.")
    expect(step.locator("button, input")).to_have_count(0)
    expect(button(page, "Help")).to_be_hidden()
    expect(page.locator(".ask-help, .help-switch")).to_have_count(0)
