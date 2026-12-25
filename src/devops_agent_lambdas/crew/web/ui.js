// What every screen shares: the API call, notices, dialogs, times, and one way to load,
// wait, fail and refresh.

import * as fx from "./fx.js";
import { ClickSounds } from "./clicks.js";
import { h } from "./dom.js";
import { agentSprite } from "./sprite.js";
import { plain } from "./copy.js";
import { ago, ms } from "./rules.js";
import { callApi, session } from "./auth.js";

// app.js fills these in: the screens draw through them and never import app.js.
export const shell = {
  state: null,         // the room's state; state.board is the last board
  render() {},         // draws the room again
  refreshBoard() {},   // asks for the board now instead of at the next tick
  changes: 0,          // goes up when an answer changed the board, so an older board is dropped
  signedOut() {},      // back to sign in, with the error that caused it
  where: () => ({ screen: "start", item: "", tab: "", dialog: "", label: "" }), // what is open, for Help
  closeDialogs() {},   // closes every dialog; `drop`: also what was typed in it
  help: { on: false, open: false, ask() {}, follow() {} }, // help.js fills this in while Help is on
  addProject() {},     // opens "Add a project"; (then) runs once one was added and the dialog closed
  addAgent() {},       // a new agent for a project, everything filled in: (repo, id of one that waits)
  startAgent() {},     // tries again to start this agent
  openAgent() {},      // the agent's own panel
};

export const go = (path) => { location.hash = path; };

// ------------------------------------------------------------------- API

// The last failed requests, newest last: kept only in memory, for a question about an error.
export const failures = [];

// What Help sends by itself: nobody pressed anything for it.
const UNASKED = /^\/api\/assistant\/(files|listen|clean|speech)/;

export async function api(method, path, body, more) {
  const mine = session.refresh;
  try {
    return await callApi(method, path, body, more);
  } catch (e) {
    if (e.signedOut && session.access && session.refresh === mine) shell.signedOut(e); // once, and never for somebody who signed in since
    const server = e.status ? e.message : "";
    if (e.status) e.message = plain(e.message);
    if (method !== "GET" && !e.signedOut && !UNASKED.test(path)) ClickSounds.fail();
    if (!e.signedOut && !e.slow && !path.startsWith("/api/assistant")) {
      failures.push({ at: Date.now(), shown: e.message, server, method, path: path.split("?")[0], status: e.status || 0, ref: e.ref || "" });
      failures.splice(0, failures.length - 10);
    }
    throw e;
  }
}

// "Ask about this", next to something that went wrong or is still to do. Nothing while Help is off.
// about: {error: the sentence on the screen, question, place, item, label}. It opens Help; the person presses Send.
export function askAbout(about) {
  if (!shell.help.on) return null;
  const key = ["ask", about.item, about.place, about.error || about.question].filter(Boolean).join("-").slice(0, 120);
  return h("button", { class: "link-btn ask-help", type: "button", "data-keep": key, "aria-haspopup": "dialog",
    onclick: (e) => { e.preventDefault(); shell.help.ask(about, `[data-keep="${CSS.escape(key)}"]`); } }, "Ask about this");
}

// The page behind an open dialog cannot be used, but Help can: then the dialog is not the only thing there.
export const modal = () => (shell.help.open ? null : "true");

// ----------------------------------------------------------------- notices

const $toasts = document.getElementById("toasts");

// `about`: what to ask Help. A notice with that link stays until it is closed or newer ones push it out.
export function toast(text, kind = "", action = null, time = 0, about = null) {
  const ask = about && askAbout(about);
  const face = agentSprite({ size: 28, eyes: kind === "bad" ? "dizzy" : kind === "good" ? "happy" : "square", motion: kind === "good" ? "cheer" : "" });
  const el = h("div", { class: `toast ${kind}`, role: kind === "bad" ? "alert" : null }, face, h("span", null, text),
    ask,
    action ? h("button", { class: "btn small", type: "button", onclick: () => { action.run(); el.remove(); } }, action.label) : null,
    ask ? h("button", { class: "btn ghost small", type: "button", onclick: () => el.remove() }, "Close") : null);
  if (ask) { el.classList.add("asks"); ask.addEventListener("click", () => el.remove()); }
  $toasts.append(el);
  // At most three at once; routine news makes room first, so an error stays readable.
  while ($toasts.children.length > 3) ([...$toasts.children].find((t) => !t.classList.contains("bad") && !t.querySelector("button")) || $toasts.firstElementChild).remove();
  if (!ask) setTimeout(() => {
    if (!el.isConnected) return;
    if (fx.still()) { el.remove(); return; }
    el.classList.add("out");
    el.addEventListener("animationend", () => el.remove(), { once: true });
    setTimeout(() => el.remove(), 600);
  }, time || (kind === "bad" ? 9000 : 4500));
  return el;
}

// Tells the person what went wrong with something they did, unless signing in again already does.
export function report(e, prefix = "") {
  if (e.signedOut) return;
  if (!e.slow) ClickSounds.fail();
  toast(prefix + e.message, e.slow ? "" : "bad", null, 0, e.slow ? null : { error: e.message });
}

// One shape for every empty or failed state: a faded agent, one sentence, one action.
export function stateCard({ title, text, action, eyes = "hollow", wide = false, tone = "" }) {
  return h("div", { class: `empty-state ${wide ? "wide" : ""} ${tone}`, role: tone === "bad" ? "alert" : null },
    agentSprite({ size: 64, eyes, ghost: true }),
    h("h3", null, title), text ? h("p", null, text) : null, action);
}

