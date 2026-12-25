// "Where your team hears it": connect a Slack or Teams channel, or try the alert e-mail, one small
// step at a time; and the cards of what is connected.
//
//   step({ repo, adminText, done })   the open step of the setup path, or the guide of "Add another".
//                                     repo: the channel is for this project. adminText: the message for the
//                                     Slack admin. done(): a channel works now, so look at the path again
//   cards()                           every channel with its sheet, the default ones, and the e-mail
//   refresh(), reset()                read again; forget everything
//   list()                            the last answer of GET /api/channels, or null: for picker.channelRow

import { h, svg } from "./dom.js";
import * as rules from "./rules.js";
import { api, box, busyButton, clear, copyRow, copy, focusOn, load, put, shell, show, toast, when } from "./ui.js";
import { PICTURE, channelRow } from "./picker.js";

const AMAZON_Q = "https://console.aws.amazon.com/chatbot/";
const SUBS = { slack: ["connect", "invite", "paste", "arrived", "tag"], teams: ["workflow", "alerts", "paste", "arrived", "owner"], email: ["email", "arrived"] };
const NAMES = { slack: "Slack", teams: "Microsoft Teams", email: "E-mail" };
const EMPTY = { kind: "", sub: "", address: "", team: "", name: "", needTeam: false, person: "", channel: "", busy: "", error: "", causes: null, adding: false, open: "", removing: false, renaming: null, tagging: null };

const s = { ...EMPTY };
const all = box();
const read = () => api("GET", "/api/channels");
let asked = false; // drawing asks for the channels once; after that, whoever shows us does

export const list = () => all.data;
export const refresh = () => load(all, read, { quiet: Boolean(all.data) });
export function reset() { Object.assign(s, EMPTY); clear(all); asked = false; }

const draw = () => shell.render();
const set = (more) => { Object.assign(s, { error: "" }, more); draw(); };
const later = () => { if (!asked && !all.data) { asked = true; queueMicrotask(refresh); } };
const channelOf = (id) => all.data?.channels.find((c) => c.id === id);

// One request at a time. True when it worked; what went wrong stays on the screen.
async function run(busy, fn) {
  if (s.busy) return false;
  set({ busy });
  let ok = true;
  try { await fn(); } catch (e) {
    ok = false;
    if (e.code === "need-team") s.needTeam = true;
    if (!e.signedOut) s.error = e.message;
  }
  s.busy = "";
  draw();
  return ok;
}

const slackWorks = () => Boolean(all.data?.channels.some((c) => c.kind === "slack" && c.confirmedAt));

function start(kind) {
  Object.assign(s, { ...EMPTY, adding: s.adding, kind, sub: kind === "slack" && slackWorks() ? "invite" : SUBS[kind][0] });
  draw();
  focusOn(".connect h3");
}

function to(sub) { set({ sub, causes: null }); focusOn(sub === "paste" ? ".connect input" : ".connect h3"); }

function back() {
  const subs = SUBS[s.kind], before = subs[subs.indexOf(s.sub) - 1];
  if (before && !(before === "connect" && slackWorks()) && s.sub !== "arrived") to(before);
  else if (s.sub === "arrived" && s.kind !== "email") to("paste");
  else start0();
}
function start0() { Object.assign(s, { ...EMPTY, adding: s.adding }); draw(); focusOn(".connect button"); }

// ---------------------------------------------------------------- connecting one

async function connect(event, repo) {
  event.preventDefault();
  if (s.kind === "slack") {
    const { problem } = rules.slackAddress(s.address);
    if (problem) { set({ error: problem }); return; }
  }
  const ok = await run("connect", async () => {
    const body = { kind: s.kind, address: s.address.trim(), name: s.name.trim(), ...(s.team.trim() ? { slackTeamId: s.team.trim() } : {}), ...(repo ? { repo } : {}) };
    const answer = await api("POST", "/api/channels", body);
    s.channel = answer.channel.id;
    s.address = ""; // a Teams link is a password: it does not stay on the page
    put(all, await read());
    Object.assign(s, { sub: "arrived", causes: null });
    if (!answer.tested) throw new Error(answer.problem);
  });
  focusOn(ok ? '[data-keep="arrived-yes"]' : s.sub === "arrived" ? '[data-keep="test-again"]' : s.needTeam ? "[name=slackTeam]" : ".connect input");
}

