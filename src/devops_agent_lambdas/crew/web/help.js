// Help: the button at the top right, the panel, and the strip it folds to when it is in the way. It lives in
// <div id="help"> next to the room, because the room is drawn again all the time and would lose what is typed.
// The server keeps the conversation (docs: tests/fixtures/assistant_contract.json); nothing here changes anything
// in the crew room, and "Show me" only points. Files are in help_files.js, voice in help_talk.js, pure parts in help_rules.js.

import { h, svg, ICON } from "./dom.js";
import { FILE_SAYS, HELP_NAME, HELP_SAYS, helpForAdmin } from "./copy.js";
import * as files from "./help_files.js";
import * as rules from "./help_rules.js";
import { renderMarkdownLite } from "./markdown.js";
import { config, session } from "./auth.js";
import { api, copy, failures, report, shell, toast, touchScreen } from "./ui.js";

const $help = document.getElementById("help");
const $app = document.getElementById("app");
const root = document.documentElement;
const BUBBLE = '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 4h16v13h-9l-5 4v-4H4z"/><path d="M9.6 8.6a2.4 2.4 0 1 1 3.3 2.2c-.6.3-.9.7-.9 1.2M12 14.4v.1"/></svg>';

// From here on the panel stands beside the room; below, it covers it (the same number is in styles.css).
const wide = () => matchMedia("(min-width: 1280px)").matches;
const phone = () => matchMedia("(max-width: 860px)").matches;

const fresh = () => ({
  open: false, folded: false, view: "talk", // view: talk, kept, part (of the guide), signin
  data: null, lines: new Map(), loadError: "",
  checking: false, // AWS is asked if the model works now
  draft: "", about: null, plain: false, // about: what the question is about; plain: the person took the chip away
  pending: null,   // the question on its way: {text, files, busy, note, confirm}
  guide: null, part: null, back: "", menu: false, showing: null, leaving: null,
  opener: "", ready: "", // ready: the question the page wrote for "Ask about this"
  trouble: "", unsent: null, lost: null, // what went wrong, the question that was not sent, and one that may be on the server
});
const s = { on: false, me: "", kept: null, saved: null, setting: null, ...fresh() }; // saved: what was typed when Help was switched off
let seen = 0; // goes up at sign-out, so an answer that comes later is dropped

const limits = () => s.data?.limits || files.LIMITS;
const lines = () => [...s.lines.values()];
const works = () => s.data?.state === "on";
const noMoney = () => rules.usedUp(s.data?.budget, Date.now()); // the server says so, with every answer
const spent = () => { s.data = { ...s.data, budget: { ...s.data.budget, full: true } }; };
const busy = () => Boolean(s.data?.busy);
const button = (label, onclick, attrs = {}) => h("button", { class: "btn small", type: "button", onclick, ...attrs }, label);
const link = (label, onclick, attrs = {}) => h("button", { class: "link-btn", type: "button", onclick, ...attrs }, label);

// ------------------------------------------------------------------ the frame

const $live = h("div", { class: "sr", role: "status" });
const $button = h("button", { class: "btn help-button", type: "button", "data-keep": "help", "aria-expanded": "false", onclick: () => open({ opener: '[data-keep="help"]' }) }, svg(BUBBLE), h("span", null, HELP_NAME));
const $top = h("div", { class: "help-top", "aria-hidden": "true" }, "Crew Room"); // phones: the button's own bar once the page is scrolled
const $title = h("h2", { id: "help-title", tabindex: "-1" }, HELP_NAME);
const $new = button("New conversation", newConversation, { class: "btn ghost small", "data-keep": "help-new", title: "Deletes this conversation and its files" });
const $back = button("Back", () => { s.view = "talk"; draw(); focusBox(); }, { class: "btn ghost small", "data-keep": "help-back" });
const $body = h("div", { class: "help-body", tabindex: "-1" });
const $files = h("div", { class: "help-tray" });
const $ask = h("div", { class: "help-ask", role: "group", "aria-label": "Before it is sent" });
const $chip = h("div", { class: "help-chip-row" });
const $note = h("p", { class: "help-note", role: "status" });
const $box = h("textarea", { id: "help-text", rows: 1, placeholder: `Ask ${HELP_NAME}`, "aria-label": `Your question to ${HELP_NAME}`, "data-keep": "help-text",
  oninput: () => { s.draft = $box.value; fit(); drawFoot(); },
  onkeydown: (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing && !touchScreen()) { e.preventDefault(); submit(); } } });
const $add = h("button", { class: "btn help-add", type: "button", "data-keep": "help-add", "aria-expanded": "false", onclick: () => { s.menu = !s.menu; draw(); if (s.menu) $menu.querySelector("button")?.focus(); } }, svg(ICON.plus), h("span", null, "Add"));
const $menu = h("div", { class: "help-menu frame", role: "group", "aria-label": "Add something" });
const $tools = h("div", { class: "help-tools" }); // Dictate and Talk go here
const $compose = h("div", { class: "help-compose" });
const $send = h("button", { class: "btn go help-send", type: "submit", "data-keep": "help-send" });
const $pick = h("input", { type: "file", multiple: true, hidden: true, "aria-label": "Files", tabindex: "-1", onchange: () => { const list = [...$pick.files]; $pick.value = ""; files.addFiles(list); focusBox(); } });
const $foot = h("form", { class: "help-foot", onsubmit: (e) => { e.preventDefault(); submit(); } },
  $files, $ask, $chip, $menu, $compose, $note, h("p", { class: "hint help-limits" }, FILE_SAYS.limits), $pick);
$compose.append($box, $add, $tools, $send);
const $drop = h("div", { class: "help-drop", "aria-hidden": "true" }, svg(ICON.plus), h("span", null, "Drop files here"));
const $panel = h("aside", { class: "help-panel", "aria-labelledby": "help-title", hidden: true },
  h("header", { class: "help-head" }, $back, $title, $new, button("Close", () => close(), { class: "btn ghost small", "data-keep": "help-close" })), $body, $foot, $drop);
const $strip = h("section", { class: "help-strip", "aria-label": `${HELP_NAME}, folded`, hidden: true });
$help.append($top, $button, $panel, $strip, $live);

const say = (words) => { $live.textContent = ""; if (words) setTimeout(() => { $live.textContent = words; }, 60); };

