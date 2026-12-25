"""Talking to Help in a real browser: simulated sound goes through the real audio code, and a
simulated Amazon Transcribe reads it with botocore. Nothing leaves the computer, and the page
around it is only this test's own."""

import io
import math
import re
import struct
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

import event_stream
import pytest

from devops_agent_lambdas.crew import app

HTML = """<!doctype html><title>Voice</title><button>Press</button><textarea></textarea>
<div id="toasts"></div><script type="module" src="/voice-test.js"></script>"""
JS = """
import { createVoice, putWords } from "/help_voice.js";
import { api, shell } from "/ui.js";
const seen = { states: [], words: [], levels: [], asked: [], stops: 0, aborted: 0 };
const settings = { voice: { region: "eu-central-1", place: "Frankfurt", languages: [
  { id: "sv", label: "Swedish and English", spoken: true }, { id: "en-US", label: "English (US)", spoken: true },
  { id: "fi", label: "Finnish and English", spoken: false }] } };
const voice = createVoice({ config: () => settings.voice, api,
  ask: async ({ text, language, signal }) => {
    signal.addEventListener("abort", () => { seen.aborted++; });
    if (window.refuseQuestion) throw Object.assign(new Error("no"), window.refuseQuestion);
    seen.asked.push([language, text]);
    return { key: `100${seen.asked.length}-0` };
  },
  stopAnswer: async () => { seen.stops++; },
  onstate: (s) => seen.states.push({ mode: s.mode, name: s.name, text: s.text, unsent: s.unsent, error: String(s.error || "") }),
  onwords: (w) => seen.words.push(w), onlevel: (l) => seen.levels.push(l) });
shell.signedOut = () => voice.reset();
sessionStorage.setItem("crew.access", "made-up");
Object.assign(window, { voice, putWords, seen, settings, ready: true });
"""
# A microphone that makes a tone when told to, and a clock that can be moved.
FAKES = """
const now = Date.now.bind(Date);
let ahead = 0;
Date.now = () => now() + ahead;
window.pass = async (seconds) => { for (let left = seconds * 1000; left > 0; left -= 3000) { ahead += Math.min(left, 3000); await new Promise((r) => setTimeout(r, 250)); } };
window.sounds = [];
window.AudioContext = class extends AudioContext { constructor(...more) { super(...more); sounds.push(this); } };
window.mic = { volume: 0.2, error: "", tracks: [], asked: [], loud(v) { this.volume = v; if (this.gain) this.gain.gain.value = v; } };
navigator.mediaDevices.getUserMedia = async (wanted) => {
  mic.asked.push(wanted.audio);
  if (mic.wait) await new Promise((r) => { mic.go = r; });
  if (mic.error) throw new DOMException("simulated", mic.error);
  const sound = new AudioContext(), tone = sound.createOscillator(), out = sound.createMediaStreamDestination();
  mic.gain = sound.createGain();
  mic.gain.gain.value = mic.volume;
  tone.frequency.value = 1000;
  tone.connect(mic.gain).connect(out);
  tone.start();
  mic.tracks.push(...out.stream.getTracks());
  return out.stream;
};
if (localStorage.getItem("first-use") === null) localStorage.setItem("crew.voice.noticed", "1");
"""


def tone(seconds: float) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"".join(struct.pack("<h", int(3000 * math.sin(i / 8))) for i in range(int(16000 * seconds))))
    return out.getvalue()


def headers() -> dict[str, str]:
    """The app's own, with the two changes a voice Region makes."""
    ours = app.security_headers()
    ours["Permissions-Policy"] = ours["Permissions-Policy"].replace("microphone=()", "microphone=(self)")
    ours["Content-Security-Policy"] = ours["Content-Security-Policy"].replace(
        "connect-src 'self'", "connect-src 'self' wss://transcribestreaming.eu-central-1.amazonaws.com:8443")
    return ours


class Files(BaseHTTPRequestHandler):
    """The web app's files and the test's page. A real server: the audio thread loads its file past page.route()."""

    def do_GET(self):
        name = urlparse(self.path).path.lstrip("/")
        own = {"voice-test": ("text/html", HTML), "voice-test.js": ("text/javascript", JS)}
        if name in own:
            kind, body = own[name][0], own[name][1].encode()
        elif name in app.WEB_FILES:
            kind, body = app.static(name)["headers"]["Content-Type"], app.WEB_FILES[name].read_bytes()
        else:
            self.send_error(404)
            return
        self.send_response(200)
        for key, value in {**headers(), "Content-Type": kind, "Content-Length": str(len(body))}.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