async function testAgain() {
  const ok = await run("test", async () => {
    s.causes = null;
    if (s.kind === "email") { await api("POST", "/api/settings/notify/test", { kind: "email" }); s.sub = "arrived"; return; }
    const { sent, problem } = await api("POST", `/api/channels/${s.channel}/test`);
    if (!sent) throw new Error(problem);
  });
  focusOn(ok ? '[data-keep="arrived-yes"]' : '[data-keep="test-again"]');
}

async function answer(arrived, done) {
  const ok = await run(arrived ? "yes" : "no", async () => {
    const said = s.kind === "email" ? await api("POST", "/api/settings/notify/confirm", { kind: "email", arrived, setAt: 0 })
      : await api("POST", `/api/channels/${s.channel}/confirm`, { arrived });
    s.causes = arrived ? null : said.causes || [];
    put(all, await read());
  });
  if (!ok || !arrived) { focusOn('[data-keep="test-again"]'); return; }
  if (s.kind === "email") finish(done);
  else to(s.kind === "slack" ? "tag" : "owner");
}

function finish(done) {
  Object.assign(s, { ...EMPTY });
  draw();
  done?.();
}

// The places a channel is used in: "" is every project.
const placesOf = (c) => [...(c.default ? [""] : []), ...c.usedBy];
const pathOf = (place) => (place ? `/api/repos/${encodeURIComponent(place)}/owner` : "/api/settings/notify");

async function tag(id, places, person) {
  for (const place of places) {
    const mentions = rules.mentionsOf(all.data.channels, place);
    if (person) mentions[id] = person; else delete mentions[id];
    await api("PUT", pathOf(place), { mentions });
  }
  put(all, await read());
  shell.changes++;
}

// ----------------------------------------------------------------- the guide

const field = (key, label, hint, attrs = {}) => h("label", { class: "field" }, h("strong", null, label), hint ? h("span", { class: "hint" }, hint) : null,
  h("input", { class: "input", name: key, value: s[key], autocomplete: "off", spellcheck: "false", "data-keep": `connect-${key}`, oninput: (e) => { s[key] = e.target.value; }, ...attrs }));
const next = (label, sub) => h("button", { class: "btn go", type: "button", "data-keep": "connect-next", onclick: () => to(sub) }, label);
const paste = (repo, ...fields) => h("form", { class: "connect-form", novalidate: true, onsubmit: (e) => connect(e, repo) }, fields,
  h("div", null, busyButton({ type: "submit", kind: "go", busy: s.busy === "connect", label: "Connect and send a test", busyLabel: "Sending…", "data-keep": "connect-save" })));

function drawArrived(done) {
  const what = s.kind === "email" ? "e-mail" : `message to ${channelOf(s.channel)?.name || NAMES[s.kind]}`;
  const failed = Boolean(s.error && !s.causes);
  return ["Did it arrive?", failed ? null : h("p", { role: "status" }, `We sent a test ${what}. It can take a minute.`),
    s.causes ? h("div", { class: "banner", role: "status" }, h("div", null, h("p", null, h("strong", null, "This is what usually stops it:")), h("ol", null, s.causes.map((c) => h("li", null, c))))) : null,
    h("div", { class: "button-row" },
      s.causes || failed ? busyButton({ kind: "go", busy: s.busy === "test", label: "Send again", busyLabel: "Sending…", "data-keep": "test-again", onclick: testAgain }) : [
        busyButton({ kind: "go", busy: s.busy === "yes", label: "Yes, it arrived", busyLabel: "Saving…", "data-keep": "arrived-yes", onclick: () => answer(true, done) }),
        busyButton({ busy: s.busy === "no", label: "No", busyLabel: "Saving…", "data-keep": "arrived-no", onclick: () => answer(false, done) })])];
}

