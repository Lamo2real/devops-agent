// Alarms: which of them belong to a project, which need one, and which are not ours.

import { h } from "./dom.js";
import * as rules from "./rules.js";
import { api, banner, box, busyButton, clear, copyRow, focusOn, go, keepFocus, load, report, shell, show, stateCard, toast, when } from "./ui.js";

const alarms = box();
// picked: the project chosen for an alarm but not saved. decided: what was decided on this visit,
// kept in its place in the list so it can be undone or investigated right away. busy: alarm -> true.
const s = { picked: {}, decided: {}, busy: {}, checking: false };
let drawn = []; // the alarms under "Needs a project", as last drawn

const get = () => api("GET", "/api/alarms");
export const open = () => load(alarms, get, { quiet: Boolean(alarms.data) });
export const refresh = () => load(alarms, get, { quiet: true });
export const title = () => "Alarms";
export function leave() { s.decided = {}; }
export function reset() { Object.assign(s, { picked: {}, decided: {}, busy: {}, checking: false }); clear(alarms); }

async function check() {
  if (s.checking) return;
  s.checking = true; shell.render();
  try {
    await api("POST", "/api/alarms/check");
    if (alarms.data) alarms.data = { ...alarms.data, lastCheck: { ...alarms.data.lastCheck, state: "running" } };
  } catch (e) { report(e); }
  s.checking = false;
  shell.render();
  watch();
}

// A running check is asked about more often than the usual refresh.
let timer = null;
function watch() {
  clearTimeout(timer);
  timer = setTimeout(async () => {
    if (shell.state.view !== "alarms") return;
    await refresh();
    if (alarms.data?.lastCheck?.state === "running") watch();
  }, 3000);
}

const keep = (key) => `[data-keep="${CSS.escape(key)}"]`;

async function decide(alarm, body) {
  const { busy } = s, { arn } = alarm;
  if (busy[arn]) return;
  busy[arn] = true;
  const place = Math.max(0, drawn.indexOf(arn));
  shell.render();
  try {
    await api("POST", "/api/alarms/decide", { arn: alarm.arn, name: alarm.name, ...body });
    if (body.undo) delete s.decided[alarm.arn];
    else s.decided[alarm.arn] = { ...body, alarm, place };
    if (body.undo) toast(`${alarm.name}: undone.`);
  } catch (e) { report(e); }
  delete busy[arn];
  await refresh();
  shell.render();
  // The card is still where the person was, so the page stays there too.
  if (document.activeElement === document.body && s.decided[arn]) focusOn(keep(`undo-${arn}`), { preventScroll: true });
  keepFocus(keep(`pick-${arn}`), "#content h2");
  shell.refreshBoard();
}

async function investigate(alarm) {
  const { busy } = s, { arn } = alarm;
  if (busy[arn]) return;
  busy[arn] = true; shell.render();
  try {
    await api("POST", `/api/cases/${encodeURIComponent(alarm.caseId)}/investigate`);
    delete busy[arn];
    if (shell.state.view === "alarms") go(`cases/${encodeURIComponent(alarm.caseId)}`);
  } catch (e) { report(e); delete busy[arn]; shell.render(); }
}

export function render() {
  const last = alarms.data?.lastCheck;
  const running = s.checking || last?.state === "running";
  return [
    h("header", { class: "page-head" }, h("div", null,
      h("h2", { tabindex: "-1" }, "Alarms"),
      h("p", null, "An alarm goes to the agent of the project it belongs to. We read the alarms in your main AWS account and Region. Other accounts you connect send us theirs when they go off.")),
      h("div", { class: "page-actions" }, busyButton({ busy: running, label: "Check my alarms", busyLabel: "Checking…", "data-keep": "check-alarms", "data-place": "alarms.check", onclick: check }))),
    show(alarms, open, draw),
  ];
}

const TONES = { quiet: "hint", busy: "hint", good: "notice", bad: "error-text" };

function draw(data) {
  const words = rules.checkWords(data.lastCheck);
  // Those decided a moment ago stay where they were.
  const need = rules.needsProject(data).filter((a) => !s.decided[a.arn]);
  const cards = need.map((a) => [a.arn, needCard(a)]);
  for (const d of Object.values(s.decided).sort((a, b) => a.place - b.place)) cards.splice(d.place, 0, [d.alarm.arn, decidedNow(d)]);
  drawn = cards.map(([arn]) => arn);
  const decided = data.decided.filter((a) => !s.decided[a.arn]);
  const noAgent = rules.noAgentWords(data.lastCheck);
  const ignored = data.ignored.filter((a) => !s.decided[a.arn]);
  return [
    h("p", { class: `check-line ${TONES[words.tone]}`, role: "status" }, h("span", null, words.text,
      data.lastCheck?.at && data.lastCheck.state === "done" ? [" Checked ", when(data.lastCheck.at), "."] : null)),
    noAgent ? banner("", h("p", null, noAgent, " ", h("a", { href: "#agents" }, "Go to Agents"), ".")) : null,
    h("section", { class: "block", "aria-labelledby": "need-title", dataset: { place: "alarms.decide" } },
      h("h3", { id: "need-title" }, "Needs a project", need.length ? h("span", { class: "count num" }, String(need.length)) : null),
      cards.length ? h("ul", { class: "cards" }, cards.map(([, card]) => card)) : nothingToPlace(data.lastCheck)),
    decided.length ? h("section", { class: "block", "aria-labelledby": "decided-title" },
      h("h3", { id: "decided-title" }, "Placed by your team"),
      h("ul", { class: "lines frame" }, decided.map((a) => line(a, ["Belongs to ", h("b", null, a.repo), a.at ? [", since ", when(a.at)] : null], true)))) : null,
    ignored.length ? h("section", { class: "block" },
      h("details", { class: "fold", "data-keep": "ignored" }, h("summary", null, `Not ours (${ignored.length})`),
        h("ul", { class: "lines frame" }, ignored.map((a) => line(a, a.why, a.byPerson))))) : null,
  ];
}

