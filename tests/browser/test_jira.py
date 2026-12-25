"""The Jira step in a real browser, on the real backend and a pretend Jira site (scripts/fake_jira.py)."""

from playwright.sync_api import expect
from test_crew_room import button, fits
from test_real_backend import get, open_case, visit

EMPTY = False  # conftest.py: this crew room has projects, agents and cases


def heading(page, name):
    return page.get_by_role("heading", level=3, name=name, exact=True)


def sign_in(page, secret="test-value"):
    page.locator("[name=site]").fill("https://example.atlassian.net/jira")
    page.locator("[name=clientId]").fill("test-client")
    page.locator("[name=clientSecret]").fill(secret)
    button(page, "Sign in").click()


def choose(page):
    repo = get(page, "api/jira")["routes"][0]["repo"]
    button(page, f"Choose the Jira project of {repo}").click()
    page.get_by_label("Jira project", exact=True).select_option("SHOP")
    expect(page.get_by_text("Bug cannot be used. It needs a field we do not fill in: Team.")).to_be_visible()
    expect(page.get_by_label("Type of ticket")).to_have_value("10001")  # the only one that can be used
    assert fits(page)
    button(page, "Save").click()
    expect(page.locator(".jira-routes")).to_contain_text("Web shop, Task")
    return repo


def test_the_whole_path_from_the_admin_to_a_test_ticket(page):
    visit(page, "setup")
    expect(page.locator('[data-place="setup.jira"]')).to_have_count(1)
    page.locator('[data-place="setup.jira"]').get_by_role("button").click()
    expect(heading(page, "Ask your Atlassian admin")).to_be_visible()
    expect(page.locator('[data-place="setup.jira"]')).to_contain_text("1 of 4")
    page.get_by_text("Read the message").click()
    expect(page.locator(".jira-message")).to_contain_text("write:jira-work")
    assert fits(page)
    button(page, "I have the client ID and secret").click()
    expect(heading(page, "Sign in to Jira")).to_be_focused()

    button(page, "Sign in").click()
    expect(page.get_by_role("alert")).to_contain_text("Fill in all three.")
    page.expected.append("502")
    sign_in(page, "wrong")
    expect(page.get_by_role("alert")).to_contain_text("Jira refused the sign-in.")
    expect(page.locator("[name=clientId]")).to_have_value("test-client")  # what was typed stays
    sign_in(page)
    expect(heading(page, "Which Jira project?")).to_be_focused()
    assert "test-value" not in page.evaluate("JSON.stringify([location.href, {...localStorage}, {...sessionStorage}, document.documentElement.outerHTML])")

    repo = choose(page)
    button(page, "Next").click()
    button(page, "Check it").click()
    expect(page.locator(".checks li.ok")).to_have_count(4)
    button(page, "Make one test ticket").click()
    link = page.get_by_role("link", name="SHOP-1")
    expect(link).to_have_attribute("href", "https://example.atlassian.net/browse/SHOP-1")
    button(page, "Make one test ticket").click()
    expect(page.get_by_role("alert")).to_contain_text("less than a minute ago")
    assert fits(page)
    button(page, "Finish").click()
    expect(page.locator('[data-place="setup.jira"]')).to_contain_text(f"{repo} to Web shop")
    visit(page, "history")
    expect(page.locator(".history")).to_contain_text(f"Jira tickets of {repo}")
    expect(page.locator(".history")).to_contain_text("Web shop, Task")


def test_no_tickets_back_and_disconnect(page):
    visit(page, "setup/jira")
    button(page, "I have the client ID and secret").click()
    sign_in(page)
    repo = choose(page)
    button(page, f"Change the Jira project of {repo}").click()
    page.get_by_label("Jira project", exact=True).select_option("")
    button(page, "Save").click()
    expect(button(page, f"Choose the Jira project of {repo}")).to_be_focused()
    button(page, "Back").click()
    expect(page.get_by_text("Signed in to example.atlassian.net")).to_be_visible()
    button(page, "Disconnect").click()
    button(page, "Disconnect").click()
    expect(heading(page, "Ask your Atlassian admin")).to_be_visible()
    assert not get(page, "api/jira")["connected"]


