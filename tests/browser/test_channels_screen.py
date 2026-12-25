"""Channels on the real backend: connected once in Setup, ticked on an agent, renamed and removed.
And a tool on an agent whose fixes go live by themselves: they wait from then on."""

from playwright.sync_api import expect
from test_crew_room import button, fits
from test_real_backend import get, visit
from test_tools import connect

EMPTY = False


def channels(page):
    return {c["name"]: c for c in get(page, "api/channels")["channels"]}


def test_a_slack_channel_is_connected_one_small_step_at_a_time(page):
    page.expected.append("400")
    visit(page, "setup")
    button(page, "Add another: Channels").click()
    expect(page.locator(".pick")).to_have_count(3)
    page.locator(".pick", has_text="Slack").click()
    title = page.locator("#guide-title")
    expect(title).to_have_text("Invite Amazon Q to the channel")  # Slack works already: nothing to connect to AWS
    expect(page.get_by_text("/invite @Amazon Q")).to_be_visible()
    assert fits(page)
    button(page, "I have done that").click()
    page.locator("[name=link]").fill("https://app.slack.com/client/T0DEVTEAM1/D0123ABCD1")
    button(page, "Send a test message").click()
    expect(page.get_by_role("alert")).to_contain_text("direct message")
    page.locator("[name=link]").fill("https://acme.slack.com/archives/C0NEWCHAN1/p1700000000000100")
    page.locator("[name=name]").fill("#new")
    button(page, "Send a test message").click()
    expect(title).to_have_text("Did it arrive?")
    expect(page.get_by_text("We sent a test message to #new.")).to_be_visible()
    button(page, "No").click()
    expect(page.locator(".causes li")).to_have_count(4)
    assert fits(page) and not channels(page)["#new"]["confirmedAt"]
    button(page, "Send again").click()
    button(page, "Yes, it arrived").click()
    expect(title).to_have_text("#new is connected")
    assert channels(page)["#new"]["confirmedAt"] and not channels(page)["#new"]["default"]  # another one gets everything already
    button(page, "Choose who uses it").click()
    expect(page.get_by_role("heading", name="Your agents")).to_be_visible()


def test_a_channel_is_renamed_and_removed_on_its_sheet(page):
    visit(page, "setup")
    button(page, "#shop-oncall").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("Used by web-storefront.")
    button(page, "Rename").click()
    dialog.locator('[data-keep="channel-renaming"]').fill("#shop")
    button(page, "Save").click()
    dialog = page.get_by_role("dialog", name="#shop")
    expect(dialog).to_be_visible()
    button(page, "Remove").click()
    expect(dialog.get_by_role("group", name="Remove #shop?")).to_contain_text("No messages go here any more.")
    assert fits(page)
    button(page, "Remove").click()
    expect(dialog).to_have_count(0, timeout=20_000)  # its agent is taken off Slack too
    expect(page.locator("[data-place='setup.messages']")).not_to_contain_text("#shop")
    assert "#shop" not in channels(page)


def test_the_last_channel_for_every_project_says_where_messages_go_then(page):
    page.expected.append("502")
    visit(page, "setup")
    button(page, "#platform").click()
    dialog = page.get_by_role("dialog")
    button(page, "Remove").click()
    expect(dialog.get_by_role("group", name="Remove #platform?")).to_contain_text("It is the last channel for every project")
    page.route("**/api/channels/*", lambda route: route.fulfill(status=502, json={"error": "#platform is not fully removed. Try again in a moment."})
               if route.request.method == "DELETE" else route.fallback())
    with page.expect_response(lambda r: r.url.endswith("/api/channels") and r.request.method == "GET"):  # what is left of it is looked up
        button(page, "Remove").click()
    expect(dialog).to_contain_text("not fully removed")
    assert fits(page)


def test_an_agent_is_given_a_channel_and_somebody_to_tag(page):
    agent = next(a for a in get(page, "api/board")["agents"] if a["deployedRepos"] == ["platform-infra"])
    visit(page, "agents")
    button(page, f"{agent['name']}, ", exact=False).first.click()
    sees = page.locator(".sees")
    expect(sees).to_contain_text("Messages go to the channels for every project: #platform.")
    sees.locator(".cartridge", has_text="#shop-oncall").click()
    expect(sees).not_to_contain_text("for every project")
    button(page, "Tag someone: #shop-oncall").click()
    sees.locator(".ask input").fill("U0456EFGH7")
    page.keyboard.press("Enter")
    expect(page.locator("#sheet-foot")).to_contain_text("who hears about it")
    assert fits(page)
    button(page, "Save changes").click()
    expect(page.locator("#sheet-foot")).to_contain_text("Nothing to do", timeout=20_000)
    found = channels(page)["#shop-oncall"]
    assert "platform-infra" in found["usedBy"] and found["mentions"]["platform-infra"] == "U0456EFGH7"


def test_the_fixes_of_an_agent_that_reads_other_tools_wait_for_a_person(page):
    agent = next(a for a in get(page, "api/board")["agents"] if a["deployedRepos"] == ["devops-agent-demo-app"])
    connect(page)
    visit(page, "agents")
    card = page.get_by_role("article", name="Project devops-agent-demo-app")
    expect(card).to_contain_text("Fix by itself after your checks pass")
    button(page, f"{agent['name']}, ", exact=False).first.click()
    page.locator(".sees .cartridge", has_text="Team docs").click()
    button(page, "Save changes").click()
    expect(page.locator("#sheet-foot")).to_contain_text("Nothing to do", timeout=20_000)
    assert next(r for r in get(page, "api/board")["repos"] if r["name"] == "devops-agent-demo-app")["waitsForPerson"], get(page, "api/board")["agents"][0]
    expect(card).to_contain_text(f"Waits for a person while {agent['name']} uses other tools.")
    assert fits(page)