@pytest.fixture(scope="module")
def home():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Files)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://localhost:{server.server_port}/voice-test"
    server.shutdown()


class Stream:
    """One listening address: what the page sent to it, and what is sent back."""

    def __init__(self, ws):
        self.ws = ws
        self.pcm = b""
        self.pieces = 0
        self.ended = self.closed = False
        ws.on_message(self.take)
        ws.on_close(lambda *_: setattr(self, "closed", True))

    def take(self, data):
        [message] = event_stream.read(data)
        assert message.headers == {":content-type": "application/octet-stream", ":event-type": "AudioEvent", ":message-type": "event"}
        if not message.payload:
            self.ended = True
            self.finish()
            return
        assert not self.ended and len(message.payload) == 3200  # a tenth of a second
        self.pcm += message.payload
        self.pieces += 1

    def finish(self):
        self.ws.close()

    @property
    def seconds(self):
        return len(self.pcm) / 32000

    def hear(self, text, result="r1", partial=False, start=None):
        """The words of `text` as if they were said just now."""
        at = max(self.seconds - 0.2, 0) if start is None else start
        self.ws.send(event_stream.transcript([(w, at + i * 0.01, at + i * 0.01 + 0.01) for i, w in enumerate(text.split())], result, partial))
        return at


class Aws:
    """The simulated AWS and the crew room's voice routes."""

    def __init__(self, page):
        self.page = page
        self.streams: list[Stream] = []
        self.listens: list[str] = []
        self.ended: list[str] = []
        self.spoken: list[str] = []
        self.answers = {"listen": 200, "clean": 200, "speech": 200}
        self.max_seconds = 300
        self.speech_seconds = 0.4
        self.refuse_sockets = 0
        self.clean = lambda text: text
        page.route("**/api/assistant/**", lambda route: self.api(
            route, urlparse(route.request.url).path.removeprefix("/api/assistant/"), route.request.post_data_json))
        page.route_web_socket(re.compile(r"^wss://"), self.connect)

    def api(self, route, what, body):
        assert route.request.method == "POST"
        kind = "end" if what.endswith("/end") else what
        status = self.answers.get(kind, 200)
        if status != 200:
            route.fulfill(status=status, json={"error": "simulated"})
        elif kind == "listen":
            assert set(body) == {"language"}
            self.listens.append(body["language"])
            number = f"L{len(self.listens)}"
            route.fulfill(json={"id": number, "url": f"wss://transcribestreaming.eu-central-1.amazonaws.com:8443/{number}",
                                "sampleRate": 16000, "expiresAt": 0, "maxSeconds": self.max_seconds})
        elif kind == "end":
            assert body == {}
            self.ended.append(what.split("/")[1])
            route.fulfill(json={})
        elif kind == "clean":
            assert set(body) == {"text", "language"}
            text = self.clean(body["text"])
            route.fulfill(json={"text": text, "changed": text != body["text"]})
        else:
            assert kind == "speech" and set(body) == {"text", "language"} and len(body["text"]) <= 600
            self.spoken.append(body["text"])
            route.fulfill(status=200, content_type="audio/mpeg", body=tone(self.speech_seconds))

    def connect(self, ws):
        if self.refuse_sockets:
            self.refuse_sockets -= 1
            ws.close(code=1011)
            return
        self.streams.append(Stream(ws))

    # --- what a test does

    def press(self, call):
        """Starts something in a real press: browsers allow sound only there."""
        self.page.evaluate(f"void (document.querySelector('button').onclick = () => {{ voice.{call}().then((r) => {{ if (r) window.result = r; }}); }})")
        self.page.get_by_role("button", name="Press").click()

    def until(self, check, what=""):
        for _ in range(400):
            if check():
                return
            self.page.wait_for_timeout(25)
        raise AssertionError(f"never happened: {what} {self.page.evaluate('[seen, window.result]')}")

    def state(self, name):
        self.until(lambda: self.page.evaluate("voice.state.name") == name, f"state {name}")
        return self.page.evaluate("voice.state")

    def listening(self, call, streams=1):
        self.press(call)
        self.state("listening")
        self.until(lambda: len(self.streams) == streams and self.streams[-1].pieces > 2, "sound arrives")
        return self.streams[-1]

    def names(self):
        return self.page.evaluate("seen.states.map((s) => s.name)")

    def answer(self, text, done=False, key="1001-1", role="help"):
        self.page.evaluate("(m) => voice.answer(m)", {"key": key, "role": role, "text": text, "done": done})