def test_another_sign_in_forgets_the_old_check(page):
    visit(page, "setup/jira")
    button(page, "I have the client ID and secret").click()
    sign_in(page)
    choose(page)
    button(page, "Next").click()
    button(page, "Check it").click()
    expect(page.locator(".checks li.ok")).to_have_count(4)
    button(page, "Back").click()
    button(page, "Back").click()
    button(page, "Change sign-in").click()
    sign_in(page)
    expect(heading(page, "Try it")).to_be_focused()
    expect(page.locator(".checks")).to_have_count(0)
    expect(page.get_by_text("It works.")).to_have_count(0)
    expect(page.locator(".jira-step .btn.go")).to_have_text("Check it")


def trouble(page, text):
    """What the desk stores when Jira refuses the sign-in. The page asks the real server for the rest."""
    def answer(route):
        got = route.fetch()
        body = got.json()
        route.fulfill(response=got, json={**body, "problem": text[0] if body.get("connected") else ""})
    page.route("**/api/jira", lambda route: answer(route) if route.request.method == "GET" else route.fallback())


def test_jira_can_be_disconnected_while_it_refuses_the_sign_in(page):
    visit(page, "setup/jira")
    button(page, "I have the client ID and secret").click()
    sign_in(page)
    choose(page)
    trouble(page, ["Jira refused the sign-in."])
    page.reload()
    expect(page.locator(".jira-step form")).to_contain_text("Jira refused the sign-in.")
    button(page, "Disconnect").click()
    expect(page.get_by_text("Disconnect Jira?")).to_be_visible()
    button(page, "Stay connected").click()
    expect(button(page, "Disconnect")).to_be_focused()
    assert fits(page)
    button(page, "Disconnect").click()
    button(page, "Disconnect").click()
    expect(heading(page, "Ask your Atlassian admin")).to_be_visible()
    assert not get(page, "api/jira")["connected"]


def test_a_green_check_takes_the_trouble_off_the_page(page):
    visit(page, "setup/jira")
    button(page, "I have the client ID and secret").click()
    sign_in(page)
    choose(page)
    button(page, "Next").click()
    said = ["Jira refused the sign-in."]
    trouble(page, said)
    page.evaluate("import('./jira.js').then((m) => m.refresh())")
    expect(page.locator(".banner")).to_contain_text("Jira refused the sign-in.")
    said[0] = ""  # the server forgets it with the green check (tests/test_crew_jira.py)
    button(page, "Check it").click()
    expect(page.locator(".checks li.ok")).to_have_count(4)
    expect(page.locator(".banner", has_text="Jira refused")).to_have_count(0)


def test_the_cloud_id_is_asked_for_only_when_atlassian_does_not_tell_it(page):
    page.expected.append("409")
    sent = []

    def answer(route):
        body = route.request.post_data_json
        if route.request.method != "PUT" or body.get("cloudId"):
            sent.append(body)
            return route.fallback()
        return route.fulfill(status=409, json={"error": "Atlassian does not tell us the Cloud ID of example.atlassian.net.", "code": "need-cloud-id"})
    page.route("**/api/jira", answer)
    visit(page, "setup/jira")
    button(page, "I have the client ID and secret").click()
    expect(page.locator("[name=cloudId]")).to_have_count(0)
    sign_in(page)
    cloud = page.locator("[name=cloudId]")
    expect(cloud).to_be_visible()
    expect(page.locator("[name=clientId]")).to_have_value("test-client")  # what was typed stays
    assert fits(page) and page.locator(".jira-step .btn.go").count() == 1
    cloud.fill("a-cloud-id")
    button(page, "Sign in").click()
    expect(cloud).to_have_value("a-cloud-id")
    page.wait_for_function("() => true")
    assert any(body and body["cloudId"] == "a-cloud-id" for body in sent)


def test_every_part_can_be_pressed_with_a_thumb(page):
    visit(page, "setup/jira")
    small = "els => els.filter(e => e.getClientRects().length && e.getBoundingClientRect().height < 44).map(e => e.textContent)"
    controls = ".jira-step button, .jira-step input, .jira-step select, .jira-step summary"
    assert page.locator(controls).evaluate_all(small) == []
    button(page, "I have the client ID and secret").click()
    assert page.locator(controls).evaluate_all(small) == []
    sign_in(page)
    choose(page)
    assert page.locator(controls).evaluate_all(small) == []


def test_a_case_says_that_its_jira_ticket_failed(page):
    page.route("**/api/cases/2*", lambda route: (lambda got: route.fulfill(response=got, json={**got.json(), "jiraDelivery": "failed"}))(route.fetch()))
    open_case(page, "platform-nat-port-errors")
    expect(page.get_by_text("The Jira ticket of this case could not be made or updated.")).to_be_visible()
