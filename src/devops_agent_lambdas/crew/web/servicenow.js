// ServiceNow: sign in, choose the groups, say which project their tickets belong to, try it out.

import { h, svg, ICON } from "./dom.js";
import * as rules from "./rules.js";
import { api, askAbout, banner, box, busyButton, clear, focusOn, keepFocus, load, report, shell, show, toast, when } from "./ui.js";

const info = box();
const EMPTY = { instanceUrl: "", clientId: "", clientSecret: "" };
const s = { form: { ...EMPTY }, editing: false, leaving: false, busy: "", error: "", ticket: "", writeTest: false, steps: null, checkError: "", kind: "service", picked: null, pickedRepo: "",
  priority: null, routes: {} }; // chosen but not saved: the lowest priority, and the project by group
const finder = () => ({ q: "", items: null, error: "", seq: 0, busy: false, timer: null });
const find = { groups: finder(), choices: finder() };

const get = () => api("GET", "/api/servicenow");
export const open = () => load(info, get, { quiet: Boolean(info.data) });
export const refresh = () => load(info, get, { quiet: true });
export function reset() {
  Object.assign(s, { form: { ...EMPTY }, editing: false, leaving: false, busy: "", error: "", ticket: "", writeTest: false, steps: null, checkError: "", picked: null, pickedRepo: "", priority: null, routes: {} });
  Object.assign(find, { groups: finder(), choices: finder() });
  clear(info);
}

async function run(busy, fn, fail = null) {
  if (s.busy) return false;
  Object.assign(s, { busy, error: "" }); shell.render();
  let ok = true;
  try { await fn(); } catch (e) { ok = false; if (!e.signedOut) { if (fail) fail(e.message); else report(e); } }
  s.busy = "";
  shell.render();
  return ok;
}

const store = (data) => { info.seq++; info.data = data; info.error = ""; };

async function connect(event) {
  event.preventDefault();
  const missing = Object.keys(EMPTY).find((k) => !s.form[k].trim());
  if (missing) { s.error = "Fill in all three."; shell.render(); focusOn(`[name=${missing}]`); return; }
  const ok = await run("connect", async () => {
    store(await api("PUT", "/api/servicenow", Object.fromEntries(Object.entries(s.form).map(([k, v]) => [k, v.trim()]))));
    Object.assign(s, { form: { ...EMPTY }, editing: false, steps: null }); // the secret is not kept in the page
    toast("Saved. Next, choose the groups.", "good");
  }, (text) => { s.error = text; });
  if (ok) focusOn('[data-keep="find-groups"]');
}

async function disconnect() {
  await run("disconnect", async () => {
    await api("DELETE", "/api/servicenow");
    store(await get());
    Object.assign(s, { leaving: false, steps: null });
    toast("ServiceNow is disconnected. Your groups and projects are kept.");
  });
  keepFocus("[name=instanceUrl]");
}

// Two people may work here at once: each change is made to the lists as they are now, not as
// they were when this page was opened.
const change = (busy, edit) => run(busy, async () => {
  const now = await get();
  store(await api("PUT", "/api/servicenow", edit(now)));
});

const addGroup = async (g) => {
  if (await change(`group-${g.sysId}`, (now) => ({ groups: [...now.groups.filter((x) => x.sysId !== g.sysId), g] }))) focusOn('[data-keep="find-groups"]');
};
const dropGroup = async (g) => {
  delete s.routes[g.sysId];
  if (await change(`group-${g.sysId}`, (now) => ({ groups: now.groups.filter((x) => x.sysId !== g.sysId), routes: rules.withRoute(now.routes, "group", g, "") }))) focusOn('[data-keep="find-groups"]');
};
const sendTo = (kind, item, repo) => change(`route-${kind}-${item.sysId}`, (now) => ({ routes: rules.withRoute(now.routes, kind, item, repo) }));

// A list shows what was chosen, and is stored with its own button: with the keyboard a person
// passes other choices on the way.
async function saveRoute(g) {
  const repo = s.routes[g.sysId];
  if (await sendTo("group", g, repo) && s.routes[g.sysId] === repo) delete s.routes[g.sysId];
  shell.render();
  keepFocus(`[data-keep="route-${CSS.escape(g.sysId)}"]`);
}

