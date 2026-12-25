// Jira: get a ticket when a person has to act. Four parts, one at a time: a message for the Atlassian
// admin, sign in, choose where the tickets go, try it.
//
// For the setup path and its card (and today for setup.js, at #setup/jira):
//   open(), refresh(), reset(), title()   as every screen has them
//   render()                              the whole screen, with its heading and the way back
//   guide()                               only the parts, to show inside another screen
//   done(data)                            true when tickets have a place to go; data: GET /api/jira
//   finish(fn)                            what the last button does; without it, it opens Setup

import { h, svg, ICON } from "./dom.js";
import { api, banner, box, busyButton, clear, copy, focusOn, go, load, put, report, shell, show, toast } from "./ui.js";

const info = box();
const EMPTY = { site: "", clientId: "", clientSecret: "" };
const NONE = { repo: "", q: "", projects: null, more: false, projectKey: "", types: null, typeId: "", error: "", loading: false };
const START = () => ({ at: "", form: { ...EMPTY }, editing: false, leaving: false, busy: "", error: "", pick: { ...NONE }, tryRepo: "", steps: null, checkError: "", made: null });
let s = START();
let seq = 0; // of the lists asked for: an old answer never replaces a newer one
let timer = null;
let finished = () => go("setup");

const get = () => api("GET", "/api/jira");
export const open = () => load(info, get, { quiet: Boolean(info.data) });
export const refresh = () => load(info, get, { quiet: true });
export const title = () => "Jira";
export const finish = (fn) => { finished = fn; };
export function reset() { clearTimeout(timer); seq++; s = START(); clear(info); }

const chosen = (d) => d.routes.filter((r) => r.projectKey);
export const done = (d) => Boolean(d?.connected && !d.problem && chosen(d).length);

// ------------------------------------------------------------------- moving

const PARTS = ["ask", "sign-in", "where", "try"];
// The first part that is not done yet; where the person went is kept.
const here = (d) => s.at || (!d.connected ? "ask" : d.problem ? "sign-in" : chosen(d).length ? "try" : "where");

function to(part) {
  Object.assign(s, { at: part, error: "", leaving: false, editing: false, form: { ...EMPTY }, pick: { ...NONE } });
  clearTimeout(timer); seq++;
  shell.render();
  focusOn("#jira-part");
}

async function run(busy, fn, fail) {
  if (s.busy) return false;
  const mine = s;
  Object.assign(s, { busy }); shell.render();
  let ok = true;
  try { await fn(mine); } catch (e) { ok = false; if (!e.signedOut) { if (fail && mine === s) fail(e.message); else report(e); } }
  mine.busy = "";
  shell.render();
  return ok && mine === s;
}

// ------------------------------------------------------------------- 1. the admin

function askAdmin(d) {
  return [
    h("p", null, "An Atlassian admin makes a sign-in only for the crew room. Send them this message. They give you back a client ID and a client secret."),
    h("details", { class: "jira-message" }, h("summary", { "data-keep": "jira-message" }, "Read the message"), h("p", null, d.adminText)),
    who("Your Atlassian admin, about 10 minutes."),
    h("div", { class: "button-row jira-main" },
      h("button", { class: "btn go", type: "button", "data-keep": "jira-copy", onclick: () => copy(d.adminText) }, "Copy the message"),
      h("button", { class: "btn ghost", type: "button", "data-keep": "jira-have", onclick: () => to("sign-in") }, "I have the client ID and secret")),
  ];
}

// ------------------------------------------------------------------- 2. sign in

const FORM = [
  ["site", "Site address", "The address of your Jira, as in the browser.", { placeholder: "yourcompany.atlassian.net", autocapitalize: "none", inputmode: "url" }],
  ["clientId", "Client ID", "From your Atlassian admin.", { class: "input mono" }],
  ["clientSecret", "Client secret", "Stored safely and never shown again.", { class: "input mono", type: "password" }],
];

