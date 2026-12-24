// Setup: one ordered list with the single next step per line, and the switch that pauses the agent.

import { h, svg, ICON } from "./dom.js";
import { session } from "./auth.js";
import * as channels from "./channels.js";
import * as servicenow from "./servicenow.js";
import { HELP_NAME, HELP_SAYS } from "./copy.js";
import * as help from "./help.js";
import { api, askAbout, box, busyButton, clear, drawerBack, focusOn, go, load, modal, report, shell, show, toast, when } from "./ui.js";

const steps = box();
const s = { sub: "", asking: false, busy: false, checking: false };

const get = () => api("GET", "/api/setup");

export function open(sub) {
  s.sub = sub === "servicenow" ? sub : "";
  if (s.sub) servicenow.open();
  else load(steps, get, { quiet: Boolean(steps.data) });
}
export const refresh = () => (s.sub ? servicenow.refresh() : load(steps, get, { quiet: true }));
export const title = () => (s.sub ? "ServiceNow" : "Setup");
export function reset() { Object.assign(s, { sub: "", asking: false, busy: false, checking: false }); clear(steps); servicenow.reset(); }

// Where a line is put right. Lines without a place here are for the admin, and their text says so.
// `again`: worth opening when it is done, too.
const PLACES = [
  { is: /^help$/, label: "Check Help", open: checkHelp },
  { is: /servicenow/, label: "Open ServiceNow", open: () => go("setup/servicenow"), again: true },
  { is: /alarms/, label: "Open Alarms", open: () => go("alarms") },
  { is: /agent|project/, label: "Open Agents", open: () => go("agents") },
  { is: /e-?mail/, label: "Send a test", open: (step) => channels.open("", `step-${step.id}`, '[data-keep="test-email"]') },
  { is: /channel|notify|teams|slack/, label: "Choose channels", open: (step) => channels.open("", `step-${step.id}`), again: true },
];
const ADMIN_ONLY = { "alert-email": "todo" }; // the address is set in project.env, not here
function placeOf(step) {
  if (step.state === "off" || ADMIN_ONLY[step.id] === step.state) return null;
  const place = PLACES.find((p) => p.is.test(step.id));
  return step.state === "ok" && !place?.again ? null : place;
}

// Where Help points: two lines have a shorter name than their id.
const HELP_PLACES = { "alert-email": "email", "default-channel": "channels" };

const MARK = { ok: ["Done", null], todo: ["To do", null], warn: ["Needs a look", "!"], off: ["Off", "–"] };

function renderStep(step, i, current) {
  const [word, sign] = MARK[step.state] || MARK.todo;
  const place = placeOf(step);
  const open = step.state === "todo" || step.state === "warn", at = `setup.${HELP_PLACES[step.id] || step.id}`;
  return h("li", { class: `step setup-step ${step.state} ${i === current ? "now" : ""}`, "aria-current": i === current ? "step" : null, dataset: { place: at } },
    h("span", { class: "step-dot", "aria-hidden": "true" }, step.state === "ok" ? svg(ICON.check) : sign || String(i + 1)),
    h("div", null, h("strong", null, step.title, h("span", { class: "sr" }, ` (${word})`)), step.help ? h("p", null, step.help) : null,
      step.id === "help" ? help.renderSwitch() : open ? askAbout({ place: at, label: step.title, question: `How do I get “${step.title}” done?` }) : null),
    step.id === "help" && s.checking ? busyButton({ busy: true, busyLabel: "Checking…", kind: "small", "data-keep": "step-help" })
      : place ? h("button", { class: `btn small ${i === current ? "go" : "ghost"}`, type: "button", onclick: () => place.open(step),
      "data-keep": `step-${step.id}`, "aria-label": `${place.label}: ${step.title}` }, step.state === "ok" ? "Change" : place.label) : null);
}

// One very small question to the model, with the app's own rights. It costs next to nothing.
async function checkHelp() {
  if (s.checking) return;
  s.checking = true;
  shell.render();
  try {
    const { ok, code } = await api("POST", "/api/assistant/check", {});
    toast(ok ? `${HELP_NAME} works.` : HELP_SAYS[code] || HELP_SAYS["model-access"], ok ? "good" : "bad");
  } catch (e) { report(e); }
  s.checking = false;
  await load(steps, get, { quiet: true });
  shell.render();
  if (document.activeElement === document.body) focusOn('[data-keep="step-help"], [data-keep="help-switch"]');
}

function draw({ steps: all }) {
  const current = all.findIndex((x) => x.state === "todo" || x.state === "warn");
  const left = all.filter((x) => x.state === "todo" || x.state === "warn").length;
  return [
    h("p", { class: left ? "hint" : "notice", role: "status" }, left ? `${left} of ${all.length} need you. Start with the marked one.` : "Everything is set up."),
    h("ol", { class: "steps setup-steps frame", dataset: { place: "setup.steps" } }, all.map((x, i) => renderStep(x, i, current))),
  ];
}

export function render() {
  if (s.sub) return servicenow.render();
  return [
    h("header", { class: "page-head" }, h("div", null, h("h2", { tabindex: "-1" }, "Setup"),
      h("p", null, "What has to be in place so that a person hears about every alarm and ticket."))),
    show(steps, () => load(steps, get), draw, { rows: 7 }),
    renderPause(),
  ];
}

// ------------------------------------------------------------------- pause

const paused = () => shell.state.board.paused || {};

function renderPause() {
  const on = paused().on;
  return h("section", { class: "pause-card frame", "aria-labelledby": "pause-title", dataset: { place: "setup.pause" } },
    h("div", null, h("h3", { id: "pause-title" }, on ? "The agent is paused" : "Pause the agent"),
      h("p", { class: "hint" }, on ? "Resume it when you are ready. Alarms that came in meanwhile stay with your team until somebody presses Investigate again."
        : "For planned work, or when something looks wrong. It stops investigations, fixes and notes on tickets. Your team still hears about every alarm.")),
    on ? busyButton({ busy: s.busy, label: "Resume", busyLabel: "Resuming…", kind: "go", "data-keep": "resume-setup", onclick: () => setPause(false) })
      : h("button", { class: "btn", type: "button", "data-keep": "pause", onclick: ask }, "Pause the agent"));
}

// On every screen while the agent is paused.
export function pauseBanner() {
  const { on, by, at } = paused();
  if (!on) return null;
  return h("div", { class: "banner paused", role: "note" },
    h("p", null, h("strong", null, "The agent is paused. "), "Alarms and tickets still reach your team, but nothing is investigated or changed. ",
      by ? h("span", null, by === session.email ? "You paused it " : `${by} paused it `, when(at), ".") : null),
    busyButton({ busy: s.busy, label: "Resume", busyLabel: "Resuming…", kind: "small", "data-keep": "resume", onclick: () => setPause(false) }));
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
      h("p", { id: "ask-pause-text" }, "Until somebody resumes it, no new investigation starts, no fix is made or merged, no disk is made bigger and no ticket gets a note. Your team still hears about every alarm and ticket."),
      h("div", { class: "foot-row" },
        h("button", { class: "btn", type: "button", onclick: closeAsk }, "Keep it working"),
        busyButton({ busy: s.busy, label: "Pause the agent", busyLabel: "Pausing…", kind: "danger", "data-keep": "pause-now", onclick: () => setPause(true) })))),
  ),
};
