// Files for Help: adding them (button, paste, drop, a picture of the screen), the cards, the upload,
// and the picture editor. A picture stays on this device until the question is sent, so what is cut away or
// covered in the editor never leaves it. Other files go up at once, one after another.

import { h, svg, ICON } from "./dom.js";
import { FILE_SAYS } from "./copy.js";
import * as rules from "./help_rules.js";
import { api } from "./ui.js";

const MOST_PIXELS = 2576; // the longest side the model reads
export const LIMITS = { pictures: 20, pictureBytes: 3750000, documents: 5, documentBytes: 4500000, totalBytes: 14000000, text: 8000, partBytes: 3000000 };

// What help.js gives: where to draw, what to do when the cards change, and how to say something aloud.
const on = { changed() {}, removed() {}, say() {}, limits: () => LIMITS };
export const setUp = (given) => Object.assign(on, given);

// A card: {n, name, kind, size, blob, state, problem, note, id, sent, thumb, gone, stop}.
// state: reading, asking (a likely password), waiting (goes up later), uploading, ready, failed.
let cards = [];
let count = 0;

export const all = () => cards;
const good = () => cards.filter((c) => c.state !== "failed");
// What a question takes along now. Not a file that is still read, or whose question nobody has answered.
export const along = () => good().filter((c) => c.state !== "asking" && c.state !== "reading");
export const any = () => good().length > 0;
export const busy = () => cards.some((c) => c.state === "reading" || c.state === "uploading");
export const asking = () => cards.some((c) => c.state === "asking");

const fail = (card, code, again = false) => { Object.assign(card, { state: "failed", code, problem: FILE_SAYS[code] || code, again }); };

// ------------------------------------------------------------------ adding

export async function addFiles(list) {
  const added = [...list].map((file) => ({ n: ++count, name: file.name || "Picture.png", file, kind: "", size: file.size, blob: file, state: "reading", problem: "", note: "", id: "", sent: 0, thumb: "" }));
  if (!added.length) return [];
  cards.push(...added);
  on.changed();
  for (const card of added) { if (!card.gone) { await read(card); on.changed(); } }
  const left = added.filter((c) => !c.gone);
  const failed = left.filter((c) => c.state === "failed").length, fine = left.length - failed;
  on.say([fine ? `${fine} file${fine === 1 ? "" : "s"} added.` : "", failed ? `${failed} could not be added.` : ""].filter(Boolean).join(" "));
  return added;
}

export const addText = (text) => addFiles([new File([text], cards.some((c) => c.name === "Pasted text.txt") ? `Pasted text ${count + 1}.txt` : "Pasted text.txt", { type: "text/plain" })]);

async function read(card) {
  try {
    if (card.file.folder) { fail(card, "folder"); return; }
    let head;
    try { head = new Uint8Array(await card.file.slice(0, 64).arrayBuffer()); } catch { fail(card, "folder"); return; } // only a folder has no bytes to read
    if (!head.length) { fail(card, "empty"); return; }
    const found = rules.kindOf(card.name, card.file.type, head);
    if (found.problem) { fail(card, found.problem); return; }
    card.kind = found.kind;
    if (card.kind === "picture") await draw(card, card.file);
    else if (card.size <= on.limits().documentBytes && (card.kind === "text" || rules.extension(card.name) === "csv")) {
      const text = rules.textOf(new Uint8Array(await card.file.arrayBuffer()));
      if (text === null) { fail(card, "encoding"); return; }
      card.blob = new Blob([text], { type: "text/plain" });
      card.size = card.blob.size;
      card.secret = rules.looksSecret(text);
    }
    if (!card.gone) settle(card);
  } catch { fail(card, card.kind === "picture" ? "heic" : "unreadable"); }
}

// A card that was read goes on: over a limit, a question about a password, or up.
function settle(card) {
  const mine = [...good().filter((c) => c !== card && c.state !== "reading"), card];
  const problem = rules.overLimits(mine, on.limits()).at(-1);
  if (problem) { fail(card, problem); return; }
  if (card.secret) { card.state = "asking"; return; }
  card.state = "waiting";
  if (card.kind !== "picture") upload(card);
}

const isOver = (card) => ["together", "pictures", "documents"].includes(card.code) && card.state === "failed";

export function remove(card) {
  card.gone = true;
  card.stop?.abort();
  cards = cards.filter((c) => c !== card);
  if (card.id) { api("DELETE", `/api/assistant/files/${encodeURIComponent(card.id)}`).catch(() => {}); on.removed(card.id); } // it also goes by itself within a day
  makeRoom();
  on.changed();
}

function makeRoom() { for (const other of cards.filter(isOver)) { other.state = "reading"; settle(other); } }

