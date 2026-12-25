"""More AWS accounts on the real backend: the guide from the first press to a linked agent, and removal.
What happens in AWS after a text was pasted is played by POST /api/dev/account (scripts/crew_dev.py)."""

import re

from playwright.sync_api import expect
from test_crew_room import button, fits

EMPTY = False
OTHER = "210987654321"


def visit(page, address):
    page.evaluate("to => { location.hash = to; }", address)


def dev(page, step):
    answer = page.request.post(page.url.split("#")[0] + "api/dev/account", data={"id": OTHER, "step": step})
    assert answer.ok, answer.text()


def one_main_button(page):
    expect(page.locator(".acc-page .btn.go")).to_have_count(1)
    assert fits(page)


def tall_enough(page):
    small = page.evaluate("""() => [...document.querySelectorAll(".acc-page .btn:not(.small), .acc-page .input, .acc-page .cartridge")]
      .filter((el) => el.getBoundingClientRect().height < 44).map((el) => el.textContent || el.name)""")
    assert small == []


def test_an_account_is_connected_step_by_step_and_removed(page):
    if page.viewport_size["width"] < 500:
        page.set_viewport_size({"width": 375, "height": 812})
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    visit(page, "setup")
    expect(page.locator(".conn", has=page.locator('[data-place="setup.accounts"]'))).to_contain_text("Main account")
    button(page, "Add another: AWS accounts").click()
    one_main_button(page)
    button(page, "Connect an account").click()
    expect(page.locator("[name=account]")).to_be_focused()
    one_main_button(page)
    tall_enough(page)

    button(page, "Next").click()
    expect(page.get_by_role("alert")).to_contain_text("12 digits")
    page.locator("[name=account]").fill("2109 8765 4321")
    page.locator("[name=name]").fill("Production")
    page.get_by_role("combobox", name="Alarms from there belong to").select_option("web-storefront")
    ticked = page.locator(".acc-page .cartridge:has(:checked)")
    expect(ticked).to_have_count(1)  # the agent of that project
    agent = ticked.locator("strong").inner_text()
    button(page, "Next").click()

    expect(page.get_by_role("heading", name="Run this in that account.")).to_be_focused()
    expect(page.locator(".acc-page .pictures li")).to_have_count(3)
    one_main_button(page)
    button(page, "Copy").click()
    text = page.evaluate("navigator.clipboard.readText()")
    key = re.search(r"'CrewKey=([^']+)'", text)[1]
    assert OTHER in text and "cloudformation deploy" in text
    assert key not in page.url and key not in page.evaluate("JSON.stringify([{...localStorage}, {...sessionStorage}])")
    one_main_button(page)
    expect(page.locator(".acc-live")).to_contain_text("Alarms reach us (waiting)")
    dev(page, "paste")
    button(page, "Look again").click()
    expect(page.locator(".acc-live")).to_contain_text("Alarms reach us (done)")
    button(page, "Next").click()

    expect(page.get_by_role("heading", name="One more paste, in your main account.")).to_be_focused()
    assert key not in page.content()
    one_main_button(page)
    button(page, "Copy").click()
    assert "associate-service" in page.evaluate("navigator.clipboard.readText()")
    button(page, "Next").click()
    expect(page.locator(".acc-live")).to_contain_text(f"{agent} is not linked yet")
    dev(page, "link")
    button(page, "Look again").click()
    expect(page.get_by_text(f"{agent} is linked to Production.").first).to_be_visible()
    expect(page.get_by_role("heading", name="Production is connected.")).to_be_visible()
    one_main_button(page)
    button(page, "Done").click()

    account = page.locator(".acc-row")
    expect(account).to_contain_text("Alarms reach us")
    expect(account).to_contain_text("Alarms from there belong to web-storefront.")
    one_main_button(page)
    dev(page, "alarm")
    visit(page, "cases")
    expect(page.locator(".case-row", has_text="checkout-errors").first).to_be_visible()

    visit(page, "setup/accounts")
    button(page, "Remove: Production").click()
    expect(button(page, "Keep it: Production").or_(button(page, "Keep it"))).to_be_focused()
    button(page, "Remove the account").click()
    expect(page.get_by_role("heading", name="Production is removed.")).to_be_focused()
    expect(page.locator(".acc-text")).to_contain_text("delete-stack")
    one_main_button(page)
    expect(account).to_have_count(0)

    page.reload()  # the text is still there, until somebody says that it was run
    expect(page.locator(".acc-text")).to_contain_text("delete-stack")
    button(page, "Copy").click()
    one_main_button(page)
    button(page, "Done").click()
    expect(page.locator(".acc-text")).to_have_count(0)
    page.reload()
    expect(button(page, "Connect an account")).to_be_visible()
    expect(page.locator(".acc-text")).to_have_count(0)