function fit() {
  $box.style.height = "auto";
  $box.style.height = `${Math.min($box.scrollHeight + 2, 168)}px`;
}

function setDraft(text) { s.draft = $box.value = text; fit(); }

// On a phone the keyboard would jump up before anything was read, so the title gets the focus there.
function focusBox() {
  if (s.view === "talk" && !$foot.hidden && !touchScreen()) $box.focus({ preventScroll: true });
  else $title.focus({ preventScroll: true });
}

// Draws one part again. What had the focus gets it back, or the panel keeps it.
function redraw(el, ...children) {
  const had = el.contains(document.activeElement) && document.activeElement;
  const opened = [...el.querySelectorAll("details[open][data-keep]")].map((d) => d.dataset.keep);
  el.replaceChildren(...children.flat(9).filter(Boolean));
  for (const d of el.querySelectorAll("details[data-keep]")) if (opened.includes(d.dataset.keep)) d.open = true;
  if (!had || el.contains(document.activeElement)) return;
  const again = had.dataset?.keep && el.querySelector(`[data-keep="${CSS.escape(had.dataset.keep)}"]`);
  (again || (el === $strip && $strip.querySelector("button")) || $body).focus({ preventScroll: true });
}

// --------------------------------------------------------- on, off, open, folded

// The board says whether Help is on, with every answer.
export function turn(on) {
  if (!session.access) return;
  s.me = session.email;
  if (s.view === "signin") { Object.assign(s, { open: false, view: "talk", opener: "" }); drawFrame(); } // they are in now
  if (Boolean(on) === s.on) return;
  if (!on) { switchedOff(); return; }
  s.on = shell.help.on = true;
  if (s.saved && same(s.saved.me, s.me)) setDraft(s.saved.text);
  s.saved = null;
  drawFrame();
}

// Somebody switched Help off for everybody, maybe while this person was typing.
function switchedOff() {
  const { open: was, me } = s, text = s.draft.trim() || s.pending?.text || "", inside = $help.contains(document.activeElement);
  s.on = shell.help.on = false;
  drop();
  s.saved = text ? { me, text } : null;
  if (was) toast(HELP_SAYS.switchedOff(Boolean(text)));
  if (inside) document.getElementById("content")?.focus({ preventScroll: true });
}

// After signing in again: the question that was not sent, for the person who wrote it and nobody else.
export function comeBack() {
  const { me, text } = s.kept || {};
  s.kept = null;
  if (!text || !s.on || !same(me, s.me)) return;
  open();
  setDraft(text);
  drawFoot();
}

const same = (a, b) => String(a).toLowerCase() === String(b).toLowerCase();

// Without a board: ask for Help itself.
export async function wake() {
  const mine = seen;
  try {
    const data = await api("GET", "/api/assistant");
    if (mine === seen) turn(data.state === "on" || data.state === "not-ready");
  } catch { /* then there is no link */ }
}

export function open({ opener = "" } = {}) {
  if (!s.open) s.opener = opener;
  Object.assign(s, { about: null, plain: false });
  if (s.ready && s.draft === s.ready) setDraft(""); // written by the page for another subject
  s.ready = "";
  Object.assign(s, { open: true, folded: false, showing: null, view: "talk" });
  point("");
  drawFrame();
  shell.render(); // an open dialog is no longer the only thing that can be used
  draw();
  focusBox();
  load();
}

function close() {
  const { opener } = s;
  away();
  Object.assign(s, { open: false, folded: false, menu: false, showing: null, view: "talk", opener: "", leaving: null });
  files.closeEditor();
  point("");
  drawFrame();
  shell.render();
  (opener && document.querySelector(opener) || $button).focus({ preventScroll: true });
  if (document.activeElement === document.body) document.getElementById("content")?.focus({ preventScroll: true });
}

// Out of the way, with everything kept.
function fold(showing) {
  away();
  Object.assign(s, { folded: true, menu: false, showing });
  drawFrame();
  drawStrip();
  $strip.querySelector("button")?.focus({ preventScroll: true }); // what had the focus is hidden now
}

function unfold() {
  const { showing } = s;
  Object.assign(s, { folded: false, showing: null });
  point("");
  drawFrame();
  draw();
  const again = showing?.key && $body.querySelector(`[data-keep="${CSS.escape(showing.key)}"]`);
  if (again) again.focus(); else focusBox();
}

function drawFrame() {
  const shown = s.open && !s.folded;
  root.classList.toggle("has-help", s.on);
  root.classList.toggle("help-open", shown);
  root.classList.toggle("help-folded", s.open && s.folded);
  $button.hidden = !s.on || s.open;
  $button.setAttribute("aria-expanded", String(s.open));
  $panel.hidden = !shown;
  $strip.hidden = !(s.open && s.folded);
  $app.inert = shown && phone(); // the panel covers all of it
  shell.help.open = shown;
}

// Everything goes at sign-out. `ended`: the unsent question waits, in memory, for the same person.
export function reset({ ended = false } = {}) {
  const text = s.draft.trim() || s.pending?.text || "";
  s.kept = ended && text ? { me: s.me, text } : null;
  s.on = shell.help.on = false;
  s.me = "";
  s.saved = s.setting = null;
  drop();
}
export const kept = () => Boolean(s.kept);

function drop() {
  seen++;
  clearTimeout(timer);
  clearTimeout(retry);
  for (const part of added) part.reset?.();
  files.reset();
  failures.length = 0;
  for (const el of document.querySelectorAll("#toasts .asks")) el.remove();
  Object.assign(s, fresh());
  setDraft("");
  point("");
  $live.textContent = "";
  drawFrame();
  for (const el of [$body, $files, $chip, $ask, $strip]) el.replaceChildren();
}

window.matchMedia("(max-width: 860px)").addEventListener("change", drawFrame);
addEventListener("scroll", () => root.classList.toggle("scrolled", scrollY > 8), { passive: true });
// The part of the window above the keyboard: the panel of a phone fills just that.
function fitKeyboard() {
  const view = window.visualViewport;
  if (!view) return;
  $help.style.setProperty("--view-h", `${Math.round(view.height)}px`);
  $help.style.setProperty("--view-top", `${Math.round(view.offsetTop)}px`);
}
for (const what of ["resize", "scroll"]) window.visualViewport?.addEventListener(what, fitKeyboard);
fitKeyboard();
if ("ResizeObserver" in window) new ResizeObserver(() => root.style.setProperty("--strip-h", `${$strip.offsetHeight}px`)).observe($strip);

