// Other tools: servers that take a key and let agents read more places, like docs or monitoring.
//
// For Setup (setup.js) this is the step "tools", and a page of its own at #setup/tools:
//   step      what the path says about it: id, title, about, who, icon
//   open()    loads it; refresh() again without a flicker; reset() forgets everything
//   render()  the page; body() the same without the heading, for inside the path
//   card()    the card for "What is connected"
// For an agent's sheet (app.js):
//   pick(agent, draft, changed)   the tiles with a tick; writes draft.tools and calls changed()
//   nameOf(id)                    what a server is called

import { h, svg, ICON } from "./dom.js";
import { api, banner, box, busyButton, clear, focusOn, keepFocus, load, report, shell, show, toast } from "./ui.js";

export const step = {
  id: "tools",
  title: "Other tools",
  about: "Let agents read more places, like your docs or your monitoring.",
  who: "You, with a key that can only read.",
  icon: ICON.plug,
};

const WAITS = "While an agent uses other tools, its fixes always wait for a person.";
const list = box();
const NEW = { kind: "bearer", token: "", header: "", value: "" };
const s = { reset() { Object.assign(this, { form: "", at: 1, name: "", url: "", auth: { ...NEW }, found: null, picked: new Set(), busy: "", error: "", removing: "" }); } };
s.reset(); // form: "" (closed), "new", or the id of the server that is changed or finished

const get = () => api("GET", "/api/tools");
export const open = () => load(list, get, { quiet: Boolean(list.data) });
export const refresh = () => load(list, get, { quiet: true });
export function reset() { s.reset(); clear(list); }

const onBoard = () => shell.state.board?.tools || [];
export const nameOf = (id) => onBoard().find((t) => t.id === id)?.name || "a removed one";
const users = (tool) => tool.agents.map((id) => shell.state.board.agents.find((a) => a.id === id)?.name).filter(Boolean);
const count = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

// ------------------------------------------------------------------- doing

async function run(busy, fn) {
  if (s.busy) return false;
  Object.assign(s, { busy, error: "" }); shell.render();
  let ok = true;
  try { await fn(); } catch (e) { ok = false; if (!e.signedOut) s.error = e.message; }
  s.busy = "";
  shell.render();
  return ok;
}

function start(id) {
  s.reset();
  Object.assign(s, { form: id, at: id === "new" ? 1 : 2 });
  shell.render();
  focusOn(id === "new" ? "[name=tools-url]" : "[name=tools-key]");
}

function cancel() { // the key does not stay in the page
  const from = s.form;
  s.reset();
  shell.render();
  focusOn(from === "new" ? '[data-keep="tools-add"], [name=tools-url]' : `[data-keep="tools-change-${CSS.escape(from)}"]`);
}

function back() {
  Object.assign(s, { at: s.at - 1, error: "", found: null });
  shell.render();
  focusOn(s.at === 1 ? "[name=tools-url]" : "[name=tools-key]");
}

function stop(text, field) { s.error = text; shell.render(); focusOn(`[name=${field}]`); }

const key = () => (s.auth.kind === "bearer" ? { kind: "bearer", token: s.auth.token.trim() }
  : { kind: "header", header: s.auth.header.trim(), value: s.auth.value.trim() });

function toKey(event) {
  event.preventDefault();
  if (!/^https:\/\/[^/\s]+\.[^/\s]+/.test(s.url.trim())) return stop("Type the whole address. It starts with https://", "tools-url");
  if (!s.name.trim()) return stop("Give it a name, so that your team knows what it is.", "tools-name");
  Object.assign(s, { at: 2, error: "" });
  shell.render();
  focusOn("[name=tools-key]");
}

async function look(event) {
  event.preventDefault();
  const auth = key();
  if (auth.kind === "header" && !auth.header) return stop("Type the name of the header.", "tools-header");
  if (!(auth.token || auth.value)) return stop("Paste the key.", "tools-key");
  // For a server we already have, its address is only known to AWS, so the server looks it up.
  const ok = await run("look", async () => {
    s.found = await (s.form === "new" ? api("POST", "/api/tools/look", { url: s.url.trim(), auth }) : api("POST", `/api/tools/${s.form}/look`, { auth }));
    const before = list.data?.tools.find((t) => t.id === s.form)?.tools.map((t) => t.name) || [];
    const names = s.found.tools.map((t) => t.name);
    const kept = names.filter((n) => before.includes(n));
    s.picked = new Set(kept.length ? kept : names);
    s.at = 3;
  });
  focusOn(ok ? '[data-keep="tools-found"]' : "[name=tools-key]");
}

