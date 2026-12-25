// Channels: what is connected, read once for every screen, and the dialogs about them.
//
//   now()                 the last answer of GET /api/channels, or null; refresh() reads it again
//   sendTest(id), sayArrived(id, arrived)      the test message, and what the person saw. id "" = the alert e-mail
//   line(repo)            who hears about a project, on its card
//   openProject(name), openAll(), openOne(id)  the dialogs: for one project, for every project without
//                         channels of its own, and the sheet of one channel
//
// A channel is connected in the guide of Setup (guide.js) and ticked here or on an agent (sees.js).

import { ClickSounds } from "./clicks.js";
import { h, svg, ICON } from "./dom.js";
import * as rules from "./rules.js";
import { api, askAbout, banner, box, busyButton, clear, drawerBack, focusOn, keepFocus, load, modal, shell, show, toast, when } from "./ui.js";
import { channelRow, closeTag, tagButton } from "./picker.js";
import { KIND, picture } from "./icons.js";

const all = box();
export const now = () => all.data;
export const refresh = () => load(all, () => api("GET", "/api/channels"), { quiet: true });
export const find = (id) => all.data?.channels.find((c) => c.id === id) || null;

export async function sendTest(id) {
  const { sent, problem } = await api("POST", id ? `/api/channels/${id}/test` : "/api/settings/notify/test");
  if (!sent) throw new Error(problem);
}

// What usually stops a message, when it did not arrive.
export async function sayArrived(id, arrived) {
  const { causes = [] } = await api("POST", id ? `/api/channels/${id}/confirm` : "/api/settings/notify/confirm", { arrived });
  await changed();
  return arrived ? null : causes;
}

// Something was changed here: the board and the list are read again.
export async function changed() {
  shell.changes++;
  await Promise.all([refresh(), shell.refreshBoard()]);
}

// The places a channel is used in: "" is everything without channels of its own.
export const pathOf = (place) => (place ? `/api/repos/${encodeURIComponent(place)}/owner` : "/api/settings/notify");
const placesOf = (c) => [...(c.default ? [""] : []), ...c.usedBy];
const inWords = (place) => place || "every project without its own";
export const usedBy = (c) => { const places = placesOf(c).map(inWords); return places.length ? `Used by ${rules.listed(places)}.` : "Nobody uses it yet. Tick it on an agent."; };

// Tag this person ("" for nobody) in a channel, in each of these places.
export async function tag(id, places, person) {
  for (const place of places) {
    const mentions = rules.mentionsOf(all.data.channels, place);
    if (person) mentions[id] = person; else delete mentions[id];
    await api("PUT", pathOf(place), { mentions });
  }
}

// ----------------------------------------------------------------- the dialog

const NEW = { view: "", repo: "", id: "", from: "", draft: null, always: null, busy: "", error: "", asked: false, causes: null, renaming: null, link: null, removing: false };
const s = { ...NEW };
let visit = 0; // an answer that comes after the dialog was closed belongs to nobody

export const isOpen = () => Boolean(s.view);
function forget() { visit++; Object.assign(s, NEW); closeTag(); }
export function reset() { forget(); clear(all); }

function open(view, from, more = {}) {
  forget();
  Object.assign(s, { view, from, ...more });
  shell.render();
  focusOn(".channels-dialog header button");
  refresh().then(() => shell.render()); // also when nothing is new: the first time this ends the waiting
}
export const openProject = (repo) => open("project", `channels-${repo}`, { repo });
export const openAll = (from) => open("all", from);
export const openOne = (id, from) => open("one", from, { id });

export function close() {
  if (s.busy) return; // the answer belongs to this dialog
  const { from } = s;
  forget();
  shell.render();
  focusOn(`[data-keep="${CSS.escape(from)}"]`);
}

// Runs one request of this dialog. True when it worked; what went wrong stays in it.
async function run(busy, fn) {
  if (s.busy) return false;
  const mine = visit;
  Object.assign(s, { busy, error: "" }); shell.render();
  let ok = true;
  try { await fn(); } catch (e) { ok = false; if (mine === visit && !e.signedOut) s.error = e.message; }
  if (mine !== visit) return false;
  s.busy = "";
  shell.render();
  return ok;
}

// ------------------------------------------------------------------- did it arrive

async function tryIt(id) {
  Object.assign(s, { asked: false, causes: null });
  const ok = await run("test", () => sendTest(id));
  s.asked = ok;
  shell.render();
  keepFocus(ok ? '[data-keep="arrived-yes"]' : '[data-keep="send-test"]');
}