// Each gives [title, ...what is under it].
const SCREENS = {
  "slack/connect": ({ adminText }) => ["Connect Slack to AWS, once.",
    h("p", { class: "hint" }, "An AWS admin and a Slack admin do this together. About 5 minutes."),
    h("p", null, "AWS then shows a workspace ID that starts with T. Copy it."),
    h("div", { class: "button-row" }, h("a", { class: "btn go", href: AMAZON_Q, target: "_blank", rel: "noopener" }, "Open Amazon Q in AWS"),
      h("button", { class: "btn", type: "button", "data-keep": "connect-next", onclick: () => to("invite") }, "It is already connected")),
    adminText ? h("button", { class: "link-btn", type: "button", onclick: () => copy(adminText) }, "Copy a message for them") : null],
  "slack/invite": () => ["Invite Amazon Q to the channel.", h("p", null, "In Slack, open the channel and type:"), copyRow("/invite @Amazon Q", "Copy the invitation"), h("div", null, next("I did that", "paste"))],
  "slack/paste": ({ repo }) => ["Paste the channel's link.", paste(repo,
    field("address", "Link to the channel", "In Slack, right-click the channel and copy its link. The channel ID works too.", { class: "input mono", placeholder: "https://…", maxlength: 500 }),
    s.needTeam ? field("team", "Workspace ID", "It starts with T. AWS shows it on the page where you connected Slack.", { class: "input mono", name: "slackTeam", placeholder: "T0123ABCD", maxlength: 13 }) : null,
    field("name", "What do you call it?", "", { placeholder: "#shop-oncall", maxlength: 80 }))],
  "slack/tag": ({ done }) => ["Who should Slack tag when a person is needed?", h("p", null, "Without a name, no phone rings."),
    h("form", { class: "connect-form", novalidate: true, onsubmit: async (e) => {
      e.preventDefault();
      if (await run("tag", () => tag(s.channel, placesOf(channelOf(s.channel)), s.person.trim()))) finish(done);
    } }, field("person", "Their Slack member ID", "In Slack, open their profile, click ⋮, then Copy member ID.", { class: "input mono", placeholder: "U0123ABCD", maxlength: 13 }),
    h("div", { class: "button-row" }, busyButton({ type: "submit", kind: "go", busy: s.busy === "tag", label: "Save", busyLabel: "Saving…", "data-keep": "tag-save" }),
      h("button", { class: "btn", type: "button", "data-keep": "tag-skip", onclick: () => finish(done) }, "Not now")))],
  "teams/workflow": () => ["Open Workflows in Teams.", h("p", null, "Go to the channel, open its … menu and choose Workflows."), h("div", null, next("I see Workflows", "alerts"))],
  "teams/alerts": () => ["Make the workflow.", h("p", null, "Choose “Send webhook alerts to a channel” and press Save. Then copy the link Teams shows."), h("div", null, next("I have the link", "paste"))],
  "teams/paste": ({ repo }) => ["Paste the link from Teams.", paste(repo,
    field("address", "Link from Teams", "It is stored safely and never shown again.", { class: "input mono", type: "password", placeholder: "https://…", maxlength: 2000 }),
    field("name", "What do you call it?", "", { placeholder: "Ops", maxlength: 80 }))],
  "teams/owner": ({ done }) => ["It works.", h("p", null, "Add a colleague as co-owner in Teams, so it keeps working when you leave."),
    h("div", null, h("button", { class: "btn go", type: "button", "data-keep": "connect-done", onclick: () => finish(done) }, "Done"))],
  "email/email": () => (!all.data ? ["Try the alert e-mail.", show(all, refresh, () => null, { rows: 1 })] : all.data.email.set
    ? ["Try the alert e-mail.", h("p", null, "Alerts go to the address your admin set."), h("div", null, busyButton({ kind: "go", busy: s.busy === "test", label: "Send a test", busyLabel: "Sending…", "data-keep": "test-again", onclick: testAgain }))]
    : ["No alert e-mail is set.", h("p", null, "Ask your admin to add ALERT_EMAILS in project.env.")]),
};