async function save(event) {
  event.preventDefault();
  if (!s.picked.size) { s.error = "Tick at least one."; shell.render(); return; }
  const fresh = s.form === "new", id = s.form;
  let name = s.name.trim(), later = [];
  const ok = await run("save", async () => {
    const body = { auth: key(), tools: [...s.picked] };
    const done = await (fresh ? api("POST", "/api/tools", { ...body, name, url: s.url.trim() }) : api("PUT", `/api/tools/${id}`, body));
    name = done.tool.name;
    later = done.later || [];
    s.auth = { ...NEW }; // AWS has it now
  });
  if (!ok) return;
  s.reset();
  shell.changes++;
  toast(later.length ? `Saved. ${later.join(" and ")} gets it at the next start.` : fresh ? `${name} is connected. Now tick it on an agent.` : `${name} is saved.`, "good");
  await Promise.all([refresh(), shell.refreshBoard()]);
  shell.render();
  keepFocus('[data-keep="tools-agents"]', '[data-keep="tools-add"]', "#content h2");
}

function askRemove(id) { Object.assign(s, { removing: id, error: "" }); shell.render(); focusOn('[data-keep="tools-stay"]'); }

function keep() {
  const id = s.removing;
  Object.assign(s, { removing: "", error: "" });
  shell.render();
  focusOn(`[data-keep="tools-remove-${CSS.escape(id)}"]`);
}

async function remove(tool) {
  let left = false, failed = null;
  await run("remove", async () => {
    try { left = (await api("DELETE", `/api/tools/${tool.id}`)).inConsole; } catch (e) { failed = e; }
  });
  s.removing = "";
  if (failed) report(failed);
  else {
    shell.changes++;
    toast(left ? `No agent uses ${tool.name} any more. Your admin can also remove it in the AWS console.` : `${tool.name} is removed.`);
  }
  await Promise.all([refresh(), shell.refreshBoard()]);
  shell.render();
  keepFocus('[data-keep="tools-add"]', "#content h2");
}

// ------------------------------------------------------------------- drawing

export function render() {
  return [
    h("a", { class: "back", href: "#setup", "data-keep": "back" }, "Setup"),
    h("header", { class: "page-head" }, h("div", null, h("h2", { tabindex: "-1" }, step.title), h("p", null, step.about))),
    body(),
  ];
}

export function body() {
  return h("div", { class: "tools-step", "data-place": "setup.tools" }, show(list, () => load(list, get), draw, { rows: 2 }));
}

function draw({ tools, problem }) {
  const form = s.form || (tools.length ? "" : "new");
  if (form && !s.form) Object.assign(s, { form, at: 1 });
  const used = tools.some((t) => t.agents.length);
  return [
    problem ? h("p", { class: "error-text", role: "status" }, problem) : null,
    tools.length ? h("ul", { class: "tool-list" }, tools.map((t) => (t.id === s.form ? h("li", { class: "frame" }, wizard(t)) : row(t)))) : null,
    form === "new" ? h("section", { class: "frame tool-form", "aria-label": "Connect a tool server" }, wizard(null)) : null,
    tools.length && !form ? h("div", { class: "button-row" },
      used || !tools.some((t) => t.state === "ok") ? null : h("a", { class: "btn go", href: "#agents", "data-keep": "tools-agents" }, "Choose who uses it"),
      h("button", { class: "btn", type: "button", "data-keep": "tools-add", onclick: () => start("new") }, svg(ICON.plus), "Add another")) : null,
    tools.length && !form ? h("p", { class: "hint" }, WAITS) : null,
  ];
}

const STATE = { ok: ["Connected", "ok"], unfinished: ["Not finished yet", ""], unsupported: ["Not supported here yet", ""], problem: ["Needs a hand", "bad"] };

