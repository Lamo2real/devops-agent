"""Choosing a model, from the page through the real crew room and the real model Lambda to a pretend Amazon
Bedrock (scripts/crew_models.py). Nothing between them is made up here, unlike in test_models.py."""

import re

import pytest
from playwright.sync_api import expect

EMPTY = False
MODELS = True


@pytest.fixture(autouse=True)
def patience(page):
    """An answer takes a few calls, and each takes a moment."""
    page.set_default_timeout(20_000)
    expect.set_options(timeout=20_000)
    yield
    expect.set_options(timeout=5_000)


def dev(page, address, ends):
    assert page.context.request.post(f"{address}api/dev/models", data={"ends": ends}).status == 200


def open_agent(page, name):
    page.locator(".agent-card", has_text=name).first.click()
    return page.get_by_role("region", name="Model", exact=True)


def ask(page, text):
    page.get_by_role("tab", name="Chat").click()
    page.locator(".composer textarea").fill(text)
    page.get_by_role("button", name="Send").click()


def test_choose_chat_stop_check_again_and_switch_off(page, address):
    expect(page.locator(".model-warning")).to_contain_text("Example Classic stops on")

    # The list, and one choice without a known price.
    model = open_agent(page, "Atlas")
    expect(model.locator(".does")).to_have_text("AWS's agent chats, investigates and writes fixes.")
    model.get_by_role("radio", name="Nova 2 Lite", exact=True).check()
    model.get_by_role("button", name="Use it anyway").click()
    page.get_by_role("button", name="Save changes").click()
    expect(model.locator(".does")).to_have_text("Nova 2 Lite chats and writes fixes. A person merges them. AWS's agent investigates.")

    # A model that was never checked can be checked, and chosen after that.
    model.get_by_role("button", name=re.compile("^Show all")).click()
    unchecked = model.get_by_role("radio", name="Claude Haiku 5.5", exact=True)
    expect(unchecked).to_be_disabled()
    model.get_by_role("button", name="Check: Claude Haiku 5.5").click()
    expect(unchecked).to_be_enabled()

    # It answers in the chat, and its name is under the answer.
    ask(page, "Why is the queue so long?")
    expect(page.locator(".written-by")).to_have_text("Written by Nova 2 Lite")
    expect(page.locator("#dialog")).to_contain_text("The oldest order waits 14 minutes.")

    # AWS refuses it: people see why, AWS's agent answers this one question, and the model is stopped.
    dev(page, address, "needs-admin")
    ask(page, "And now?")
    page.get_by_role("button", name="Use AWS's agent").click()
    expect(page.locator("#dialog .line.agent")).to_have_count(2)
    expect(page.locator("#dialog .bubble.typing, #dialog .bubble.dots")).to_have_count(0)
    expect(page.locator(".written-by")).to_have_count(1)
    page.reload()
    expect(page.locator(".model-warning", has_text="Nova 2 Lite is stopped.")).to_be_visible()

    # It works again after a good check. This dev code leaves it stopped, and lets it answer.
    dev(page, address, "stopped")
    model = open_agent(page, "Atlas")
    if page.get_by_role("tab", name="What it does").get_attribute("aria-selected") != "true":
        page.get_by_role("tab", name="What it does").click()
    model.get_by_role("button", name="Check again: Nova 2 Lite").click()
    expect(model.locator(".model-card.picked .model-state")).to_have_text("Works")

    # Switched off, nothing about models is left.
    dev(page, address, "off")
    page.reload()
    open_agent(page, "Atlas")
    expect(page.get_by_role("tab", name="Chat")).to_be_visible()
    expect(page.locator(".model-section, .model-warning, .written-by")).to_have_count(0)


def test_setup_says_that_models_are_on(page, address):
    page.goto(f"{address}#setup")
    expect(page.get_by_role("region", name="Models")).to_contain_text("On. Choose a model on the page of each agent.")
