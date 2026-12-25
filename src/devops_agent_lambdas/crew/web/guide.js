// The way to the first channel of a team, one small step at a time: Slack, Microsoft Teams or e-mail.
// The channel chosen here is the one for everything without a channel of its own. It counts once a
// person said that a test message arrived. What is typed stays here only, never in the address.

import * as rules from "./rules.js";
import { h } from "./dom.js";
import { api, askAbout, banner, busyButton, copyRow, focusOn, say, shell, slackLinkHint, toast } from "./ui.js";
import { forThem, mainButton, pictures, quietButton, showStep } from "./path.js";
import { picture } from "./icons.js";

const NEW = { kind: "", at: "", busy: "", error: "", failed: "", sent: false, setAt: 0, causes: null, needTeam: false, link: "", name: "", team: "", person: "", label: "", left: [] };
const g = { ...NEW };
let visit = 0; // an answer that comes after the guide was left belongs to nobody

export const reset = () => { visit++; Object.assign(g, NEW); };
export const started = () => Boolean(g.kind);

const CONSOLE = "https://console.aws.amazon.com/chatbot/"; // Amazon Q Developer in chat applications
const NAMES = { slack: "Slack", teams: "Microsoft Teams", email: "E-mail" };
const PATHS = { slack: ["connect", "invite", "paste", "arrived"], teams: ["open", "choose", "paste", "arrived"], email: ["send", "arrived"] };

const channel = (data, kind) => data.notify?.channels.find((c) => c.kind === kind) || null;
// Some Slack channel works, so Slack is connected to AWS.
const slackWorks = (data) => Boolean(channel(data, "slack")?.confirmedAt) || shell.state.board.repos.some((r) => rules.channelOf(r, "slack")?.confirmedAt);
const pathOf = (data) => PATHS[g.kind].filter((x) => x !== "connect" || !slackWorks(data));

const to = (at, focus = "") => { Object.assign(g, { at, error: "", failed: "" }); shell.render(); focusOn(focus || "#guide-title", { preventScroll: true }); showStep("messages"); };

function pick(kind, data) {
  reset();
  g.kind = kind;
  const now = channel(data, kind);
  g.label = now?.label || "";
  // One that is chosen but never confirmed only needs its test message.
  to(now && !now.confirmedAt ? "arrived" : pathOf(data)[0]);
}

async function run(busy, fn, fail = (e) => { g.error = e.message; }) {
  if (g.busy) return false;
  const mine = visit;
  g.busy = busy; g.error = ""; shell.render();
  let ok = true;
  try { await fn(); } catch (e) { ok = false; if (!e.signedOut && mine === visit) fail(e); }
  if (mine !== visit) return false;
  g.busy = "";
  shell.render();
  return ok;
}

async function save(event, body, room) {
  event.preventDefault();
  const kind = g.kind;
  const ok = await run("save", () => api("PUT", "/api/settings/notify", body), (e) => {
    if (e.code === "need-team" && !g.needTeam) g.needTeam = true; // asked for, not a mistake
    else g.error = e.message;
  });
  if (!ok) { focusOn(g.needTeam && !g.error ? "[name=team]" : g.needTeam && /workspace/i.test(g.error) ? "[name=team]" : "[name=link]"); return; }
  Object.assign(g, { label: g.name.trim() || NAMES[kind], link: "", needTeam: false });
  shell.changes++;
  to("arrived");
  await send(room);
}

const TEAM_ERROR = "The workspace ID starts with T, like T0123ABCD.";

// The ID that AWS showed in the first small step is kept here until the channel is saved.
function keepTeam(event) {
  event.preventDefault();
  if (g.team.trim() && !rules.slackTeam(g.team)) { g.error = TEAM_ERROR; shell.render(); focusOn("[name=team]"); return; }
  to("invite");
}

function saveSlack(event, room) {
  const { error } = rules.slackAddress(g.link);
  if (error) { event.preventDefault(); g.error = error; shell.render(); focusOn("[name=link]"); return; }
  const team = g.team.trim();
  if (team && !rules.slackTeam(team)) { event.preventDefault(); Object.assign(g, { needTeam: true, error: TEAM_ERROR }); shell.render(); focusOn("[name=team]"); return; }
  save(event, { slackChannel: g.link.trim(), slackLabel: g.name.trim(), ...(team ? { slackTeamId: team } : {}) }, room);
}

function saveTeams(event, room) {
  if (!g.link.trim() || !g.name.trim()) {
    event.preventDefault();
    g.error = g.link.trim() ? "Give the channel a name, so your team knows it." : "Paste the link from Teams first.";
    shell.render(); focusOn(g.link.trim() ? "[name=name]" : "[name=link]"); return;
  }
  save(event, { teamsUrl: g.link.trim(), teamsLabel: g.name.trim() }, room);
}