// The question took these along: they belong to it now. What was added since stays for the next one.
export function letGo(ids) {
  cards = cards.filter((c) => c.state === "failed" ? isOver(c) : !ids.includes(c.id));
  makeRoom();
}

export function reset() {
  for (const card of cards) { card.gone = true; card.stop?.abort(); }
  cards = [];
  closeEditor();
}

// ------------------------------------------------------------------ upload

let line = Promise.resolve(); // one file after another

export function upload(card) {
  if (card.state === "uploading") return card.going;
  card.state = "uploading"; card.sent = 0;
  card.going = line = line.then(() => (card.gone ? null : send(card)));
  return line;
}

async function send(card) {
  const stop = card.stop = new AbortController();
  const { partBytes } = on.limits();
  try {
    const { id, parts } = await api("POST", "/api/assistant/files", { name: card.name, size: card.size, type: card.blob.type || card.file.type });
    if (card.gone) { api("DELETE", `/api/assistant/files/${encodeURIComponent(id)}`).catch(() => {}); return; }
    card.id = id;
    let last = null;
    for (let n = 0; n < parts; n++) {
      last = await api("PUT", `/api/assistant/files/${encodeURIComponent(id)}/${n}`, card.blob.slice(n * partBytes, (n + 1) * partBytes, "application/octet-stream"), { signal: stop.signal });
      card.sent = (n + 1) / parts;
      if (card.gone) return;
      on.changed();
    }
    card.state = "ready";
    if (last?.long) card.note = FILE_SAYS.long;
  } catch (e) {
    if (card.gone || e.signedOut) return;
    card.id = "";
    if (e.status === 415) fail(card, e.code || "unreadable");
    else if (e.status === 413) fail(card, "size");
    else if (e.status === 429) fail(card, "waiting", true);
    else if (e.status === 400) fail(card, "program");
    else fail(card, "lost", true);
  }
  if (!card.gone) on.changed();
}

// Everything that goes with the question is up: their ids, or null when one did not make it.
export async function ready() {
  const mine = along();
  await Promise.all(mine.map((card) => (card.state === "ready" ? null : upload(card))));
  on.changed();
  const left = mine.filter((card) => !card.gone);
  return left.every((card) => card.state === "ready") ? left.map((card) => card.id) : null;
}

// The server no longer has them (a day has passed): they go up again with the next try.
export function sendAgain() { for (const card of good()) if (card.state === "ready") { card.id = ""; card.state = "waiting"; } }

// ---------------------------------------------------------------- pictures

const blobOf = (canvas, type, quality) => new Promise((done) => { canvas.toBlob(done, type, quality); });

function canvasOf(source, width, height, from = [0, 0, source.width, source.height]) {
  const canvas = h("canvas", { width: Math.max(1, Math.round(width)), height: Math.max(1, Math.round(height)) });
  canvas.getContext("2d").drawImage(source, ...from, 0, 0, canvas.width, canvas.height);
  return canvas;
}

// Draws a picture again, at most as large as the model reads. Only pixels are left, not where it was taken.
async function draw(card, blob) {
  const bitmap = await createImageBitmap(blob);
  const scale = Math.min(1, MOST_PIXELS / Math.max(bitmap.width, bitmap.height));
  const canvas = canvasOf(bitmap, bitmap.width * scale, bitmap.height * scale);
  bitmap.close?.();
  await keep(card, canvas, blob.type === "image/jpeg");
}

async function keep(card, canvas, photo) {
  const most = on.limits().pictureBytes;
  let blob = photo ? null : await blobOf(canvas, "image/png");
  if (!blob || blob.size > most) {
    const flat = h("canvas", { width: canvas.width, height: canvas.height }); // JPEG has no see-through parts
    const pen = flat.getContext("2d");
    pen.fillStyle = "#fff";
    pen.fillRect(0, 0, flat.width, flat.height);
    pen.drawImage(canvas, 0, 0);
    for (const quality of [0.92, 0.8, 0.6]) { blob = await blobOf(flat, "image/jpeg", quality); if (blob.size <= most) break; }
  }
  const small = Math.min(1, 160 / Math.max(canvas.width, canvas.height));
  Object.assign(card, { blob, size: blob.size, thumb: canvasOf(canvas, canvas.width * small, canvas.height * small).toDataURL("image/png") });
  card.name = `${card.name.replace(/\.[A-Za-z0-9]{1,5}$/, "")}.${blob.type === "image/png" ? "png" : "jpg"}`;
}

// ----------------------------------------------------------------- drawing

const PAPER = '<svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round" aria-hidden="true"><path d="M6 3h8l4 4v14H6zM14 3v4h4M9 12h6M9 15.5h6"/></svg>';
const WORDS = { reading: "Reading it", waiting: "Ready", ready: "Ready" };