@pytest.fixture
def aws(browser, home):
    context = browser.new_context(locale="sv-SE")
    page = context.new_page()
    page.set_default_timeout(10000)
    problems: list[str] = []
    page.on("pageerror", lambda error: problems.append(str(error)))
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" and "Failed to load resource" not in m.text else None)
    page.add_init_script(FAKES)
    aws = Aws(page)
    page.goto(home)
    page.wait_for_function("window.ready")
    yield aws
    page.unroute_all(behavior="ignoreErrors")
    context.close()
    assert not problems


def microphone_is_off(page):
    return page.evaluate("mic.tracks.length > 0 && mic.tracks.every((t) => t.readyState === 'ended')")


# --- dictation

def test_dictation_writes_cleaned_words_at_the_cursor(aws):
    page = aws.page
    aws.clean = lambda text: text.replace("eh ", "").replace("ett ett", "ett")
    stream = aws.listening("dictate")
    assert aws.listens == ["sv"]
    assert page.evaluate("mic.asked[0].echoCancellation") is True
    stream.hear("Hur l\u00e4gger jag", partial=True)
    aws.until(lambda: page.evaluate("seen.words.at(-1)?.loose") == "Hur l\u00e4gger jag", "grey words")
    stream.hear("Hur l\u00e4gger jag till ett ett nytt eh projekt ?")
    aws.until(lambda: page.evaluate("seen.words.at(-1).settled").endswith("projekt?"), "settled words")

    # The sound arrives as it was made: a tone of 1000 Hz at 16,000 samples a second.
    aws.until(lambda: stream.seconds > 1, "a second of sound")
    samples = struct.unpack(f"<{len(stream.pcm) // 2}h", stream.pcm)[-8000:]
    assert 480 <= sum(1 for a, b in zip(samples, samples[1:]) if a < 0 <= b) <= 520
    assert max(samples) > 1000

    page.evaluate("document.querySelector('textarea').value = 'Hej. Tack.'; document.querySelector('textarea').setSelectionRange(4, 4)")
    aws.press("dictate")  # again: stop
    aws.until(lambda: page.evaluate("voice.state.mode") == "", "stopped")
    # The first press gets the words, the second one only stops.
    assert page.evaluate("[result.text, result.exact, result.changed]") == [
        "Hur l\u00e4gger jag till ett nytt projekt?", "Hur l\u00e4gger jag till ett ett nytt eh projekt?", True]
    assert page.evaluate("putWords(document.querySelector('textarea'), result), document.querySelector('textarea').value") == (
        "Hej. Hur l\u00e4gger jag till ett nytt projekt? Tack.")
    assert stream.ended and microphone_is_off(page)
    aws.until(lambda: aws.ended == ["L1"], "the rest of the time is given back")
    assert aws.names() == ["asking", "listening", "cleaning", "idle"]


def test_the_exact_words_can_come_back(aws):
    page = aws.page
    page.evaluate("""() => {
      window.box = document.querySelector("textarea");
      box.value = "Hej.Tack."; box.setSelectionRange(4, 4);
      window.typed = 0; box.addEventListener("input", () => { typed++; });
      window.put = putWords(box, { text: "Hur d\u00e5?", exact: "Hur eh d\u00e5?" });
    }""")
    assert page.evaluate("[box.value, box.selectionStart, typed]") == ["Hej. Hur d\u00e5? Tack.", 13, 1]
    assert page.evaluate("[put.swap(), box.value]") == ["exact", "Hej. Hur eh d\u00e5? Tack."]
    assert page.evaluate("[put.swap(), box.value]") == ["cleaned", "Hej. Hur d\u00e5? Tack."]
    page.evaluate("box.value = 'Something else'")
    assert page.evaluate("[put.swap(), box.value]") == [None, "Something else"]


def test_dictation_ends_after_four_silent_seconds_and_survives_failed_cleaning(aws):
    page = aws.page
    aws.answers["clean"] = 500
    stream = aws.listening("dictate")
    # Words still on their way when it ends count too.
    stream.finish = lambda: (stream.hear("pause the agent please ."), stream.ws.close())
    stream.hear("pause the agent", partial=True)
    aws.until(lambda: page.evaluate("seen.words.at(-1)?.loose") == "pause the agent", "words")
    page.evaluate("pass(3)")
    page.wait_for_timeout(400)
    assert page.evaluate("voice.state.name") == "listening"
    page.evaluate("pass(1)")
    aws.state("idle")
    assert page.evaluate("window.result") == {"text": "pause the agent please.", "exact": "pause the agent please.", "changed": False}