// ------------------------------------------------------------------- keys

// What is pressed in Help stays in Help: the page has its own Tab and Esc for its dialogs.
$help.addEventListener("keydown", (e) => {
  e.stopPropagation();
  if (e.key === "F6") { e.preventDefault(); toPage(); return; }
  if (e.key !== "Escape" || e.isComposing) return;
  e.preventDefault();
  if (files.editing()) files.closeEditor();
  else if (s.menu) { s.menu = false; draw(); $add.focus(); }
  else if (added.some((part) => part.escape?.())) return; // talking stops first
  else if (s.folded) unfold();
  else if (s.view === "kept" || s.view === "part") { s.view = "talk"; draw(); focusBox(); }
  else if (s.open) close();
});

const toPage = () => (document.querySelector(".drawer button, .drawer input") || document.getElementById("content"))?.focus();

addEventListener("keydown", (e) => {
  if (e.key !== "F6" || !s.open) return;
  e.preventDefault();
  if (s.folded) $strip.querySelector("button")?.focus(); else ($foot.hidden ? $title : $box).focus();
});

// ---------------------------------------------------------- talking to the server

let timer = null;

// Reads the conversation. `all`: from the start, not only from the last line on.
async function load({ all = true } = {}) {
  clearTimeout(timer);
  const mine = seen, first = !s.data, after = all ? "" : [...s.lines.keys()].at(-1) || "";
  let wait = 0;
  try {
    const data = await api("GET", `/api/assistant${after ? `?after=${encodeURIComponent(after)}` : ""}`);
    if (mine !== seen) return;
    if (after && !data.messages.some((m) => m.key === after)) { load(); return; } // cleared in another window
    const was = busy();
    if (!after) s.lines = new Map();
    for (const line of data.messages) s.lines.set(line.key, line);
    s.data = data;
    s.setting = data.state;
    s.loadError = "";
    if (data.state === "off" || data.state === "switched-off") { switchedOff(); shell.render(); return; }
    if (s.lost && data.messages.some((m) => m.ask === s.lost.ask)) arrived(s.lost); // the server had it all the time
    if (was && !data.busy) { const last = lines().at(-1); say(last?.role === "help" ? `${HELP_NAME} has answered.` : lineWords(last)); }
    for (const part of added) part.lines?.(lines());
    if (data.busy) wait = added.some((part) => part.active?.()) ? 500 : 1500;
    else if (s.lost && s.lost.looks-- > 0) wait = 2500;
  } catch (e) {
    if (e.signedOut || mine !== seen) return;
    s.loadError = e.status ? HELP_SAYS.failed : HELP_SAYS.offline;
    wait = 3000;
  }
  if (wait && s.open) timer = setTimeout(() => load({ all: false }), wait);
  draw();
  if (first && s.data && s.open && !s.folded && document.activeElement === $title) focusBox(); // the box was not there yet
}

let retry = null; // a question that waits for one of the three places

async function submit() {
  for (const part of added) await part.finish?.(); // what is being dictated belongs to it
  const text = $box.value.trim();
  if (busy() || s.pending) return;
  if (!works() || noMoney() || files.busy() || files.asking()) { drawFoot(); return; }
  if (!text && !files.any()) { $box.focus(); return; }
  if (text.length > limits().text) { setDraft(""); await files.addText(text); drawFoot(); return; }
  send({ text });
}

// Sends one question. It leaves the box only when the server has it, so nothing is lost.
// `done` and `fail` are for a spoken one: it was sent, or it never will be.
async function send({ text, spoken = false, language = "", again = null, done = null, fail = null, signal = null }) {
  if (s.pending) { fail?.(Object.assign(new Error("not sent"), { quiet: true })); return; } // pressed twice
  const mine = seen, before = s.unsent;
  forget();
  const about = aboutNow();
  const q = s.pending = { text, spoken, language, again, done, fail, signal, about, from: s.about, busy: true, note: "", confirm: null, names: again ? [] : files.along().map((c) => c.name) };
  draw({ down: true });
  const ids = again || (files.any() ? await files.ready() : []);
  if (mine !== seen || s.pending !== q) return;
  if (!ids) { letBe(); return; } // the card says what went wrong
  q.ids = ids;
  // The same question once more keeps its number: the server never answers it twice.
  q.ask = before && before.text === text && String(before.ids) === String(ids) ? before.ask : crypto.randomUUID();
  await post();
}

// The question is on the server: it leaves the box, with its own files. What was added since stays.
function arrived(q) {
  forget();
  if (!q.again) { files.letGo(q.ids); if ($box.value.trim() === q.text) setDraft(""); }
  if (s.about === q.from) Object.assign(s, { about: null, plain: false });
  else if (s.about && !$box.value.trim()) setDraft(s.ready = s.about.question); // something else was asked about since
}

// The question is not sent, and nothing is wrong.
function letBe() {
  const q = s.pending;
  s.pending = null;
  draw();
  q?.fail?.(Object.assign(new Error("not sent"), { quiet: true }));
}

async function post(confirm = false) {
  const mine = seen, q = s.pending;
  Object.assign(q, { busy: true, confirm: null });
  drawFoot();
  try {
    const { key } = await api("POST", "/api/assistant/messages", { ask: q.ask, text: q.text, files: q.ids, spoken: q.spoken, language: q.language, confirm, about: q.about,
      ...(q.about.error ? { recent: failures.map(({ at, ...failure }) => failure) } : {}) });
    if (mine !== seen) return;
    if (s.pending !== q) { // stopped while it was on its way; a newer typed question still waits for its own answer
      if (s.pending && !s.pending.spoken) stopServer(); else stop();
      return;
    }
    s.pending = null;
    q.done?.({ key });
    arrived(q);
    s.data = { ...s.data, busy: true };
    say(`${HELP_NAME} is thinking.`);
    await load({ all: false });
    draw({ down: true });
  } catch (e) {
    if (e.signedOut || mine !== seen || s.pending !== q) return;
    if (e.code === "queue") {
      Object.assign(q, { busy: false, note: HELP_SAYS.queue });
      retry = setTimeout(() => { if (s.pending === q) post(confirm); }, 3000);
    } else if (e.code === "confirm") Object.assign(q, { busy: false, confirm: e.usd });
    else {
      s.pending = null;
      q.fail?.(e);
      if (e.code === "budget") spent();
      else if (e.code === "answering") s.data = { ...s.data, busy: true };
      if (e.status === 400 && q.ids.length) files.sendAgain();
      s.trouble = e.code === "budget" ? "" : e.code === "answering" ? HELP_SAYS.answering : !e.status && !e.slow ? HELP_SAYS.offline : e.message;
      s.unsent = s.trouble && e.code !== "answering" && !q.signal ? q : null; // spoken words go back to the box
      if (!e.status) s.lost = Object.assign(q, { looks: 2 }); // maybe only the answer was lost
      if (!e.status || e.code === "budget" || e.code === "answering") load({ all: false });
      say(s.trouble || budgetWords());
    }
    draw({ down: true });
  }
}