def test_what_waits_for_an_admin_can_be_handed_to_them(page):
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    base = page.url.split("#")[0]
    agent = next(a for a in page.request.get(base + "api/board").json()["agents"] if a["status"] == "ready")
    assert page.request.post(base + "api/accounts", data={"id": OTHER, "name": "Production", "repo": "", "agents": [agent["id"]]}).ok
    dev(page, "paste")
    visit(page, "setup/accounts")
    expect(page.locator(".acc-row")).to_contain_text(f"{agent['name']}: Waiting for your AWS admin")
    button(page, "Copy the text for them").click()
    expect(page.locator(".toast")).to_contain_text("Copied")
    assert "associate-service" in page.evaluate("navigator.clipboard.readText()")

    # The guide of a second account does not show the text that is only for the first one.
    page.reload()  # the first one was connected behind the page's back
    button(page, "Add another").click()
    page.locator("[name=account]").fill("333344445555")
    page.locator("[name=name]").fill("Staging")
    page.locator(".acc-page .cartridge", has_text=agent["name"]).click()
    expect(page.locator(".acc-page .cartridge:has(:checked)")).to_have_count(1)
    button(page, "Next").click()
    expect(page.get_by_role("heading", name="Run this in that account.")).to_be_focused()
    button(page, "Next").click()
    expect(page.get_by_text("This text comes when the first signal of Staging has arrived.")).to_be_visible()
    expect(page.locator(".acc-page .acc-text")).to_have_count(0)
    page.reload()

    page.locator(".acc-row", has_text="Staging").get_by_role("button", name="Remove: Staging").click()
    button(page, "Remove the account").click()
    button(page, "Done").click()
    button(page, "Change: Production").click()
    expect(page.locator("[name=acc-name]")).to_be_focused()
    page.locator("[name=acc-name]").fill("Live")
    page.locator(".acc-page .cartridge:has(:checked)").click()
    button(page, "Save changes").click()
    row = page.locator(".acc-row")
    expect(row).to_contain_text("Live")
    expect(row).not_to_contain_text("Waiting for your AWS admin")
    expect(page.get_by_text("Copy the text for them")).to_have_count(0)
    page.reload()
    expect(page.locator(".acc-row")).to_contain_text("We ask which project")
    assert fits(page)
    tree = page.locator("body").aria_snapshot()
    assert not re.search(r"^\s*- (button|link|combobox|textbox|checkbox)(:| \[|$)", tree, re.M), tree
    assert "!" not in page.locator("#content").inner_text()


def test_a_save_sends_only_what_was_changed_and_a_new_key_waits(page):
    base = page.url.split("#")[0]
    agent = next(a for a in page.request.get(base + "api/board").json()["agents"] if a["status"] == "ready")
    assert page.request.post(base + "api/accounts", data={"id": OTHER, "name": "Production", "repo": "", "agents": [agent["id"]]}).ok
    dev(page, "paste")
    dev(page, "link")
    visit(page, "setup/accounts")
    row = page.locator(".acc-row")
    expect(row).to_contain_text(f"{agent['name']} is linked to Production.")

    def save():
        with page.expect_request(lambda r: r.method == "PUT" and "/api/accounts/" in r.url) as sent:
            button(page, "Save changes").click()
        return sent.value.post_data_json
    button(page, "Change: Production").click()
    page.locator("[name=acc-name]").fill("Live")
    assert save() == {"name": "Live", "repo": ""}
    expect(row).to_contain_text("Live")

    # Until the new text was run, nothing says that all is done.
    button(page, "New key: Live").click()
    live = page.locator(".acc-live")
    expect(live).to_contain_text("The new key is not in use yet (waiting)")
    button(page, "Next").click()
    button(page, "Next").click()
    expect(page.get_by_role("heading", name="Now we wait for the signals.")).to_be_visible()
    button(page, "Finish later").click()
    expect(row).to_contain_text("A new key waits.")
    button(page, "New key: Live").click()
    expect(live).to_contain_text("The new key is not in use yet (waiting)")  # the new key is stored by now
    dev(page, "paste")
    button(page, "Look again").click()
    expect(live).to_contain_text("The new key is in use (done)")
    button(page, "Next").click()
    button(page, "Next").click()
    expect(page.get_by_role("heading", name="Live is connected.")).to_be_visible()
    button(page, "Done").click()
    expect(row).not_to_contain_text("A new key waits.")

    # An agent whose tick was taken off, while AWS did not take its access away.
    def still_linked(route):
        answer = route.fetch()
        body = answer.json()
        for one in body["accounts"][0]["agents"]:
            one["chosen"] = False
        route.fulfill(response=answer, json=body)
    page.route("**/api/accounts", still_linked)
    page.reload()
    expect(row).to_contain_text("An agent can still read it")
    button(page, "Change: Live").click()
    expect(page.locator(".acc-page .cartridge").first).to_be_visible()
    expect(page.locator(".acc-page .cartridge:has(:checked)")).to_have_count(0)
    page.locator(".acc-page .cartridge", has_text=agent["name"]).click()
    assert save() == {"name": "Live", "repo": "", "agents": [agent["id"]], "was": []}