async function connect(event) {
  event.preventDefault();
  const missing = FORM.map(([name]) => name).find((name) => !s.form[name].trim());
  if (missing) { s.error = "Fill in all three."; shell.render(); focusOn(`[name=${missing}]`); return; }
  s.error = "";
  const ok = await run("connect", async (mine) => {
    put(info, await api("PUT", "/api/jira", Object.fromEntries(Object.entries(mine.form).map(([k, v]) => [k, v.trim()]))));
    mine.form = { ...EMPTY }; // the secret is not kept in the page
  }, (text) => { s.error = text; });
  if (ok) { toast("Signed in to Jira.", "good"); to(chosen(info.data).length ? "try" : "where"); }
}

async function disconnect() {
  const ok = await run("disconnect", async () => {
    await api("DELETE", "/api/jira");
    put(info, await get());
  });
  if (ok) { toast("Jira is disconnected. Its tickets stay as they are."); to("ask"); }
}

function signIn(d) {
  if (d.connected && !d.problem && !s.editing) {
    if (s.leaving) {
      return h("div", { class: "ask", role: "group", "aria-labelledby": "jira-leave-text" },
        h("p", { id: "jira-leave-text" }, "Disconnect Jira? The sign-in and the chosen Jira projects are removed. Tickets that exist stay as they are, and get no more comments."),
        h("div", { class: "button-row" },
          h("button", { class: "btn small", type: "button", "data-keep": "jira-stay", onclick: () => { s.leaving = false; shell.render(); focusOn('[data-keep="jira-leave"]'); } }, "Stay connected"),
          busyButton({ busy: s.busy === "disconnect", label: "Disconnect", busyLabel: "Disconnecting…", kind: "small danger", "data-keep": "jira-leave-now", onclick: disconnect })));
    }
    return [
      h("p", { class: "notice" }, h("span", null, "Signed in to ", h("b", null, d.site))),
      h("div", { class: "button-row jira-main" },
        h("button", { class: "btn go", type: "button", "data-keep": "jira-next", onclick: () => to("where") }, "Next"),
        h("button", { class: "btn ghost", type: "button", "data-keep": "jira-edit", onclick: () => { Object.assign(s, { editing: true, form: { ...EMPTY, site: d.site } }); shell.render(); focusOn("[name=clientId]"); } }, "Change sign-in"),
        h("button", { class: "btn ghost", type: "button", "data-keep": "jira-leave", onclick: () => { s.leaving = true; shell.render(); focusOn('[data-keep="jira-stay"]'); } }, "Disconnect")),
    ];
  }
  return h("form", { class: "sn-form", onsubmit: connect, novalidate: true },
    d.problem ? h("p", { class: "error-text", role: "status" }, `${d.problem} Ask your Atlassian admin for a new client secret.`) : null,
    FORM.map(([name, label, hint, attrs]) => h("label", { class: "field" }, h("strong", null, label), h("span", { class: "hint" }, hint),
      h("input", { class: "input", name, value: s.form[name], "data-keep": `jira-${name}`, autocomplete: "off", spellcheck: "false", maxlength: 500, ...attrs, oninput: (e) => { s.form[name] = e.target.value; } }))),
    s.editing && chosen(d).length ? h("p", { class: "hint" }, "Another site address removes the Jira projects you chose.") : null,
    s.error ? h("p", { class: "error-text", role: "alert" }, s.error) : null,
    who("You, 1 minute. We try the sign-in before anything is stored."),
    h("div", { class: "button-row jira-main" },
      busyButton({ busy: s.busy === "connect", type: "submit", kind: "go", label: "Sign in", busyLabel: "Signing in…", "data-keep": "jira-connect" }),
      s.editing ? h("button", { class: "btn ghost", type: "button", onclick: () => { Object.assign(s, { editing: false, error: "", form: { ...EMPTY } }); shell.render(); focusOn('[data-keep="jira-edit"]'); } }, "Cancel") : null));
}

// ------------------------------------------------------------------- 3. where the tickets go

function edit(r) {
  Object.assign(s, { pick: { ...NONE, repo: r.repo, projectKey: r.projectKey, typeId: r.typeId } });
  findProjects("");
  if (r.projectKey) findTypes();
  shell.render();
  focusOn('[data-keep="jira-project"]');
}