const forget = () => { s.trouble = ""; s.unsent = s.lost = null; };

async function stop() {
  clearTimeout(retry);
  if (s.pending) { letBe(); focusBox(); if (!busy()) return; }
  await stopServer();
}

async function stopServer() {
  try { await api("POST", "/api/assistant/stop", {}); } catch (e) { report(e); }
  await load({ all: false });
}

async function newConversation() {
  if (busy() || s.pending) return;
  const mine = seen;
  try {
    await api("DELETE", "/api/assistant/messages");
    if (mine !== seen) return;
    for (const card of [...files.all()]) files.remove(card);
    Object.assign(s, { lines: new Map(), about: null, plain: false, view: "talk" });
    forget();
    say("New conversation.");
  } catch (e) { if (!e.signedOut) { s.trouble = e.code === "answering" ? HELP_SAYS.answering : e.message; } }
  draw();
  focusBox();
}

// ------------------------------------------------------------------- about

// From "Ask about this": the panel opens with a chip and a ready question. The person presses Send.
function ask(about, opener) {
  const failure = about.error && failures.findLast((f) => f.shown === about.error);
  const error = about.error ? { shown: about.error, server: "", method: "", path: "", status: 0, ref: "", ...failure } : null;
  if (error) delete error.at;
  const where = shell.where();
  open({ opener });
  const question = about.question || "What does this mean, and what should I do?";
  s.about = { ...where, question, item: about.item || where.item, place: about.place || "", ...(error ? { error } : {}), label: [where.label, about.label].filter(Boolean).join(", ") };
  s.plain = false;
  forget();
  if (!s.draft.trim()) setDraft(s.ready = question);
  draw();
  focusBox();
}

const NAME = /^[A-Za-z0-9_. -]{0,100}$/; // what the server takes for an id
const cut = (text) => String(text || "").slice(0, 500);

function aboutNow() {
  const { screen, item, tab, dialog, place = "", error } = s.plain ? { screen: shell.where().screen } : s.about || shell.where();
  const id = (value) => (NAME.test(value || "") ? value || "" : "");
  return { screen, item: id(item), tab: id(tab), dialog: id(dialog), place: id(place),
    ...(error ? { error: { ...error, shown: cut(error.shown), server: cut(error.server) } } : {}) };
}

function renderChip() {
  if (s.plain) return null;
  const { label, error } = s.about || shell.where();
  return h("span", { class: "help-chip" }, h("span", null, error ? `Looking at: ${label}. “${error.shown}”` : `Looking at: ${label}`),
    h("button", { type: "button", "aria-label": "Don't send where I am", "data-keep": "help-chip", onclick: () => { s.plain = true; s.about = null; drawFoot(); focusBox(); } }, svg(ICON.x)));
}

// The room was drawn again: another screen may be open now.
function follow() {
  if (!s.open || s.folded || s.view !== "talk") return;
  redraw($chip, renderChip());
  const { screen } = shell.where();
  if (!lines().length && screen !== s.asked) drawBody();
}

// ---------------------------------------------------------------- drawing

function draw({ down = false } = {}) {
  if (!s.open || s.folded) return;
  const talk = s.view === "talk";
  $title.textContent = { kept: "What is kept", signin: "Trouble signing in?", part: s.part?.title || "Guide" }[s.view] || HELP_NAME;
  $back.hidden = s.view !== "kept" && s.view !== "part";
  $new.hidden = !talk || !lines().length;
  $new.setAttribute("aria-disabled", String(busy() || Boolean(s.pending)));
  $foot.hidden = !works() || !(talk || added.some((part) => part.listening?.())); // the microphone is never on without its bar
  drawBody(down);
  drawFoot();
}

let drawn = "";
function drawBody(down = false) {
  s.asked = shell.where().screen;
  const now = JSON.stringify([s.view, lines(), s.pending, s.trouble, s.loadError, s.guide, s.part, s.data?.state, s.data?.problem, s.checking, busy(), noMoney(), s.leaving, s.asked, failures.length]);
  if (now === drawn && !down && $body.firstChild) return;
  const same = drawn.startsWith(`["${s.view}"`);
  drawn = now;
  const bottom = $body.scrollHeight - $body.scrollTop - $body.clientHeight < 48, top = $body.scrollTop;
  redraw($body, { kept: renderKept, part: renderPart, signin: renderSignIn, talk: renderTalk }[s.view]());
  $body.scrollTop = s.view === "talk" && (down || bottom || !same) ? $body.scrollHeight : same ? top : 0;
}

function renderTalk() {
  const { data } = s;
  if (!data) return s.loadError ? blocked(s.loadError, button("Try again", () => load(), { "data-keep": "help-retry" })) : h("div", { class: "bones", "aria-busy": "true" }, h("div", { class: "bone row" }), h("div", { class: "bone row" }), h("p", { class: "sr" }, "Loading…"));
  if (!works()) return renderNotReady(data);
  const all = lines();
  return [
    all.length || s.pending ? null : renderEmpty(),
    all.map((line, i) => renderLine(line, i === all.length - 1)),
    s.pending ? h("div", { class: "help-line person" }, h("div", { class: "help-said" }, s.pending.text, renderNames(s.pending.names.map((name) => ({ name }))))) : null,
    s.leaving ? renderLeaving() : null,
    s.trouble ? blocked(s.trouble, s.unsent ? button("Try again", tryAgain, { "data-keep": "help-again" }) : null) : null,
    s.loadError && !s.trouble ? blocked(s.loadError, button("Try again", () => load(), { "data-keep": "help-retry" })) : null,
    noMoney() ? blocked(budgetWords()) : null,
  ];
}