async function send(room) {
  Object.assign(g, { at: "arrived", sent: false, causes: null, failed: "" });
  const kind = g.kind;
  const ok = await run("send", async () => { g.setAt = (await api("POST", "/api/settings/notify/test", { kind })).setAt?.[kind]; }, (e) => { g.failed = e.message; });
  if (ok) { g.sent = true; shell.render(); say("We sent a test. Did it arrive?"); focusOn('[data-keep="setup-main"]'); }
  if (room) room.look();
}

async function answer(arrived, room) {
  const kind = g.kind;
  let causes = null, channels = [];
  const ok = await run(arrived ? "yes" : "no", async () => { ({ causes = [], channels = [] } = await api("POST", "/api/settings/notify/confirm", { kind, arrived, setAt: g.setAt })); }, (e) => { g.failed = e.message; g.sent = false; });
  if (!ok) return;
  shell.changes++;
  if (!arrived) { Object.assign(g, { causes, sent: false }); shell.render(); focusOn("#guide-title"); room.look(); return; }
  // E-mail is only used without a channel, so one that nobody confirmed would still get everything.
  g.left = kind === "email" && !channels.some((c) => c.confirmedAt) ? channels : [];
  if (kind === "email" && !g.left.length) { toast("E-mail works. Everyone hears about everything there until you choose otherwise.", "good"); end(room); return; }
  g.at = "after"; shell.render(); focusOn("#guide-title");
}

const end = (room) => { reset(); room.finish(); };

// Nothing goes to these channels any more.
const NOT_USED = { slack: { slackChannel: "", slackMention: "" }, teams: { teamsUrl: "", teamsLabel: "" } };
async function stopUsing(channels, room) {
  const names = channels.map((c) => c.label).join(" and ");
  const ok = await run("stop", () => api("PUT", "/api/settings/notify", Object.assign({}, ...channels.map((c) => NOT_USED[c.kind]))), (e) => { g.failed = e.message; });
  if (!ok) return;
  shell.changes++;
  toast(`${names} is not used any more.`, "good");
  const more = g.kind !== "email"; // back to the choice of a way, or on when e-mail works
  end(room);
  if (more) { shell.render(); focusOn("#setup-messages h3"); }
}

async function saveMention(event, room) {
  event.preventDefault();
  if (!g.person.trim()) { g.error = "Paste the member ID, or press Not now."; shell.render(); focusOn("[name=person]"); return; }
  if (await run("mention", () => api("PUT", "/api/settings/notify", { slackMention: g.person.trim() }))) end(room);
  else focusOn("[name=person]");
}

// ------------------------------------------------------------------ drawing

function field(name, label, hint, attrs = {}) {
  return h("label", { class: "field" }, h("strong", null, label), hint ? h("span", { class: "hint", id: `hint-${name}` }, hint) : null,
    h("input", { class: "input", name, value: g[name], "data-keep": `guide-${name}`, autocomplete: "off", spellcheck: "false", "aria-describedby": hint ? `hint-${name}` : null,
      oninput: (e) => { g[name] = e.target.value; }, ...attrs }));
}

const errorLine = () => (g.error ? [h("p", { class: "error-text", role: "alert" }, g.error), askAbout({ error: g.error, place: "setup.messages" })] : null);

function cards(step, data) {
  const cards = [["slack", "hash"], ["teams", "people"], ["email", "letter"]].map(([kind, pic]) => {
    const now = channel(data, kind);
    const confirmed = kind === "email" ? data.notify?.emailConfirmedAt : now?.confirmedAt;
    const state = kind === "email" ? (data.notify && !data.notify.emailsSet ? "No address yet" : confirmed ? "Works" : "") : now ? `${now.label}${confirmed ? "" : ", not confirmed yet"}` : "";
    return h("li", null, h("button", { class: `pick ${confirmed ? "on" : ""}`, type: "button", "data-keep": `pick-${kind}`, onclick: () => pick(kind, data) },
      picture(pic, 56), h("strong", null, NAMES[kind]), state ? h("span", { class: "hint" }, state) : null));
  });
  return h("ul", { class: "picks", "aria-label": "Ways to reach your team" }, cards);
}

const teamField = () => field("team", "Workspace ID", "It starts with T. AWS shows it on the page where you connected Slack.", { maxlength: 20, placeholder: "T0123ABCD", class: "input mono" });