def test_nothing_said_gives_nothing(aws):
    aws.listening("dictate")
    aws.page.evaluate("voice.stop()")
    aws.state("idle")
    assert aws.page.evaluate("window.result") is None


def test_a_lost_connection_keeps_what_was_dictated(aws):
    stream = aws.listening("dictate")
    stream.hear("open setup")
    aws.until(lambda: aws.page.evaluate("seen.words.length"), "words")
    stream.ws.close(code=1011)
    assert aws.state("lost")["text"] == "The connection was lost. Press Dictate to go on."
    assert aws.page.evaluate("result.exact") == "open setup"
    assert microphone_is_off(aws.page)


# --- what can refuse

@pytest.mark.parametrize("error, name, text", [
    ("NotAllowedError", "refused", "The microphone is blocked."),
    ("NotFoundError", "no-microphone", "No microphone found. You can still type."),
    ("NotReadableError", "microphone-busy", "Another app may be using the microphone."),
])
def test_a_microphone_that_cannot_be_used(aws, error, name, text):
    aws.page.evaluate("(error) => { mic.error = error; }", error)
    aws.press("talk")
    state = aws.state(name)
    assert state["mode"] == "" and state["text"].startswith(text)
    assert aws.names() == ["asking", name] and aws.listens == []
    aws.page.evaluate("mic.error = ''")
    aws.listening("talk")  # pressing again works


@pytest.mark.parametrize("answer, name", [(429, "budget"), (500, "failed"), (404, "failed")])
def test_the_crew_room_refuses_to_listen(aws, answer, name):
    aws.answers["listen"] = answer
    aws.press("talk")
    aws.state(name)
    assert microphone_is_off(aws.page)


@pytest.mark.parametrize("kind, name", [("LimitExceededException", "busy"), ("ServiceUnavailableException", "busy"),
                                        ("BadRequestException", "lost"), ("InternalFailureException", "lost")])
def test_transcribe_refuses(aws, kind, name):
    stream = aws.listening("talk")
    stream.ws.send(event_stream.refusal(kind))
    aws.state(name)
    assert microphone_is_off(aws.page)
    aws.until(lambda: aws.ended == ["L1"], "given back")


def test_a_network_that_blocks_it_gets_one_more_try(aws):
    aws.refuse_sockets = 1
    aws.listening("talk")
    assert aws.listens == ["sv", "sv"]
    aws.page.evaluate("voice.stop()")
    aws.state("idle")
    aws.refuse_sockets = 2
    aws.press("talk")
    assert "This network may block it" in aws.state("unreachable")["text"]


def test_no_voice_without_a_region_and_the_notice_comes_first(aws):
    page = aws.page
    assert page.evaluate("[voice.ready, voice.languages.length, voice.language.id, voice.notice]") == [True, 3, "sv", ""]
    page.evaluate("localStorage.removeItem('crew.voice.noticed')")
    aws.press("talk")
    notice = aws.state("notice")["text"]
    assert "AWS in Frankfurt" in notice and "does not save the recording" in notice
    assert page.evaluate("mic.asked.length") == 0
    page.evaluate("voice.accept()")
    aws.listening("talk")
    page.evaluate("voice.reset(); settings.voice = null")
    assert page.evaluate("[voice.ready, voice.languages.length, voice.language]") == [False, 0, None]


# --- live talk

def test_a_talk_from_question_to_spoken_answer(aws):
    page = aws.page
    stream = aws.listening("talk")
    stream.hear("What happens when", partial=True)
    page.wait_for_timeout(700)
    stream.hear("What happens when I pause ?")
    aws.state("thinking")
    assert page.evaluate("seen.asked") == [["sv", "What happens when I pause?"]]
    aws.answer("Your agents stop. Al")
    aws.state("speaking")
    assert page.evaluate("voice.state.text") == "Speaking. Talk to interrupt."
    aws.answer("Your agents stop. Alarms still reach you. [[go:setup.pa", key="0999-1")  # an older answer
    aws.answer("Your agents stop. Alarms still reach you. [[go:setup.pause]]", done=True)
    aws.state("listening")
    assert aws.spoken == ["Your agents stop.", "Alarms still reach you."]
    # the next question goes over the same connection
    stream.hear("And who starts it again ?", "r2")
    aws.until(lambda: page.evaluate("seen.asked.length") == 2, "second question")
    assert page.evaluate("seen.asked[1][1]") == "And who starts it again?"
    assert page.evaluate("seen.stops") == 0 and len(aws.streams) == 1
    page.evaluate("voice.stop()")
    aws.state("idle")
    assert microphone_is_off(page)