// The box may hold other words by now, and other files may be there: what is sent is what the person sees.
function tryAgain() {
  const q = s.unsent;
  if (q.again) { send(q); return; }
  if (!$box.value.trim()) setDraft(q.text);
  submit();
}

const QUESTIONS = {
  agents: ["How do I put an agent to work on a project?", "What can the agent change by itself?", "Can one agent look after two projects?"],
  cases: ["What does “Waiting for you” mean?", "Who hears about a new case?", "How do I have a case looked at again?"],
  alarms: ["How does an alarm find its project?", "What does “Not ours” do?", "Why did nobody get my alarm?"],
  setup: ["What is left to set up?", "What happens when I pause the agent?", "How do I connect ServiceNow, step by step?"],
  history: ["What is written to History?", "How long are changes kept?", "Who can use the crew room?"],
  start: ["Why doesn't my crew room open?", "Who can fix this?", "Do alarms still reach my team?"],
};

function renderEmpty() {
  const last = failures.findLast((f) => Date.now() - f.at < 5 * 60000);
  const ready = QUESTIONS[shell.where().screen] || QUESTIONS.agents;
  const choices = last
    ? [[`Ask about the last error: ${last.shown}`, () => ask({ error: last.shown }, s.opener)], ...ready.slice(0, 2).map(fill)]
    : ready.map(fill);
  return h("div", { class: "help-empty" }, h("p", { class: "help-who" }, HELP_SAYS.who),
    h("ul", null, choices.map(([label, run]) => h("li", null, h("button", { class: "help-choice", type: "button", onclick: run }, label)))),
    h("p", { class: "hint" }, HELP_SAYS.careful, " ", link("What is kept", () => { s.view = "kept"; draw(); $title.focus(); }, { "data-keep": "help-kept" })));
}
const fill = (question) => [question, () => { setDraft(question); drawFoot(); $box.focus(); }];

const renderNames = (list) => (list?.length ? h("ul", { class: "help-names" }, list.map((f) => h("li", null, f.name, f.gone ? h("span", null, " (no longer kept)") : null))) : null);

const lineWords = (line) => (line?.code === "not-ready" ? HELP_SAYS["model-access"] : line?.code === "budget" ? budgetWords() : HELP_SAYS[line?.code] || line?.text || HELP_SAYS.failed);

function renderLine(line, last) {
  if (line.role === "person") {
    return h("div", { class: "help-line person" }, h("div", { class: "help-said", dir: "auto" }, h("span", { class: "sr" }, "You: "), line.text, renderNames(line.files)),
      line.about ? h("p", { class: "help-of" }, `About: ${line.about}`) : null);
  }
  if (line.role === "system") {
    if (line.code === "budget" && last && noMoney()) return null; // said below, with the time
    const again = last && ["busy", "failed", "starting"].includes(line.code) && !noMoney() && !busy() && !s.pending;
    return h("div", { class: "help-line system" }, blocked(lineWords(line), again ? button("Try again", () => sendLast(), { "data-keep": "help-again" }) : null, last && line.code !== "stopped" && line.code !== "refused"));
  }
  const working = !line.done;
  const state = line.status === "looking" ? `Looking at ${line.looking}` : line.text ? "" : "Thinking";
  return h("div", { class: "help-line help" }, h("span", { class: "sr" }, `${HELP_NAME}: `),
    line.text ? h("div", { class: "help-answer" }, renderAnswer(line)) : null,
    working && state ? h("p", { class: "help-state" }, h("i"), h("i"), h("i"), h("span", null, state)) : null,
    line.cut ? h("div", { class: "help-cut" }, h("p", null, HELP_SAYS.cut), last && !busy() && !s.pending ? button("Go on", () => send({ text: "Go on.", again: [] }), { "data-keep": "help-go-on" }) : null) : null,
    line.sources?.length ? h("p", { class: "help-sources" }, "From the guide: ", line.sources.map((source, i) => [i ? ", " : "", link(source.title, () => openPart(source.id), { "data-keep": `${line.key}-${source.id}` })])) : null);
}

function sendLast() {
  const line = lines().findLast((l) => l.role === "person");
  if (line) send({ text: line.text, again: (line.files || []).filter((f) => !f.gone).map((f) => f.id) });
}

function renderAnswer(line) {
  const text = (line.done ? line.text : rules.withoutHalfMarker(line.text)).replace(/\s*\[\[guide:[^\]\n]*\]\]/g, ""); // the sources are listed below
  const steps = rules.stepsOf(text);
  const places = new Map((line.places || []).map((p) => [p.id, p]));
  let nth = 0;
  return rules.answerParts(text).map((part) => {
    if (part.admin) return forAdmin(part.admin);
    const nodes = renderMarkdownLite(part.text, { links: rules.onlyLinks(line.links) });
    for (const node of nodes) {
      const walk = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
      const texts = [];
      while (walk.nextNode()) if (walk.currentNode.data.includes("[[")) texts.push(walk.currentNode);
      for (const at of texts) {
        at.replaceWith(...at.data.split(/\s*\[\[([^\]\n]*)\]\]/).flatMap((piece, i) => {
          if (i % 2 === 0) return piece;
          const place = piece.startsWith("go:") && places.get(piece.slice(3));
          if (!place) return [];
          const key = `${line.key}-show-${nth++}`;
          return [" ", button("Show me", () => showMe(place, steps, key), { class: "btn small help-show", "data-keep": key, "aria-label": `Show me: ${place.label}` })];
        }));
      }
    }
    return nodes;
  });
}

const forAdmin = (text) => h("div", { class: "help-admin" }, h("div", null, h("strong", null, "For your admin"), button("Copy for your admin", () => copy(text), { "data-keep": "help-admin" })), h("div", null, renderMarkdownLite(text, { links: false })));

// Something Help can't do now: the sentence, the guide's own line about the error on the screen, and its parts.
function blocked(words, action = null, guide = true) {
  if (guide) readGuide();
  return h("div", { class: "help-blocked", role: "group" }, h("p", null, words), action, guide ? renderGuide() : null);
}

function renderNotReady(data) {
  const again = button(s.checking ? "Trying…" : "Try again", tryModel, { "data-keep": "help-retry", "aria-disabled": s.checking ? "true" : null });
  return blocked(HELP_SAYS[data.problem] || HELP_SAYS["model-access"], data.problem === "starting" ? again : [forAdmin(helpForAdmin(data.model)), again]);
}

