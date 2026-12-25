"""Dictate and Talk in Help's panel, on the real backend: it signs the address for listening, books the money,
cleans the words, answers and speaks. Only the microphone and Amazon Transcribe are simulated (test_talking.py)."""

import re

import pytest
from playwright.sync_api import expect
from real_help import Help
from test_crew_room import button, fits
from test_desk_screens import until, visit
from test_help import ask, box, give, open_help, panel, phone
from test_talking import FAKES, Stream, microphone_is_off

HELP = True


class Talk(Help):
    def __init__(self, page) -> None:
        super().__init__(page)
        self.streams: list[Stream] = []
        page.route_web_socket(re.compile(r"^wss://transcribestreaming\.eu-central-1\.amazonaws\.com:8443/"), lambda ws: self.streams.append(Stream(ws)))

    def listening(self, name="Talk", streams=1) -> Stream:
        button(self.page, name).click()
        expect(self.bar).to_contain_text("Listening")
        until(self.page, lambda: len(self.streams) == streams and self.streams[-1].pieces > 2)
        return self.streams[-1]

    @property
    def bar(self):
        return self.page.locator(".help-voice")

    def spoken(self) -> list[str]:
        return self.page.request.get(self.home + "api/dev/help").json()["spoken"]


@pytest.fixture
def talk(page):
    page.add_init_script(FAKES)
    helper = Talk(page)
    page.reload()
    open_help(page)
    yield helper
    assert not helper.wrong


def test_dictated_words_are_cleaned_and_land_at_the_cursor(page, talk):
    box(page).fill("Hello. Thanks.")
    box(page).evaluate("(el) => el.setSelectionRange(6, 6)")
    stream = talk.listening("Dictate")
    assert "X-Amz-Expires=30" in stream.ws.url and "language-code=en-US" in stream.ws.url
    stream.hear("um how do I", partial=True)
    expect(talk.bar.locator("i").last).to_have_text("um how do I")  # grey: it can still change
    stream.hear("um how do I do I pause it ?")
    expect(talk.bar).to_contain_text("um how do I do I pause it?")
    assert fits(page)
    button(page, "Done").click()
    expect(box(page)).to_have_value(re.compile(r"^Hello\. how do I .*pause it\? Thanks\.$"))
    cleaned = box(page).input_value()
    assert "um" not in cleaned.split()
    expect(talk.bar).to_be_hidden()
    button(page, "Show what I said").click()
    expect(box(page)).to_have_value("Hello. um how do I do I pause it? Thanks.")
    button(page, "Take out the filler words again").click()
    expect(box(page)).to_have_value(cleaned)
    assert microphone_is_off(page) and not talk.asked  # the person presses Send
    talk.will("On Setup.")
    button(page, "Send").click()
    expect(panel(page).get_by_text("On Setup.")).to_be_visible()
    assert talk.asked[0]["spoken"] is False
    expect(button(page, "Show what I said")).to_have_count(0)


def test_send_takes_what_is_being_dictated_along(page, talk):
    talk.will("Yes, it does.")
    stream = talk.listening("Dictate")
    stream.hear("Does it work ?")
    expect(talk.bar).to_contain_text("Does it work?")
    button(page, "Send").click()
    expect(panel(page).get_by_text("Yes, it does.")).to_be_visible(timeout=10000)
    assert talk.asked[0]["text"] == "Does it work?"


def test_a_talk_goes_from_question_to_spoken_answer_and_on(page, talk):
    talk.will("Your agents stop at once. Alarms still reach your team.", "Press Resume on Setup.")
    stream = talk.listening()
    expect(box(page)).to_be_hidden()
    expect(button(page, "Stop talking")).to_be_focused()
    expect(button(page, "Add")).to_be_visible()  # a file can come along
    assert fits(page)
    stream.hear("What happens when I pause ?")
    expect(talk.bar).to_contain_text("Thinking")
    expect(panel(page).locator(".help-said")).to_contain_text("What happens when I pause?")
    expect(talk.bar).to_contain_text("Speaking. Talk to interrupt.", timeout=10000)
    expect(panel(page).get_by_text("Alarms still reach your team.")).to_be_visible()
    expect(talk.bar).to_contain_text("Listening", timeout=20000)
    assert sorted(talk.spoken()) == ["Alarms still reach your team.", "Your agents stop at once."]
    assert (talk.asked[0]["spoken"], talk.asked[0]["language"]) == (True, "en-US")
    stream.hear("How do I start them again ?", "r2")
    expect(panel(page).get_by_text("Press Resume on Setup.")).to_be_visible(timeout=10000)
    button(page, "Mute").click()
    expect(talk.bar).to_contain_text("Muted", timeout=10000)
    expect(button(page, "Unmute")).not_to_have_attribute("aria-pressed", re.compile(""))  # its name says it already
    button(page, "Stop talking").click()
    expect(box(page)).to_be_visible()
    expect(talk.bar).to_be_hidden()
    assert microphone_is_off(page)
    until(page, lambda: talk.state()["budget"]["usedUsd"] < 0.2)  # the time that was not used is given back