async function answer(id, arrived) {
  if (await run(arrived ? "yes" : "no", async () => { s.causes = await sayArrived(id, arrived); })) s.asked = false;
  shell.render();
  keepFocus('[data-keep="send-test"]', ".channels-dialog header button");
}

function testArea(id, name) {
  if (s.asked) {
    return h("div", { class: "ask", role: "group", "aria-labelledby": "arrived" },
      h("p", { id: "arrived", role: "status" }, h("strong", null, "Did it arrive? "), `We sent a test ${id ? `message to ${name}` : "e-mail"}. It can take a minute.`),
      h("div", { class: "button-row" },
        busyButton({ busy: s.busy === "yes", label: "Yes, it arrived", busyLabel: "Saving…", kind: "go small", "data-keep": "arrived-yes", onclick: () => answer(id, true) }),
        busyButton({ busy: s.busy === "no", label: "No", busyLabel: "One moment…", kind: "small", "data-keep": "arrived-no", onclick: () => answer(id, false) })));
  }
  return [
    s.causes ? banner("", h("div", { role: "status" }, h("p", null, h("strong", null, "This is what usually stops it:")), h("ol", null, s.causes.map((c) => h("li", null, c))))) : null,
    h("div", null, busyButton({ busy: s.busy === "test", label: s.causes ? "Send again" : id ? "Send a test" : "Send a test e-mail", busyLabel: "Sending…", kind: "small", "data-keep": "send-test", onclick: () => tryIt(id) })),
  ];
}

// ------------------------------------------------------------- for a project, or for every project

const repoOf = (name) => shell.state.board.repos.find((r) => r.name === name);
const choice = () => s.draft || (s.repo ? rules.hears(repoOf(s.repo)) : { channels: all.data.defaults, mentions: rules.mentionsOf(all.data.channels, "") });

async function save(event) {
  event.preventDefault();
  const { repo } = s, chosen = choice();
  let news = "Saved.", failed = false;
  const ok = await run("save", async () => {
    const said = await api("PUT", pathOf(repo), { ...chosen, ...(s.always === null || !provenIn(chosen.channels) ? {} : { alwaysEmail: s.always }) });
    const agent = shell.state.board.agents.find((a) => a.id === repoOf(repo)?.agent);
    if (repo) news = rules.ownerNews(repo, chosen.channels.length, said.agentSlack, agent?.name || "Your agent", shell.state.board.channels.length, all.data.email.set);
    failed = said.agentSlack === "failed";
    await changed();
    Object.assign(s, { draft: null, always: null });
  });
  if (!ok) return;
  if (failed) ClickSounds.fail();
  toast(news, failed ? "bad" : "good");
  if (!failed) close();
}

// Without a confirmed channel among the chosen ones, e-mail always goes out too.
const provenIn = (ids) => all.data.channels.some((c) => ids.includes(c.id) && c.confirmedAt);
const connectMore = (text) => h("a", { class: "link-btn", href: "#setup/messages", "data-keep": "connect-more", onclick: () => { forget(); } }, text);

function drawChoice(data) {
  const { channels, mentions } = choice();
  const proven = provenIn(channels);
  const always = s.always ?? data.email.always;
  return [
    h("p", null, s.repo ? "When something goes wrong with this project, we post where your team already talks."
      : "Alarms without a project, and projects without channels of their own, go here."),
    data.channels.length ? channelRow({ place: "dialog", label: "Channels", all: data.channels, defaults: data.defaults, chosen: channels, mentions,
      email: data.email.set, none: s.repo ? undefined : rules.defaultsLine([], [], data.email.set), change: (next) => { s.draft = next; shell.render(); } }) : h("p", { class: "hint" }, "No channel is connected yet."),
    h("div", null, connectMore(data.channels.length ? "Connect more in Setup" : "Connect a channel in Setup")),
    s.repo ? null : h("section", { class: "channel", "aria-labelledby": "email-title" },
      h("header", null, h("h3", { id: "email-title" }, "E-mail"), h("span", { class: data.email.set && data.email.confirmedAt && !data.email.problem ? "notice" : "hint unproven" }, rules.emailState(data.email))),
      askAbout({ place: "setup.messages", question: "How do I set the alert e-mail?" }),
      data.email.problem ? h("p", { class: "error-text", role: "status" }, data.email.problem) : null,
      data.email.set ? null : banner("bad", h("p", null, "No alert e-mail is set. Ask your admin to add ALERT_EMAILS in project.env. It is what still reaches people when a channel stops working.")),
      h("label", { class: "switch" },
        h("input", { type: "checkbox", checked: always || !proven, disabled: !proven, "data-keep": "always-email", "aria-describedby": "always-about", onchange: (e) => { s.always = e.target.checked; } }),
        h("span", null, h("strong", null, "Always e-mail what needs a person"), h("span", { class: "hint", id: "always-about" },
          proven ? "Also when it went to Slack or Teams." : "You can turn this off once a channel is confirmed."))),
      data.email.set ? testArea("", "") : null),
  ];
}

