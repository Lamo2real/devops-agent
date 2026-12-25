// Setup: one numbered path until everything works, then what is connected. The server says what is
// done; path.js draws the path, guide.js the way to a channel, connected.js the cards. The switches for
// Help and for pausing the agent are here, too.

import { ClickSounds } from "./clicks.js";
import { h } from "./dom.js";
import { session } from "./auth.js";
import * as rules from "./rules.js";
import * as path from "./path.js";
import * as guide from "./guide.js";
import * as connected from "./connected.js";
import * as servicenow from "./servicenow.js";
import * as jira from "./jira.js";
import * as tools from "./tools.js";
import * as accounts from "./accounts.js";
import * as channels from "./channels.js";
import { HELP_NAME, HELP_SAYS } from "./copy.js";
import * as getapp from "./getapp.js";
import * as help from "./help.js";
import { api, box, busyButton, clear, drawerBack, focusOn, go, load, modal, put, report, say, shell, show, toast, when } from "./ui.js";

const look = box(); // {readyAt, current, steps, help}
// opened: a step a person opened, instead of the one that is next. was: the step on screen after the last
// look, and its state. again: "Go through the steps again", for this visit. until: how long to keep looking.
const NEW = { sub: "", opened: "", was: null, again: false, ready: false, until: 0, asking: false, busy: false, checking: false };
const s = { ...NEW };

const get = (fresh) => async () => {
  // Only the list of accounts asks AWS whether an admin has linked one meanwhile.
  if (fresh && step("accounts")?.state === "waiting") await accounts.refresh();
  const [setup] = await Promise.all([api("GET", `/api/setup${fresh ? "?fresh=1" : ""}`), channels.refresh()]);
  return setup;
};

const step = (id) => look.data?.steps.find((x) => x.id === id);
// A guide that was begun keeps its step open, also when the step is done meanwhile.
const inGuide = () => guide.started() && (!s.opened || s.opened === "messages");
// The one open step.
const openId = () => (inGuide() ? "messages" : s.opened || (look.data?.readyAt ? "" : rules.openStep(look.data?.steps || [])));
const showsCards = () => Boolean(look.data?.readyAt) && !s.again && !openId();

// Steps with a page of their own: #setup/<step id>.
const PAGES = { servicenow, jira, tools, accounts };

export function open(sub) {
  if (s.sub !== sub) PAGES[s.sub]?.leave?.();
  s.sub = Object.hasOwn(PAGES, sub) ? sub : "";
  s.opened = s.sub ? "" : path.isStep(sub) ? sub : "";
  Object.assign(s, { was: null, again: false });
  if (s.opened !== "messages" && look.data?.readyAt) guide.reset();
  if (s.sub) PAGES[s.sub].open();
  else check({ quiet: Boolean(look.data) });
}
export function leave() { PAGES[s.sub]?.leave?.(); Object.assign(s, { again: false, ready: false, until: 0, opened: "", was: null }); guide.reset(); clearTimeout(timer); }
export const refresh = () => (s.sub ? PAGES[s.sub].refresh() : check());
export const title = () => (s.sub ? path.titleOf(s.sub) : "Setup");
export function reset() { clearTimeout(timer); Object.assign(s, NEW); guide.reset(); clear(look); for (const page of Object.values(PAGES)) page.reset(); }

// ------------------------------------------------------------- looking again

let timer = null;
const here = () => shell.state?.view === "setup" && !s.sub;

async function check({ fresh = false, quiet = true } = {}) {
  await load(look, get(fresh), { quiet });
  if (here() && look.data) settle();
}

// After a look: the step on screen may be done now. Then the next one opens, and people are told.
function settle() {
  const { was } = s;
  if (!inGuide() && s.opened && was?.id === s.opened && was.state !== "done" && step(s.opened)?.state === "done") s.opened = "";
  const id = openId(), now = { id, state: step(id)?.state, readyAt: was?.id === id ? was.readyAt : look.data.readyAt };
  s.was = now;
  if (was && was.id !== id && step(was.id)?.state === "done" && was.state !== undefined) {
    const finished = !was.readyAt && now.readyAt;
    if (finished) s.ready = true;
    shell.refreshBoard();
    shell.render();
    say(finished ? "Done. You are ready. The rest is optional." : id ? `Done. Next: ${path.titleOf(id)}.` : "Done.");
    // Whoever writes in a dialog or to Help is left alone.
    if (!document.querySelector(".drawer") && !document.activeElement?.closest("#help")) { focusOn(id ? `#setup-${id} h3` : "#content h2", { preventScroll: true }); path.showStep(id); }
  } else if (was && was.id !== id) shell.render();
  watch();
}

