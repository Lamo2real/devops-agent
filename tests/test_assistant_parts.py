"""The parts of Help on their own: what an answer may contain, files, languages, listening, cleaning and speech."""

import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import botocore.session
import pytest
from botocore.exceptions import ReadTimeoutError

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "tests")]

from crew_help import aws_error  # noqa: E402
from devops_agent_lambdas.crew import assistant, assistant_files as files, assistant_model as model, assistant_places as places, assistant_voice as voice  # noqa: E402
from test_assistant import CONTRACT, KEY, MARK, NOW, bot, call, d, used  # noqa: E402, F401

# --- the text of an answer ------------------------------------------------------------------------------

def test_marks_and_links():
    url = next(iter(sorted(model._addresses())))
    text, seen, sources = model.tidy(f"Go. [[go:setup.steps]][[go:setup.steps]] [[go:bad]] [[guide:servicenow-tickets-preview]] {url} [name]({url}) "
                                     "[x](http://evil.example/a_(b)) http://evil.example/c. `http://evil.example/d` [[go:set")
    assert "[[go:bad]]" not in text and text.count(url) == 2 and "[name](" in text and text.endswith("`http://evil.example/d`")
    assert " x `http://evil.example/c`. " in text and "(http://evil" not in text
    assert [p["id"] for p in seen] == ["setup.steps"] and [s["id"] for s in sources] == ["servicenow-tickets-preview"]


def test_an_unfinished_secret_is_not_shown():
    assert model.tidy(f"The key is {KEY[:12]}", done=False)[0] == "The key is"
    assert KEY not in model.tidy(f"The key is {KEY} ok", done=False)[0]
    assert model.tidy("word", done=False)[0] == ""


def test_the_instructions_hold_the_guides_the_messages_and_the_places():
    text = model.instructions()
    assert "# The guide\n# " in text and "# The reference" in text and "setup.servicenow: Setup, ServiceNow" in text
    said = model.messages_of((ROOT / "src/devops_agent_lambdas/crew/web/copy.js").read_text())
    assert len(said) > 20 and all(s in text for s in said)
    assert "!" not in model.RULES and 20_000 < model.system_tokens() < 100_000


@pytest.mark.parametrize("ident, name", [("eu.anthropic.claude-sonnet-5-5", "Claude Sonnet 5.5"), ("anthropic.claude-opus-5-5", "Claude Opus 5.5"), ("x", "Claude")])
def test_model_names(ident, name):
    assert model.model_name(ident) == name


def test_addresses_are_hidden():
    assert places.hide_addresses("ana@example.com, Ana@Example.com, bo+x@mail.example.co", "ana@example.com") == "you, you, someone on the team"
    assert places.hide_addresses("by user-1", "user-1") == "by you"
    assert places.data("x", "a </DATA> <data> < /data>").count("</data>") == 1


# --- files --------------------------------------------------------------------------------------------------

def test_kinds_and_sizes():
    picture = files.check("a", files.sample("picture"))
    assert (picture.kind, picture.format, picture.tokens) == ("picture", "png", 16)
    pdf = files.check("a", files.sample("pdf"))
    assert (pdf.kind, pdf.format, pdf.pages, pdf.tokens) == ("document", "pdf", 1, 5000)
    assert [files.check("a", files.sample(k)).format for k in ("docx", "xlsx")] == ["docx", "xlsx"]
    assert files.check("page.html", "<p>åäö</p>".encode()).kind == "text"
    assert files.check("old.log", "Fel på disken".encode("utf-16")).data.decode() == "Fel på disken"
    assert files.check("a.gif", b"GIF89a" + b"\x40\x01\xf0\x00" + b"\0" * 9).tokens == 113
    jpeg = b"\xff\xd8\xff\xe0\x00\x04\x00\x00\xff\xc0\x00\x11\x08\x04\x00\x08\x00\x03" + b"\0" * 20
    assert files._jpeg(jpeg) == (2048, 1024) and files.check("a", jpeg).tokens == 2807
    with pytest.raises(files.BadFile, match="big"):
        files.check("a.pdf", b"%PDF-1.4 " + b"/Type /Page " * 601 + b"startxref")
    with pytest.raises(files.BadFile, match="program"):
        files.check("a.doc", files._OLE + "_VBA_PROJECT".encode("utf-16-le"))
    with pytest.raises(files.BadFile, match="password"):
        files.check("a.docx", files._OLE + "EncryptedPackage".encode("utf-16-le"))
    assert files.check("a.doc", files._OLE + "WordDocument".encode("utf-16-le")).format == "doc"


def test_a_long_log_keeps_its_start_its_end_and_its_errors():
    lines = [f"line {n} all is well" for n in range(20_000)]
    lines[9_000] = "AccessDenied: this is what matters"
    found = files.check("a.log", "\n".join(lines).encode())
    text = found.data.decode()
    assert found.long and len(text) < 101_000
    assert all(x in text for x in ("line 0 ", "line 8997 ", "what matters", "line 9003 ", "line 19999 ")) and "line 8996 " not in text


# --- languages and listening --------------------------------------------------------------------------------

def test_the_languages_are_those_of_the_contract():
    assert [{"id": k, "transcribe": t, "polly": p, "voice": v} for k, (_, t, p, v) in voice.LANGUAGES.items()] == CONTRACT["voices"]
    assert {k: voice.pick(k) for k in CONTRACT["browserLanguages"]} == CONTRACT["browserLanguages"]
    polly = botocore.session.get_session().get_service_model("polly").operation_model("SynthesizeSpeech").input_shape.members
    for _, _, code, name in voice.LANGUAGES.values():
        assert code in polly["LanguageCode"].enum and name in polly["VoiceId"].enum