// ------------------------------------------------------------------- one channel

// The agent's own app in Slack is a second one from AWS, so it is never part of the main way.
const FINDINGS = {
  off: "Not set up", "not-registered": "Not set up", "pending-confirmation": "Waiting: press Authorize in the channel", invalid: "AWS says this link does not work",
  "one-only": "AWS lets an agent post in one channel only, and it posts in another one", valid: "The agent posts its findings here",
};

const linkAgents = (c) => run("link", async () => {
  for (const place of c.usedBy) await api("PUT", pathOf(place), { link: true }); // no lists: ours may be old
  await changed();
});

const findings = (c) => h("details", { class: "more", "data-keep": "agent-in-slack" }, h("summary", null, "Let the agent post its findings here"),
  h("div", { class: "findings" }, h("p", { class: c.agentPosts === "valid" ? "notice" : "unproven", role: "status" }, FINDINGS[c.agentPosts] || FINDINGS.off),
    h("p", { class: "hint" }, "This is a second app from AWS. The messages of the crew room arrive without it."),
    h("ol", { class: "how" },
      h("li", null, "In AWS Ops Agent, under Capability providers, register Slack. An AWS admin and a Slack admin do that once."),
      h("li", null, "In the channel, type /invite @AWS Ops Agent and pick the one with your Region in its name."),
      h("li", null, c.usedBy.length ? "Press Link the agent. Then press Authorize on the message that AWS posts in the channel." : "Tick this channel on an agent. Then press Authorize on the message that AWS posts in the channel.")),
    c.usedBy.length ? h("div", null, busyButton({ busy: s.busy === "link", label: "Link the agent", busyLabel: "Linking…", kind: "small", "data-keep": "link-agent", onclick: () => linkAgents(c) })) : null));

function oneField({ key, label, hint, attrs, busy, save: send }) {
  return h("form", { class: "ask", novalidate: true, onsubmit: (e) => { e.preventDefault(); if (s[key].trim()) send(s[key].trim()); } },
    h("label", { class: "field" }, h("strong", null, label), hint ? h("span", { class: "hint" }, hint) : null,
      h("input", { class: "input", value: s[key], autocomplete: "off", spellcheck: "false", "data-keep": `channel-${key}`, oninput: (e) => { s[key] = e.target.value; }, ...attrs })),
    h("div", { class: "button-row" }, busyButton({ busy: s.busy === busy, type: "submit", kind: "small go", label: "Save", busyLabel: "Saving…", "data-keep": "channel-save" }),
      h("button", { class: "btn small ghost", type: "button", onclick: () => toggle(key, null) }, "Cancel")));
}

// One of the small questions of a sheet at a time.
function toggle(key, value) {
  Object.assign(s, { renaming: null, link: null, removing: false, error: "", [key]: value });
  shell.render();
  focusOn(key === "removing" ? value ? '[data-keep="channel-stay"]' : '[data-keep="ask-removing"]' : value === null ? `[data-keep="ask-${key}"]` : `[data-keep="channel-${key}"]`);
}

const change = (id, body) => run("change", async () => {
  await api("PUT", `/api/channels/${id}`, body);
  await changed();
  Object.assign(s, { renaming: null, link: null });
});

async function remove(c) {
  const ok = await run("remove", async () => { await api("DELETE", `/api/channels/${c.id}`); await changed(); });
  if (!ok) { await changed(); return; } // it may be half removed: the list says so
  toast(`${rules.channelName(c)} is removed. No messages go here any more.`, "good");
  close();
}

function lastOne(c) {
  if (!c.default || all.data.defaults.length > 1) return "";
  return all.data.email.set ? " It is the last channel for every project, so those messages go to the alert e-mail."
    : " It is the last channel for every project, so nobody hears about alarms without a project until you choose another.";
}

