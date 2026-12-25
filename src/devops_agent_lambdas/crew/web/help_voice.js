// Talking to Help: the microphone, Amazon Transcribe, and the answers read aloud. It draws
// nothing and never touches the conversation; help.js does both.
//
//   const voice = createVoice({
//     config: () => settings.voice,   // "voice" from GET /api/assistant, or null
//     api,                            // api() from ui.js
//     ask: ({ text, language, signal }) => ({ key }),
//                                     // sends a spoken question. When it can't be sent, throw.
//                                     // `signal` ends the wait for a free place.
//     stopAnswer: () => promise,      // stops the answer; settles when a new question can be sent
//     onstate: (state) => {},         // { mode: "" | "dictate" | "talk", name, text, error, unsent }
//     onwords: (words) => {},         // { settled, loose }: heard so far, and what may still change
//     onlevel: (level) => {},         // 0 to 1, ten times a second; nothing while the page is hidden
//   });
//
//   voice.ready                 false: no voice here, so show no buttons
//   voice.languages             [{ id, label, spoken }]
//   voice.language              the chosen one; voice.setLanguage(id) also works while listening
//   voice.notice                what to show before the first use, or ""; voice.accept() after it
//   voice.state                 the last state
//   await voice.dictate()       listens until pressed again or 4 s of silence. Gives
//                               { text, exact, changed }, or null when nothing was said.
//                               putWords(box, result) writes it at the cursor.
//   await voice.talk()          live talk, until stopped. Call both in the press itself:
//                               browsers allow sound and microphone only there.
//   voice.answer(message)       every update of the "help" message being written, while talking
//   voice.interrupt()           the person tapped: stops the voice and the answer
//   voice.mute(on)              voice.muted says how it is now
//   voice.stop()                the same as calling dictate() or talk() while one of them runs
//   voice.reset()               signing out: everything off at once, nothing given back
//
// State names: idle, notice, asking, listening, cleaning, thinking, speaking, echo, muted, and
// how it ended: refused, no-microphone, microphone-busy, unsupported, lost, unreachable, busy,
// silent, budget, failed. `text` is the sentence for it. When talk ends in the middle of a
// sentence, `unsent` holds the words, so they can go in the box.

import { VOICE_SAYS } from "./copy.js";

const RATE = 16000;
const TURN_ENDS = 1200;         // ms without a new word
const DICTATION_ENDS = 4000;
const TALK_ENDS = 60000;
const OPEN_WAIT = 10000;        // for the connection to Transcribe
const LAST_WORDS = 2500;        // for the words still on their way when listening ends
const CLEAN_WAIT = 6000;
const NO_SOUND = 5000;          // the computer slept, or the microphone is gone
const HOLD = 1500;              // page hidden: ms of quiet still sent after a voice
const ALIVE = 5000;             // Transcribe gives up after 15 s without any sound
const WAITING_PIECES = 150;     // 15 s of sound kept while a connection opens
const BEHIND = RATE * 2 * 10;   // 10 s of sound not sent yet: the network is too slow
const SPEECH_MAX = 600;         // characters in one request
const ECHO_LASTS = 8000;        // ms a sentence can still be heard after it was read
const LANGUAGE = "crew.voice.language";
const NOTICED = "crew.voice.noticed";

// ------------------------------------------------- the AWS event stream format

const CRC = Uint32Array.from({ length: 256 }, (_, n) => {
  for (let i = 0; i < 8; i++) n = n & 1 ? (n >>> 1) ^ 0xedb88320 : n >>> 1;
  return n;
});