// While something is on its way the page looks every 5 seconds, for at most 10 minutes.
const LOOK_FOR = 10 * 60 * 1000;
function watch() {
  clearTimeout(timer);
  const id = openId();
  const waits = step(id)?.state === "waiting";
  if (waits && !s.until) s.until = Date.now() + LOOK_FOR;
  if (!waits && !path.away(id)) s.until = 0;
  if (Date.now() < s.until) timer = setTimeout(() => (document.hidden || !here() ? watch() : check({ fresh: id === "github" })), 5000);
}

// Coming back from AWS, GitHub or Slack in another tab.
let last = 0;
function cameBack() {
  if (document.hidden || !here() || !look.data || !session.access || Date.now() - last < 3000) return;
  last = Date.now();
  check({ fresh: true });
}
window.addEventListener("focus", cameBack);
document.addEventListener("visibilitychange", cameBack);

// What the path, the guide and the cards can do here.
const room = {
  look: (fresh = false) => check({ fresh }),
  keepLooking: () => { s.until = Date.now() + LOOK_FOR; watch(); },
  take: (setup) => { put(look, setup); shell.render(); settle(); },
  open: (id) => {
    s.opened = id === s.opened && !look.data.readyAt ? "" : id;
    s.was = null;
    shell.render(); settle();
    focusOn(openId() ? `#setup-${openId()} h3` : "#content h2", { preventScroll: true });
    path.showStep(openId());
  },
  // A step was put away. In "Go through the steps again" the address is #setup already, so nothing else closes it.
  close: (id) => {
    if (look.data.readyAt && location.hash !== "#setup") { go("setup"); return; }
    Object.assign(s, { opened: "", was: null });
    shell.render(); settle();
    const next = openId();
    focusOn(next ? `#setup-${next} h3` : `[data-keep="setup-line-${id}"]`, { preventScroll: true });
    path.showStep(next || id);
  },
  // A guide has come to its end.
  finish: async () => {
    s.opened = look.data.readyAt ? s.opened : "";
    await check();
    if (look.data?.readyAt && s.opened) go("setup");
  },
};

// ------------------------------------------------------------------- drawing

export function render() {
  if (s.sub) return PAGES[s.sub].render();
  return [
    h("header", { class: "page-head setup-head" }, h("h2", { tabindex: "-1" }, "Setup"), look.data && showsCards() ? connected.status(look.data) : null),
    show(look, () => check({ quiet: false }), draw, { rows: 7 }),
    look.data ? [renderModels(look.data.models), renderHelp(look.data.help), renderPause(), getapp.bringBack()] : null,
  ];
}

function draw(data) {
  if (showsCards()) {
    return [
      s.ready ? path.readyCard(step("alarms")?.data) : null,
      connected.render(data, room),
      h("div", null, h("button", { class: "link-btn", type: "button", "data-keep": "setup-again", onclick: () => { s.again = true; shell.render(); focusOn("#content h2"); scrollTo(0, 0); } }, "Go through the steps again")),
    ];
  }
  const id = openId();
  // Opened from a card: only that step, and the way back.
  if (data.readyAt && s.opened && !s.again) return path.single(data, id, room);
  return path.render(data, id, room, s.again ? () => { Object.assign(s, { again: false, opened: "" }); shell.render(); focusOn("#content h2"); scrollTo(0, 0); } : null);
}

// Whether agents can use a named model: {state, help}, missing while the switch is off.
const renderModels = (now) => (now ? h("section", { class: "pause-card models-line frame", "aria-labelledby": "models-line-title" },
  h("div", null, h("h3", { id: "models-line-title" }, "Models"), h("p", { class: "hint" }, now.help))) : null);

// -------------------------------------------------------------------- Help

function renderHelp(now) {
  if (!now) return null;
  return h("section", { class: "pause-card help-card frame", "aria-labelledby": "help-card-title", dataset: { place: "setup.help" } },
    h("div", null, h("h3", { id: "help-card-title" }, HELP_NAME), h("p", { class: "hint" }, now.help || "Answers questions about this app.")),
    h("div", { class: "button-row" }, help.renderSwitch(),
      now.state === "warn" || s.checking ? busyButton({ busy: s.checking, label: `Check ${HELP_NAME}`, busyLabel: "Checking…", kind: "small", "data-keep": "check-help", onclick: checkHelp }) : null));
}