async function savePriority() {
  const n = s.priority;
  if (await change("priority", () => ({ minPriority: n })) && s.priority === n) s.priority = null;
  shell.render();
  keepFocus('[data-keep="sn-priority"]');
}

async function dropRule(r) {
  await sendTo(r.kind, r, "");
  keepFocus('[data-keep="find-choices"]', '[data-keep="rule-repo"]');
}

async function addRule() {
  if (!s.picked || !s.pickedRepo) return;
  if (await sendTo(s.kind, s.picked, s.pickedRepo)) {
    Object.assign(s, { picked: null, pickedRepo: "" });
    find.choices = finder();
    shell.render();
    focusOn('[data-keep="find-choices"]');
  }
}

async function check(event) {
  event.preventDefault();
  Object.assign(s, { steps: null, checkError: "" });
  const ticket = s.ticket.trim();
  await run("check", async () => {
    s.steps = (await api("POST", "/api/servicenow/check", { ...(ticket ? { ticket } : {}), ...(s.writeTest ? { writeTest: true } : {}) })).steps;
  }, (text) => { s.checkError = text; });
}

// ------------------------------------------------------------------- finding

function type(name, q) {
  const f = find[name];
  f.q = q;
  clearTimeout(f.timer);
  f.seq++;
  if (q.trim().length < 2) { Object.assign(f, { items: null, error: "", busy: false }); shell.render(); return; }
  f.busy = true;
  shell.render();
  f.timer = setTimeout(() => ask(name), 300);
}

async function ask(name) {
  const f = find[name], seq = ++f.seq;
  const q = encodeURIComponent(f.q.trim());
  let items = null, error = "";
  try { ({ items } = await api("GET", name === "groups" ? `/api/servicenow/groups?q=${q}` : `/api/servicenow/choices?kind=${s.kind}&q=${q}`)); } catch (e) {
    if (e.signedOut) return;
    error = e.message;
  }
  if (seq !== f.seq) return; // typed on since
  Object.assign(f, { items, error, busy: false });
  shell.render();
}

function finderField(name, label, pick, have = []) {
  const f = find[name];
  const left = f.items?.filter((x) => !have.some((g) => g.sysId === x.sysId));
  return h("div", { class: "finder" },
    h("label", { class: "field" }, h("span", { class: "label" }, label),
      h("input", { class: "input", type: "search", value: f.q, "data-keep": `find-${name}`, placeholder: "Type part of the name", autocomplete: "off",
        onkeydown: (e) => { if (e.key === "Enter") e.preventDefault(); },
        // Half a character (Japanese, an accent) is not searched for.
        oninput: (e) => { if (e.isComposing) f.q = e.target.value; else type(name, e.target.value); }, oncompositionend: (e) => type(name, e.target.value) })),
    h("p", { class: f.error ? "error-text" : "hint", role: "status" }, f.error || (f.busy ? "Looking…" : left && !left.length ? (f.items.length ? "Already added." : "Nothing found with that name.") : "")),
    left?.length ? h("ul", { class: "found" }, left.map((x) => h("li", null,
      busyButton({ busy: s.busy === `group-${x.sysId}`, label: [svg(ICON.plus), x.name], busyLabel: "Adding…", kind: "small ghost", "aria-label": `Choose ${x.name}`, "data-keep": `pick-${x.sysId}`, onclick: () => pick(x) })))) : null);
}

// ------------------------------------------------------------------- drawing

export function render() {
  return [
    h("a", { class: "back", href: "#setup", "data-keep": "back" }, "Setup"),
    h("header", { class: "page-head" }, h("div", null, h("h2", { tabindex: "-1" }, "ServiceNow"),
      h("p", null, "The agent reads new tickets of the groups you choose, finds out what is wrong, and tells your team. A person always closes the ticket."))),
    show(info, () => load(info, get), draw, { rows: 3 }),
  ];
}

const block = (n, heading, ...body) => h("section", { class: "sn-block frame", "aria-labelledby": `sn-${n}` }, h("h3", { id: `sn-${n}` }, `${n}. ${heading}`), body);