function drawOne(c) {
  const places = placesOf(c), state = rules.tileState(c), name = rules.channelName(c);
  const act = (key, value, label) => h("button", { class: "btn small ghost", type: "button", "data-keep": `ask-${key}`, "aria-disabled": s.busy ? "true" : null, onclick: () => !s.busy && toggle(key, value) }, label);
  return [
    h("div", { class: "channel-top" }, picture(KIND[c.kind], 56), h("div", null, h("p", { class: state.bad ? "unproven" : "notice" }, state.note), h("p", null, usedBy(c)),
      c.lastOkAt ? h("p", { class: "hint" }, "Last message sent ", when(c.lastOkAt), ".") : null)),
    testArea(c.id, name),
    c.kind === "slack" && places.length ? h("ul", { class: "tags-of" }, places.map((place) => h("li", null, h("span", null, `For ${inWords(place)}`),
      tagButton({ key: `one-${place}`, name: `${name}, for ${inWords(place)}`, who: c.mentions[place], save: (person) => run("tag", async () => { await tag(c.id, [place], person); await changed(); }) })))) : null,
    c.kind === "slack" ? findings(c) : null,
    s.renaming !== null ? oneField({ key: "renaming", label: "What do you call it?", busy: "change", attrs: { maxlength: 80 }, save: (text) => change(c.id, { name: text }) }) : null,
    s.link !== null ? oneField({ key: "link", label: "New link from Teams", hint: "Your apps, tags and history stay. Send a test afterwards.", busy: "change", attrs: { type: "password", class: "input mono", placeholder: "https://…", maxlength: 2000 }, save: (text) => change(c.id, { address: text }) }) : null,
    s.removing ? h("div", { class: "ask", role: "group", "aria-label": `Remove ${name}?` },
      h("p", null, h("strong", null, `Remove ${name}? `), places.length ? `${usedBy(c)} No messages go here any more.` : "No messages go here any more.", c.kind === "teams" ? " The link is deleted." : "", lastOne(c)),
      h("div", { class: "button-row" }, h("button", { class: "btn small", type: "button", "data-keep": "channel-stay", onclick: () => toggle("removing", false) }, "Keep it"),
        busyButton({ busy: s.busy === "remove", label: "Remove", busyLabel: "Removing…", kind: "small danger", "data-keep": "channel-remove", onclick: () => remove(c) }))) : null,
    h("div", { class: "button-row" }, s.renaming === null ? act("renaming", c.name, "Rename") : null, c.kind === "teams" && s.link === null ? act("link", "", "Use another link") : null, s.removing ? null : act("removing", true, "Remove")),
  ];
}

// ------------------------------------------------------------------- drawing

export function line(repo) {
  const { missing, text } = rules.channelLine(repo, shell.state.board.channels);
  return h("div", { class: `owner-line ${missing ? "missing" : ""}` }, h("span", null, svg(ICON.bell), h("span", null, missing ? null : h("span", { class: "sr" }, "Messages go to "), text)),
    h("button", { class: "btn ghost small", type: "button", "data-keep": `channels-${repo.name}`, onclick: () => openProject(repo.name),
      "aria-label": `${missing ? "Choose" : "Change"} who hears about ${repo.name}` }, missing ? "Choose" : "Change"));
}

export function render() {
  const c = find(s.id);
  if ((s.repo && !repoOf(s.repo)) || (s.view === "one" && all.data && !c && !s.busy)) { forget(); return null; } // a colleague removed it
  const title = s.view === "one" ? (c ? rules.channelName(c) : "Channel") : s.repo ? `Who should hear about ${s.repo}?` : "For every project without its own channels";
  const body = show(all, () => load(all, () => api("GET", "/api/channels")), (data) => (s.view === "one" ? c && drawOne(c) : drawChoice(data)), { rows: 2 });
  const parts = [body, s.error ? [h("p", { class: "error-text", role: "alert" }, s.error), askAbout({ error: s.error })] : null];
  return drawerBack(close, h("div", { class: "drawer frame owner-dialog channels-dialog", role: "dialog", "aria-modal": modal(), "aria-labelledby": "owner-title", "aria-busy": s.busy ? "true" : null },
    h("header", null, h("h2", { id: "owner-title" }, title), h("button", { class: "btn ghost small", type: "button", onclick: close }, "Close")),
    s.view === "one" ? h("div", { class: "drawer-body" }, parts) : h("form", { class: "drawer-body", id: "channels-form", onsubmit: save, novalidate: true }, parts),
    s.view === "one" || !all.data ? null : h("footer", { class: "save-foot" }, h("p", null),
      busyButton({ busy: s.busy === "save", kind: "go", label: "Save", busyLabel: "Saving…", "data-keep": "channels-save", type: "submit", form: "channels-form" }))));
}