// One very small question to the model, with the app's own rights. It costs next to nothing.
async function checkHelp() {
  if (s.checking) return;
  s.checking = true;
  shell.render();
  try {
    const { ok, code } = await api("POST", "/api/assistant/check", {});
    if (!ok) ClickSounds.fail();
    toast(ok ? `${HELP_NAME} works.` : HELP_SAYS[code] || HELP_SAYS["model-access"], ok ? "good" : "bad");
  } catch (e) { report(e); }
  s.checking = false;
  await check();
  shell.render();
  if (document.activeElement === document.body) focusOn('[data-keep="check-help"], [data-keep="help-switch"]');
}

// ------------------------------------------------------------------- pause

const paused = () => shell.state.board.paused || {};

function renderPause() {
  const on = paused().on;
  return h("section", { class: "pause-card frame", "aria-labelledby": "pause-title", dataset: { place: "setup.pause" } },
    h("div", null, h("h3", { id: "pause-title" }, on ? "The agent is paused" : "Pause the agent"),
      h("p", { class: "hint" }, on ? "Resume it when you are ready. Alarms that came in meanwhile stay with your team until somebody presses Investigate again."
        : "For planned work, or when something looks wrong. Nothing new is looked into, fixed or written on tickets. Your team still hears about every alarm.")),
    on ? busyButton({ busy: s.busy, label: "Resume", busyLabel: "Resuming…", "data-keep": "resume-setup", onclick: () => setPause(false) })
      : h("button", { class: "btn", type: "button", "data-keep": "pause", onclick: ask }, "Pause the agent"));
}

// On every screen while the agent is paused.
export function pauseBanner() {
  const { on, by, at } = paused();
  if (!on) return null;
  return h("div", { class: "banner paused", role: "note" },
    h("p", null, h("strong", null, "The agent is paused. "), "Alarms and tickets still reach your team, but no new investigation starts and no fix is made. ",
      by ? h("span", null, by === session.email ? "You paused it " : `${by} paused it `, when(at), ".") : null),
    busyButton({ busy: s.busy, label: "Resume", busyLabel: "Resuming…", kind: "small", "data-keep": "resume", onclick: () => setPause(false) }));
}

// On Agents, while nobody has come to the end of Setup: a colleague may be the one who goes on.
export function unfinished() {
  const { repos, setupReadyAt } = shell.state.board;
  if (setupReadyAt !== 0 || !repos.length) return null; // without a project a card leads to Setup
  return h("div", { class: "banner unfinished", role: "note" }, h("p", null, "Setup is not finished yet. ", h("a", { href: "#setup", "data-keep": "to-setup" }, "Go on with Setup"), "."));
}

function ask() {
  s.asking = true;
  shell.render();
  focusOn(".pause-dialog .btn");
}

function closeAsk() {
  if (s.busy) return;
  s.asking = false;
  shell.render();
  focusOn('[data-keep="pause"]');
}

async function setPause(on) {
  if (s.busy) return;
  s.busy = true; shell.render();
  try {
    shell.state.board.paused = await api("PUT", "/api/pause", { on });
    shell.changes++;
    if (!on) toast("The agent works again.", "good"); // while it is paused every screen says so
  } catch (e) { report(e); }
  Object.assign(s, { busy: false, asking: false });
  shell.render();
  if (document.activeElement === document.body) focusOn('[data-keep="resume-setup"], [data-keep="pause"], #content h2');
}

export const dialog = {
  isOpen: () => s.asking,
  close: closeAsk,
  render: () => drawerBack(closeAsk, h("div", { class: "drawer frame confirm-dialog pause-dialog", role: "alertdialog", "aria-modal": modal(), "aria-labelledby": "ask-pause", "aria-describedby": "ask-pause-text" },
    h("div", { class: "drawer-body" },
      h("h2", { id: "ask-pause" }, "Pause the agent for everybody?"),
      h("p", { id: "ask-pause-text" }, "Until somebody resumes it, no new investigation starts, no fix is made or merged, no disk is made bigger and no ticket gets a note. An investigation that already runs is finished. Your team still hears about every alarm and ticket."),
      h("div", { class: "foot-row" },
        h("button", { class: "btn", type: "button", onclick: closeAsk }, "Keep it working"),
        busyButton({ busy: s.busy, label: "Pause the agent", busyLabel: "Pausing…", kind: "danger", "data-keep": "pause-now", onclick: () => setPause(true) })))),
  ),
};