export function crc32(bytes) {
  let c = 0xffffffff;
  for (const b of bytes) c = CRC[(c ^ b) & 255] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

const utf8 = new TextEncoder();
const fromUtf8 = new TextDecoder();

// Lengths and their checksum, then headers and payload, then a checksum over all of it.
export function encodeMessage(headers, payload = new Uint8Array()) {
  const parts = Object.entries(headers).map(([name, value]) => [utf8.encode(name), utf8.encode(value)]);
  const headerBytes = parts.reduce((sum, [name, value]) => sum + name.length + value.length + 4, 0);
  const bytes = new Uint8Array(16 + headerBytes + payload.length);
  const view = new DataView(bytes.buffer);
  view.setUint32(0, bytes.length);
  view.setUint32(4, headerBytes);
  view.setUint32(8, crc32(bytes.subarray(0, 8)));
  let at = 12;
  for (const [name, value] of parts) {
    view.setUint8(at, name.length);
    bytes.set(name, at + 1);
    at += 1 + name.length;
    view.setUint8(at, 7); // a string
    view.setUint16(at + 1, value.length);
    bytes.set(value, at + 3);
    at += 3 + value.length;
  }
  bytes.set(payload, at);
  view.setUint32(bytes.length - 4, crc32(bytes.subarray(0, -4)));
  return bytes;
}

// No sound in it means: that was all.
export const audioEvent = (pcm = new Uint8Array()) => encodeMessage(
  { ":content-type": "application/octet-stream", ":event-type": "AudioEvent", ":message-type": "event" }, pcm);

// How many bytes the value of a header takes, by its type. 6 and 7 carry their own length.
const HEADER_SIZE = { 0: 0, 1: 0, 2: 1, 3: 2, 4: 4, 5: 8, 8: 8, 9: 16 };

export function decodeMessage(buffer) {
  const bytes = new Uint8Array(buffer);
  const view = new DataView(bytes.buffer);
  if (bytes.length < 16 || view.getUint32(0) !== bytes.length) throw new Error("event stream: wrong length");
  if (view.getUint32(8) !== crc32(bytes.subarray(0, 8)) || view.getUint32(bytes.length - 4) !== crc32(bytes.subarray(0, -4))) {
    throw new Error("event stream: wrong checksum");
  }
  const end = 12 + view.getUint32(4);
  if (end > bytes.length - 4) throw new Error("event stream: wrong header length");
  const headers = {};
  for (let at = 12; at < end;) {
    const name = fromUtf8.decode(bytes.subarray(at + 1, at + 1 + bytes[at]));
    at += 1 + bytes[at];
    const type = bytes[at++];
    let size = HEADER_SIZE[type];
    if (type === 6 || type === 7) { size = view.getUint16(at); at += 2; }
    if (size === undefined) throw new Error("event stream: unknown header");
    if (type === 7) headers[name] = fromUtf8.decode(bytes.subarray(at, at + size));
    at += size;
  }
  return { headers, payload: bytes.subarray(end, -4) };
}

// ------------------------------------------------------------ words and sentences

export const bare = (word) => word.toLowerCase().normalize("NFC").replace(/[^\p{L}\p{N}]/gu, "");
const bareWords = (text) => text.split(/\s+/).map(bare).filter(Boolean);

// Transcribe's items as text: a comma or a full stop belongs to the word before it.
export const join = (items) => items.reduce((text, i) => text + (i.mark || !text ? "" : " ") + i.text, "");

// Was it the app's own voice? Almost everything heard is then in the sentence being read.
export function compare(items, spoken) {
  const words = items.filter((i) => !i.mark && bare(i.text));
  const fresh = words.filter((i) => !spoken.has(bare(i.text)));
  return { fresh, echo: words.length >= 3 && fresh.length <= words.length * 0.3 };
}

// An answer as it is read aloud: no buttons, sources, addresses, code blocks or formatting.
// An unfinished mark at the end waits for its rest.
export function speakable(text) {
  return text
    .replace(/```[\s\S]*?(```|$)/g, "\n")
    .replace(/\[\[[^\]]*\]\]/g, "")
    .replace(/!?\[([^\][]*)\]\([^)\s]*\)/g, "$1")
    .replace(/\[[^\n]*$/, "")
    .replace(/https?:\/\/\S+/g, "")
    .replace(/^[ \t]*(#+|[-*>])[ \t]+/gm, "")
    .replace(/[*`]/g, "");
}

// "1.", "12.", "e.g." and single letters end no sentence.
const NO_END = /(^|[\s(])(\d{1,3}|\p{L}|e\.g|i\.e|t\.ex|bl\.a|z\.B|d\.h|p\.ex|etc|bijv|nr|ca|Mr|Dr)\.$/u;

// The sentences that are complete; with `done` also what is left.
export function sentences(text, done = false) {
  const found = [];
  let from = 0;
  for (const m of text.matchAll(/([.!?\u2026]+["')\u201d\u00bb]*)[^\S\n]+(?=\S)|\n+/g)) {
    const stop = m.index + (m[1] || "").length;
    if (m[1] && (NO_END.test(text.slice(from, stop)) || /\p{Ll}/u.test(text[m.index + m[0].length]))) continue;
    found.push(text.slice(from, stop));
    from = m.index + m[0].length;
  }
  if (done) found.push(text.slice(from));
  return found.map((s) => s.trim()).filter((s) => /[\p{L}\p{N}]/u.test(s)).flatMap(shorten);
}

function shorten(sentence) {
  const parts = [];
  let rest = sentence;
  while (rest.length > SPEECH_MAX) {
    const room = rest.slice(0, SPEECH_MAX);
    const cut = Math.max(room.lastIndexOf(", ") + 1, room.lastIndexOf("; ") + 1) || room.lastIndexOf(" ");
    parts.push(rest.slice(0, cut > 0 ? cut : SPEECH_MAX).trim());
    rest = rest.slice(cut > 0 ? cut : SPEECH_MAX).trim();
  }
  return [...parts, rest];
}

// The browser's language as one of ours: Norwegian has three codes, English two dialects here.
export function pickLanguage(code, languages) {
  const [base, place = ""] = String(code || "").toLowerCase().split("-");
  const english = ["gb", "au", "ie", "nz"].includes(place) ? "en-GB" : "en-US";
  const id = base === "en" ? english : ["nb", "no", "nn"].includes(base) ? "nb" : base;
  return languages.find((l) => l.id === id) || languages.find((l) => l.id === "en-US") || languages[0] || null;
}

// Puts dictated words in the message box, at the cursor or over the selection. swap() changes
// between the cleaned and the exact words ("Show what I said") and says which are there now;
// null when the person has edited them since.
export function putWords(box, { text, exact }) {
  const { selectionStart: start, selectionEnd: end, value } = box;
  const before = start && !/\s/.test(value[start - 1]) ? " " : "";
  const after = end < value.length && !/[\s.,!?;:]/.test(value[end]) ? " " : "";
  const at = start + before.length;
  let now = text;
  const write = (from, to, words) => {
    box.setRangeText(words, from, to, "end");
    box.dispatchEvent(new Event("input", { bubbles: true }));
  };
  write(start, end, before + text + after);
  return {
    swap() {
      if (box.value.slice(at, at + now.length) !== now) return null;
      const next = now === exact ? text : exact;
      write(at, at + now.length, next);
      now = next;
      return now === exact ? "exact" : "cleaned";
    },
  };
}

// ------------------------------------------------------------------- listening

// A state name with the error behind it.
class Trouble extends Error {
  constructor(name, cause) {
    super(name);
    Object.assign(this, { name, cause });
  }
}

function apiTrouble(e) {
  if (e instanceof Trouble) return e;
  if (e.status === 429 && ["queue", "busy"].includes(e.code)) return new Trouble("busy", e); // not today's limit
  return new Trouble(e.status === 429 ? "budget" : e.status ? "failed" : "lost", e);
}

const wait = (ms) => new Promise((done) => { setTimeout(done, ms); });

// Sends sound to Transcribe and keeps what it heard. An address is good for 5 minutes, so one
// stream follows the other; `clock` counts the seconds of sound over all of them.
class Ear {
  constructor({ api, language, onwords, onopen, onfail }) {
    Object.assign(this, { api, language, onwords, onopen, onfail });
    this.waiting = [];         // sound while no stream is open
    this.stream = null;
    this.clock = 0;
    this.from = 0;             // words before this second are used up
    this.segments = new Map();
    this.closed = false;
    this.resting = false;      // muted: no stream, and none wanted
    this.busy = null;          // while one stream takes over from another
    this.streams = 0;
  }

  get live() { return Boolean(this.stream?.open); }

  async open(again = false) {
    const { language } = this;
    let grant;
    try {
      grant = await this.api("POST", "/api/assistant/listen", { language });
    } catch (e) {
      if (!this.closed) this.onfail(apiTrouble(e));
      return;
    }
    if (this.closed || this.resting) { this.giveBack(grant.id); return; }
    let socket;
    try { socket = new WebSocket(grant.url); } catch (e) { this.onfail(new Trouble("unreachable", e)); return; }
    socket.binaryType = "arraybuffer";
    const stream = { id: grant.id, language, no: ++this.streams, socket, open: false, ending: false, offset: 0, since: Date.now(), life: grant.maxSeconds * 1000 };
    stream.closed = new Promise((done) => { stream.over = done; });
    this.stream = stream;
    const late = setTimeout(() => socket.close(), OPEN_WAIT);
    socket.onopen = () => {
      if (this.stream !== stream) return;
      clearTimeout(late);
      stream.open = true;
      stream.offset = this.clock;
      this.waiting.splice(0).forEach((pcm) => this.send(pcm));
      this.onopen();
      if (language !== this.language) this.renew(); // changed in the meantime
    };
    socket.onmessage = ({ data }) => this.read(stream, data);
    socket.onclose = () => {
      clearTimeout(late);
      stream.over();
      if (this.closed || stream.ending || this.stream !== stream) return;
      this.stream = null;
      this.giveBack(stream.id);
      if (stream.open) this.onfail(new Trouble("lost"));
      else if (navigator.onLine === false) this.onfail(new Trouble("lost"));
      // The address is good for 30 seconds only: a slow phone gets a second one.
      else if (again) this.onfail(new Trouble("unreachable"));
      else this.busy = this.open(true).finally(() => { this.busy = null; });
    };
  }

  start() { this.busy = this.open().finally(() => { this.busy = null; }); return this.busy; }

  push(pcm) {
    if (this.closed || this.resting) return;
    if (this.live) { this.send(pcm); return; }
    this.waiting.push(pcm);
    if (this.waiting.length > WAITING_PIECES) this.waiting.shift();
  }

  send(pcm) {
    const { socket } = this.stream;
    if (socket.readyState !== WebSocket.OPEN) return; // onclose is on its way
    if (socket.bufferedAmount > BEHIND) { this.onfail(new Trouble("lost")); return; }
    socket.send(audioEvent(new Uint8Array(pcm)));
    this.clock += pcm.byteLength / 2 / RATE;
  }

  read(stream, data) {
    if (this.closed) return;
    let message;
    try { message = decodeMessage(data); } catch (e) { this.onfail(new Trouble("lost", e)); return; }
    const { headers, payload } = message;
    if (headers[":message-type"] !== "event") {
      if (stream.ending) { stream.over(); return; } // the words are in already
      const kind = headers[":exception-type"] || headers[":error-code"] || "";
      this.onfail(new Trouble(/LimitExceeded|ServiceUnavailable/.test(kind) ? "busy" : "lost", new Error(kind)));
      return;
    }
    if (headers[":event-type"] !== "TranscriptEvent") return;
    const { Transcript } = JSON.parse(fromUtf8.decode(payload));
    for (const result of Transcript?.Results || []) {
      const items = (result.Alternatives?.[0]?.Items || []).map((i) => ({
        text: i.Content, mark: i.Type === "punctuation", at: stream.offset + (i.StartTime + i.EndTime) / 2, end: stream.offset + i.EndTime }));
      this.segments.set(`${stream.no} ${result.ResultId}`, { key: `${stream.no} ${result.ResultId}`, final: !result.IsPartial, items });
    }
    this.onwords();
  }

  // What was heard and not used yet.
  unread() {
    const left = [];
    for (const [key, s] of this.segments) {
      const items = s.items.filter((i) => i.at > this.from);
      if (items.some((i) => !i.mark)) left.push({ ...s, items });
      else if (s.final) this.segments.delete(key);
    }
    return left;
  }

  use(until) { this.from = Math.max(this.from, until); }

  giveBack(id) { return this.api("POST", `/api/assistant/listen/${encodeURIComponent(id)}/end`, {}).catch(() => {}); }

  // Ends a stream after its last words.
  async end() {
    const { stream } = this;
    if (!stream) return;
    this.stream = null; // new sound waits for the next stream
    stream.ending = true;
    if (stream.open && stream.socket.readyState === WebSocket.OPEN) {
      stream.socket.send(audioEvent());
      await Promise.race([stream.closed, wait(LAST_WORDS)]);
    }
    stream.socket.close();
    this.returned = this.giveBack(stream.id);
  }

  // A new address: before the old one ends, or for another language.
  renew() {
    this.busy ||= this.end().then(() => this.returned).then(() => (this.closed || this.resting ? null : this.open())).finally(() => { this.busy = null; });
    return this.busy;
  }

  // In a pause when there is one, and in any case just before the address ends.
  mayRenew(pause) {
    if (!this.live || this.busy) return;
    const age = (Date.now() - this.stream.since) / this.stream.life;
    if (age > 0.96 || (pause && age > 0.8)) this.renew();
  }

  async rest(on) {
    this.resting = on;
    this.waiting = [];
    await this.busy;
    if (this.closed || this.resting !== on) return;
    if (on) await this.end();
    else if (!this.stream) this.start();
  }

  async finish() {
    if (this.busy && !this.stream) await Promise.race([this.busy, wait(LAST_WORDS)]);
    // Said before the connection was there: it still counts.
    for (let i = 0; this.stream && !this.stream.open && this.waiting.length && i < 20 && !this.closed; i++) await wait(100);
    await this.end();
    this.kill();
  }

  kill() {
    this.closed = true;
    this.waiting = [];
    this.stream?.socket.close();
    this.stream = null;
  }
}

// -------------------------------------------------------------------- speaking

// Reads sentences one after the other; the next is fetched while one is read.
class Mouth {
  constructor({ sound, fetchSpeech, onstart, onend, onidle, onfail }) {
    Object.assign(this, { sound, fetchSpeech, onstart, onend, onidle, onfail });
    this.line = [];
    this.running = false;
    this.off = false;
  }

  say(text) {
    this.line.push({ text });
    this.fetchAhead();
    if (!this.running) this.run();
  }

  fetchAhead() {
    for (const s of this.line.slice(0, 2)) s.audio ||= this.fetchSpeech(s.text).then((data) => this.sound.decodeAudioData(data)).catch((e) => { s.error = e; });
  }

  async run() {
    this.running = true;
    while (this.line.length) {
      const [s] = this.line;
      const audio = await s.audio;
      if (this.off) return;
      if (s.error) { this.line = []; this.running = false; this.onfail(s.error); return; }
      this.line.shift();
      this.fetchAhead();
      this.onstart(s.text);
      await this.play(audio);
      if (this.off) return;
      this.onend(s.text);
    }
    this.running = false;
    this.onidle();
  }

  play(audio) {
    return new Promise((done) => {
      this.source = this.sound.createBufferSource();
      this.source.buffer = audio;
      this.source.onended = done;
      this.source.connect(this.sound.destination);
      this.source.start();
    });
  }

  stop() {
    this.off = true;
    this.line = [];
    try { this.source?.stop(); } catch { /* it has ended */ }
  }
}

// ----------------------------------------------------------------------- voice

const MICROPHONE = { NotAllowedError: "refused", SecurityError: "refused", NotFoundError: "no-microphone", OverconstrainedError: "no-microphone",
  NotReadableError: "microphone-busy", AbortError: "microphone-busy" };

const stored = (key) => { try { return localStorage.getItem(key); } catch { return null; } };
const store = (key, value) => { try { localStorage.setItem(key, value); } catch { /* asked again next time */ } };

const silence = () => new ArrayBuffer(RATE / 5); // a tenth of a second

// Quiet to loud as 0 to 1. A voice is somewhere from 0.01 to 0.3.
export const loudness = (level) => (level > 0 ? Math.max(0, Math.min(1, (20 * Math.log10(level) + 55) / 45)) : 0);

export function createVoice({ config, api, ask, stopAnswer, onstate = () => {}, onwords = () => {}, onlevel = () => {} }) {
  let run = null; // what is going on now: one dictation or one talk
  let state = { mode: "", name: "idle", text: "" };

  const languages = () => config()?.languages || [];
  const language = () => languages().find((l) => l.id === stored(LANGUAGE)) || pickLanguage(navigator.language, languages());

  function show(name, more = {}) {
    const line = VOICE_SAYS[name] || "";
    const button = (run?.mode || more.was) === "dictate" ? "Dictate" : "Talk";
    const text = typeof line === "function" ? line(button) : line;
    const { was, ...rest } = more;
    state = { mode: run?.mode || "", name: name === "unread" ? "listening" : name, text, ...rest };
    onstate(state);
  }

  function microphone(r) {
    r.sound = new AudioContext();
    r.sound.resume().catch(() => {});
    if (navigator.audioSession) navigator.audioSession.type = "play-and-record"; // iPhone: hear and speak at once
    return navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 } });
  }

  async function start(mode) {
    if (run) { await stop(); return null; }
    if (!languages().length) return null;
    if (!navigator.mediaDevices?.getUserMedia || !globalThis.AudioWorkletNode) { show("unsupported", { was: mode }); return null; }
    if (voice.notice) { show("notice", { text: voice.notice }); return null; }

    const r = { mode, phase: "asking", language: language(), over: false, muted: false, lastWord: Date.now(), lastSound: Date.now(), seen: "",
      floor: 0.01, loudAt: 0, aliveAt: 0, before: [], spoken: [], echoUntil: 0, echoes: new Set(), said: 0 };
    r.result = new Promise((done) => { r.settle = done; });
    run = r;
    show("asking");
    listen(r);
    return r.result;
  }

  async function listen(r) {
    try {
      const asked = microphone(r); // in the press itself, before anything waits
      const loaded = r.sound.audioWorklet.addModule("/pcm-worklet.js").catch((e) => { throw new Trouble("failed", e); });
      loaded.catch(() => {});
      r.input = await asked;
      if (r.over) { quiet(r); return; }
      await loaded;
      if (r.over) return;
    } catch (e) {
      if (!r.over) end(r, e instanceof Trouble ? e.name : MICROPHONE[e.name] || "failed", { error: e });
      return;
    }
    const [track] = r.input.getAudioTracks();
    track.onended = () => end(r, "no-microphone");
    r.sound.onstatechange = () => { if (!r.over && r.sound.state !== "running") r.sound.resume().catch(() => {}); };
    r.node = new AudioWorkletNode(r.sound, "pcm", { numberOfInputs: 1, numberOfOutputs: 1 });
    r.node.port.onmessage = ({ data }) => heardSound(r, data);
    r.source = r.sound.createMediaStreamSource(r.input);
    r.source.connect(r.node);
    r.node.connect(r.sound.destination); // it stays silent; without this some browsers don't run it
    r.ear = new Ear({ api, language: r.language.id,
      onwords: () => { if (!r.over) heardWords(r); },
      onopen: () => { r.lastWord = Date.now(); },
      onfail: (trouble) => end(r, trouble.name, { error: trouble.cause }) });
    r.lastWord = r.lastSound = Date.now();
    r.watch = setInterval(() => tick(r), 1000);
    phase(r, "listening");
    r.ear.start();
  }

  function phase(r, name) {
    if (r.over) return;
    if (name === "listening" && r.phase !== "listening") r.lastWord = Date.now();
    r.phase = name;
    if (r.muted && name === "listening") show("muted");
    else if (name === "speaking" && r.tapOnly) show("echo");
    else show(name === "listening" && r.unread ? "unread" : name);
  }

  // ---- sound, ten times a second

  function heardSound(r, { pcm, level }) {
    if (r.over) return;
    r.lastSound = Date.now();
    if (!document.hidden) onlevel(r.muted ? 0 : loudness(level));
    if (!r.muted) {
      if (r.phase === "speaking" && r.tapOnly) stayAlive(r);
      else if (document.hidden) sendWhenVoice(r, pcm, level);
      else r.ear.push(pcm);
    }
    tick(r);
  }

  function stayAlive(r) {
    if (Date.now() - r.aliveAt < ALIVE) return;
    r.aliveAt = Date.now();
    r.ear.push(silence());
  }

  // Nobody looks at the page: only a voice is sent, with the moment before it.
  function sendWhenVoice(r, pcm, level) {
    r.floor = level < r.floor ? level : r.floor + (level - r.floor) * 0.01;
    if (level > Math.max(0.01, r.floor * 3)) r.loudAt = Date.now();
    if (Date.now() - r.loudAt < HOLD) {
      r.before.splice(0).forEach((p) => r.ear.push(p));
      r.ear.push(pcm);
      r.aliveAt = Date.now();
      return;
    }
    r.before.push(pcm);
    if (r.before.length > 3) r.before.shift();
    stayAlive(r);
  }

  function tick(r) {
    if (r.over || r.finishing) return;
    const now = Date.now();
    if (now - r.lastSound > NO_SOUND) { end(r, "lost"); return; }
    const pause = now - r.lastWord;
    if (r.mode === "dictate") {
      if (r.ear.live && pause >= DICTATION_ENDS) { finish(r); return; }
    } else if (r.phase === "listening") {
      const words = pending(r);
      if (words.length && pause >= TURN_ENDS) { turn(r, words); return; }
      if (!words.length && !r.muted && r.ear.live && pause >= TALK_ENDS) { end(r, "silent"); return; }
    }
    r.ear.mayRenew(pause > 600);
  }

  // ---- words

  // The words of the sentences read in the last seconds.
  function spokenWords(r) {
    r.spoken = r.spoken.filter((s) => s.until > Date.now());
    return new Set(r.spoken.flatMap((s) => s.words));
  }

  // What the person said and nobody has used, without the app's own voice coming back.
  function pending(r) {
    const spoken = spokenWords(r);
    return r.ear.unread().flatMap((segment) => {
      const during = segment.items.filter((i) => i.at < r.echoUntil);
      if (!during.length) return segment.items;
      const { fresh, echo } = compare(during, spoken);
      if (echo) r.echoes.add(segment.key);
      if (!echo && fresh.length >= 2) return segment.items.slice(segment.items.indexOf(fresh[0]));
      if (r.phase === "speaking" && segment.final) r.ear.use(segment.items.at(-1).end);
      return segment.items.slice(during.length);
    });
  }

  function heardWords(r) {
    const segments = r.ear.unread();
    const items = segments.flatMap((s) => s.items);
    const seen = items.map((i) => bare(i.text)).filter(Boolean).join(" ");
    if (seen && seen !== r.seen) r.lastWord = Date.now(); // a comma added later is no new word
    r.seen = seen;
    if (r.mode === "dictate") {
      const settled = segments.filter((s) => s.final).flatMap((s) => s.items);
      onwords({ settled: join(settled), loose: join(segments.filter((s) => !s.final).flatMap((s) => s.items)) });
      return;
    }
    const words = pending(r);
    if (r.phase !== "listening") {
      if (r.echoes.size >= 2 && !r.tapOnly) {
        r.tapOnly = true;
        if (r.phase === "speaking") { phase(r, "speaking"); return; }
      }
      if (r.tapOnly && r.phase === "speaking") return;
      if (words.filter((i) => !i.mark).length < 2) return;
      cut(r);
    }
    onwords({ settled: "", loose: join(words) });
  }

  // ---- dictation

  async function finish(r, ending = "idle", more = {}) {
    if (r.finishing) return r.finishing;
    r.finishing = (async () => {
      if (r.ear) {
        show("cleaning");
        quiet(r);
        await r.ear.finish();
        if (r.over) return;
      }
      const exact = r.ear ? join(r.ear.unread().flatMap((s) => s.items)) : "";
      let text = exact;
      if (exact) {
        const cleaned = await Promise.race([
          api("POST", "/api/assistant/clean", { text: exact, language: r.language.id }).catch(() => null), wait(CLEAN_WAIT)]);
        if (r.over) return;
        text = cleaned?.text || exact;
      }
      close(r, ending, more, exact ? { text, exact, changed: text !== exact } : null);
    })();
    return r.finishing;
  }

  // ---- live talk

  function turn(r, words) {
    const text = join(words);
    r.ear.use(r.ear.unread().flatMap((s) => s.items).at(-1).end + 0.3); // its times can still move a little
    Object.assign(r, { seen: "", said: 0, key: null, early: null, answered: false, unread: false, asking: new AbortController() });
    const { signal } = r.asking;
    onwords({ settled: "", loose: "" });
    phase(r, "thinking");
    r.sent = (async () => {
      await r.stopping;
      if (signal.aborted) return;
      try {
        const { key } = await ask({ text, language: r.language.id, signal });
        if (signal.aborted) return;
        r.key = String(key).split("-")[0]; // the question and its answer share it
        if (r.early) answer(r.early);
      } catch (e) {
        if (!signal.aborted) end(r, apiTrouble(e).name, { error: e, unsent: text });
      }
    })();
  }

  // Stops the voice and the answer. The next question waits until the server has stopped too.
  function cut(r) {
    r.asking?.abort();
    r.mouth?.stop();
    r.mouth = null;
    for (const s of r.spoken) s.until = Math.min(s.until, Date.now() + ECHO_LASTS); // a sentence that is cut off has no end of its own
    r.echoUntil = Math.min(r.echoUntil, r.ear.clock + 0.3);
    if (!r.answered) r.stopping = Promise.resolve(r.sent).then(() => stopAnswer()).catch(() => {});
    r.answered = true;
    r.key = null;
    phase(r, "listening");
  }

  function answer(message) {
    const r = run;
    if (!r || r.phase === "listening" || r.answered) return;
    if (!r.key) { r.early = message; return; } // faster than the answer to ask()
    if (String(message.key).split("-")[0] !== r.key) return;
    const aloud = r.language.spoken && message.role !== "system" && !r.unread;
    if (aloud) {
      const ready = sentences(speakable(message.text || ""), message.done);
      for (const s of ready.slice(r.said)) speaker(r).say(s);
      r.said = Math.max(r.said, ready.length);
    }
    if (!message.done) return;
    r.answered = true;
    if (!r.mouth?.running) spoken(r);
  }

  function speaker(r) {
    if (r.mouth) return r.mouth;
    r.mouth = new Mouth({
      sound: r.sound,
      fetchSpeech: (text) => api("POST", "/api/assistant/speech", { text, language: r.language.id }, { as: "arrayBuffer" }),
      onstart: (text) => {
        r.spoken.push({ text, words: bareWords(text), until: Infinity });
        r.echoUntil = Infinity;
        if (r.phase !== "speaking") phase(r, "speaking");
      },
      onend: (text) => { for (const s of r.spoken) if (s.text === text) s.until = Date.now() + ECHO_LASTS; },
      onidle: () => {
        if (r.answered) { spoken(r); return; }
        r.echoUntil = r.ear.clock + 0.3;
        phase(r, "thinking"); // the next sentence is still being written
      },
      onfail: () => {
        r.unread = true; // the rest of this answer can be read on the screen
        r.echoUntil = Math.min(r.echoUntil, r.ear.clock + 0.3);
        if (r.answered) spoken(r); else phase(r, "thinking");
      },
    });
    return r.mouth;
  }

  // The answer is complete and read: the person's turn.
  function spoken(r) {
    r.echoUntil = Math.min(r.echoUntil, r.ear.clock + 0.3);
    r.mouth = null;
    r.key = null;
    phase(r, "listening");
  }

  // ---- ending

  // Microphone and sound off.
  function quiet(r) {
    clearInterval(r.watch);
    r.mouth?.stop();
    r.input?.getTracks().forEach((t) => { t.onended = null; t.stop(); });
    if (r.sound) r.sound.onstatechange = null;
    if (r.sound?.state !== "closed") r.sound?.close().catch(() => {});
    if (navigator.audioSession) navigator.audioSession.type = "auto";
  }

  function close(r, name, more, result) {
    r.over = true;
    if (run === r) run = null;
    quiet(r);
    onwords({ settled: "", loose: "" });
    onlevel(0);
    show(name, { ...more, was: r.mode });
    r.settle(result);
  }

  // Something ended it. What was dictated until then is kept.
  function end(r, name, more = {}) {
    if (r.over) return null;
    if (r.mode === "dictate" && r.ear) return finish(r, name, more);
    const unsent = more.unsent || (r.ear && r.phase === "listening" ? join(pending(r)) : "");
    r.asking?.abort();
    close(r, name, { ...more, unsent }, null);
    return r.ear?.finish();
  }

  async function stop() {
    const r = run;
    if (!r) return;
    if (r.mode === "dictate" && r.ear) await finish(r);
    else end(r, "idle");
  }

  const voice = {
    get ready() { return Boolean(languages().length && navigator.mediaDevices?.getUserMedia && globalThis.AudioWorkletNode && globalThis.WebSocket); },
    get languages() { return languages(); },
    get language() { return language(); },
    get state() { return state; },
    get muted() { return Boolean(run?.muted); },
    get notice() {
      if (stored(NOTICED) || !config()) return "";
      const phone = navigator.standalone ? ` ${VOICE_SAYS.noticePhone}` : ""; // only iPhones and iPads have it
      return VOICE_SAYS.notice(config().place) + phone;
    },
    accept() { store(NOTICED, "1"); },
    dictate: () => start("dictate"),
    talk: () => start("talk"),
    answer,
    stop,
    interrupt() { if (run && ["thinking", "speaking"].includes(run.phase)) cut(run); },
    mute(on = !run?.muted) {
      if (!run?.ear || run.mode !== "talk" || run.muted === on) return;
      run.muted = on;
      run.lastWord = Date.now();
      run.input.getTracks().forEach((t) => { t.enabled = !on; });
      run.ear.rest(on);
      phase(run, run.phase);
    },
    setLanguage(id) {
      const chosen = languages().find((l) => l.id === id);
      if (!chosen) return;
      store(LANGUAGE, id);
      if (!run) return;
      run.language = chosen;
      if (!run.ear || run.ear.language === id) return;
      run.ear.language = id;
      if (run.ear.live) run.ear.renew(); // one that is still opening looks at the language itself
    },
    reset() {
      const r = run;
      if (!r) return;
      r.over = true;
      run = null;
      r.asking?.abort();
      r.ear?.kill();
      quiet(r);
      onwords({ settled: "", loose: "" });
      onlevel(0);
      show("idle");
      r.settle(null);
    },
  };

  // A closed or left page keeps no microphone.
  addEventListener("pagehide", () => voice.reset());
  return voice;
}