export function render() {
  if (!cards.length) return null;
  return h("ul", { class: "help-files", "aria-label": "Files for your question" }, cards.map((card) => {
    const picture = card.kind === "picture" && card.thumb;
    const face = picture ? h("img", { src: card.thumb, alt: "" }) : svg(PAPER);
    const words = card.state === "uploading" ? `Sending, ${Math.round(card.sent * 100)} %` : WORDS[card.state];
    return h("li", { class: `help-file ${card.state}` },
      picture && card.state !== "uploading"
        ? h("button", { class: "help-thumb", type: "button", "aria-label": `Cut or cover parts of ${card.name}`, "data-keep": `edit-file-${card.n}`, onclick: () => openEditor(card) }, face)
        : h("span", { class: "help-thumb" }, face),
      h("div", { class: "help-file-about" }, h("strong", null, card.name),
        card.state === "failed" ? h("p", { class: "error-text" }, card.problem)
          : card.state === "asking" ? h("p", null, FILE_SAYS.secret)
          : h("p", { class: "hint" }, card.note || words),
        card.state === "uploading" ? h("div", { class: "help-progress" }, h("i", { style: `transform:scaleX(${card.sent})` })) : null,
        card.state === "asking" ? h("button", { class: "link-btn", type: "button", "data-keep": `anyway-${card.n}`, onclick: () => { card.secret = false; settle(card); on.changed(); } }, "Send it anyway") : null,
        card.again ? h("button", { class: "link-btn", type: "button", "data-keep": `again-${card.n}`, onclick: () => { card.again = false; settle(card); on.changed(); } }, "Try again") : null,
        picture && card.state === "waiting" ? h("button", { class: "link-btn", type: "button", "data-keep": `cut-file-${card.n}`, onclick: () => openEditor(card) }, "Cut or cover") : null),
      h("button", { class: "btn ghost small", type: "button", "aria-label": `Remove ${card.name}`, "data-keep": `remove-file-${card.n}`, onclick: () => remove(card) }, "Remove"));
  }));
}

// ------------------------------------------------------------------ editor

let editor = null; // {el, back}
export const editing = () => Boolean(editor);

export function closeEditor() {
  if (!editor) return;
  const { el, back } = editor;
  editor = null;
  for (const other of el.parentElement?.children || []) other.inert = false;
  el.remove();
  if (back) document.querySelector(`#help [data-keep="${back}"]`)?.focus();
}