// Asks AWS once more, with one very small question. Without it the crew room would believe the old answer for 15 minutes.
async function tryModel() {
  if (s.checking) return;
  const mine = seen;
  s.checking = true;
  draw();
  try { await api("POST", "/api/assistant/check", {}); } catch (e) { if (!e.signedOut && mine === seen && e.code !== "budget") s.loadError = e.message; }
  if (mine !== seen) return;
  s.checking = false;
  await load();
  if (works()) focusBox();
}

function budgetWords() {
  const { limitUsd, resetsAt } = s.data?.budget || {};
  return HELP_SAYS.budget(limitUsd, new Date(resetsAt).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }));
}

function drawFoot() {
  if (!s.open || s.folded || $foot.hidden) return;
  const q = s.pending, going = busy() || Boolean(q && !q.confirm), limit = s.data?.budget?.limitUsd;
  redraw($files, files.render());
  redraw($ask, q?.confirm ? [h("p", null, HELP_SAYS.confirm(Number(q.confirm).toFixed(2), limit)), h("div", { class: "button-row" },
    button("Send it", () => post(true), { class: "btn go small", "data-keep": "help-confirm" }), button("Don't send", () => { letBe(); focusBox(); }, { "data-keep": "help-dont" }))] : null);
  $ask.hidden = !q?.confirm;
  redraw($chip, renderChip());
  $add.setAttribute("aria-expanded", String(s.menu));
  $menu.hidden = !s.menu;
  $foot.classList.toggle("choosing", s.menu);
  if (s.menu) redraw($menu, renderMenu());
  const off = !going && (noMoney() || files.busy() || files.asking() || (!s.draft.trim() && !files.any() && !added.some((part) => part.writing?.())));
  $send.setAttribute("aria-disabled", String(off));
  $send.classList.toggle("stop", going);
  $send.type = going ? "button" : "submit";
  $send.onclick = going ? (e) => { e.preventDefault(); stop(); } : null; // stopping makes it Send again, before the press is over
  if ($send.textContent !== (going ? "Stop" : "Send")) $send.replaceChildren(going ? "Stop" : "Send");
  $foot.classList.toggle("filled", Boolean(s.draft.trim()) || files.any());
  $foot.classList.toggle("going", going);
  const words = q?.note || (files.asking() ? "Answer the question on the file first." : files.busy() ? "Wait for your files, then send." : q?.busy ? "Sending" : noMoney() ? "" : rules.moneyLeft(s.data?.budget, HELP_SAYS));
  if ($note.textContent !== words) $note.textContent = words;
  for (const part of added) part.drawn?.({ filled: Boolean(s.draft.trim()) || files.any(), going, spent: noMoney() });
  fit(); // other buttons leave it another width
}

function renderMenu() {
  const done = (run) => () => { s.menu = false; draw(); run(); };
  return [
    h("p", { class: "help-menu-limits" }, FILE_SAYS.limits),
    button("Choose files", done(() => $pick.click()), { "data-keep": "menu-files" }),
    files.canTakeScreen() ? button("Take a picture of my screen", done(files.takeScreen), { "data-keep": "menu-screen" })
      : h("p", { class: "hint" }, HELP_SAYS.noScreen),
    files.canTakeScreen() && wide() ? null : button(`Hide ${HELP_NAME}`, done(() => fold({ words: files.canTakeScreen() ? `${HELP_NAME} is folded.` : HELP_SAYS.hidden, steps: [], at: -1 })), { "data-keep": "menu-hide" }),
    h("p", { class: "hint" }, HELP_SAYS.noPicture),
    h("p", { class: "hint" }, FILE_SAYS.works, h("br"), FILE_SAYS.refused),
  ];
}

const KEPT = [
  ["Who answers", (d) => `${d?.model || "Claude"}, on Amazon Bedrock in your company's own AWS account. Your crew room runs in the AWS Region ${config.region || "your company chose"}. AWS may process a question in other Regions of the same part of the world, and anywhere only if your admin allowed that. Your admin's guide lists the Regions.`],
  ["What is sent", () => "Your question, your files, which screen is open, and what this app knows about your setup, alarms and cases. If you ask about an error: its sentence and the last failed requests. Never what is typed in a form."],
  ["How long", () => "The conversation is only yours and is shown for 30 days. Files can be used for 24 hours and are usually deleted within two days. Remove and New conversation delete them at once."],
  ["Who else could read it", () => "Nobody on your team sees it here. An AWS administrator can bring back deleted text, not files, for 35 days, and has a copy if your company turned on logging in Amazon Bedrock."],
  ["Passwords and keys", () => "Common forms of passwords and keys are taken out of text, not all of them, and never out of pictures, PDF, Word or Excel files. Cover them in the picture, or take them out of the file, first."],
];
const renderKept = () => h("dl", { class: "help-kept" }, KEPT.map(([head, text]) => h("div", null, h("dt", null, head), h("dd", null, text(s.data)))));

// ------------------------------------------------------------------- guide

async function readGuide() {
  if (s.guide || !session.access) return;
  const mine = seen;
  s.guide = { parts: [], errors: [] };
  try {
    const guide = await api("GET", "/api/assistant/guide");
    if (mine !== seen) return;
    s.guide = guide;
    draw();
  } catch { if (mine === seen) s.guide = null; }
}

// The error to look up: the one asked about, or what the page shows, or the last request that failed.
const errorNow = () => s.about?.error?.shown || s.unsent?.about.error?.shown || $app.querySelector(".error-text:not([hidden]), .banner.bad")?.textContent || failures.at(-1)?.shown || "";

function renderGuide() {
  if (!s.guide?.parts?.length) return null;
  const row = rules.rowFor(s.guide.errors, errorNow());
  return h("div", { class: "help-guide" },
    row ? h("div", { class: "help-row" }, h("strong", null, "From the guide"), guideText(row.means), guideText(row.do)) : null,
    h("details", { "data-keep": "help-parts" }, h("summary", null, "Open the guide"),
      h("ul", null, s.guide.parts.map((part) => h("li", null, link(part.title, () => openPart(part.id), { "data-keep": `part-${part.id}` }))))));
}

