// More AWS accounts, at #setup/accounts: a guide of four short steps, and the accounts that are connected.
// They are ticked on an agent, too (sees.js):
//
//   all(), find(id)   the accounts of the last answer; refresh() reads again
//   adminPaste()      the text for the admin of the main account, "" when no link waits

import { h, svg, ICON } from "./dom.js";
import * as rules from "./rules.js";
import { agentSprite } from "./sprite.js";
import { TEXT_FOR_THEM, backButton, part, pictures, titleOf } from "./path.js";
import { tiles } from "./picker.js";
import { picture } from "./icons.js";
import { api, banner, box, busyButton, clear, copy, focusOn, keepFocus, load, put, report, shell, show, toast, when } from "./ui.js";

const LOOK = 5000, LOOK_FOR = 600000; // the guide looks every 5 s, for 10 minutes
const PLACE = "setup.accounts";
export const FIXES_WAIT = "While an agent reads other AWS accounts, its fixes always wait for a person.";
const list = box();
const EMPTY = { id: "", name: "", repo: "", agents: null }; // agents: null until a person ticks, then theirs
const FRESH = () => ({ guide: null, form: { ...EMPTY }, edit: null, leaving: "", busy: "", error: "", copied: "", timer: null, until: 0 });
const s = FRESH(); // guide: {at: 1 to 4, id, paste, renew: a new key for an account that is connected}. A text with a key lives here only, and goes when its step is left.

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
  Object.assign(s, { guide: { at: 1, id: "", paste: "" }, form: { ...EMPTY }, edit: null, leaving: "", error: "", copied: "" });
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
  Object.assign(s, { guide: { at: 2, id: a.id, paste, renew: a.state === "connected" }, copied: "" });
  if (list.data) put(list, { ...list.data, accounts: all().map((x) => (x.id === a.id ? { ...x, keyWaits: true } : x)) });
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
    // Only the ticks this person changed: a colleague may have changed others since.
    const same = e.agents.length === e.was.length && e.agents.every((id) => e.was.includes(id));
    await api("PUT", `/api/accounts/${a.id}`, { name: e.name.trim(), repo: e.repo, ...(same ? {} : { agents: e.agents, was: e.was }) });
  }, (text) => { s.error = text; });
  afterChange();
  if (ok) { s.edit = null; toast("Saved.", "good"); shell.render(); focusOn(`[data-keep="acc-change-${a.id}"]`); }
}

async function remove(a) {
  const ok = await run(`remove-${a.id}`, async () => {
    const { paste } = await api("DELETE", `/api/accounts/${a.id}`);
    Object.assign(s, { leaving: "", copied: "" });
    if (list.data) put(list, { ...list.data, accounts: all().filter((x) => x.id !== a.id), removed: [...list.data.removed.filter((x) => x.id !== a.id), { id: a.id, name: a.name, paste }] });
  });
  if (!ok) s.leaving = "";
  afterChange();
  shell.render();
  if (ok) focusOn(`#acc-gone-${a.id}`); else keepFocus(`[data-keep="acc-again-${a.id}"]`, `[data-keep="acc-leave-${a.id}"]`);
}

// Its admin ran the last text, so it is not shown any more.
async function cleanedUp(x) {
  const ok = await run(`gone-${x.id}`, async () => {
    await api("DELETE", `/api/accounts/${x.id}/removed`);
    put(list, { ...list.data, removed: list.data.removed.filter((y) => y.id !== x.id) });
  });
  if (ok) focusOn('[data-keep="acc-add"]');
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
  return h("form", { class: "guide-form", onsubmit: connect, novalidate: true },
    field("account", "Account number", "12 digits. AWS shows it at the top right, under your name.", { class: "input mono", value: f.id, inputmode: "numeric", maxlength: 20, placeholder: "1234 5678 9012" }, (e) => { f.id = e.target.value; }),
    field("name", "What do you call it?", "For example Production.", { value: f.name, maxlength: 40 }, (e) => { f.name = e.target.value; }),
    projectField(f.repo, (repo) => { f.repo = repo; shell.render(); }),
    whoReads(ticked(), (id) => { f.agents = toggle(ticked(), id); shell.render(); }),
    s.error ? h("p", { class: "error-text", role: "alert" }, s.error) : null,
    h("div", { class: "step-actions" }, busyButton({ busy: s.busy === "connect", type: "submit", kind: "go main", label: "Next", busyLabel: "Making the text…", "data-keep": "acc-next" }),
      h("button", { class: "btn ghost", type: "button", "data-keep": "acc-cancel", onclick: close }, "Cancel")));
}