export function step({ repo = "", adminText = "", done = null } = {}) {
  later();
  if (!s.kind) {
    return h("div", { class: "connect" }, h("p", null, "Pick one. You can add more later."),
      h("div", { class: "pick-cards" }, Object.keys(SUBS).map((kind) => h("button", { class: "pick-card", type: "button", "data-keep": `pick-${kind}`, onclick: () => start(kind) }, svg(PICTURE[kind]), h("strong", null, NAMES[kind])))));
  }
  if (s.sub === "connect" && slackWorks()) s.sub = "invite"; // the list came after the press
  const subs = SUBS[s.kind];
  const [title, ...rest] = s.sub === "arrived" ? drawArrived(done) : SCREENS[`${s.kind}/${s.sub}`]({ repo, adminText, done });
  return h("div", { class: "connect", "aria-busy": s.busy ? "true" : null },
    h("div", { class: "connect-top" }, s.sub === "tag" || s.sub === "owner" ? h("span") : h("button", { class: "link-btn", type: "button", "data-keep": "connect-back", onclick: back }, "Back"),
      h("span", { class: "hint" }, `${NAMES[s.kind]}, ${subs.indexOf(s.sub) + 1} of ${subs.length}`)),
    h("h3", { tabindex: "-1" }, title), rest, s.error ? h("p", { class: "error-text", role: "alert" }, s.error) : null);
}

// ----------------------------------------------------------------- the cards

const usedBy = (c) => { const places = placesOf(c).map((p) => p || "every project without its own"); return places.length ? `Used by ${places.join(", ")}.` : "Nobody uses it yet."; };

function sheet(c) {
  const wide = (label, busy, onclick, more = {}) => busyButton({ kind: "small", busy: s.busy === busy, label, busyLabel: "Working…", "aria-disabled": Boolean(s.busy), "data-keep": `sheet-${busy}`, onclick, ...more });
  const places = placesOf(c), tagged = [...new Set(Object.values(c.mentions))];
  return h("div", { class: "channel-sheet" },
    h("p", null, usedBy(c)),
    c.lastOkAt ? h("p", { class: "hint" }, "Last message sent ", when(c.lastOkAt), ".") : null,
    c.kind === "slack" && tagged.length ? h("p", { class: "hint" }, `Slack tags ${tagged.join(", ")} when a person is needed.`) : null,
    s.renaming === null ? null : h("form", { class: "choice-row", novalidate: true, onsubmit: (e) => { e.preventDefault(); run("rename", async () => {
      await api("PUT", `/api/channels/${c.id}`, { name: s.renaming.trim() }); put(all, await read()); s.renaming = null; shell.changes++; }); } },
    h("input", { class: "input", "aria-label": "Name of the channel", value: s.renaming, maxlength: 80, "data-keep": "sheet-name", oninput: (e) => { s.renaming = e.target.value; } }),
    busyButton({ type: "submit", kind: "go small", busy: s.busy === "rename", label: "Save", busyLabel: "Saving…" })),
    s.tagging === null ? null : h("form", { class: "choice-row", novalidate: true, onsubmit: (e) => { e.preventDefault(); run("tag", async () => { await tag(c.id, places, s.tagging.trim()); s.tagging = null; }); } },
      h("input", { class: "input mono", "aria-label": "Slack member ID of the person to tag", placeholder: "U0123ABCD", value: s.tagging, maxlength: 13, "data-keep": "sheet-person", oninput: (e) => { s.tagging = e.target.value; } }),
      busyButton({ type: "submit", kind: "go small", busy: s.busy === "tag", label: "Save", busyLabel: "Saving…" })),
    s.removing ? h("div", { class: "banner bad", role: "alert" }, h("div", null, h("p", null, places.length ? `${usedBy(c)} No messages go here any more.` : "No messages go here any more."),
      h("div", { class: "button-row" }, wide("Remove it", "remove", () => run("remove", async () => {
        await api("DELETE", `/api/channels/${c.id}`); put(all, await read()); shell.changes++; shell.refreshBoard(); Object.assign(s, { removing: false, open: "" }); toast("Removed.", "good"); }), { kind: "bad small" }),
      h("button", { class: "btn small", type: "button", "data-keep": "sheet-keep", onclick: () => set({ removing: false }) }, "Keep it")))) : null,
    s.error ? h("p", { class: "error-text", role: "alert" }, s.error) : null,
    s.removing ? null : h("div", { class: "button-row" },
      wide("Send a test", "again", () => { const { id, kind } = c; Object.assign(s, { ...EMPTY, adding: true, kind, sub: "arrived", channel: id }); testAgain(); }),
      wide("Rename", "name", () => { set({ renaming: s.renaming === null ? c.name : null, tagging: null }); focusOn('[data-keep="sheet-name"]'); }),
      c.kind === "slack" && places.length ? wide("Tag someone", "person", () => { set({ tagging: s.tagging === null ? tagged[0] || "" : null, renaming: null }); focusOn('[data-keep="sheet-person"]'); }) : null,
      wide("Remove", "ask", () => { set({ removing: true, renaming: null, tagging: null }); focusOn('[data-keep="sheet-keep"]'); })));
}