async function openPart(id) {
  const mine = seen;
  Object.assign(s, { view: "part", part: { id, title: "Guide", markdown: "" } });
  draw();
  $title.focus();
  try {
    const part = await api("GET", `/api/assistant/guide/${encodeURIComponent(id)}`);
    if (mine !== seen || s.part?.id !== id) return;
    s.part = { id, ...part };
  } catch (e) {
    if (e.signedOut || mine !== seen || s.part?.id !== id) return;
    s.part = { id, title: "Guide", error: HELP_SAYS.noGuide };
  }
  draw();
}

// A wide table does not fit here: every row becomes a small block, its first column on top.
const guideText = (markdown) => rules.guideBlocks(markdown).map((block) => (block.text !== undefined ? renderMarkdownLite(block.text)
  : h("dl", { class: "help-table" }, block.rows.map(([first, ...rest]) => h("div", null, h("dt", null, renderMarkdownLite(first)), rest.map((cell, i) => (cell ? h("dd", null, rest.length > 1 ? h("span", { class: "label" }, block.head[i + 1]) : null, renderMarkdownLite(cell)) : null)))))));

function renderPart() {
  const { part } = s;
  if (part.error) return h("p", null, part.error);
  return part.markdown ? h("div", { class: "help-part prose" }, guideText(part.markdown)) : h("div", { class: "bones", "aria-busy": "true" }, h("div", { class: "bone row" }), h("div", { class: "bone row" }));
}

// Before anybody is signed in: a fixed text from the guide. No model, and also there while Help is off.
let signInText = "";
export async function openSignIn() {
  Object.assign(s, { open: true, folded: false, view: "signin", opener: ".trouble" });
  drawFrame();
  draw();
  $title.focus();
  if (signInText) return;
  try {
    const answer = await fetch("/sign-in-help.md");
    const text = await answer.text();
    // The server answers an address it does not know with the page itself.
    signInText = answer.ok && !/^\s*</.test(text) ? text : "";
  } catch { signInText = ""; }
  s.part = { signin: signInText || HELP_SAYS.noGuide };
  draw();
}
const renderSignIn = () => (signInText || s.part?.signin ? h("div", { class: "help-part prose" }, guideText(signInText || s.part.signin)) : h("div", { class: "bones", "aria-busy": "true" }, h("div", { class: "bone row" })));

// ----------------------------------------------------------------- show me

// The outline is a rule in the style sheet, so it stays when the room is drawn again.
let rule = null;
function point(id) {
  const [sheet] = document.styleSheets;
  if (rule) { const at = [...sheet.cssRules].indexOf(rule); if (at >= 0) sheet.deleteRule(at); rule = null; }
  if (id) rule = sheet.cssRules[sheet.insertRule(`[data-place="${CSS.escape(id)}"] { outline: 4px solid var(--ink) !important; outline-offset: 3px !important; box-shadow: 0 0 0 12px rgb(17 17 17 / 0.12) !important; }`, sheet.cssRules.length)];
}
// Until the person does something on the page, by mouse, finger or keyboard.
document.addEventListener("click", (e) => { if (rule && !$help.contains(e.target)) point(""); }, true);
$panel.addEventListener("pointerdown", () => point(""));

const placeOn = (id) => [...document.querySelectorAll(`[data-place="${CSS.escape(id)}"]`)].find((el) => el.getClientRects().length);

// Text typed in a dialog, and a secret that is shown only once, are gone when it closes.
const unsaved = () => {
  const dialog = $app.querySelector(".drawer");
  return Boolean(dialog && (dialog.querySelector(".copy-secret") || [...dialog.querySelectorAll("textarea, input:not([type=checkbox], [type=radio], [type=search])")].some((el) => el.value.trim())));
};

function showMe(place, steps, key, at = steps.findIndex((step) => step.place === place.id)) {
  const inDialog = placeOn(place.id)?.closest(".drawer");
  if (!inDialog && unsaved()) { s.leaving = { place, steps, key, at }; draw({ down: true }); $body.querySelector('[data-keep="help-leave"]')?.focus(); return; }
  s.leaving = null;
  s.showing = { place, steps, at, key };
  if (!wide()) fold(s.showing); else draw();
  goTo(place, Boolean(inDialog));
}

const renderLeaving = () => h("div", { class: "help-ask" }, h("p", null, HELP_SAYS.leave), h("div", { class: "button-row" },
  button("Show me anyway", () => { const { place, steps, key, at } = s.leaving; shell.closeDialogs({ drop: true }); showMe(place, steps, key, at); }, { "data-keep": "help-leave" }),
  button("Stay here", () => { s.leaving = null; draw(); focusBox(); })));

let looking = 0;
async function goTo(place, inDialog) {
  const mine = ++looking;
  if (!inDialog) shell.closeDialogs({ drop: true });
  const here = location.hash.slice(1) || "agents";
  // A case or an agent that is open already may hold what is looked for.
  if (here !== place.hash && !placeOn(place.id)) location.hash = place.hash;
  point(place.id);
  for (let tries = 0; tries < 40; tries++) {
    const el = placeOn(place.id);
    if (el) { await clear(el); return; }
    await new Promise((done) => { setTimeout(done, 100); });
    if (mine !== looking || !s.open) return;
  }
  const words = HELP_SAYS.notDrawn(place.label);
  say(words);
  if (s.folded && s.showing) { s.showing.words = words; drawStrip(); } else { $note.textContent = words; }
}

// Scrolls until the whole target stands free of the bar at the top and the strip at the bottom.
async function clear(el) {
  await new Promise((done) => { requestAnimationFrame(() => requestAnimationFrame(done)); });
  const at = document.contains(el) ? el : placeOn(el.dataset.place);
  if (!at) return;
  at.scrollIntoView({ block: "center" });
  const box = at.getBoundingClientRect();
  const top = (phone() ? 68 : (document.querySelector(".hud")?.offsetHeight || 0)) + 16, bottom = innerHeight - (s.folded ? $strip.offsetHeight : 0) - 16;
  if (box.top < top || box.height > bottom - top) scrollBy(0, box.top - top);
  else if (box.bottom > bottom) scrollBy(0, box.bottom - bottom);
  if (at.matches("button, a, input")) at.focus({ preventScroll: true });
}