const SLACK = {
  connect: (step, data, room) => ["Connect Slack to AWS, once",
    h("p", { class: "step-who" }, "This needs an AWS admin and a Slack admin."),
    h("p", null, step.data.slackTeamId ? "AWS then shows that your workspace is connected." : "AWS then shows a workspace ID that starts with T. Copy it and paste it here."),
    h("div", { class: "step-actions" },
      h("a", { class: "btn go main", href: CONSOLE, target: "_blank", rel: "noopener noreferrer", "data-keep": "setup-main" }, "Open Amazon Q in AWS", h("span", { class: "sr" }, " (opens a new tab)")),
      quietButton("It is already connected", () => to("invite"), "guide-next")),
    pictures([["bubble", "Choose Slack"], ["button", "Press Configure, then Allow"], ["ticket", "Copy the workspace ID"]]),
    step.data.slackTeamId ? null : h("form", { class: "guide-form", novalidate: true, onsubmit: keepTeam }, teamField(), errorLine(),
      h("div", { class: "step-actions" }, h("button", { class: "btn", type: "submit", "data-keep": "guide-team-next" }, "Next"))),
    forThem(step.adminText.filter((t) => t.who === "slack-admin"))],
  invite: () => ["Invite Amazon Q to the channel",
    h("p", null, "In Slack, open the channel where your team should hear it. Type this there and send it:"),
    copyRow("/invite @Amazon Q", "Copy the invitation"),
    h("div", { class: "step-actions" }, mainButton("I have done that", () => to("paste", "[name=link]")))],
  paste: (step, data, room) => ["Paste the channel's link",
    replaces(data, "slack"),
    h("form", { class: "guide-form", novalidate: true, onsubmit: (e) => saveSlack(e, room) },
      field("link", "Link to the channel", slackLinkHint(), { maxlength: 500, placeholder: "https://…", inputmode: "url" }),
      field("name", "What do you call it?", "", { maxlength: 60, placeholder: "#shop-oncall" }),
      g.needTeam ? teamField() : null,
      errorLine(),
      h("div", { class: "step-actions" }, mainButton("Send a test message", null, { type: "submit", busy: g.busy === "save", busyLabel: "Saving…" })))],
};

const TEAMS = {
  open: () => ["Open Workflows in Teams",
    h("p", null, "In Microsoft Teams, find the channel where your team should hear it."),
    pictures([["people", "Pick the channel"], ["list", "Open its … menu"], ["play", "Choose Workflows"]]),
    h("div", { class: "step-actions" }, mainButton("I see Workflows", () => to("choose")))],
  choose: () => ["Choose the right workflow",
    h("p", null, "Pick “Send webhook alerts to a channel” and press Save. Teams then shows a link. Copy it."),
    h("div", { class: "step-actions" }, mainButton("I have the link", () => to("paste", "[name=link]")))],
  paste: (step, data, room) => ["Paste the link",
    replaces(data, "teams"),
    h("form", { class: "guide-form", novalidate: true, onsubmit: (e) => saveTeams(e, room) },
      field("link", "Link from Teams", "It is stored safely and never shown again.", { type: "password", maxlength: 2000, placeholder: "https://…" }),
      field("name", "What do you call the channel?", "", { maxlength: 60, placeholder: "Orders on call" }),
      errorLine(),
      h("div", { class: "step-actions" }, mainButton("Send a test message", null, { type: "submit", busy: g.busy === "save", busyLabel: "Saving…" })))],
};

const EMAIL = {
  send: (step, data, room) => (data.notify?.emailsSet
    ? ["Send a test e-mail", h("p", null, "Alerts go to the address your admin set."), sendButton("Send a test", room)]
    : ["No address for alerts yet", h("p", null, "Your admin has to set one first."),
      h("div", { class: "step-actions" }, forThem(step.adminText.filter((t) => t.who === "admin"), { main: true }))]),
};

const replaces = (data, kind) => (channel(data, kind)?.confirmedAt
  ? banner("", h("p", null, `This one takes the place of ${channel(data, kind).label}. A project can also have a channel of its own: choose it on the project's card under Agents.`)) : null);

const sendButton = (label, room) => h("div", { class: "step-actions" }, mainButton(label, () => send(room), { busy: g.busy === "send", busyLabel: "Sending…" }));