// What to do with a text: three pictures, the text, and one button.
function pasteBox({ name, text, where, main = true }) {
  const done = s.copied === name;
  return [
    pictures([["cloud", where], ["shell", "Press the CloudShell icon at the top of the page. It looks like this: >_"], ["paste", "Paste the text and press Enter. Let the window stay open until it says Done."]]),
    h("pre", { class: "command acc-text", tabindex: "0", role: "region", "aria-label": "The text to paste" }, text),
    h("div", { class: "step-actions" }, h("button", { class: `btn main ${main && !done ? "go" : ""}`, type: "button", "data-keep": `acc-copy-${name}`, onclick: () => copyText(name, text) }, done ? "Copy again" : "Copy")),
  ];
}

const line = (ok, text) => h("li", { class: ok ? "ok" : "waits" }, h("span", { class: "step-dot", "aria-hidden": "true" }, ok ? svg(ICON.check) : "…"),
  h("strong", null, text, h("span", { class: "sr" }, ok ? " (done)" : " (waiting)")));

const keyWaits = (a) => Boolean(s.guide?.renew && a.keyWaits);
const heard = (a) => a.seenAt > 0 && !keyWaits(a);

function waiting(a, everything) {
  const lines = [line(a.seenAt > 0, "Alarms reach us"),
    s.guide.renew ? line(!keyWaits(a), keyWaits(a) ? "The new key is not in use yet" : "The new key is in use") : null, everything ? a.agents.map((x) => line(x.state === "linked", x.state === "linked" ? `${x.name} is linked` : `${x.name} is not linked yet`)) : null];
  const all = heard(a) && (!everything || a.agents.every((x) => x.state === "linked"));
  return h("div", { class: `acc-live ${all ? "" : "acc-waits"}` }, h("ul", { class: "checks", role: "status" }, lines),
    all ? null : h("div", { class: "button-row" }, h("span", { class: "hint" }, s.timer ? "We look every few seconds." : "We stopped looking."), lookAgain()));
}

const lookAgain = () => busyButton({ busy: s.busy === "look", label: "Look again", busyLabel: "Looking…", kind: "small", "data-keep": "acc-look",
  onclick: () => run("look", async () => { await look(); if (s.guide) wait(); }) });

// The text for the main account names only links that wait, of accounts whose first signal arrived.
const covered = () => all().filter((a) => adminPaste().includes(`:${a.id}:`));

function guide() {
  const g = s.guide, a = find(g.id) || { id: g.id, name: s.form.name, agents: [], seenAt: 0 };
  const any = g.at === 1 ? ticked().length > 0 : a.agents.length > 0;
  const steps = any ? [1, 2, 3, 4] : [1, 2, 4], n = steps.indexOf(g.at) + 1, next = steps[n], back = steps[n - 2], covers = covered().some((x) => x.id === a.id);
  const row = (main) => h("div", { class: "step-actions" }, h("button", { class: `btn main ${main ? "go" : ""}`, type: "button", "data-keep": "acc-next", onclick: () => to(next) }, "Next"));
  const body = {
    1: () => ["Which account?", form()],
    2: () => ["Run this in that account.",
      h("p", null, `An admin of ${a.name} does this. It lets your agents look, and sends the alarms of that account to us. The text holds a key: give it to that admin only.`),
      pasteBox({ name: "connect", text: g.paste, where: `Open account ${a.id} in AWS.` }), waiting(a, false), row(s.copied === "connect" || heard(a))],
    3: () => ["One more paste, in your main account.",
      h("p", null, `Your AWS admin does this. It links every agent that waits${covered().length > 1 ? `, for ${rules.listed(covered().map((x) => x.name))}` : ""}.`),
      covers ? pasteBox({ name: "link", text: adminPaste(), where: `Open your main account, ${list.data?.main.id}, in AWS.` })
        : a.seenAt ? h("p", { class: "notice" }, "No link waits.") : [h("p", { class: "hint" }, `This text comes when the first signal of ${a.name} has arrived.`), waiting(a, false)],
      row(s.copied === "link" || !covers)],
    4: () => finished(a),
  }[g.at]();
  const [title, ...rest] = body;
  return part({ id: "acc-step", pic: "clouds", title, at: n, of: steps.length, back: back > 1 && (back > 2 || g.paste) ? backButton("acc-back", () => to(back)) : null }, rest);
}

