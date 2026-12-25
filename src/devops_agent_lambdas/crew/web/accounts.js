// More AWS accounts, at #setup/accounts: a guide of four short steps, and the accounts that are connected.
// They are ticked on an agent, too (sees.js):
//
//   all(), find(id)   the accounts of the last answer; refresh() reads again
//   adminPaste()      the text for the admin of the main account, "" when no link waits

import { h, svg, ICON } from "./dom.js";
import * as rules from "./rules.js";
import { agentSprite } from "./sprite.js";
import { TEXT_FOR_THEM, pictures, titleOf } from "./path.js";
import { tiles } from "./picker.js";
import { picture } from "./icons.js";
import { api, banner, box, busyButton, clear, copy, focusOn, keepFocus, load, put, report, shell, show, toast, when } from "./ui.js";

const LOOK = 5000, LOOK_FOR = 600000; // the guide looks every 5 s, for 10 minutes
const PLACE = "setup.accounts";
const list = box();
const EMPTY = { id: "", name: "", repo: "", agents: null }; // agents: null until a person ticks, then theirs
const FRESH = () => ({ guide: null, form: { ...EMPTY }, edit: null, leaving: "", gone: null, busy: "", error: "", copied: "", timer: null, until: 0 });
const s = FRESH(); // guide: {at: 1 to 4, id, paste}. A text with a key lives here only, and goes when its step is left.

const board = () => shell.state.board;
export const all = () => list.data?.accounts || [];
export const find = (id) => all().find((a) => a.id === id);
export const adminPaste = () => list.data?.adminPaste || "";

// ------------------------------------------------------------------- loading

async function get() {
  const before = list.data;
  const data = await api("GET", "/api/accounts");
  for (const line of rules.newLinks(before, data)) toast(line, "good");
  return data;
}
const look = (quiet = true) => load(list, get, { quiet });

export function open() { look(Boolean(list.data)); }
export const refresh = () => look();
export function leave() { stopWaiting(); Object.assign(s, FRESH()); }
export function reset() { leave(); clear(list); }

addEventListener("focus", () => { if (document.querySelector(`[data-place="${PLACE}"] .acc-waits`)) look(); });

function wait() {
  stopWaiting();
  s.until = Date.now() + LOOK_FOR;
  const again = async () => {
    if (!s.guide || s.guide.at < 2 || Date.now() > s.until) { s.timer = null; shell.render(); return; }
    if (!document.hidden) await look();
    if (s.timer) s.timer = setTimeout(again, LOOK);
  };
  s.timer = setTimeout(again, LOOK);
}
function stopWaiting() { clearTimeout(s.timer); s.timer = null; }

// ------------------------------------------------------------------- doing

async function run(busy, fn, fail = null) {
  if (s.busy) return false;
  Object.assign(s, { busy, error: "" }); shell.render();
  let ok = true;
  try { await fn(); } catch (e) { ok = false; if (!e.signedOut) { if (fail) fail(e.message); else report(e); } }
  s.busy = "";
  shell.render();
  return ok;
}

function start() {
  Object.assign(s, { guide: { at: 1, id: "", paste: "" }, form: { ...EMPTY }, edit: null, leaving: "", gone: null, error: "", copied: "" });
  shell.render();
  focusOn("[name=account]");
}

function to(at) {
  const g = s.guide;
  Object.assign(g, { at, paste: at > 2 ? "" : g.paste });
  Object.assign(s, { error: "", copied: "" });
  look();
  shell.render();
  focusOn("#acc-step");
}

function close() {
  stopWaiting();
  Object.assign(s, { guide: null, form: { ...EMPTY }, error: "", copied: "" });
  shell.render();
  focusOn('[data-keep="acc-add"]');
}

const ticked = () => s.form.agents ?? board().agents.filter((a) => s.form.repo && a.repos.includes(s.form.repo)).map((a) => a.id);
const toggle = (ids, id) => (ids.includes(id) ? ids.filter((x) => x !== id) : [...ids, id]);