def ask_and_speak(aws, answer="Open Setup and press Pause agents. Then wait.", seconds=3.0):
    aws.speech_seconds = seconds
    stream = aws.listening("talk")
    stream.hear("How do I pause ?", "question")
    aws.state("thinking")
    aws.answer(answer)
    aws.state("speaking")
    return stream


def test_two_words_of_the_person_interrupt(aws):
    page = aws.page
    stream = ask_and_speak(aws)
    stream.hear("press", "x")  # its own word, or one word: goes on
    page.wait_for_timeout(300)
    assert page.evaluate("voice.state.name") == "speaking"
    stream.hear("press no wait", "y", partial=True)
    aws.state("listening")
    aws.until(lambda: page.evaluate("seen.stops") == 1, "the answer is stopped")
    stream.hear("press no wait what about alarms ?", "y", start=stream.seconds - 0.3)
    aws.until(lambda: page.evaluate("seen.asked.length") == 2, "the new question")
    assert page.evaluate("seen.asked[1][1]") == "no wait what about alarms?"
    aws.answer("Open Setup and press Pause agents. Then wait. Late.", done=True)  # the old answer is not read
    assert page.evaluate("voice.state.name") == "thinking"


def test_its_own_voice_twice_switches_to_tapping(aws):
    page = aws.page
    stream = ask_and_speak(aws, seconds=4.0)
    stream.hear("open setup and", "e1")
    page.wait_for_timeout(300)
    assert page.evaluate("voice.state.name") == "speaking"
    stream.hear("and press paws agents", "e2")  # one word misheard
    assert aws.state("echo")["text"] == "Speaking. Tap to interrupt."
    page.wait_for_timeout(300)
    before = stream.pieces
    page.wait_for_timeout(700)
    assert stream.pieces - before <= 1  # it does not listen to itself any more
    page.evaluate("voice.interrupt()")
    aws.state("listening")
    page.wait_for_timeout(1600)
    assert page.evaluate("seen.asked.length") == 1  # the echo never became a question
    assert page.evaluate("seen.stops") == 1


def test_a_sentence_that_was_interrupted_is_no_echo_later(aws):
    page = aws.page
    stream = ask_and_speak(aws, "You can pause the agent in Setup, and then no new case is started until you press Resume there. Then wait.", seconds=4.0)
    page.evaluate("voice.interrupt()")
    aws.state("listening")
    page.evaluate("pass(9)")  # its sound is long gone
    stream.hear("What about alarms ?", "r2")
    aws.until(lambda: page.evaluate("seen.asked.length") == 2, "the second question")
    aws.answer("Alarms still reach your team by e-mail. Good.", key="1002-1")
    aws.state("speaking")
    stream.hear("And then can you start the agent", "r3", partial=True)
    aws.state("listening")


def test_a_language_without_a_voice_and_speech_that_fails(aws):
    page = aws.page
    page.evaluate("voice.setLanguage('fi')")
    stream = aws.listening("talk")
    stream.hear("Mit\u00e4 nyt ?")
    aws.state("thinking")
    aws.answer("Avaa Setup. Paina.", done=True)
    aws.state("listening")
    assert aws.spoken == [] and aws.listens == ["fi"]
    page.evaluate("voice.setLanguage('en-US')")  # while it listens: a new address in that language
    aws.until(lambda: len(aws.streams) == 2 and aws.streams[1].pieces > 2, "a stream in English")
    assert aws.listens == ["fi", "en-US"] and aws.ended == ["L1"] and stream.ended
    aws.answers["speech"] = 500
    aws.streams[1].hear("What now ?")
    aws.until(lambda: page.evaluate("seen.asked.length") == 2, "asked")
    assert page.evaluate("seen.asked[1][0]") == "en-US"
    aws.answer("Open Setup. Press it.", done=True, key="1002-1")
    assert aws.state("listening")["text"] == "Listening. That answer couldn't be read aloud."


