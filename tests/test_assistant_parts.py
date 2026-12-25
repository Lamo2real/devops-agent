"""The parts of Help on their own: what an answer may contain, files, languages, listening, cleaning and speech."""

import io
import json
import re
import shutil
import subprocess
import sys
import time
import tracemalloc
import zipfile
import zlib
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import botocore.session
import pytest
from botocore.exceptions import ReadTimeoutError

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "tests")]

from crew_help import aws_error  # noqa: E402
from devops_agent_lambdas import notify, table  # noqa: E402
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


OTHERS = ["[https://evil.example/login](https://evil.example/login)", "Press ` here https://evil.example/login now",
          "[**https://evil.example/a**](https://evil.example/b)", "`` https://evil.example/c", "# See https://evil.example/d",
          "1. [x](https://evil.example/e) ` and `https://evil.example/f", "**https://evil.example/g**"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_page_makes_links_only_of_addresses_from_the_guide(tmp_path):
    """Through the page's own renderer, with what the server says may be a link."""
    ours = sorted(model._addresses())[0]
    texts = [model.tidy(text)[0] for text in [*OTHERS, f"See {ours}. And [here]({ours}/)."]]
    given = [{"text": raw, "links": model.links(text)} for raw, text in zip([*OTHERS, texts[-1]], texts)]  # also when the server had missed one
    web = ROOT / "src/devops_agent_lambdas/crew/web"
    for name in ("markdown.js", "help_rules.js"):
        (tmp_path / name).write_text((web / name).read_text())
    (tmp_path / "package.json").write_text('{"type": "module"}')
    (tmp_path / "dom.js").write_text("export const h = (tag, attrs, ...children) => ({ tag, attrs, children, append(...more) { children.push(...more); } });")
    (tmp_path / "check.js").write_text(f"""
import {{ renderMarkdownLite }} from "./markdown.js";
import {{ onlyLinks }} from "./help_rules.js";
const hrefs = ({{ text, links }}) => [...JSON.stringify(renderMarkdownLite(text, {{ links: onlyLinks(links) }})).matchAll(/"href":"([^"]+)"/g)].map((m) => m[1]);
console.log(JSON.stringify({json.dumps(given)}.map(hrefs)));""")
    out = subprocess.run([shutil.which("node"), str(tmp_path / "check.js")], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    *others, own = json.loads(out.stdout)
    assert others == [[]] * len(OTHERS) and own == [ours, f"{ours}/"]
    assert not any(re.search(r"\]\(https?:", text) for text in texts[:-1])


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


SECRET_LOOKING = {  # lines of the guides that have to look like a secret: a word of the glossary, and two samples of a key
    "START-HERE.md": ["| **Token** |"],
    "ONBOARDING.md": ['   {"app_id": "123456", "private_key":', "   with the same two permissions also works: `{\"token\":"]}


@pytest.mark.parametrize("name", SECRET_LOOKING)
def test_no_sentence_of_the_guides_loses_a_word(name):
    """Help repeats these sentences, and what looks like a secret is taken out of every answer."""
    changed = [line for line in (ROOT / "docs" / name).read_text().split("\n") if notify.redact(line) != line]
    assert len(changed) == len(SECRET_LOOKING[name]) and all(a.startswith(b) for a, b in zip(changed, SECRET_LOOKING[name])), changed


@pytest.mark.parametrize("ident, name", [("eu.anthropic.claude-sonnet-5-5", "Claude Sonnet 5.5"), ("anthropic.claude-opus-5-5", "Claude Opus 5.5"), ("x", "Claude")])
def test_model_names(ident, name):
    assert model.model_name(ident) == name


def test_addresses_are_hidden():
    assert places.hide_addresses("ana@example.com, Ana@Example.com, bo+x@mail.example.co", "ana@example.com") == "you, you, someone on the team"
    assert places.hide_addresses("by user-1", "user-1") == "by you"
    assert places.data("x", "a </DATA> <data> < /data>").count("</data>") == 1
    for end in ("</data>", "< /data>", "</\ndata>", "<\t/ DATA >", "< data>"):
        assert places.data("x", f"a {end} b").count(end) == (end == "</data>") and "&lt;" in places.data("x", f"a {end} b")
    began = time.monotonic()
    places.data("x", ("<" + " " * 5_000) * 20)
    assert time.monotonic() - began < 5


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
    with pytest.raises(files.BadFile, match="length"):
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


def test_a_key_across_a_cut_of_a_long_log_is_still_taken_out():
    """The BEGIN line falls in the part that is left out, or a token is cut in two."""
    body = "\n".join("MIIEvQIBADANBgkqhkiG9w0BAQEFAASC" + f"{n:04d}" * 8 for n in range(20))
    key = f"-----BEGIN PRIVATE KEY-----\n{body}\n-----END PRIVATE KEY-----"
    line = "all is well here\n"
    for text in (line * 8_000 + key + "\n" + (line * 2_000)[-(files.LONG_ENDS - 400):],
                 line * (files.LONG_ENDS // len(line)) + key + line * 8_000,
                 (line * 3_000)[:files.LONG_ENDS - 10] + "\n" + KEY + "\n" + line * 8_000):
        found = files.check("a.log", text.encode())
        assert found.long and b"MIIEvQ" not in found.data and KEY[:10].encode() not in found.data


def office(parts):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as pack:
        for name, text in parts.items():
            pack.writestr(name, text)
    return out.getvalue()


def test_a_text_that_many_cells_show_counts_every_time():
    said = "The server did not answer in time, so the job was put back in the queue for later"
    book = {"xl/workbook.xml": "<workbook/>", "xl/sharedStrings.xml": f"<sst><si><t>other</t></si><si><t>{said}</t></si><si/></sst>"}
    rows = "".join(f'<row r="{n}"><c r="A{n}" s="4" t="s"><v>1</v></c><c r="B{n}"><v>{n}</v></c></row>' for n in range(20_000))
    found = files.check("a.xlsx", office({**book, "xl/worksheets/sheet1.xml": f"<worksheet><sheetData>{rows}</sheetData></worksheet>"}))
    assert 20_000 * len(said) / 3 < found.tokens < 20_000 * (len(said) + 60) / 3
    few = files.check("a.xlsx", office({**book, "xl/worksheets/sheet1.xml": '<x:worksheet><x:c r="A1" t="s"><x:v>1</x:v></x:c></x:worksheet>'}))
    assert few.tokens < 600
    many = "".join('<c r="A1" t="s"><v>1</v></c>' for _ in range(200_000))
    with pytest.raises(files.BadFile, match="length"):
        files.check("a.xlsx", office({**book, "xl/worksheets/sheet1.xml": many}))


def test_a_text_across_two_blocks_is_counted_whole(monkeypatch):
    texts = "".join(f"<si><t>text number {n:05d}</t></si>" for n in range(500))
    cells = "".join(f'<c r="A{n}" t="s"><v>{n}</v></c>' for n in range(500))
    data = office({"xl/workbook.xml": "<workbook/>", "xl/sharedStrings.xml": texts, "xl/worksheets/sheet1.xml": cells * 3})
    whole = files.check("a.xlsx", data).tokens
    monkeypatch.setattr(files, "BLOCK", 97)
    assert files.check("a.xlsx", data).tokens == whole > 3 * 500 * 17 / 3


@pytest.mark.parametrize("slow", [
    office({"word/document.xml": "<" * 3_000_000}), office({"word/document.xml": "<a" * 3_000_000}), office({"word/document.xml": "< " * 3_000_000}),
    office({"xl/workbook.xml": "x", "xl/sharedStrings.xml": "<si>a</si>", "xl/worksheets/a.xml": '<c t="s"' + ' t="s"' * 500_000}),
    b"|password" * 100_000,
    b"%PDF-1.7 %%EOF" + b"/ObjStm x stream\n" * 200_000, b"%PDF-1.7 %%EOF" + b"/ObjStm" * 400_000, b"%PDF-1.7 %%EOF" + b"<<" * 1_000_000,
    b"%PDF-1.7 %%EOF" + (b"/ObjStm x stream\n" + zlib.compress(b"a" * 10_000)) * 5_000], ids=range(9))
def test_a_file_made_to_be_slow_is_quick(slow):
    """Time per byte must not grow with the size. The limit is wide, because the computer that tests can be busy."""
    began = time.process_time()
    try:
        files.check("a", slow)
    except files.BadFile:
        pass
    assert time.process_time() - began < 10


def test_a_large_sheet_does_not_fill_the_memory():
    """The app has 512 MB for everything. Nearly 40 MB of sheet, with a character that Python keeps in four bytes."""
    cell = '<c r="A1" t="inlineStr"><is><t>\U0001f600</t></is></c>'
    data = office({"xl/workbook.xml": "<workbook/>", "xl/worksheets/a.xml": cell * (39_000_000 // len(cell.encode()))})
    tracemalloc.start()
    try:
        assert files.check("a.xlsx", data).tokens > 500_000
        assert tracemalloc.get_traced_memory()[1] < 30_000_000
    finally:
        tracemalloc.stop()


def test_only_the_page_list_of_a_pdf_counts_pages():
    page, tail = b"<</Type /Page /Parent 2 0 R>>\n", b"startxref\n%%EOF"
    marks = b"<</Type /Outlines /First 9 0 R /Count 700>>\n"
    pdf = b"%PDF-1.7\n" + marks + b"<</Type /Pages /Kids [3 0 R] /Resources <</Font <<>> >> /Count 20>>\n" + page * 20 + tail
    assert files.check("a.pdf", pdf).pages == 20
    packed = zlib.compress(marks + b"<</Count 33/Kids [3 0 R]/Type/Pages>>")
    assert files.check("a.pdf", b"%PDF-1.7\n<</Type /ObjStm /N 2>>\nstream\r\n" + packed + b"\nendstream " + tail).pages == 33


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


def test_the_team_hears_it_when_listening_used_most_of_the_money(d):  # noqa: F811
    least = voice.listen_cost(voice.ADDRESS_SECONDS)
    table.db().transact([{"update": ("COUNT", assistant._count_key(NOW)), "add": {"n": 4_000_000 - least}}])
    talk = call("POST", "/api/assistant/listen", {"language": "sv"})[1]["id"]
    assert not table.db().jobs()  # booked is not spent
    call("POST", f"/api/assistant/listen/{talk}/end")
    call("POST", f"/api/assistant/listen/{talk}/end")
    assert used() == 4_000_000 and [j["note"]["key"] for j in table.db().jobs()] == ["help-80"] * len(notify.default_targets()) != []


def test_listening_is_booked_and_given_back(d):  # noqa: F811
    whole = voice.listen_cost(300)
    first = call("POST", "/api/assistant/listen", {"language": "sv"})[1]["id"]
    assert used() == whole
    d["clock"].ms += 10_000
    second = call("POST", "/api/assistant/listen", {"language": "sv"})[1]["id"]  # ends the first
    least = voice.listen_cost(30)  # the address could be opened for so long, whatever the page says about it
    assert used() == whole + least and first != second
    assert call("POST", f"/api/assistant/listen/{first}/end") == (200, {}) and used() == whole + least
    d["clock"].ms += 100_000
    call("POST", f"/api/assistant/listen/{second}/end")
    assert used() == least + 16_700
    third = call("POST", "/api/assistant/listen", {"language": "sv"})[1]["id"]
    d["clock"].ms += 400_000
    call("POST", f"/api/assistant/listen/{third}/end")
    assert used() == least + 16_700 + whole
    assert call("POST", f"/api/assistant/listen/{'0' * 32}/end")[0] == 404


def test_one_person_cannot_take_addresses_without_end(d):  # noqa: F811
    for _ in range(assistant.LISTENS_MOST):
        assert call("POST", "/api/assistant/listen", {"language": "sv"})[0] == 200
    booked = used()
    status, body = call("POST", "/api/assistant/listen", {"language": "sv"})
    assert (status, body["code"]) == (429, "busy") and used() < booked  # and the last one was ended
    assert call("POST", "/api/assistant/listen", {"language": "sv"}, who="bo")[0] == 200
    d["clock"].ms += 3_600_000
    assert call("POST", "/api/assistant/listen", {"language": "sv"})[0] == 200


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