async function connect(event) {
  event.preventDefault();
  const problem = rules.accountProblem(s.form, list.data?.main.id);
  if (problem) { s.error = problem.text; shell.render(); focusOn(`[name=${problem.field}]`); return; }
  const agents = ticked();
  const revisions = Object.fromEntries(board().agents.filter((a) => agents.includes(a.id)).map((a) => [a.id, a.revision]));
  const ok = await run("connect", async () => {
    const made = await api("POST", "/api/accounts", { id: s.form.id, name: s.form.name.trim(), repo: s.form.repo, agents, revisions });
    s.guide = { at: 2, id: made.account.id, paste: made.paste };
    if (list.data) put(list, { ...list.data, accounts: [...all(), made.account] });
  }, (text) => { s.error = text; });
  if (!ok) return;
  afterChange();
  wait();
  focusOn("#acc-step");
}

// The ticks are in the rows of the agents, so the board is asked again too.
function afterChange() { look(); shell.changes++; shell.refreshBoard(); }

const textAgain = (a) => run(`paste-${a.id}`, async () => {
  const { paste } = await api("POST", `/api/accounts/${a.id}/paste`);
  Object.assign(s, { guide: { at: 2, id: a.id, paste }, copied: "" });
  wait();
}).then((ok) => ok && focusOn("#acc-step"));

async function check(a) {
  await run(`check-${a.id}`, () => look());
  if (!list.error && !list.data?.problem) toast(rules.accountLine(find(a.id) || a).text);
}

async function save(event) {
  event.preventDefault();
  const e = s.edit, a = find(e.id);
  if (!e.name.trim()) { s.error = "Give the account a name, for example Production."; shell.render(); focusOn("[name=acc-name]"); return; }
  const ok = await run("save", async () => {
    if (e.name.trim() !== a.name || e.repo !== a.repo) await api("PUT", `/api/accounts/${a.id}`, { name: e.name.trim(), repo: e.repo });
    const had = a.agents.map((x) => x.id);
    // Only this account changes, so it is added to what each agent has now, not to what this page last saw.
    for (const agent of (await api("GET", "/api/board")).agents.filter((x) => had.includes(x.id) !== e.agents.includes(x.id))) {
      const now = agent.accounts.map((x) => x.id).filter((x) => x !== a.id);
      await api("PUT", `/api/agents/${agent.id}`, { accounts: e.agents.includes(agent.id) ? [...now, a.id] : now, revision: agent.revision });
    }
  }, (text) => { s.error = text; });
  afterChange();
  if (ok) { s.edit = null; toast("Saved.", "good"); shell.render(); focusOn(`[data-keep="acc-change-${a.id}"]`); }
}

async function remove(a) {
  const ok = await run(`remove-${a.id}`, async () => {
    const { paste } = await api("DELETE", `/api/accounts/${a.id}`);
    Object.assign(s, { gone: { name: a.name, paste }, leaving: "", copied: "" });
  });
  if (!ok) s.leaving = "";
  afterChange();
  shell.render();
  if (ok) focusOn("#acc-gone"); else keepFocus(`[data-keep="acc-again-${a.id}"]`, `[data-keep="acc-leave-${a.id}"]`);
}

async function copyText(name, text) {
  await copy(text);
  s.copied = name;
  shell.render();
}

// ------------------------------------------------------------------- the guide

const projects = () => board().repos.map((r) => r.name);

function projectField(value, onpick) {
  const names = projects();
  if (value && !names.includes(value)) names.push(value);
  return h("label", { class: "field" }, h("strong", null, "Alarms from there belong to"),
    h("select", { class: "input", "data-keep": "acc-repo", onchange: (e) => onpick(e.target.value) },
      h("option", { value: "", selected: !value }, "Ask me each time"), names.map((name) => h("option", { value: name, selected: name === value }, name))));
}

const whoReads = (ids, toggle) => (board().agents.length
  ? tiles({ label: "Which agents may read it?", toggle, items: board().agents.map((a) => ({ id: a.id, title: a.name, note: a.repos[0] || "No project yet", on: ids.includes(a.id), picture: agentSprite({ size: 32, seed: a.id, motion: "" }) })) })
  : h("p", { class: "hint" }, "You have no agents yet. You can choose them here later."));