function drawStrip() {
  const { steps = [], at = -1, words = "", place } = s.showing || {};
  const step = steps[at], next = steps[at + 1];
  redraw($strip, h("p", { role: "status" }, step ? [h("b", null, `${at + 1}. `), step.text] : words || (place ? `Look for: ${place.label}` : `${HELP_NAME} is folded.`), step && words ? h("span", { class: "hint" }, ` ${words}`) : null),
    h("div", { class: "button-row" },
      next ? button("Next step", nextStep, { class: "btn go small", "data-keep": "strip-next" }) : null,
      button(`Back to ${HELP_NAME}`, unfold, { "data-keep": "strip-back" })));
}

function nextStep() {
  const showing = s.showing, at = showing.at + 1;
  const step = showing.steps[at];
  const place = step.place && lines().flatMap((l) => l.places || []).find((p) => p.id === step.place);
  const inDialog = Boolean(place && placeOn(place.id)?.closest(".drawer"));
  if (place && !inDialog && unsaved()) { unfold(); showMe(place, showing.steps, showing.key, at); return; } // it asks first
  point("");
  Object.assign(showing, { at, words: "", place });
  drawStrip();
  if (place) goTo(place, inDialog);
}

// ------------------------------------------------------------ paste and drop

$help.addEventListener("paste", (e) => {
  if ($foot.hidden || s.view !== "talk") return;
  const list = files.pasted(e);
  const text = e.clipboardData?.getData("text/plain") || "";
  if (list) { e.preventDefault(); files.addFiles(list); }
  else if (e.target === $box && text.length > limits().text) { e.preventDefault(); files.addText(text); }
});

// One sign while a file is dragged over the window: a frame over the panel, or the button grown into the same.
let dragging = null;
const overHelp = (e) => $drop.contains(e.target) || $panel.contains(e.target) || $button.contains(e.target);
const canDrop = () => s.on && !s.folded && (!s.open || (s.view === "talk" && works()));

function dragSign(e) {
  if (!s.on || !files.hasFiles(e)) return;
  e.preventDefault(); // otherwise the browser would open the file instead of this page
  const over = canDrop() && overHelp(e);
  e.dataTransfer.dropEffect = over ? "copy" : "none";
  root.classList.toggle("help-dragging", canDrop());
  root.classList.toggle("help-over", over);
  clearTimeout(dragging);
  dragging = setTimeout(endDrag, 1500); // the browser says nothing when the file is let go outside
}
function endDrag() { clearTimeout(dragging); root.classList.remove("help-dragging", "help-over"); }

addEventListener("dragenter", dragSign);
addEventListener("dragover", dragSign);
addEventListener("dragleave", (e) => { if (!e.relatedTarget) endDrag(); });
addEventListener("drop", (e) => {
  if (!s.on || !files.hasFiles(e)) return;
  e.preventDefault();
  const list = canDrop() && overHelp(e) ? files.dropped(e) : [];
  endDrag();
  if (!list.length) return;
  if (!s.open) open({ opener: '[data-keep="help"]' });
  files.addFiles(list);
});

files.setUp({ changed: () => { s.menu = false; if (s.trouble && files.all().length === 0) forget(); draw(); }, removed, say, limits });

// A file was taken away while its question waits: it goes without it.
function removed(id) {
  const q = s.pending;
  if (!q?.ids?.includes(id)) return;
  q.ids = q.ids.filter((x) => x !== id);
  q.names = files.all().filter((c) => q.ids.includes(c.id)).map((c) => c.name);
  if (!q.ids.length && !q.text) { clearTimeout(retry); letBe(); }
}

// ------------------------------------------------------------------- setup

// The Setup screen asks once: may the switch be shown? Not when an admin has left Help off.
async function look() {
  const mine = seen;
  s.setting = "off";
  try {
    const { state } = await api("GET", "/api/assistant");
    if (mine !== seen) return;
    s.setting = state;
    shell.render();
  } catch { /* the line on the screen says how it is */ }
}

export function renderSwitch() {
  if (!s.setting) look();
  if (s.setting === "off") return null;
  return h("label", { class: "switch help-switch" },
    h("input", { type: "checkbox", checked: s.setting !== "switched-off", "aria-disabled": s.switching ? "true" : null, "data-keep": "help-switch", onchange: (e) => { if (s.switching) shell.render(); else setSwitch(e.target.checked); } }),
    h("span", null, `${HELP_NAME} for everybody`));
}

async function setSwitch(on) {
  const mine = seen;
  s.switching = true;
  try {
    const now = await api("PUT", "/api/assistant/switch", { on });
    if (mine !== seen) return;
    shell.changes++;
    const state = now.on ? "on" : "switched-off";
    if (shell.state.board) shell.state.board.help = now.on;
    turn(now.on);
    s.setting = state;
  } catch (e) { report(e); }
  s.switching = false;
  shell.render();
}

// ------------------------------------------------------------ for help_talk.js

const added = [];
// Another module's part of the panel. Nodes: tools (beside the box), above and under (the box). What help.js tells it:
// drawn({filled, going, spent}), lines(messages), away() (the panel closes or folds), reset() (signing out). What it
// asks: active() reads the conversation more often, listening() keeps the foot in every view, writing() (words are on their way to the box), finish() waits for them,
// escape() is true when it used the key.
export function addPart(part) {
  added.push(part);
  if (part.tools) $tools.append(part.tools);
  if (part.above) $compose.before(part.above);
  if (part.under) $compose.after(part.under);
}
function away() { for (const part of added) part.away?.(); }

const pause = (ms) => new Promise((done) => { setTimeout(done, ms); });
async function untilFree(signal) { for (let i = 0; busy() && !signal?.aborted && i < 150; i++) await pause(200); }

// A spoken question. `signal`: the person went on talking, so it need not be sent any more.
export async function askAloud({ text, language, signal }) {
  await untilFree(signal);
  return new Promise((done, fail) => {
    if (signal.aborted) { fail(new Error("not needed")); return; }
    signal.addEventListener("abort", () => { if (s.pending?.signal === signal) { clearTimeout(retry); letBe(); } });
    send({ text, spoken: true, language, done, fail, signal });
  });
}

// Stops the answer, and waits until the next question can be sent.
export async function stopAnswer() {
  if (!busy()) return;
  await stop();
  await untilFree();
}

export const panel = {
  box: $box, foot: $foot, data: () => s.data, focus: focusBox,
  changed: () => draw(),
  setDraft: (text) => { setDraft(text); drawFoot(); },
  spent() { spent(); draw({ down: true }); load({ all: false }); },
};

Object.assign(shell.help, { ask, follow, show: () => open() });
drawFrame(); // nothing to see until the board says Help is on