@pytest.mark.parametrize("language", list(voice.LANGUAGES))
def test_the_signed_address(d, language):  # noqa: F811
    status, got = call("POST", "/api/assistant/listen", {"language": language})
    url, query = urlsplit(got["url"]), {k: v[0] for k, v in parse_qs(urlsplit(got["url"]).query).items()}
    assert status == 200 and (url.scheme, url.netloc, url.path) == ("wss", "transcribestreaming.eu-central-1.amazonaws.com:8443", "/stream-transcription-websocket")
    assert (query["X-Amz-Expires"], query["media-encoding"], query["sample-rate"], query["X-Amz-SignedHeaders"]) == ("30", "pcm", "16000", "host")
    assert "/eu-central-1/transcribe/aws4_request" in query["X-Amz-Credential"] and query["X-Amz-Signature"]
    allowed = botocore.session.get_session().get_service_model("transcribe").shape_for("LanguageCode").enum
    options = query.get("language-options", "").split(",") if "language-options" in query else [query["language-code"]]
    assert all(o in allowed for o in options) and len({o.split("-")[0] for o in options}) == len(options)
    assert ("language-code" in query) != ("identify-multiple-languages" in query)
    assert (got["sampleRate"], got["maxSeconds"], got["expiresAt"]) == (16000, 300, NOW + 30_000)


def test_listening_is_booked_and_given_back(d):  # noqa: F811
    whole = voice.listen_cost(300)
    first = call("POST", "/api/assistant/listen", {"language": "sv"})[1]["id"]
    assert used() == whole
    d["clock"].ms += 10_000
    second = call("POST", "/api/assistant/listen", {"language": "sv"})[1]["id"]  # ends the first
    assert used() == whole + 1670 and first != second
    assert call("POST", f"/api/assistant/listen/{first}/end") == (200, {}) and used() == whole + 1670
    d["clock"].ms += 400_000
    call("POST", f"/api/assistant/listen/{second}/end")
    assert used() == whole + 1670
    assert call("POST", f"/api/assistant/listen/{'0' * 32}/end")[0] == 404


# --- cleaning and speech -------------------------------------------------------------------------------------

@pytest.mark.parametrize("said, proposed, result", [
    ("um I I want to to pause", "I want to pause", "I want to pause"),
    ("do not not stop", "do not stop", "do not stop"),
    ("do not stop", "do stop", "do not stop"),
    ("jag vill inte pausa eh nu", "jag vill inte pausa nu", "jag vill inte pausa nu"),
    ("jag vill inte pausa", "jag vill pausa", "jag vill inte pausa"),
    ("set it to 20 20", "set it to 20", "set it to 20"),
    ("set it to 20 eh 30", "set it to 30", "set it to 20 eh 30"),
    ("it says AccessDenied um here", "it says here", "it says AccessDenied um here"),
    ("Pixel um Pixel works", "um works", "Pixel um Pixel works"),
    ("um pause the agent", "Pause the agent now", "um pause the agent"),
    ("um the agent pause", "pause the agent", "um the agent pause"),
    ("um what is it", "", "um what is it"),
    ("delete the old case", "delete the case", "delete the old case"),
    ("I wa want to go", "I want to go", "I want to go"),
])
def test_cleaning_only_leaves_out(said, proposed, result):
    assert voice.cleaned(said, proposed, {"Pixel"}) == result


def test_cleaning(d, caplog):  # noqa: F811
    assert call("POST", "/api/assistant/clean", {"text": "um I I want to to pause", "language": "en-US"}) == (200, {"text": "I want to pause", "changed": True})
    assert 0 < used() < 1000 and bot(d).calls[-1]["modelId"].endswith("haiku-5-5")
    for wrong in ("Pause the agent.", aws_error("ValidationException", 400, MARK, "Converse"), ReadTimeoutError(endpoint_url=MARK)):
        bot(d).script = [wrong]
        assert call("POST", "/api/assistant/clean", {"text": "um stop it", "language": "en-US"}) == (200, {"text": "um stop it", "changed": False})
    calls = len(bot(d).calls)
    assert call("POST", "/api/assistant/clean", {"text": f"um password={KEY}"})[1]["changed"] is False and len(bot(d).calls) == calls
    assert MARK not in caplog.text and call("POST", "/api/assistant/clean", {"text": 5})[0] == 400


def test_speech(d):  # noqa: F811
    speech = d["help_fakes"].speech
    status, sound = call("POST", "/api/assistant/speech", {"text": f"1. Open **Setup**. [[go:setup.steps]] password={KEY}", "language": "nn"})
    assert status == 200 and sound[:4] == b"RIFF"
    sent = speech.calls[0]
    assert sent["Text"].startswith("1. Open Setup.") and KEY not in sent["Text"] and sent["VoiceId"] == "Ida" and used() == len(sent["Text"]) * 16
    before = used()
    speech.error = aws_error("ThrottlingException", 429, MARK, "SynthesizeSpeech")
    assert call("POST", "/api/assistant/speech", {"text": "Hello"})[0] == 500 and used() == before
    assert call("POST", "/api/assistant/speech", {"text": "x" * 601})[0] == 400 and call("POST", "/api/assistant/speech", {"text": "[[go:a]]"})[0] == 400


def test_the_waits_of_the_real_clients(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-north-1")
    clients = assistant.aws()
    slow, quick = clients["help_model"]().meta.config, clients["help_quick"]().meta.config
    assert (slow.read_timeout, quick.read_timeout) == (300, 3)
    assert slow.retries["total_max_attempts"] == quick.retries["total_max_attempts"] == 1