function draw(d) {
  if (d.mode === "off") {
    return banner("", h("p", null, "ServiceNow is turned off. Your admin turns it on with SERVICENOW_MODE in project.env: read to only read tickets, or notes to also write work notes on them."));
  }
  return [
    d.connected ? health(d) : null,
    h("div", { dataset: { place: "setup.servicenow" } }, block(1, "Sign in", signIn(d))),
    d.connected ? [
      block(2, "Whose tickets?", groups(d)),
      block(3, "Which project?", routes(d)),
      block(4, "Try it", tryIt(d)),
    ] : null,
  ];
}

function health(d) {
  if (d.lastError) return banner("bad", h("p", null, h("strong", null, "The last read did not work. "), d.lastError, d.lastGoodPoll ? [" The last good one was ", when(d.lastGoodPoll), "."] : null),
    askAbout({ error: d.lastError, place: "setup.servicenow" }));
  if (!d.groups.length) return null;
  if (d.late) return banner("bad", h("p", null, h("strong", null, "No tickets were read in the last 15 minutes. "), "Press Check connection below.", d.lastGoodPoll ? [" The last good read was ", when(d.lastGoodPoll), "."] : null));
  return h("p", { class: d.lastGoodPoll ? "notice" : "hint", role: "status" }, h("span", null,
    d.lastGoodPoll ? ["Tickets were read ", when(d.lastGoodPoll), ". "] : "The first read starts within a minute. ",
    d.mode === "notes" ? "The agent writes work notes on them." : "The agent only reads them; it writes nothing."));
}

const FORM = [
  ["instanceUrl", "Address", "The address of your ServiceNow, as in the browser.", { type: "url", placeholder: "https://example.service-now.com", autocapitalize: "none" }],
  ["clientId", "Client ID", "From the “OAuth - Client credentials grant” integration your ServiceNow admin made.", { class: "input mono" }],
  ["clientSecret", "Client secret", "Stored safely and never shown again.", { class: "input mono", type: "password" }],
];

function signIn(d) {
  if (d.connected && !s.editing) {
    if (s.leaving) {
      return h("div", { class: "ask", role: "group", "aria-labelledby": "leave-text" },
        h("p", { id: "leave-text" }, "Disconnect ServiceNow? No new tickets are read until you sign in again. Your groups and projects are kept for this address."),
        h("div", { class: "button-row" },
          h("button", { class: "btn small", type: "button", "data-keep": "sn-stay", onclick: () => { s.leaving = false; shell.render(); focusOn('[data-keep="sn-leave"]'); } }, "Stay connected"),
          busyButton({ busy: s.busy === "disconnect", label: "Disconnect", busyLabel: "Disconnecting…", kind: "small danger", "data-keep": "sn-leave-now", onclick: disconnect })));
    }
    const works = d.lastGoodPoll && !d.lastError; // Save only stores the sign-in
    return h("div", { class: "signed-in" }, h("p", { class: works ? "notice" : "hint" }, h("span", null, works ? "Signed in to " : "Sign-in saved for ", h("b", null, d.instanceUrl))),
      h("div", { class: "button-row" },
        h("button", { class: "btn small", type: "button", "data-keep": "sn-edit", onclick: () => { Object.assign(s, { editing: true, error: "", form: { ...EMPTY, instanceUrl: d.instanceUrl } }); shell.render(); focusOn("[name=clientId]"); } }, "Change sign-in"),
        h("button", { class: "btn small ghost", type: "button", "data-keep": "sn-leave", onclick: () => { s.leaving = true; shell.render(); focusOn('[data-keep="sn-stay"]'); } }, "Disconnect")));
  }
  return h("form", { class: "sn-form", onsubmit: connect, novalidate: true },
    FORM.map(([name, label, hint, attrs]) => h("label", { class: "field" }, h("strong", null, label), h("span", { class: "hint" }, hint),
      h("input", { class: "input", name, value: s.form[name], "data-keep": `sn-${name}`, autocomplete: "off", spellcheck: "false", maxlength: 500, ...attrs, oninput: (e) => { s.form[name] = e.target.value; } }))),
    d.instanceUrl && (d.groups.length || d.routes.length)
      ? h("p", { class: "hint" }, `Your groups and project rules belong to ${d.instanceUrl}. When you save another address, they are removed, and you choose them again.`) : null,
    s.error ? [h("p", { class: "error-text", role: "alert" }, s.error), askAbout({ error: s.error, place: "setup.servicenow" })] : null,
    h("div", { class: "button-row" },
      busyButton({ busy: s.busy === "connect", type: "submit", kind: "go", label: "Save", busyLabel: "Saving…", "data-keep": "sn-save" }),
      s.editing ? h("button", { class: "btn ghost", type: "button", onclick: () => { Object.assign(s, { editing: false, error: "", form: { ...EMPTY } }); shell.render(); focusOn('[data-keep="sn-edit"]'); } }, "Cancel") : null));
}