function form() {
  const f = s.form;
  const field = (name, label, hint, attrs, oninput) => h("label", { class: "field" }, h("strong", null, label), h("span", { class: "hint" }, hint),
    h("input", { class: "input", name, "data-keep": `acc-${name}`, autocomplete: "off", spellcheck: "false", ...attrs, oninput }));
  return h("form", { class: "acc-form", onsubmit: connect, novalidate: true },
    field("account", "Account number", "12 digits. AWS shows it at the top right, under your name.", { class: "input mono", value: f.id, inputmode: "numeric", maxlength: 20, placeholder: "1234 5678 9012" }, (e) => { f.id = e.target.value; }),
    field("name", "What do you call it?", "For example Production.", { value: f.name, maxlength: 40 }, (e) => { f.name = e.target.value; }),
    projectField(f.repo, (repo) => { f.repo = repo; shell.render(); }),
    whoReads(ticked(), (id) => { f.agents = toggle(ticked(), id); shell.render(); }),
    s.error ? h("p", { class: "error-text", role: "alert" }, s.error) : null,
    h("div", { class: "button-row" }, busyButton({ busy: s.busy === "connect", type: "submit", kind: "go", label: "Next", busyLabel: "Making the text…", "data-keep": "acc-next" }),
      h("button", { class: "btn ghost", type: "button", "data-keep": "acc-cancel", onclick: close }, "Cancel")));
}

// What to do with a text: three pictures, the text, and one button.
function pasteBox({ name, text, where, main = true }) {
  const done = s.copied === name;
  return [
    pictures([["cloud", where], ["shell", "Press the CloudShell icon at the top of the page. It looks like this: >_"], ["paste", "Paste the text and press Enter. Let the window stay open until it says Done."]]),
    h("pre", { class: "command acc-text", tabindex: "0", role: "region", "aria-label": "The text to paste" }, text),
    h("div", { class: "button-row" }, h("button", { class: `btn ${main && !done ? "go" : ""}`, type: "button", "data-keep": `acc-copy-${name}`, onclick: () => copyText(name, text) }, done ? "Copy again" : "Copy")),
  ];
}

const line = (ok, text) => h("li", { class: ok ? "ok" : "waits" }, h("span", { class: "step-dot", "aria-hidden": "true" }, ok ? svg(ICON.check) : "…"),
  h("strong", null, text, h("span", { class: "sr" }, ok ? " (done)" : " (waiting)")));

function waiting(a, everything) {
  const lines = [line(a.seenAt > 0, "Alarms reach us"), everything ? a.agents.map((x) => line(x.state === "linked", x.state === "linked" ? `${x.name} is linked` : `${x.name} is not linked yet`)) : null];
  const all = a.seenAt > 0 && (!everything || a.agents.every((x) => x.state === "linked"));
  return h("div", { class: `acc-live ${all ? "" : "acc-waits"}` }, h("ul", { class: "checks", role: "status" }, lines),
    all ? null : h("div", { class: "button-row" }, h("span", { class: "hint" }, s.timer ? "We look every few seconds." : "We stopped looking."), lookAgain()));
}

const lookAgain = () => busyButton({ busy: s.busy === "look", label: "Look again", busyLabel: "Looking…", kind: "small", "data-keep": "acc-look",
  onclick: () => run("look", async () => { await look(); if (s.guide) wait(); }) });

function guide() {
  const g = s.guide, a = find(g.id) || { id: g.id, name: s.form.name, agents: [], seenAt: 0 };
  const any = g.at === 1 ? ticked().length > 0 : a.agents.length > 0;
  const steps = any ? [1, 2, 3, 4] : [1, 2, 4], n = steps.indexOf(g.at) + 1, next = steps[n], back = steps[n - 2];
  const row = (main) => h("div", { class: "button-row" },
    h("button", { class: `btn ${main ? "go" : ""}`, type: "button", "data-keep": "acc-next", onclick: () => to(next) }, "Next"),
    back > 1 && (back > 2 || g.paste) ? h("button", { class: "btn ghost", type: "button", "data-keep": "acc-back", onclick: () => to(back) }, "Back") : null);
  const body = {
    1: () => ["Which account?", form()],
    2: () => ["Run this in that account.",
      h("p", null, `An admin of ${a.name} does this. It lets your agents look, and sends the alarms of that account to us. The text holds a key: give it to that admin only.`),
      pasteBox({ name: "connect", text: g.paste, where: `Open account ${a.id} in AWS.` }), waiting(a, false), row(s.copied === "connect" || a.seenAt > 0)],
    3: () => ["One more paste, in your main account.",
      h("p", null, "Your AWS admin does this. It links every agent that waits."),
      adminPaste() ? pasteBox({ name: "link", text: adminPaste(), where: `Open your main account, ${list.data?.main.id}, in AWS.` })
        : a.seenAt ? h("p", { class: "notice" }, "No link waits.") : [h("p", { class: "hint" }, `This text comes when the first signal of ${a.name} has arrived.`), waiting(a, false)],
      row(s.copied === "link" || !adminPaste())],
    4: () => finished(a),
  }[g.at]();
  return h("section", { class: "acc-guide frame", "aria-labelledby": "acc-step" },
    h("p", { class: "hint" }, `${n} of ${steps.length}`), h("h3", { id: "acc-step", tabindex: "-1" }, body[0]), body.slice(1));
}