function row(t) {
  const names = users(t);
  const [word, tone] = STATE[t.state] || STATE.ok;
  return h("li", { class: "frame tool-row", dataset: { tool: t.id } },
    h("span", { class: "tool-icon", "aria-hidden": "true" }, svg(ICON.plug)),
    h("div", { class: "tool-about" },
      h("strong", null, t.name), h("span", { class: "hint" }, t.host),
      h("span", { class: `tool-state ${tone}` }, word, t.state === "ok" ? `. ${count(t.tools.length, "tool")}, ${names.length ? `used by ${names.join(", ")}` : "no agent uses it yet"}.` : "."),
      t.state === "problem" ? h("p", { class: "error-text", role: "status" }, t.problem) : null,
      t.state === "unfinished" ? h("p", { class: "hint" }, "It was added in the AWS console. Type its key once, so that we can see which of its tools only read.") : null),
    s.removing === t.id ? h("div", { class: "ask", role: "group", "aria-label": `Remove ${t.name}?` },
      h("p", null, `Remove ${t.name}? ${names.length ? `${names.join(" and ")} can no longer read it.` : "No agent uses it."} You need its key to connect it again.`),
      h("div", { class: "button-row" },
        h("button", { class: "btn", type: "button", "data-keep": "tools-stay", onclick: keep }, "Keep it"),
        busyButton({ busy: s.busy === "remove", label: "Remove", busyLabel: "Removing…", kind: "danger", "data-keep": "tools-remove-now", onclick: () => remove(t) })))
      : h("div", { class: "button-row" },
        t.state === "unsupported" || t.gone ? null : h("button", { class: `btn small ${t.state === "unfinished" ? "go" : ""}`, type: "button", "data-keep": `tools-change-${t.id}`,
          "aria-label": `${t.state === "unfinished" ? "Finish" : "Change the tools of"} ${t.name}`, onclick: () => start(t.id) }, t.state === "unfinished" ? "Finish" : "Change"),
        t.state === "unsupported" || t.state === "unfinished" ? null : h("button", { class: "btn small ghost", type: "button", "data-keep": `tools-remove-${t.id}`, "aria-label": `Remove ${t.name}`, onclick: () => askRemove(t.id) }, "Remove")));
}

function field(label, name, value, set, attrs, hint) {
  return h("label", { class: "field" }, h("strong", null, label), hint ? h("span", { class: "hint" }, hint) : null,
    h("input", { class: "input", name, value, "data-keep": name, autocomplete: "off", oninput: (e) => set(e.target.value), ...attrs }));
}

function wizard(tool) {
  const fresh = !tool, at = fresh ? s.at : s.at - 1, of = fresh ? 3 : 2;
  const [heading, submit, parts, button] = s.at === 1 ? ["Address and name", toKey, address(), ["next", "Next", "Next"]]
    : s.at === 2 ? ["Key", look, keyFields(), ["look", "Look at its tools", "Looking…"]]
    : ["What agents may read", save, found(), ["save", fresh ? "Connect" : "Save", fresh ? "Connecting…" : "Saving…"]];
  const [busy, label, busyLabel] = button;
  const none = s.at === 3 && !s.found.tools.length;
  return h("form", { class: "tool-wizard", onsubmit: submit, novalidate: true },
    h("header", null, h("h3", null, tool ? `${tool.name}: ${heading.toLowerCase()}` : heading), h("span", { class: "label num" }, `${at} of ${of}`)),
    parts,
    s.error ? h("p", { class: "error-text", role: "alert" }, s.error) : null,
    h("div", { class: "button-row" },
      none ? null : busyButton({ busy: s.busy === busy, type: "submit", kind: "go", label, busyLabel, "data-keep": "tools-go" }),
      at > 1 ? h("button", { class: `btn ${none ? "" : "ghost"}`, type: "button", "data-keep": "tools-back", onclick: () => !s.busy && back() }, "Back") : null,
      tool || list.data.tools.length ? h("button", { class: "btn ghost", type: "button", "data-keep": "tools-cancel", onclick: () => !s.busy && cancel() }, "Cancel") : null));
}

const address = () => [
  h("p", { class: "hint" }, "Works with servers that take a key. Servers that open a sign-in window are not supported yet."),
  field("Address", "tools-url", s.url, (v) => { s.url = v; }, { type: "url", placeholder: "https://tools.example.com/mcp", autocapitalize: "none", spellcheck: "false", maxlength: 2048 },
    "The address of its MCP server. The maker of the tool gives it."),
  field("Name", "tools-name", s.name, (v) => { s.name = v; }, { placeholder: "Team docs", maxlength: 40 }, "What your team calls it."),
  h("details", { class: "more", "data-keep": "tools-atlassian" }, h("summary", null, "For Jira and Confluence"),
    h("p", null, "Ask your Atlassian admin for two things: to allow API tokens for its MCP server, and to make a key for a service account that can only read.")),
];