def test_a_new_address_in_a_pause_loses_no_sound(aws):
    aws.max_seconds = 5
    first = aws.listening("talk")
    aws.until(lambda: len(aws.streams) == 2 and aws.streams[1].pieces > 5, "a second stream")
    assert first.ended and aws.ended == ["L1"] and aws.listens == ["sv", "sv"]
    assert first.seconds >= 3
    aws.max_seconds = 300
    aws.streams[1].hear("Still here ?")
    aws.state("thinking")
    assert aws.names() == ["asking", "listening", "thinking"]  # nobody noticed


def test_a_minute_of_silence_ends_it(aws):
    aws.listening("talk")
    aws.page.evaluate("pass(61)")
    assert aws.state("silent")["text"] == "Stopped listening. Press Talk to go on."
    assert microphone_is_off(aws.page)


def test_a_microphone_that_is_unplugged(aws):
    aws.listening("talk")
    aws.page.evaluate("mic.tracks[0].dispatchEvent(new Event('ended'))")
    aws.state("no-microphone")
    assert microphone_is_off(aws.page)


def test_sound_that_stops_coming_is_a_lost_connection(aws):
    stream = aws.listening("talk")
    # The first sound system is the app's own, the second one the simulated microphone's.
    aws.page.evaluate("sounds[0].resume = async () => {}; sounds[0].suspend()")
    assert aws.state("lost")["text"] == "The connection was lost. Press Talk to go on."
    aws.until(lambda: stream.closed and aws.ended == ["L1"], "closed and given back")


def test_muting_closes_the_connection(aws):
    page = aws.page
    stream = aws.listening("talk")
    page.evaluate("voice.mute(true)")
    aws.state("muted")
    aws.until(lambda: stream.ended and aws.ended == ["L1"], "closed")
    page.evaluate("pass(70)")
    page.wait_for_timeout(300)
    assert page.evaluate("[voice.state.name, voice.muted, mic.tracks[0].enabled]") == ["muted", True, False]
    page.evaluate("voice.mute(false)")
    aws.until(lambda: len(aws.streams) == 2 and aws.streams[1].pieces > 2, "listens again")
    assert page.evaluate("[voice.state.name, voice.muted]") == ["listening", False]


def test_a_hidden_page_sends_only_a_voice(aws):
    page = aws.page
    page.evaluate("mic.loud(0.0005)")
    stream = aws.listening("talk")
    page.evaluate("Object.defineProperty(document, 'hidden', { get: () => window.away, configurable: true }); window.away = true; seen.levels.length = 0")
    page.wait_for_timeout(300)
    before = stream.pieces
    page.wait_for_timeout(1500)
    assert stream.pieces - before <= 1 and page.evaluate("seen.levels.length") == 0
    page.evaluate("mic.loud(0.3)")
    aws.until(lambda: stream.pieces - before > 10, "the voice is sent")
    page.evaluate("mic.loud(0.0005); window.away = false")
    aws.until(lambda: page.evaluate("seen.levels.length") > 3, "the level moves again")


def test_a_question_that_cannot_be_sent_keeps_its_words(aws):
    aws.page.evaluate("window.refuseQuestion = { status: 429 }")
    aws.listening("talk").hear("What now ?")
    assert aws.state("budget")["unsent"] == "What now?"


def test_signing_out_turns_everything_off_at_once(aws):
    page = aws.page
    stream = ask_and_speak(aws)
    page.evaluate("voice.reset()")
    assert page.evaluate("[voice.state.name, voice.state.mode]") == ["idle", ""]
    assert microphone_is_off(page)
    aws.until(lambda: stream.closed, "connection closed")
    page.wait_for_timeout(300)
    assert page.evaluate("[voice.state.name, window.result]") == ["idle", None]
    # and while the browser still asks for the microphone
    page.evaluate("mic.wait = true")
    aws.press("dictate")
    aws.state("asking")
    page.evaluate("voice.reset(); mic.go()")
    page.wait_for_timeout(200)
    assert microphone_is_off(page) and len(aws.streams) == 1
    # an ended session does the same by itself
    page.evaluate("mic.wait = false")
    aws.answers["listen"] = 401
    aws.press("talk")
    aws.until(lambda: "listening" in aws.names()[-2:] and page.evaluate("voice.state.name") == "idle", "signed out")
    assert microphone_is_off(page)