function finished(a) {
  const bad = a.agents.filter((x) => x.state === "failed");
  const all = heard(a) && a.agents.every((x) => x.state === "linked");
  return [all ? `${a.name} is connected.` : "Now we wait for the signals.", waiting(a, true), bad.map((x) => banner("bad", h("p", null, `${x.name}: ${x.problem}`))),
    h("div", { class: "step-actions" }, h("button", { class: `btn main ${all ? "go" : ""}`, type: "button", "data-keep": "acc-done", onclick: close }, all ? "Done" : "Finish later"))];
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
    a.keyWaits && a.state === "connected" ? h("p", { class: "hint" }, "A new key waits. The old one works until the new text has been run.") : null,
    a.agents.length ? h("ul", { class: "acc-links" }, a.agents.map((x) => agentLine(a, x))) : null,
    open ? editForm(a) : s.leaving === a.id ? leaveAsk(a) : h("div", { class: "button-row" },
      a.state === "removing" ? busyButton({ busy: s.busy === `remove-${a.id}`, label: "Try again", busyLabel: "Removing…", kind: "small", "aria-label": `Try again: ${a.name}`, "data-keep": `acc-again-${a.id}`, onclick: () => remove(a) }) : [
        a.state === "new" ? act("Show the text again", "text", () => textAgain(a)) : act("Check", "check", () => check(a)),
        act("Change", "change", () => { const was = a.agents.filter((x) => x.chosen !== false).map((x) => x.id); Object.assign(s, { edit: { id: a.id, name: a.name, repo: a.repo, agents: was, was }, leaving: "", error: "" }); shell.render(); focusOn("[name=acc-name]"); }),
        a.state === "connected" ? act("New key", "text", () => textAgain(a), "small ghost") : null,
        act("Remove", "leave", () => { Object.assign(s, { leaving: a.id, edit: null }); shell.render(); focusOn(`[data-keep="acc-stay-${a.id}"]`); }, "small ghost")]));
}

function editForm(a) {
  const e = s.edit;
  return h("form", { class: "guide-form", onsubmit: save, novalidate: true },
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

function gonePaste(x, first) {
  const name = `gone-${x.id}`;
  return part({ id: `acc-${name}`, pic: "clouds", title: `${x.name} is removed.` },
    h("p", null, `Run this in account ${x.id}, so that nothing is left there. It deletes the stack this app made. The text stays here until you press Done.`),
    pasteBox({ name, text: x.paste, where: `Open ${x.name} in AWS.`, main: first }),
    h("div", { class: "step-actions" }, busyButton({ busy: s.busy === name, label: "Done", busyLabel: "One moment…", kind: first && s.copied === name ? "go" : "", "data-keep": `acc-${name}-done`, onclick: () => cleanedUp(x) })));
}

function adminCard() {
  if (!adminPaste()) return null;
  return part({ id: "acc-admin", pic: "clouds", name: "acc-waits", title: "Waiting for your AWS admin" },
    h("p", null, "Agents read a new account when an admin has run one text in your main account."),
    h("div", { class: "step-actions" }, h("button", { class: "btn go main", type: "button", "data-keep": "acc-copy-admin", onclick: () => copyText("admin", adminPaste()) }, TEXT_FOR_THEM), lookAgain()));
}

const add = (kind, label) => h("button", { class: `btn ${kind}`, type: "button", "data-keep": "acc-add", onclick: start }, label);

function draw(data) {
  if (s.guide) return [data.problem ? h("p", { class: "error-text", role: "status" }, data.problem) : null, guide()];
  const first = !data.accounts.length, { removed } = data;
  return [
    data.problem ? h("p", { class: "error-text", role: "status" }, data.problem) : null,
    removed.map((x, n) => gonePaste(x, !n && !adminPaste())),
    adminCard(),
    first && !removed.length ? part({ id: "acc-first", pic: "clouds", title: "Do you use more than one AWS account?" },
      h("p", null, "Connect it once. Its alarms become cases here, and the agents you choose can look there. They cannot change anything in it."),
      h("p", { class: "step-who" }, "About 5 minutes. An AWS admin runs one or two texts."),
      h("div", { class: "step-actions" }, add("go main", "Connect an account"))) : null,
    first ? null : h("ul", { class: "acc-list" }, data.accounts.map(drawAccount)),
    first && !removed.length ? null : h("div", { class: "step-actions" }, add(adminPaste() || removed.length || s.edit ? "" : "go", first ? "Connect an account" : "Add another")),
    h("p", { class: "hint" }, `Your main account ${data.main.id} is connected already. Only alarms in the Region ${data.main.region} are sent. A fix for an alarm of another account always waits for a person. ${FIXES_WAIT}`),
  ];
}

export function render() {
  return [
    h("a", { class: "back", href: "#setup", "data-keep": "back" }, "Setup"),
    h("header", { class: "page-head" }, h("div", null, h("h2", { tabindex: "-1" }, titleOf("accounts")), h("p", null, "Your agents can look at other AWS accounts, and take their alarms."))),
    h("div", { class: "path acc-page", "data-place": PLACE }, show(list, () => look(false), draw, { rows: 3 })),
  ];
}