def test_talking_interrupts_a_long_answer(page, talk):
    talk.will("This is a long story about pausing. " + "It goes on and on. " * 60, "It is fine.")
    stream = talk.listening()
    stream.hear("Tell me all ?")
    expect(talk.bar).to_contain_text("Speaking.", timeout=10000)
    if phone(page):
        talk.bar.locator(".help-voice-state").click()  # a tap on the bar
        button(page, "Stop talking").focus()
    else:
        button(page, "Interrupt").click()
        expect(button(page, "Stop talking")).to_be_focused()
    expect(talk.bar).to_contain_text("Listening")
    stream.hear("What about tickets ?", "r2")
    expect(panel(page).get_by_text("It is fine.", exact=True)).to_be_visible(timeout=15000)
    assert [q["text"] for q in talk.asked] == ["Tell me all?", "What about tickets?"]
    button(page, "Mute").click()
    expect(talk.bar).not_to_contain_text("Talk to interrupt")
    page.keyboard.press("Escape")  # ends the talk, not the panel
    expect(box(page)).to_be_visible()


def test_before_the_first_use_it_says_where_the_voice_goes(page, talk):
    page.evaluate("localStorage.setItem('first-use', '1'); localStorage.removeItem('crew.voice.noticed')")
    button(page, "Talk").click()
    expect(talk.bar).to_contain_text("Your voice is turned into text by AWS in Frankfurt.")
    assert fits(page) and not talk.streams
    button(page, "Not now").click()
    expect(talk.bar).to_be_hidden()
    assert page.evaluate("mic.asked.length") == 0
    button(page, "Talk").click()
    button(page, "Go on").click()
    expect(talk.bar).to_contain_text("Listening")


def test_the_language_is_remembered(page, talk):
    choice = page.get_by_role("combobox", name="The language you speak")
    choice.select_option("sv")
    stream = talk.listening()
    assert "preferred-language=sv-SE" in stream.ws.url and "language-options=sv-SE%2Cen-US" in stream.ws.url
    button(page, "Stop talking").click()
    page.reload()
    open_help(page)
    expect(choice).to_have_value("sv")


@pytest.mark.parametrize("error,words", [("NotAllowedError", "The microphone is blocked."), ("NotFoundError", "No microphone found.")])
def test_a_microphone_that_cannot_be_used_leaves_typing(page, talk, error, words):
    page.evaluate("(e) => { mic.error = e; }", error)
    button(page, "Talk").click()
    expect(talk.bar).to_contain_text(words)
    talk.will("Typing works.")
    ask(page, "Can I type?")
    expect(panel(page).get_by_text("Typing works.")).to_be_visible()
    expect(talk.bar).to_be_hidden()


def test_the_limit_ends_a_talk_and_keeps_the_words(page, talk):
    page.expected.append("429")
    stream = talk.listening()
    talk.dev(used=4.9)
    stream.hear("Is there money left ?")
    expect(panel(page).get_by_text("Help has reached today's limit of 5 USD.", exact=False)).to_be_visible(timeout=10000)
    expect(box(page)).to_have_value("Is there money left?")
    expect(talk.bar).to_be_hidden()
    if not phone(page):
        expect(button(page, "Talk")).to_have_attribute("aria-disabled", "true")
    assert microphone_is_off(page)


def test_a_full_house_keeps_a_spoken_question_waiting(page, talk):
    page.expected.append("429")
    talk.will("Your turn.")
    talk.dev(full=True)
    stream = talk.listening()
    stream.hear("Am I first ?")
    until(page, lambda: len(talk.asked) > 1)
    expect(talk.bar).to_contain_text("Thinking")
    talk.dev(full=False)
    expect(panel(page).get_by_text("Your turn.")).to_be_visible(timeout=15000)


def test_a_spoken_question_leaves_a_file_that_is_still_asked_about(page, talk):
    talk.will("Without the file.")
    stream = talk.listening()
    give(page, ("app.log", "text/plain", b"password=not-a-real-one"))
    question = panel(page).get_by_text("This looks like it has a password in it. Remove it, or send it anyway?")
    expect(question).to_be_visible()
    stream.hear("What is wrong here ?")
    expect(panel(page).get_by_text("Without the file.")).to_be_visible(timeout=10000)
    assert talk.asked[0]["files"] == [] and talk.in_bucket() == 0
    expect(question).to_be_visible()


def test_the_microphone_never_stays_on_behind_a_closed_panel(page, talk):
    talk.listening()
    button(page, "Close").click()
    until(page, lambda: microphone_is_off(page))
    button(page, "Help").click()
    talk.listening(streams=2)
    button(page, "What is kept").click()
    expect(talk.bar).to_be_visible()  # another view of the panel: it can be seen that it listens
    button(page, "Back").click()
    button(page, "Stop talking").click()
    stream = talk.listening("Dictate", streams=3)
    button(page, "What is kept").click()
    expect(talk.bar).to_be_visible()
    before = stream.pieces
    until(page, lambda: stream.pieces > before)
    expect(button(page, "Done")).to_be_visible()
    if phone(page):
        button(page, "Close").click()
    button(page, "Sign out").click()
    until(page, lambda: microphone_is_off(page))
    expect(talk.bar).to_be_hidden()


def test_a_lost_connection_says_how_to_go_on(page, talk):
    stream = talk.listening()
    stream.hear("Half a", partial=True)
    expect(talk.bar).to_contain_text("Half a")
    stream.ws.close(code=1011)
    expect(talk.bar).to_contain_text("The connection was lost. Press Talk to go on.")
    expect(box(page)).to_have_value("Half a")
    visit(page, "cases")
    assert fits(page)