function kind(id, label, about) {
  return h("label", { class: "choice" }, h("input", { type: "radio", name: "tools-kind", value: id, checked: s.auth.kind === id, "data-keep": `tools-kind-${id}`,
    onchange: () => { s.auth.kind = id; shell.render(); } }), h("span", null, h("strong", null, label), h("span", { class: "hint" }, about)));
}

function keyFields() {
  const bearer = s.auth.kind === "bearer", slot = bearer ? "token" : "value";
  return [
    h("p", null, h("strong", null, "Use a key that can only read. "), "Then nothing can be changed, whatever the server says about itself."),
    h("fieldset", { class: "choices" }, h("legend", { class: "sr" }, "How the server takes its key"),
      kind("bearer", "A token", "Most servers. It may also be called an access token or a bearer token."),
      kind("header", "A key with a name of its own", "The maker tells you the name, like X-Api-Key.")),
    bearer ? null : field("Name of the header", "tools-header", s.auth.header, (v) => { s.auth.header = v; }, { class: "input mono", placeholder: "X-Api-Key", autocapitalize: "none", spellcheck: "false", maxlength: 64 }),
    field(bearer ? "Token" : "Key", "tools-key", s.auth[slot], (v) => { s.auth[slot] = v; }, { class: "input mono", type: "password", autocomplete: "new-password", maxlength: 8192 },
      "AWS keeps it. It is never shown again."),
  ];
}

function found() {
  const { tools, leftOut } = s.found;
  const others = leftOut ? `${count(leftOut, "tool")} ${leftOut === 1 ? "was" : "were"} left out because ${leftOut === 1 ? "it" : "they"} can change things or ${leftOut === 1 ? "does" : "do"} not say.` : "";
  if (!tools.length) {
    return banner("", h("p", { tabindex: "-1", "data-keep": "tools-found" }, h("strong", null, "None of its tools can be used here. "), others || "This server has no tools for this key."));
  }
  return [
    h("p", { tabindex: "-1", "data-keep": "tools-found" }, h("strong", null, "This server says these tools only read."), " Untick what your agents do not need."),
    h("div", { class: "cartridges tool-tiles" }, tools.map((t) => tile(t.name, s.picked.has(t.name), t.title, null, (on) => { if (on) s.picked.add(t.name); else s.picked.delete(t.name); }))),
    others ? h("p", { class: "hint" }, others) : null,
    h("p", { class: "hint" }, WAITS),
  ];
}

const tile = (id, on, title, about, set) => h("label", { class: "cartridge" },
  h("input", { class: "sr", type: "checkbox", checked: on, "data-keep": `tool-${id}`, onchange: (e) => set(e.target.checked) }),
  h("span", { class: "slot", "aria-hidden": "true" }, svg(ICON.check)), h("span", null, h("strong", null, title), about));

// ------------------------------------------------------------------- elsewhere

// Reads the board only, so it can stand on a page that did not load the list.
export function card() {
  const have = onBoard();
  return h("a", { class: "frame tool-row tool-card", href: "#setup/tools", "data-keep": "card-tools" },
    h("span", { class: "tool-icon", "aria-hidden": "true" }, svg(ICON.plug)),
    h("span", { class: "tool-about" }, h("strong", null, step.title), h("span", { class: "hint" }, have.length ? have.map((t) => t.name).join(", ") : step.about)),
    h("span", { class: "tool-state" }, have.length ? "Add another" : "Set up"));
}

export function pick(agent, draft, changed) {
  const have = onBoard();
  if (!have.length) return null;
  draft.tools ||= [];
  const now = Object.fromEntries((agent.tools || []).map((t) => [t.id, t]));
  return h("section", { class: "section", "aria-labelledby": "agent-tools" },
    h("header", null, h("h3", { id: "agent-tools" }, step.title)),
    h("div", { class: "cartridges tool-tiles" }, have.map((t) => tile(t.id, draft.tools.includes(t.id), t.name, [
      h("span", { class: "about" }, `${count(t.count, "tool")} from ${t.host}`),
      now[t.id]?.problem ? h("span", { class: "error-text" }, now[t.id].problem) : null,
    ], (on) => { draft.tools = on ? [...draft.tools, t.id].sort() : draft.tools.filter((x) => x !== t.id); changed(); }))),
    h("p", { class: "hint" }, WAITS),
    h("a", { class: "link-btn", href: "#setup/tools" }, "Connect more in Setup"));
}