async function ask(path, answer) {
  const mine = s.pick, n = ++seq;
  Object.assign(mine, { loading: true, error: "" });
  shell.render();
  let got = null;
  try { got = await api("GET", path); } catch (e) { if (e.signedOut) return; if (mine === s.pick) mine.error = e.message; }
  if (mine !== s.pick) return;
  if (n === seq) mine.loading = false;
  if (got) answer(mine, got);
  shell.render();
}

const findProjects = (q) => ask(`/api/jira/projects?q=${encodeURIComponent(q)}`, (p, got) => { if (p.q.trim() === q) Object.assign(p, { projects: got.projects, more: got.more || Boolean(q) }); });
function findTypes() {
  const key = s.pick.projectKey;
  s.pick.types = null;
  return ask(`/api/jira/types?project=${encodeURIComponent(key)}`, (p, got) => {
    if (p.projectKey !== key) return;
    p.types = got.types;
    const fine = got.types.filter((t) => t.usable);
    if (!fine.some((t) => t.id === p.typeId)) p.typeId = fine.length === 1 ? fine[0].id : "";
  });
}

function search(q) {
  s.pick.q = q;
  clearTimeout(timer);
  timer = setTimeout(() => findProjects(q.trim()), 300);
}

async function saveChoice(event) {
  event.preventDefault();
  const { repo, projectKey, typeId } = s.pick;
  if (projectKey && !typeId) { s.pick.error = "Choose a type of ticket."; shell.render(); focusOn('[data-keep="jira-type"]'); return; }
  s.pick.error = "";
  const ok = await run("save", async () => {
    const { jira } = await api("PUT", `/api/repos/${encodeURIComponent(repo)}/jira`, projectKey ? { projectKey, typeId } : { projectKey: "" });
    const now = { projectKey: "", projectName: "", typeId: "", typeName: "", ...jira };
    put(info, { ...info.data, routes: info.data.routes.map((r) => (r.repo === repo ? { repo, ...now } : r)) });
  }, (text) => { s.pick.error = text; });
  if (!ok) return;
  Object.assign(s, { pick: { ...NONE }, steps: null, made: null });
  shell.render();
  focusOn(`[data-keep="jira-change-${CSS.escape(repo)}"]`);
}

function chooser(r) {
  const p = s.pick;
  const list = [...(p.projects || [])];
  if (p.projectKey && !list.some((x) => x.key === p.projectKey)) list.unshift({ key: p.projectKey, name: r.projectKey === p.projectKey ? r.projectName : p.projectKey });
  const barred = (p.types || []).filter((t) => !t.usable);
  return h("form", { class: "sn-form jira-choice", onsubmit: saveChoice },
    p.more ? h("label", { class: "field" }, h("strong", null, "Find a Jira project"),
      h("input", { class: "input", type: "search", value: p.q, "data-keep": "jira-find", placeholder: "Type part of the name", autocomplete: "off",
        onkeydown: (e) => { if (e.key === "Enter") e.preventDefault(); },
        oninput: (e) => { if (e.isComposing) p.q = e.target.value; else search(e.target.value); }, oncompositionend: (e) => search(e.target.value) })) : null,
    h("label", { class: "field" }, h("strong", null, "Jira project"),
      h("select", { class: "input", "data-keep": "jira-project", "aria-label": "Jira project", onchange: (e) => { Object.assign(p, { projectKey: e.target.value, typeId: "", types: null, error: "" }); if (p.projectKey) findTypes(); else { seq++; p.loading = false; shell.render(); } } },
        h("option", { value: "", selected: !p.projectKey }, "No tickets"),
        list.map((x) => h("option", { value: x.key, selected: x.key === p.projectKey }, `${x.name} (${x.key})`)))),
    p.projectKey && p.types ? h("label", { class: "field" }, h("strong", null, "Type of ticket"),
      h("select", { class: "input", "data-keep": "jira-type", "aria-label": "Type of ticket", onchange: (e) => { p.typeId = e.target.value; p.error = ""; shell.render(); } },
        h("option", { value: "", selected: !p.typeId }, "Choose a type"),
        p.types.map((t) => h("option", { value: t.id, selected: t.id === p.typeId, disabled: !t.usable }, t.name)))) : null,
    barred.length ? h("ul", { class: "hint jira-barred" }, barred.map((t) => h("li", null, h("b", null, t.name), " cannot be used. ", t.why))) : null,
    h("p", { class: p.error ? "error-text" : "hint", role: "status" }, p.error || (p.loading ? "Looking in Jira…" : p.projects && !p.projects.length ? "No Jira project found." : "")),
    h("div", { class: "button-row jira-main" },
      busyButton({ busy: s.busy === "save", type: "submit", kind: "go", label: "Save", busyLabel: "Saving…", "data-keep": "jira-save" }),
      h("button", { class: "btn ghost", type: "button", onclick: () => { s.pick = { ...NONE }; seq++; shell.render(); focusOn(`[data-keep="jira-change-${CSS.escape(r.repo)}"]`); } }, "Cancel")));
}