function arrived(step, data, room) {
  const mail = g.kind === "email";
  const now = channel(data, g.kind);
  const again = () => {
    // Until a channel works, the workspace may be the wrong one, so it can be corrected here.
    if (g.kind === "slack" && !slackWorks(data)) Object.assign(g, { needTeam: true, team: g.team || step.data.slackTeamId || "" });
    if (!g.name && now && now.label !== data.notify.slackChannel) g.name = now.label;
    to("paste", "[name=link]");
  };
  if (g.sent) {
    return ["Did it arrive?",
      h("p", null, `We sent a test ${mail ? "e-mail" : `message to ${g.label || NAMES[g.kind]}`}. It can take a minute.`),
      h("div", { class: "step-actions" },
        mainButton("Yes, it arrived", () => answer(true, room), { busy: g.busy === "yes", busyLabel: "Saving…" }),
        busyButton({ busy: g.busy === "no", label: "No", busyLabel: "One moment…", "data-keep": "guide-no", onclick: () => answer(false, room) }))];
  }
  const sending = g.busy === "send";
  return [sending ? "Sending a test" : g.causes ? "This is what usually stops it" : g.failed ? "The test could not be sent" : "Send a test message",
    g.causes ? h("ol", { class: "causes" }, g.causes.map((c) => h("li", null, c))) : null,
    g.failed ? [h("p", { class: "error-text", role: "alert" }, g.failed), askAbout({ error: g.failed, place: "setup.messages" })] : null,
    !g.causes && !g.failed && !sending ? h("p", null, `Then we know that ${g.label || NAMES[g.kind]} works.`) : null,
    h("div", { class: "step-actions" }, mainButton(g.causes || g.failed ? "Send again" : "Send a test message", () => send(room), { busy: sending, busyLabel: "Sending…" }),
      mail ? null : quietButton("Paste another link", again, "guide-other"),
      g.causes && now && !now.confirmedAt ? busyButton({ busy: g.busy === "stop", label: "Do not use this channel", busyLabel: "One moment…", kind: "ghost", "data-keep": "guide-stop", onclick: () => stopUsing([now], room) }) : null)];
}

function after(room) {
  const works = h("p", { class: "notice" }, "It works. Everyone hears about everything here until you choose otherwise.");
  if (g.kind === "email") {
    const names = g.left.map((c) => c.label).join(" and ");
    return [`Stop using ${names}?`, h("p", { class: "notice" }, "E-mail works."),
      h("p", null, `But everything still goes to ${names}, where nobody has said that a test arrived. E-mail is used only without a channel.`),
      g.failed ? [h("p", { class: "error-text", role: "alert" }, g.failed), askAbout({ error: g.failed, place: "setup.messages" })] : null,
      h("div", { class: "step-actions" }, mainButton(`Stop using ${names}`, () => stopUsing(g.left, room), { busy: g.busy === "stop", busyLabel: "One moment…" }),
        quietButton("Keep it and test it again", () => { const [{ kind, label }] = g.left; reset(); Object.assign(g, { kind, label }); to("arrived"); room.look(); }, "guide-keep"))];
  }
  if (g.kind === "teams") {
    return ["Teams is connected", works, h("p", null, "Add a colleague as co-owner in Teams, so it keeps working when you leave."),
      h("div", { class: "step-actions" }, mainButton("Continue", () => end(room)))];
  }
  return ["Who should Slack tag when a person is needed?", works, h("p", null, "Without a name, no phone rings."),
    h("form", { class: "guide-form", novalidate: true, onsubmit: (e) => saveMention(e, room) },
      pictures([["person", "Open their profile in Slack"], ["list", "Press ⋮"], ["ticket", "Copy member ID"]]),
      field("person", "Their member ID", "It starts with U.", { maxlength: 20, placeholder: "U0123ABCD", class: "input mono" }),
      errorLine(),
      h("div", { class: "step-actions" }, mainButton("Save", null, { type: "submit", busy: g.busy === "mention", busyLabel: "Saving…" }),
        quietButton("Not now", () => end(room), "guide-not-now")))];
}

export function render(step, data, room) {
  if (!data.notify) return h("p", { class: "error-text", role: "status" }, "We could not look up your channels just now. We try again in a moment.");
  if (!g.kind) return cards(step, data);
  const path = pathOf(data);
  const at = Math.max(0, path.indexOf(g.at));
  const part = g.at === "after" ? after(room) : g.at === "arrived" ? arrived(step, data, room) : { slack: SLACK, teams: TEAMS, email: EMAIL }[g.kind][g.at](step, data, room);
  const [title, ...rest] = part;
  const back = () => { if (at > 0) to(path[at - 1]); else { reset(); shell.render(); focusOn("#setup-messages h3"); } };
  return h("section", { class: "guide", "aria-labelledby": "guide-title" },
    h("div", { class: "guide-head" },
      g.at === "after" ? null : h("button", { class: "btn ghost small", type: "button", "data-keep": "guide-back", "aria-disabled": g.busy ? "true" : null, onclick: () => { if (!g.busy) back(); } }, "Back"),
      h("span", { class: "hint" }, g.at === "after" ? NAMES[g.kind] : `${NAMES[g.kind]}, ${at + 1} of ${path.length}`)),
    h("h4", { id: "guide-title", tabindex: "-1" }, title), rest);
}