const saveChoice = (busy, about, keep, onclick) => busyButton({ busy: s.busy === busy, "aria-disabled": Boolean(s.busy), label: "Save", busyLabel: "Saving…", kind: "go", "aria-label": about, "data-keep": keep, onclick });

function groups(d) {
  const lowest = s.priority ?? d.minPriority;
  return [
    h("p", { class: "hint" }, "Only tickets of these groups are read, and only those made from now on."),
    d.groups.length ? h("ul", { class: "chips" }, d.groups.map((g) => h("li", { class: "chip" }, g.name,
      h("button", { type: "button", "aria-label": `Take out ${g.name}`, "data-keep": `drop-${g.sysId}`, "aria-disabled": s.busy ? "true" : null, onclick: () => dropGroup(g) }, svg(ICON.x))))) : null,
    finderField("groups", d.groups.length ? "Add another group" : "Find a group", addGroup, d.groups),
    h("div", { class: "field" }, h("label", { class: "label", for: "sn-priority" }, "Which priorities?"),
      h("div", { class: "choice-row short" },
        h("select", { class: "input", id: "sn-priority", "data-keep": "sn-priority", "aria-describedby": "sn-priority-about", onchange: (e) => { s.priority = Number(e.target.value); shell.render(); } },
          rules.PRIORITIES.map(([n, text]) => h("option", { value: n, selected: n === lowest }, text))),
        lowest === d.minPriority ? null : saveChoice("priority", "Save the priorities", "save-priority", savePriority)),
      h("span", { class: "hint", id: "sn-priority-about" }, lowest === 5 ? "No ticket is left out." : "Tickets below this are left alone, and nobody is told.")),
  ];
}

// A project that was taken out of the crew room can still be named by an older rule.
const known = (repo) => (shell.state.board.repos.some((r) => r.name === repo) ? repo : `${repo} (removed)`);

function projectSelect({ value, empty, label, keep, onpick }) {
  const names = shell.state.board.repos.map((r) => r.name);
  if (value && !names.includes(value)) names.push(value);
  return h("select", { class: "input", "aria-label": label, "data-keep": keep, onchange: (e) => onpick(e.target.value) },
    h("option", { value: "", selected: !value }, empty), names.map((name) => h("option", { value: name, selected: name === value }, known(name))));
}

const KIND_NAMES = { service: "Service", ci: "Configuration item" };