function where(d) {
  if (!d.routes.length) return [h("p", null, "Add a project to the crew room first."), h("div", { class: "button-row jira-main" }, h("a", { class: "btn go", href: "#agents" }, "Open Agents"))];
  return [
    h("p", null, "Choose for each of your projects which Jira project gets its tickets. Jira projects for customer service are not in the list, because customers can read comments there."),
    h("ul", { class: "jira-routes" }, d.routes.map((r) => h("li", null, s.pick.repo === r.repo ? [h("strong", null, r.repo), chooser(r)] : h("div", { class: "jira-route" },
      h("div", null, h("strong", null, r.repo), h("p", { class: "hint" }, r.projectKey ? `${r.projectName}, ${r.typeName}` : "No tickets")),
      h("button", { class: `btn ${!s.pick.repo && !chosen(d).length && r === d.routes[0] ? "go" : ""}`, type: "button", "data-keep": `jira-change-${r.repo}`, "aria-label": `${r.projectKey ? "Change" : "Choose"} the Jira project of ${r.repo}`,
        "aria-disabled": s.busy ? "true" : null, onclick: () => { if (!s.busy) edit(r); } }, r.projectKey ? "Change" : "Choose"))))),
    s.pick.repo ? null : who("You, 1 minute."),
    !s.pick.repo && chosen(d).length ? h("div", { class: "button-row jira-main" }, h("button", { class: "btn go", type: "button", "data-keep": "jira-next", onclick: () => to("try") }, "Next")) : null,
  ];
}

// ------------------------------------------------------------------- 4. try it

const CHECKS = { "sign-in": "Sign in", project: "Jira project", type: "Type of ticket", "may-create": "Permission" };
const tried = (d) => chosen(d).find((r) => r.repo === s.tryRepo) || chosen(d)[0];

const check = (repo) => {
  Object.assign(s, { steps: null, checkError: "", made: null });
  return run("check", async (mine) => { mine.steps = (await api("POST", "/api/jira/check", { repo })).steps; }, (text) => { s.checkError = text; });
};
const makeOne = (repo) => {
  Object.assign(s, { checkError: "", made: null });
  return run("test", async (mine) => { mine.made = await api("POST", "/api/jira/test", { repo }); }, (text) => { s.checkError = text; });
};