function finished(a) {
  const bad = a.agents.filter((x) => x.state === "failed");
  const all = a.seenAt > 0 && a.agents.every((x) => x.state === "linked");
  return [all ? `${a.name} is connected.` : "Now we wait for the signals.", waiting(a, true), bad.map((x) => banner("bad", h("p", null, `${x.name}: ${x.problem}`))),
    h("div", { class: "button-row" }, h("button", { class: `btn ${all ? "go" : ""}`, type: "button", "data-keep": "acc-done", onclick: close }, all ? "Done" : "Finish later"))];
}

// ------------------------------------------------------------------- the accounts

function agentLine(a, x) {
  if (x.state === "linked") return h("li", null, h("p", { class: "notice" }, `${x.name} is linked to ${a.name}.`));
  if (x.state === "failed") return h("li", null, h("p", { class: "error-text" }, `${x.name}: ${x.problem}`));
  return h("li", null, h("p", { class: "unproven" }, `${x.name}: ${rules.linkWords(a, x)}`));
}

function drawAccount(a) {
  const words = rules.accountLine(a), open = s.edit?.id === a.id;
  const act = (label, keep, onclick, kind = "small") => h("button", { class: `btn ${kind}`, type: "button", "data-keep": `acc-${keep}-${a.id}`, "aria-label": `${label}: ${a.name}`, "aria-disabled": s.busy ? "true" : null, onclick }, label);
  return h("li", { class: `acc-row frame ${words.tone}`, "aria-label": a.name },
    h("header", null, h("div", null, h("h3", null, a.name), h("p", { class: "hint mono" }, a.id)), h("p", { class: words.tone === "ok" ? "notice" : "unproven" }, words.text)),
    h("p", { class: "hint" }, a.repo ? `Alarms from there belong to ${a.repo}.` : "We ask which project an alarm from there belongs to.", a.lastAlarmAt ? [" The last one came ", when(a.lastAlarmAt), "."] : null),
    a.agents.length ? h("ul", { class: "acc-links" }, a.agents.map((x) => agentLine(a, x))) : null,
    open ? editForm(a) : s.leaving === a.id ? leaveAsk(a) : h("div", { class: "button-row" },
      a.state === "removing" ? busyButton({ busy: s.busy === `remove-${a.id}`, label: "Try again", busyLabel: "Removing…", kind: "small", "aria-label": `Try again: ${a.name}`, "data-keep": `acc-again-${a.id}`, onclick: () => remove(a) }) : [
        a.state === "new" ? act("Show the text again", "text", () => textAgain(a)) : act("Check", "check", () => check(a)),
        act("Change", "change", () => { Object.assign(s, { edit: { id: a.id, name: a.name, repo: a.repo, agents: a.agents.map((x) => x.id) }, leaving: "", error: "" }); shell.render(); focusOn("[name=acc-name]"); }),
        a.state === "connected" ? act("New key", "text", () => textAgain(a), "small ghost") : null,
        act("Remove", "leave", () => { Object.assign(s, { leaving: a.id, edit: null }); shell.render(); focusOn(`[data-keep="acc-stay-${a.id}"]`); }, "small ghost")]));
}