export const touchScreen = () => matchMedia("(pointer: coarse)").matches;
// Where a channel's link is in Slack. A phone has no right click.
export const slackLinkHint = () => (touchScreen()
  ? "This is easiest on a computer: in Slack, right-click the channel, then Copy, then Copy link. You can open the crew room there and go on."
  : "In Slack, right-click the channel, then Copy, then Copy link.");

export const banner = (tone, ...children) => h("div", { class: `banner ${tone}`, role: tone === "bad" ? "alert" : "note" }, children);

// The dimmed room around a dialog: pressing it closes the dialog. The press must start there
// too, so selecting text and letting go outside doesn't close it.
export function drawerBack(close, dialog) {
  let pressed = false;
  return h("div", { class: "drawer-back", onpointerdown: (e) => { pressed = e.target === e.currentTarget; },
    onclick: (e) => { if (pressed && e.target === e.currentTarget) close(); } }, dialog);
}

export async function copy(text) {
  try {
    await navigator.clipboard.writeText(text);
    toast("Copied", "good");
    return true;
  } catch { ClickSounds.fail(); toast("That couldn't be copied. Select the text and copy it yourself.", "bad"); }
  return false;
}

export function copyRow(text, label, kind = "") {
  return h("div", { class: "copy-row" }, h("code", { class: "command" }, text),
    h("button", { class: `btn small ${kind}`, type: "button", "aria-label": label, "data-keep": `copy-${label}`, onclick: () => copy(text) }, "Copy"));
}

// A button that is busy while its request runs keeps its place and says so.
export function busyButton({ busy = false, label, busyLabel = label, kind = "", ...attrs }) {
  return h("button", { type: "button", ...attrs, class: `btn ${kind} ${busy ? "loading" : ""}`, "aria-disabled": busy || attrs["aria-disabled"] ? "true" : null },
    busy ? busyLabel : label);
}

// Told to a screen reader, not shown. The place is outside the room, which is drawn anew each time.
export function say(text) {
  const el = document.getElementById("say");
  if (el) el.textContent = text;
}

export const focusOn = (selector, options) => document.querySelector(selector)?.focus(options);

// When what had the focus is gone: the first of these places that is there and can be used.
function focusFirst(places, options) {
  if (document.activeElement === document.body) places.map((at) => document.querySelector(at)).find((el) => el && !el.disabled)?.focus(options);
}
export const keepFocus = (...places) => focusFirst(places);
// The same, and the page stays where it is.
export const keepFocusHere = (...places) => focusFirst(places, { preventScroll: true });

// ------------------------------------------------------------------- times

const full = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

export function when(at) {
  const time = ms(at);
  return time ? h("time", { datetime: new Date(time).toISOString(), title: full.format(time), dataset: { at: time } }, ago(time)) : null;
}

export const exactly = (at) => (ms(at) ? h("time", { datetime: new Date(ms(at)).toISOString() }, full.format(ms(at))) : null);

// "3 min ago" stays true while nothing else on the page changes.
export function refreshTimes() {
  for (const el of document.querySelectorAll("time[data-at]")) {
    const text = ago(Number(el.dataset.at));
    if (el.textContent !== text) el.textContent = text;
  }
}

// ------------------------------------------------------- loading and refreshing

// What one screen shows: its data, or why there is none yet.
export const box = () => ({ data: null, error: "", seq: 0 });

// Fills a box. Only the newest request counts, so a slow old answer never replaces a newer one.
// `quiet`: a refresh, drawn only when something changed.
export async function load(b, get, { quiet = false } = {}) {
  const seq = ++b.seq;
  if (!quiet) { b.error = ""; shell.render(); }
  const before = JSON.stringify([b.data, b.error]);
  let data = b.data, error = "";
  try { data = await get(); } catch (e) {
    if (e.signedOut) return;
    error = e.message;
  }
  if (seq !== b.seq) return;
  Object.assign(b, { data, error });
  if (!quiet || JSON.stringify([data, error]) !== before) shell.render();
}

// An answer to something the person did: it is newer than any refresh still on its way.
export function put(b, data) { b.seq++; Object.assign(b, { data, error: "" }); }

export function clear(b) { b.seq++; Object.assign(b, { data: null, error: "" }); }

const bones = (n) => h("div", { class: "bones", "aria-busy": "true" },
  Array.from({ length: n }, () => h("div", { class: "bone row" })), h("p", { class: "sr", role: "status" }, "Loading…"));

// Draws a box: waiting, failed, or its data with a note when the last refresh did not work.
// `retry` returns the promise of its load.
export function show(b, retry, draw, { rows = 4 } = {}) {
  if (!b.data) {
    return b.error
      ? stateCard({ wide: true, tone: "bad", eyes: "dizzy", title: "We couldn't load this", text: b.error,
          action: [h("button", { class: "btn go", type: "button", "data-keep": "retry",
            onclick: async () => { await retry(); keepFocus('[data-keep="retry"]', ".drawer header button", "#content h2"); } }, "Try again"), askAbout({ error: b.error })] })
      : bones(rows);
  }
  return [b.error ? h("p", { class: "error-text", role: "status" }, `This may be out of date. ${b.error}`) : null, draw(b.data)];
}