function tryIt(d) {
  const r = tried(d);
  if (!r) return [h("p", null, "Choose a Jira project first."), h("div", { class: "button-row jira-main" }, h("button", { class: "btn go", type: "button", onclick: () => to("where") }, "Choose a Jira project"))];
  const green = s.steps?.length === 4 && s.steps.every((x) => x.ok);
  return [
    h("p", null, "The check looks if everything is in place. It makes nothing in Jira."),
    chosen(d).length > 1 ? h("label", { class: "field" }, h("strong", null, "Project"),
      h("select", { class: "input", "data-keep": "jira-try", "aria-label": "Project", onchange: (e) => { Object.assign(s, { tryRepo: e.target.value, steps: null, made: null, checkError: "" }); shell.render(); } },
        chosen(d).map((x) => h("option", { value: x.repo, selected: x === r }, `${x.repo}: ${x.projectName}`)))) : h("p", { class: "hint" }, `${r.repo}: tickets go to ${r.projectName}, ${r.typeName}.`),
    s.steps ? h("ul", { class: "checks", role: "status" }, s.steps.map((x) => h("li", { class: x.ok ? "ok" : "bad" },
      h("span", { class: "step-dot", "aria-hidden": "true" }, x.ok ? svg(ICON.check) : svg(ICON.x)),
      h("div", null, h("strong", null, CHECKS[x.step] || x.step, h("span", { class: "sr" }, x.ok ? " (works)" : " (does not work)")), h("p", { class: "hint" }, x.plain))))) : null,
    s.checkError ? h("p", { class: "error-text", role: "alert" }, s.checkError) : null,
    s.made ? h("p", { class: "notice", role: "status" }, h("span", null, "The test ticket is there: ", h("a", { href: s.made.url, target: "_blank", rel: "noopener noreferrer" }, s.made.key), ". You can close it in Jira.")) : null,
    green ? h("p", null, "It works. A case that needs a person gets a ticket about 10 minutes after we asked. A person closes it. The agent only adds comments.") : who("You, 1 minute."),
    h("div", { class: "button-row jira-main" },
      green ? h("button", { class: "btn go", type: "button", "data-keep": "jira-finish", onclick: () => finished() }, "Finish") : null,
      busyButton({ busy: s.busy === "check", label: s.steps ? "Check again" : "Check it", busyLabel: "Checking…", kind: green ? "" : "go", "data-keep": "jira-check", onclick: () => check(r.repo) }),
      green ? busyButton({ busy: s.busy === "test", label: "Make one test ticket", busyLabel: "Making it…", kind: "ghost", "data-keep": "jira-test", onclick: () => makeOne(r.repo) }) : null),
    green && !s.made ? h("p", { class: "hint" }, "The test ticket is a real ticket in your Jira.") : null,
  ];
}

// ------------------------------------------------------------------- drawing

const who = (text) => h("p", { class: "hint jira-who" }, text);

const PICTURE = '<svg class="jira-picture" width="96" height="72" viewBox="0 0 32 24" shape-rendering="crispEdges" aria-hidden="true"><path fill="#fff1e8" d="M0 0h32v24H0z"/><path fill="#ec7a47" d="M3 8h9v8H3zM5 6h5v2H5z"/><path fill="#111" d="M5 10h1v2H5zM9 10h1v2H9z"/><path fill="#6b6356" d="M14 11h1v1h-1zM16 11h1v1h-1zM18 11h1v1h-1z"/><path fill="#fff" d="M20 4h10v16H20z"/><path fill="#111" d="M20 3h10v1H20zM20 20h10v1H20zM19 4h1v16h-1zM30 4h1v16h-1z"/><path fill="#cdc2b0" d="M22 11h6v1h-6zM22 14h6v1h-6zM22 17h4v1h-4z"/><path fill="#2f9e4f" d="M22 6h3v3h-3z"/></svg>';
const HEADS = { ask: ["Ask your Atlassian admin", askAdmin], "sign-in": ["Sign in to Jira", signIn], where: ["Which Jira project?", where], try: ["Try it", tryIt] };

function draw(d) {
  const part = here(d), n = PARTS.indexOf(part), [heading, body] = HEADS[part];
  return h("section", { class: "sn-block frame jira-step", "aria-labelledby": "jira-part", "data-place": "setup.jira" },
    svg(PICTURE),
    h("div", { class: "jira-where" },
      n ? h("button", { class: "btn ghost", type: "button", "data-keep": "jira-back", "aria-disabled": s.busy ? "true" : null, onclick: () => { if (!s.busy) to(PARTS[n - 1]); } }, "Back") : null,
      h("span", { class: "hint" }, `${n + 1} of ${PARTS.length}`)),
    h("h3", { id: "jira-part", tabindex: "-1" }, heading),
    d.problem && part !== "sign-in" ? banner("bad", h("p", null, d.problem, " ", h("button", { class: "link-btn", type: "button", onclick: () => to("sign-in") }, "Sign in again"))) : null,
    body(d));
}

export const guide = () => show(info, () => load(info, get), draw, { rows: 3 });

export const render = () => [
  h("a", { class: "back", href: "#setup", "data-keep": "back" }, "Setup"),
  h("header", { class: "page-head" }, h("div", null, h("h2", { tabindex: "-1" }, "Jira"),
    h("p", null, "Get a Jira ticket when a person has to act. You can also do this later."))),
  guide(),
];