function routes(d) {
  const others = d.routes.filter((r) => r.kind !== "group");
  return [
    h("p", { class: "hint" }, "If all tickets of a group are about one project, choose it here. If it depends on the ticket, leave it open and add a rule below. When no rule fits, a person is asked."),
    d.groups.length ? h("ul", { class: "routes" }, d.groups.map((g) => {
      const stored = rules.routeFor(d.routes, "group", g.sysId), value = s.routes[g.sysId] ?? stored;
      return h("li", null, h("span", null, g.name), h("div", { class: "choice-row" },
        projectSelect({ value, empty: "Depends on the ticket", label: `Project for ${g.name}`, keep: `route-${g.sysId}`, onpick: (repo) => { s.routes[g.sysId] = repo; shell.render(); } }),
        value === stored ? null : saveChoice(`route-group-${g.sysId}`, `Save the project for ${g.name}`, `save-route-${g.sysId}`, () => saveRoute(g))));
    })) : h("p", { class: "hint" }, "Choose a group first."),
    h("div", { class: "rules" }, h("h4", null, "Rules for a service or a configuration item"),
      others.length ? h("ul", { class: "routes" }, others.map((r) => h("li", null, h("span", null, r.name, h("span", { class: "hint" }, ` ${KIND_NAMES[r.kind]}`)),
        h("span", { class: "rule-to" }, h("span", null, `to ${known(r.repo)}`), h("button", { class: "btn small ghost", type: "button", "aria-label": `Remove the rule for ${r.name}`, "data-keep": `unrule-${r.sysId}`,
          "aria-disabled": s.busy ? "true" : null, onclick: () => dropRule(r) }, "Remove"))))) : null,
      s.picked ? h("div", { class: "new-rule" }, h("p", null, "Tickets about ", h("b", null, s.picked.name), " belong to"),
        projectSelect({ value: s.pickedRepo, empty: "Choose a project", label: `Project for ${s.picked.name}`, keep: "rule-repo", onpick: (repo) => { s.pickedRepo = repo; shell.render(); } }),
        h("div", { class: "button-row" },
          busyButton({ busy: s.busy === `route-${s.kind}-${s.picked.sysId}`, label: "Add the rule", busyLabel: "Adding…", kind: s.pickedRepo ? "go" : "", "aria-disabled": !s.pickedRepo, "data-keep": "add-rule", onclick: addRule }),
          h("button", { class: "btn ghost", type: "button", onclick: () => { s.picked = null; shell.render(); focusOn('[data-keep="find-choices"]'); } }, "Cancel")))
        : h("div", { class: "find-rule" },
          h("label", { class: "field" }, h("span", { class: "label" }, "Kind"), h("select", { class: "input", "data-keep": "rule-kind", onchange: (e) => { s.kind = e.target.value; find.choices = finder(); shell.render(); } },
            Object.entries(KIND_NAMES).map(([id, name]) => h("option", { value: id, selected: s.kind === id }, name)))),
          finderField("choices", `Find a ${KIND_NAMES[s.kind].toLowerCase()}`, (x) => { s.picked = x; shell.render(); focusOn('[data-keep="rule-repo"]'); }))),
  ];
}

const CHECKS = { "sign-in": "Sign in", groups: "Groups", group: "Tickets of a group", ticket: "This ticket", note: "Work note" };

function tryIt(d) {
  return [
    h("p", { class: "hint" }, "Checks the sign-in, your groups and one ticket. ServiceNow hides what this user may not see, so a real ticket is the best proof."),
    h("form", { class: "try", onsubmit: check },
      h("label", { class: "field" }, h("span", { class: "label" }, "Ticket number or link (optional)"),
        h("input", { class: "input mono", value: s.ticket, placeholder: "INC0010001", maxlength: 2000, autocomplete: "off", spellcheck: "false", "data-keep": "sn-ticket", oninput: (e) => { s.ticket = e.target.value; } })),
      busyButton({ busy: s.busy === "check", type: "submit", kind: "go", label: "Check connection", busyLabel: "Checking…", "data-keep": "sn-check" })),
    d.mode === "notes" ? h("label", { class: "tick" }, h("input", { type: "checkbox", checked: s.writeTest, "data-keep": "sn-write", onchange: (e) => { s.writeTest = e.target.checked; } }),
      h("span", null, "Also write a test work note on this ticket")) : null,
    s.checkError ? [h("p", { class: "error-text", role: "alert" }, s.checkError), askAbout({ error: s.checkError, place: "setup.servicenow" })] : null,
    s.steps ? h("ul", { class: "checks", role: "status" }, s.steps.map((x) => h("li", { class: x.ok ? "ok" : "bad" },
      h("span", { class: "step-dot", "aria-hidden": "true" }, x.ok ? svg(ICON.check) : svg(ICON.x)),
      h("div", null, h("strong", null, CHECKS[x.step] || x.step, h("span", { class: "sr" }, x.ok ? " (works)" : " (does not work)")), x.plain ? h("p", { class: "hint" }, x.plain) : null)))) : null,
  ];
}