// Good news only after a check that looked at every alarm.
function nothingToPlace(check) {
  if (check?.state === "done" && rules.noAgentWords(check)) {
    return stateCard({ wide: true, title: "No alarm needs a project", text: "But some belong to a project without an agent at work. It is named above." });
  }
  if (check?.state === "done") {
    return stateCard({ wide: true, eyes: "happy", title: "Every alarm we know has its place", text: "An alarm we cannot place appears here, and your team is told." });
  }
  return s.checking || check?.state === "running"
    ? stateCard({ wide: true, title: "Checking your alarms", text: "The ones without a project appear here." })
    : stateCard({ wide: true, title: "We have not looked at all your alarms yet", text: "Press Check my alarms to see which ones have a project." });
}

const undoButton = (a) => busyButton({ busy: Boolean(s.busy[a.arn]), label: "Undo", busyLabel: "Undoing…", kind: "ghost small", "aria-label": `Undo for ${a.name}`,
  "data-keep": `undo-${a.arn}`, onclick: () => decide(a, { undo: true }) });

const from = (a) => (a.account ? ` (in ${a.account.name})` : ""); // an alarm of another AWS account

const line = (a, text, undo) => h("li", null, h("div", null, h("strong", null, a.name, from(a)), h("span", { class: "hint" }, text)), undo ? undoButton(a) : null);

function decidedNow({ alarm, repo }) {
  const paused = shell.state.board.paused?.on;
  return h("li", { class: "card frame settled" },
    h("div", { class: "card-head" }, h("div", null, h("h4", null, alarm.name),
      h("p", { class: "notice", role: "status" }, repo ? `Belongs to ${repo} from now on.` : "Not ours. It is ignored from now on."))),
    h("div", { class: "button-row" },
      repo && alarm.caseId && !paused ? busyButton({ busy: Boolean(s.busy[alarm.arn]), label: "Investigate now", busyLabel: "Starting…", kind: "go",
        "data-keep": `now-${alarm.arn}`, "aria-label": `Investigate ${alarm.name} now`, onclick: () => investigate(alarm) }) : null,
      undoButton(alarm)));
}

function needCard(a) {
  const repos = shell.state.board.repos.map((r) => r.name);
  const { likely, others } = rules.projectChoices(repos, a.candidates);
  const picked = s.picked[a.arn] ?? (likely.length === 1 ? likely[0] : "");
  const options = (names) => names.map((name) => h("option", { value: name, selected: name === picked }, name));
  const busy = Boolean(s.busy[a.arn]);
  const save = () => {
    if (picked) { decide(a, { repo: picked }); return; }
    toast("Choose a project first.");
    focusOn(keep(`pick-${a.arn}`));
  };
  return h("li", { class: "card frame" },
    h("div", { class: "card-head" }, h("div", null, h("h4", null, a.name, from(a)), h("p", null, a.why)),
      a.lastFiredAt ? h("p", { class: "hint card-when" }, a.firedCount > 1 ? `Went off ${a.firedCount} times, last ` : "Went off ", when(a.lastFiredAt)) : h("p", { class: "hint card-when" }, "Has not gone off yet")),
    repos.length
      ? h("div", { class: "place" },
        h("label", { class: "field" }, h("span", { class: "label" }, "Belongs to"),
          h("select", { class: "input", "data-keep": `pick-${a.arn}`, "aria-label": `Project of ${a.name}`, onchange: (e) => { s.picked[a.arn] = e.target.value; shell.render(); } },
            h("option", { value: "", selected: !picked }, "Choose a project"),
            likely.length ? h("optgroup", { label: "Best guess" }, options(likely)) : null,
            likely.length && others.length ? h("optgroup", { label: "Others" }, options(others)) : options(others))),
        h("div", { class: "button-row" },
          busyButton({ busy, label: "Save", busyLabel: "Saving…", kind: picked ? "go" : "", "aria-disabled": !picked, "aria-label": `Save the project of ${a.name}`, "data-keep": `save-${a.arn}`, onclick: save }),
          busyButton({ busy: false, label: "Not ours", kind: "ghost", "aria-disabled": busy, "aria-label": `${a.name} is not ours`, "data-keep": `not-${a.arn}`, onclick: () => decide(a, { ignore: true }) })))
      : banner("", h("p", null, "Add a project first, then choose it here. ", h("a", { href: "#agents" }, "Go to your projects"), ".")),
    a.tag ? h("details", { class: "more", "data-keep": `tag-${a.arn}` }, h("summary", null, "Or add a tag in your code"),
      h("p", null, "With this tag on the alarm, or on what it watches, it finds its project by itself, also after it is made again."),
      copyRow(a.tag, `Copy the tag for ${a.name}`)) : null);
}