function card(c) {
  const open = s.open === c.id, state = rules.tileState(c);
  return h("li", { class: `channel-card ${state.bad ? "bad" : ""}`, dataset: { channel: c.id } },
    h("button", { class: "channel-head", type: "button", "aria-expanded": open ? "true" : "false", "data-keep": `card-${c.id}`,
      onclick: () => set({ open: open ? "" : c.id, removing: false, renaming: null, tagging: null }) },
    svg(PICTURE[c.kind]), h("span", null, h("strong", null, rules.channelName(c)), h("span", { class: "hint" }, state.note))),
    open ? sheet(c) : null);
}

function emailCard(email) {
  const note = !email.set ? "No alert e-mail is set. Ask your admin to add ALERT_EMAILS in project.env." : email.problem || (email.confirmedAt ? "Messages arrive here." : "Nobody has confirmed that messages arrive here.");
  return h("li", { class: `channel-card ${email.set && !email.problem && email.confirmedAt ? "" : "bad"}` },
    h("div", { class: "channel-head" }, svg(PICTURE.email), h("span", null, h("strong", null, "Alert e-mail"), h("span", { class: "hint" }, note))),
    email.set ? h("div", null, h("button", { class: "btn small", type: "button", "data-keep": "card-email", onclick: () => { s.adding = true; start("email"); } }, "Send a test e-mail")) : null);
}

export function cards() {
  later();
  if (s.adding) {
    return h("div", { class: "connect-again" }, step({ done: () => { s.adding = false; draw(); } }),
      h("div", null, h("button", { class: "link-btn", type: "button", "data-keep": "connect-close", onclick: () => { Object.assign(s, EMPTY); draw(); focusOn('[data-keep="add-channel"]'); } }, "Close")));
  }
  return show(all, refresh, ({ channels, defaults, email }) => h("div", { class: "channel-cards" },
    h("ul", null, [...channels].sort((a, b) => rules.tileState(b).bad - rules.tileState(a).bad).map(card), emailCard(email)),
    h("div", null, h("button", { class: "btn", type: "button", "data-keep": "add-channel", onclick: () => { Object.assign(s, { ...EMPTY, adding: true }); draw(); focusOn(".connect button"); } }, channels.length ? "Add another" : "Add a channel")),
    channelRow({ label: "Channels for every project", all: channels, chosen: defaults, mentions: rules.mentionsOf(channels, ""),
      change: (choice) => run("defaults", async () => { try { await api("PUT", "/api/settings/notify", choice); } finally { put(all, await read()); } }) })));
}
