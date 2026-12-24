"""The tiles, the guide and the cards for channels (picker.js, messages.js) on the real backend, drawn alone:
the setup path and the agent's sheet show the same functions."""

import pytest
from playwright.sync_api import expect
from test_crew_room import fits

EMPTY = False

DRAW = """async (what) => {
  const { shell } = await import("/ui.js"), messages = await import("/messages.js"), picker = await import("/picker.js");
  const place = document.createElement("div");
  place.id = "alone";
  document.body.replaceChildren(place, Object.assign(document.createElement("div"), { id: "toasts" }));
  window.done = 0; window.choice = { channels: [], mentions: {} };
  const row = () => messages.list() ? picker.channelRow({ all: messages.list().channels, defaults: messages.list().defaults,
    chosen: window.choice.channels, mentions: window.choice.mentions, change: (c) => { window.choice = c; shell.render(); }, tag: (id) => { window.tagged = id; } }) : null;
  shell.render = () => place.replaceChildren(...[what === "step" ? messages.step({ done: () => { window.done++; } }) : what === "cards" ? messages.cards() : row()].flat(9).filter(Boolean));
  shell.render();
  if (what === "row") await messages.refresh();
}"""


@pytest.fixture
def draw(page):
    expect(page.locator(".agent-card, .case-row").first).to_be_visible()

    def start(what):
        page.evaluate(DRAW, what)
        return page.locator("#alone")
    return start


def press(page, name):
    page.get_by_role("button", name=name, exact=True).click()


def test_a_slack_channel_is_connected_one_small_step_at_a_time(page, draw):
    alone = draw("step")
    expect(alone.locator(".pick-card")).to_have_count(3)
    expect(alone).to_contain_text("Pick one. You can add more later.")
    page.wait_for_function("async () => (await import('/messages.js')).list()")
    press(page, "Slack")
    expect(alone.locator("h3")).to_have_text("Invite Amazon Q to the channel.")  # Slack works already: nothing to connect to AWS
    expect(alone).to_contain_text("/invite @Amazon Q")
    fits(page)
    press(page, "I did that")
    page.get_by_label("Link to the channel").fill("https://app.slack.com/client/T0DEVTEAM1/D0123ABCD1")
    press(page, "Connect and send a test")
    expect(alone.get_by_role("alert")).to_have_text("This is a direct message. Open a channel.")
    page.get_by_label("Link to the channel").fill("https://acme.slack.com/archives/C0NEWCHAN1/p1700000000000100")
    page.get_by_label("What do you call it?").fill("#new")
    press(page, "Connect and send a test")
    expect(alone).to_contain_text("We sent a test message to #new.")
    press(page, "No")
    expect(alone.locator("ol li")).to_have_count(3)
    press(page, "Send again")
    press(page, "Yes, it arrived")
    expect(alone.locator("h3")).to_have_text("Who should Slack tag when a person is needed?")
    fits(page)
    press(page, "Not now")
    assert page.evaluate("window.done") == 1
    found = page.request.get(page.url.split("#")[0] + "api/channels").json()["channels"]
    assert next(c for c in found if c["name"] == "#new")["confirmedAt"]


def test_the_cards_rename_and_remove_a_channel(page, draw):
    alone = draw("cards")
    card = alone.locator(".channel-card", has_text="#shop-oncall")
    card.locator(".channel-head").click()
    expect(card).to_contain_text("Used by")
    press(page, "Rename")
    page.get_by_label("Name of the channel").fill("#shop")
    press(page, "Save")
    card = alone.locator(".channel-card", has_text="#shop")
    press(page, "Remove")
    expect(card.get_by_role("alert")).to_contain_text("No messages go here any more.")
    fits(page)
    press(page, "Remove it")
    expect(alone.locator(".channel-card", has_text="#shop")).to_have_count(0)
    press(page, "Add another")
    expect(alone.locator(".pick-card")).to_have_count(3)


def test_the_tiles_choose_channels_and_say_where_messages_go_without_one(page, draw):
    alone = draw("row")
    expect(alone).to_contain_text("Messages go to the channels for every project: #platform.")
    alone.locator(".tile", has_text="#shop-oncall").locator("label").click()
    assert page.evaluate("window.choice.channels") == ["slack-C0SHOPOPS1"]
    expect(alone).not_to_contain_text("for every project")
    alone.get_by_role("button", name="Tag someone").click()
    assert page.evaluate("window.tagged") == "slack-C0SHOPOPS1"
    fits(page)
