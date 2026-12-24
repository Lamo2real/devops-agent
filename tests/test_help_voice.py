"""Talking to Help, the parts without a page: the event stream format against botocore, the
change of sample rate, and what is said or heard. The states run in tests/browser/test_talking.py."""

import base64
import json
import re
import shutil
import struct
import subprocess
from pathlib import Path

import event_stream
import pytest

from devops_agent_lambdas.crew import app

WEB = Path(app.__file__).parent / "web"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not installed")


def run_js(tmp_path: Path, code: str) -> str:
    (tmp_path / "package.json").write_text('{"type": "module"}')
    for name in ("help_voice.js", "pcm-worklet.js", "copy.js"):
        (tmp_path / name).write_text((WEB / name).read_text())
    (tmp_path / "check.js").write_text(
        'import assert from "node:assert/strict";\nimport * as voice from "./help_voice.js";\n'
        'import { Resampler, pcm16 } from "./pcm-worklet.js";\nimport { VOICE_SAYS } from "./copy.js";\n' + code)
    result = subprocess.run([NODE, str(tmp_path / "check.js")], capture_output=True, text=True, timeout=60, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    return result.stdout


@needs_node
def test_botocore_reads_the_sound_we_send(tmp_path):
    out = run_js(tmp_path, """
const sound = Uint8Array.from({ length: 3200 }, (_, i) => (i * 7) % 256);
const odd = voice.encodeMessage({ "name": "v\\u00e4rde", "empty": "" }, new Uint8Array([1]));
for (const m of [voice.audioEvent(sound), voice.audioEvent(), odd]) console.log(Buffer.from(m).toString("base64"));
""")
    sound, last, odd = (event_stream.read(base64.b64decode(line)) for line in out.split())
    headers = {":content-type": "application/octet-stream", ":event-type": "AudioEvent", ":message-type": "event"}
    assert [m.headers for m in sound + last] == [headers, headers]
    assert sound[0].payload == bytes(i * 7 % 256 for i in range(3200))
    assert last[0].payload == b""  # the end of the sound
    assert (odd[0].headers, odd[0].payload) == ({"name": "v\u00e4rde", "empty": ""}, b"\x01")


@needs_node
def test_we_read_what_transcribe_sends(tmp_path):
    words = event_stream.transcript([("Hall\u00e5", 0.1, 0.4), (",", 0.4, 0.4), ("Atlas", 0.5, 0.9)])
    refused = event_stream.refusal("LimitExceededException")
    # One header of every type the format has, before the one we need.
    every = b"".join(struct.pack("!B", 1) + name + bytes([kind]) + value for name, kind, value in [
        (b"a", 0, b""), (b"b", 1, b""), (b"c", 2, b"\x01"), (b"d", 3, b"\x00\x01"), (b"e", 4, b"\x00" * 4),
        (b"f", 5, b"\x00" * 8), (b"g", 6, b"\x00\x02hi"), (b"h", 8, b"\x00" * 8), (b"i", 9, b"\x00" * 16)])
    mixed = event_stream.write({":message-type": "event"}, b"{}", raw_headers=every)
    run_js(tmp_path, f"const sent = {json.dumps([base64.b64encode(m).decode() for m in (words, refused, mixed)])};" + """
const bytes = (text) => Uint8Array.from(Buffer.from(text, "base64")).buffer;
const [words, refused, mixed] = sent.map((m) => voice.decodeMessage(bytes(m)));
assert.equal(words.headers[":event-type"], "TranscriptEvent");
const [result] = JSON.parse(new TextDecoder().decode(words.payload)).Transcript.Results;
assert.equal(result.Alternatives[0].Items[0].Content, "Hall\\u00e5");
assert.deepEqual([refused.headers[":message-type"], refused.headers[":exception-type"]], ["exception", "LimitExceededException"]);
assert.equal(mixed.headers[":message-type"], "event");
// one changed bit anywhere is noticed, and so is a part of a message
const whole = new Uint8Array(bytes(sent[1]));
for (let i = 0; i < whole.length; i++) {
  const broken = whole.slice();
  broken[i] ^= 1;
  assert.throws(() => voice.decodeMessage(broken.buffer), /event stream/, `byte ${i}`);
}
assert.throws(() => voice.decodeMessage(whole.slice(0, -1).buffer), /wrong length/);
assert.throws(() => voice.decodeMessage(new ArrayBuffer(3)), /wrong length/);
""")


@needs_node
def test_sound_is_brought_to_16000_samples_a_second(tmp_path):
    run_js(tmp_path, """
const tone = (rate, hz, seconds = 1) => Float32Array.from({ length: rate * seconds }, (_, i) => 0.5 * Math.sin((2 * Math.PI * hz * i) / rate));
const strength = (x) => Math.sqrt(x.reduce((s, v) => s + v * v, 0) / x.length);
const inPieces = (rate, input, size) => {
  const r = new Resampler(rate), out = [];
  for (let i = 0; i < input.length; i += size) out.push(...r.push(input.subarray(i, i + size)));
  return out;
};
for (const rate of [8000, 16000, 22050, 44100, 48000, 96000, 192000]) {
  const out = inPieces(rate, tone(rate, 1000), 128); // 128 is what the browser hands over
  assert.ok(Math.abs(out.length - 16000) < 60, `${rate}: ${out.length} samples`);
  const middle = out.slice(1000, 15000);
  assert.ok(Math.abs(strength(middle) - 0.5 / Math.SQRT2) < 0.005, `${rate}: strength ${strength(middle)}`);
  const turns = middle.filter((v, i) => i && v >= 0 && middle[i - 1] < 0).length;
  assert.ok(Math.abs(turns - 875) <= 1, `${rate}: ${turns} waves`);
  assert.deepEqual(inPieces(rate, tone(rate, 1000), 5000).slice(0, 15000), out.slice(0, 15000), "the pieces make no difference");
  if (rate > 24000) assert.ok(strength(inPieces(rate, tone(rate, 11000), 128).slice(1000, 15000)) < 0.005, `${rate}: a high tone comes back`);
}
const view = new DataView(pcm16([0, 1, -1, 2, -2, 0.5]));
assert.deepEqual([0, 2, 4, 6, 8, 10].map((at) => view.getInt16(at, true)), [0, 32767, -32768, 32767, -32768, 16384]);
""")


@needs_node
def test_answers_are_read_sentence_by_sentence(tmp_path):
    run_js(tmp_path, """
const { sentences, speakable } = voice;
assert.deepEqual(sentences("You can fix this here. Open Setup"), ["You can fix this here."]);
assert.deepEqual(sentences("You can fix this here."), []);  // it may go on: "here.txt"
assert.deepEqual(sentences("You can fix this here.", true), ["You can fix this here."]);
assert.deepEqual(sentences("1. Open Setup.\\n2. Press Pause, e.g. at night. Then wait 1.5 minutes\\n3. Go"),
  ["1. Open Setup.", "2. Press Pause, e.g. at night.", "Then wait 1.5 minutes"]);
assert.deepEqual(sentences("Really?! \\u201cYes.\\u201d Good. ok", true), ["Really?!", "\\u201cYes.\\u201d", "Good. ok"]);
assert.deepEqual(sentences(" \\n --- \\n", true), []);
const long = sentences(`${"word, ".repeat(300)}end.`, true);
assert.ok(long.every((s) => s.length <= 600) && long.length === 4);
assert.equal(long.join(" "), `${"word, ".repeat(300)}end.`);
assert.ok(sentences("x".repeat(1500), true).every((s) => s.length <= 600));

assert.equal(speakable("Open **Setup** [[go:setup.steps]] and read [the guide](https://example.com/a_(b)."), "Open Setup  and read the guide.");
assert.equal(speakable("## First\\n- press `Save`\\n```\\ncode\\n```\\nDone"), "First\\npress Save\\n\\n\\nDone");

// While it is written, a sentence that was read never changes.
const answer = "You can fix *this* here. Open [the guide](https://example.com/x) or https://example.com/y first.\\n\\n1. Press **Start** [[go:agents.start]].\\n2. Wait. ```\\nmake it. Now. \\n```\\nThat is [[guide:setup]] all.";
const whole = sentences(speakable(answer), true);
for (let i = 0; i <= answer.length; i++) {
  const part = sentences(speakable(answer.slice(0, i)));
  assert.deepEqual(part, whole.slice(0, part.length), answer.slice(0, i));
}
""")


@needs_node
def test_its_own_voice_is_told_from_the_persons(tmp_path):
    run_js(tmp_path, """
const heard = (text) => text.split(" ").map((t) => ({ text: t, mark: t === "," }));
const spoken = new Set(["open", "setup", "and", "press", "pause", "agents"]);
const { compare } = voice;
assert.equal(compare(heard("open Setup , and press paws"), spoken).echo, true);       // one word misheard
assert.equal(compare(heard("wait stop"), spoken).fresh.length, 2);
assert.equal(compare(heard("no what does pause do"), spoken).echo, false);
assert.equal(compare(heard("open setup"), spoken).echo, false);                          // too short to tell
assert.equal(voice.join(heard("Open Setup , please")), "Open Setup, please");
""")


@needs_node
def test_the_browsers_language_picks_one_of_ours(tmp_path):
    run_js(tmp_path, """
const all = ["sv", "en-US", "en-GB", "de", "nb"].map((id) => ({ id }));
const pick = (code) => voice.pickLanguage(code, all).id;
for (const [code, id] of Object.entries({ sv: "sv", "sv-FI": "sv", nb: "nb", no: "nb", "nn-NO": "nb", "de-AT": "de", en: "en-US", "en-CA": "en-US",
  "en-GB": "en-GB", "en-AU": "en-GB", "en-IE": "en-GB", "en-NZ": "en-GB", ja: "en-US", "": "en-US" })) assert.equal(pick(code), id, code);
assert.equal(voice.pickLanguage("sv", []), null);
assert.deepEqual([voice.loudness(0), voice.loudness(1)], [0, 1]);
""")


def test_every_state_has_a_sentence():
    says = (WEB / "copy.js").read_text().split("VOICE_SAYS = {")[1].split("\n};")[0]
    keys = set(re.findall(r'^  "?([a-z-]+)"?:', says, re.M))
    js = (WEB / "help_voice.js").read_text()
    listed = js.split("// State names: ")[1].split(". `text`")[0].replace("//", "").replace("how it ended:", "")
    names = {name.strip() for name in re.split(r"[,\n]", listed)} - {"", "and"}
    assert len(names) == 19 and names - keys == {"idle"}
    used = set(re.findall(r'(?:Trouble|phase|show|end)\((?:r, )?"([a-z-]+)"', js))
    assert used - {"unread"} <= names