function editForm(a) {
  const e = s.edit;
  return h("form", { class: "acc-form", onsubmit: save, novalidate: true },
    h("label", { class: "field" }, h("strong", null, "What do you call it?"), h("input", { class: "input", name: "acc-name", value: e.name, maxlength: 40, autocomplete: "off", "data-keep": "acc-name-edit", oninput: (x) => { e.name = x.target.value; } })),
    projectField(e.repo, (repo) => { e.repo = repo; shell.render(); }),
    whoReads(e.agents, (id) => { e.agents = toggle(e.agents, id); shell.render(); }),
    s.error ? h("p", { class: "error-text", role: "alert" }, s.error) : null,
    h("div", { class: "button-row" }, busyButton({ busy: s.busy === "save", type: "submit", kind: "go", label: "Save changes", busyLabel: "Saving…", "data-keep": "acc-save" }),
      h("button", { class: "btn ghost", type: "button", "data-keep": "acc-cancel", onclick: () => { Object.assign(s, { edit: null, error: "" }); shell.render(); focusOn(`[data-keep="acc-change-${a.id}"]`); } }, "Cancel")));
}

function leaveAsk(a) {
  return h("div", { class: "ask", role: "group", "aria-labelledby": "acc-leave" },
    h("p", { id: "acc-leave" }, `Remove ${a.name}? Your agents cannot look there any more, and its alarms do not reach us. Open cases stay.`),
    h("div", { class: "button-row" },
      h("button", { class: "btn small", type: "button", "data-keep": `acc-stay-${a.id}`, onclick: () => { s.leaving = ""; shell.render(); focusOn(`[data-keep="acc-leave-${a.id}"]`); } }, "Keep it"),
      busyButton({ busy: s.busy === `remove-${a.id}`, label: "Remove the account", busyLabel: "Removing…", kind: "small danger", "data-keep": `acc-leave-now-${a.id}`, onclick: () => remove(a) })));
}

function gonePaste() {
  return h("section", { class: "acc-guide frame", "aria-labelledby": "acc-gone" },
    h("h3", { id: "acc-gone", tabindex: "-1" }, `${s.gone.name} is removed.`),
    h("p", null, "Run this in that account, so that nothing is left there."),
    pasteBox({ name: "gone", text: s.gone.paste, where: `Open ${s.gone.name} in AWS.` }),
    h("div", { class: "button-row" }, h("button", { class: `btn ${s.copied === "gone" ? "go" : ""}`, type: "button", "data-keep": "acc-gone-done", onclick: () => { s.gone = null; shell.render(); focusOn('[data-keep="acc-add"]'); } }, "Done")));
}

function adminCard() {
  if (!adminPaste()) return null;
  return h("section", { class: "acc-guide frame acc-waits", "aria-labelledby": "acc-admin" },
    h("h3", { id: "acc-admin" }, "Waiting for your AWS admin"),
    h("p", null, "Agents read a new account when an admin has run one text in your main account."),
    h("div", { class: "button-row" }, h("button", { class: "btn", type: "button", "data-keep": "acc-copy-admin", onclick: () => copyText("admin", adminPaste()) }, TEXT_FOR_THEM), lookAgain()));
}

function draw(data) {
  if (s.guide) return [data.problem ? h("p", { class: "error-text", role: "status" }, data.problem) : null, guide()];
  const first = !data.accounts.length;
  return [
    data.problem ? h("p", { class: "error-text", role: "status" }, data.problem) : null,
    s.gone ? gonePaste() : null,
    adminCard(),
    first ? h("section", { class: "acc-first frame" }, picture("clouds", 72), h("div", null, h("h3", null, "Do you use more than one AWS account?"),
      h("p", null, "Connect it once. Its alarms become cases here, and the agents you choose can look there. They cannot change anything in it."),
      h("p", { class: "hint" }, "About 5 minutes. An AWS admin runs one or two texts."))) : h("ul", { class: "acc-list" }, data.accounts.map(drawAccount)),
    h("div", { class: "button-row" }, h("button", { class: `btn ${s.gone || s.edit ? "" : "go"}`, type: "button", "data-keep": "acc-add", onclick: start }, first ? "Connect an account" : "Add another")),
    h("p", { class: "hint" }, `Your main account ${data.main.id} is connected already. Only alarms in the Region ${data.main.region} are sent. A fix for an alarm of another account always waits for a person.`),
  ];
}

export function render() {
  return [
    h("a", { class: "back", href: "#setup", "data-keep": "back" }, "Setup"),
    h("header", { class: "page-head" }, h("div", null, h("h2", { tabindex: "-1" }, titleOf("accounts")), h("p", null, "Your agents can look at other AWS accounts, and take their alarms."))),
    h("div", { class: "acc-page", "data-place": PLACE }, show(list, () => look(false), draw, { rows: 3 })),
  ];
}