// One picture, one box: keep only what is in it, or cover it in black. Mouse, finger or arrow keys.
export async function openEditor(card) {
  if (editor) closeEditor();
  const first = await createImageBitmap(card.blob);
  let canvas = canvasOf(first, first.width, first.height);
  let box = null, from = null, changed = false; // the box in parts of the picture, 0 to 1
  const frame = h("div", { class: "edit-box", hidden: true });
  const stage = h("div", { class: "edit-stage", tabindex: 0, role: "group", "aria-label": "The picture. Drag a box over it, or move the box with the arrow keys and change its size with Shift and the arrow keys." });
  const words = h("p", { class: "hint", role: "status" }, "Drag a box over the picture.");
  const button = (label, run, attrs = {}) => h("button", { class: "btn small", type: "button", onclick: run, ...attrs }, label);
  const only = button("Keep only this", () => cut());
  const cover = button("Cover this", () => paint());
  const undo = button("Start over", () => { canvas = canvasOf(first, first.width, first.height); changed = false; setBox(null); show(); }, { class: "btn ghost small" });

  function setBox(next) {
    box = next;
    frame.hidden = !box;
    if (box) for (const [name, i] of [["left", 0], ["top", 1], ["width", 2], ["height", 3]]) frame.style[name] = `${box[i] * 100}%`;
    for (const b of [only, cover]) b.disabled = !box;
  }
  const pixels = () => { const x = Math.floor(box[0] * canvas.width), y = Math.floor(box[1] * canvas.height);
    return [x, y, Math.max(1, Math.ceil((box[0] + box[2]) * canvas.width) - x), Math.max(1, Math.ceil((box[1] + box[3]) * canvas.height) - y)]; };
  function show() { stage.replaceChildren(canvas, frame); undo.disabled = !changed; done.disabled = !changed; }
  function cut() { const at = pixels(); canvas = canvasOf(canvas, at[2], at[3], at); changed = true; setBox(null); show(); stage.focus(); words.textContent = "Only that part is left."; }
  function paint() { const pen = canvas.getContext("2d"); pen.fillStyle = "#000"; pen.fillRect(...pixels()); changed = true; setBox(null); show(); stage.focus(); words.textContent = "Covered. It can't be seen by anybody."; }

  const done = button("Use this picture", async () => {
    done.disabled = true;
    const old = card.id;
    await keep(card, canvas, card.blob.type === "image/jpeg");
    if (old) { api("DELETE", `/api/assistant/files/${encodeURIComponent(old)}`).catch(() => {}); card.id = ""; }
    if (card.state !== "failed" || isOver(card)) { card.state = "reading"; settle(card); }
    closeEditor();
    on.changed();
  }, { class: "btn go small" });

  const point = (e) => { const at = canvas.getBoundingClientRect(); return [(e.clientX - at.left) / at.width, (e.clientY - at.top) / at.height].map((v) => Math.min(1, Math.max(0, v))); };
  const stretch = (e) => { const to = point(e); setBox([Math.min(from[0], to[0]), Math.min(from[1], to[1]), Math.abs(to[0] - from[0]), Math.abs(to[1] - from[1])]); };
  stage.addEventListener("pointerdown", (e) => { if (e.button) return; e.preventDefault(); stage.focus(); stage.setPointerCapture(e.pointerId); from = point(e); });
  stage.addEventListener("pointermove", (e) => { if (from) stretch(e); });
  stage.addEventListener("pointerup", (e) => { if (!from) return; stretch(e); from = null; if (box[2] < 0.005 || box[3] < 0.005) setBox(null); });
  stage.addEventListener("pointercancel", () => { from = null; setBox(null); });
  stage.addEventListener("keydown", (e) => {
    const move = { ArrowLeft: [-0.02, 0], ArrowRight: [0.02, 0], ArrowUp: [0, -0.02], ArrowDown: [0, 0.02] }[e.key];
    if (!move) return;
    e.preventDefault();
    const [x, y, w, high] = box || [0.3, 0.3, 0.4, 0.4];
    const fit = (v, least, most) => Math.min(most, Math.max(least, v));
    setBox(e.shiftKey ? [x, y, fit(w + move[0], 0.02, 1 - x), fit(high + move[1], 0.02, 1 - y)] : [fit(x + move[0], 0, 1 - w), fit(y + move[1], 0, 1 - high), w, high]);
  });

  const el = h("div", { class: "help-editor", role: "group", "aria-label": `Edit ${card.name}` },
    h("header", { class: "help-head" }, h("h2", null, "Cut or cover"), h("button", { class: "btn ghost small", type: "button", onclick: closeEditor }, "Cancel")),
    h("div", { class: "edit-room" }, stage),
    h("div", { class: "edit-foot" }, words, h("div", { class: "button-row" }, only, cover, undo, done),
      h("p", { class: "hint" }, "The picture as it was never leaves this device.")));
  if (card.gone) return;
  const under = document.querySelector("#help .help-panel");
  for (const other of under.children) other.inert = true; // it is covered: the keyboard must not go there
  under.append(el);
  editor = { el, back: `edit-file-${card.n}` };
  setBox(null);
  show();
  stage.focus();
}

// -------------------------------------------------------- picture of the screen

// Phones have no way to do it from a page.
export const canTakeScreen = () => Boolean(navigator.mediaDevices?.getDisplayMedia) && !matchMedia("(pointer: coarse)").matches;

// The person picks the screen or window in the browser's own list. One picture is taken, then it stops.
export async function takeScreen() {
  let stream;
  try { stream = await navigator.mediaDevices.getDisplayMedia({ video: true, audio: false }); } catch { return; } // they changed their mind
  try {
    const video = h("video", { muted: true, playsinline: true });
    video.muted = true;
    video.srcObject = stream;
    await video.play();
    document.documentElement.classList.add("help-away"); // Help itself does not belong in the picture
    await new Promise((done) => { setTimeout(done, 350); });
    const size = [video.videoWidth, video.videoHeight];
    const canvas = canvasOf(video, ...size, [0, 0, ...size]);
    const [card] = await addFiles([new File([await blobOf(canvas, "image/png")], "Screen.png", { type: "image/png" })]);
    document.documentElement.classList.remove("help-away");
    if (card?.state === "waiting") await openEditor(card);
  } finally {
    document.documentElement.classList.remove("help-away");
    for (const track of stream.getTracks()) track.stop();
  }
}

// ---------------------------------------------------------- paste and drop

// Word and Excel put a picture next to the text they copy: then the text is what was meant.
export function pasted(event) {
  const { files, types } = event.clipboardData || {};
  return files?.length && ![...types].includes("text/plain") ? [...files] : null;
}

export const hasFiles = (event) => [...(event.dataTransfer?.types || [])].includes("Files");

// Folders come as entries without bytes. Read before the event ends; afterwards the browser forgets them.
export function dropped(event) {
  const { items, files } = event.dataTransfer;
  if (!items?.length) return [...files];
  return [...items].filter((item) => item.kind === "file").map((item) => {
    const file = item.getAsFile();
    if (item.webkitGetAsEntry?.()?.isDirectory) return Object.assign(new File([], file?.name || "Folder"), { folder: true });
    return file;
  }).filter(Boolean);
}
