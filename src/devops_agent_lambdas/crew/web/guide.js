// The way to a channel, one small step at a time: Slack, Microsoft Teams or e-mail. The first one is for
// everything; one that is added later is ticked on the agents that use it. It counts once a person said
// that a test message arrived. What is typed stays here only, never in the address.

import * as rules from "./rules.js";
import { h } from "./dom.js";
import { api, askAbout, busyButton, copyRow, focusOn, go, say, shell, slackLinkHint, toast } from "./ui.js";
import * as channels from "./channels.js";
import { forThem, mainButton, pictures, quietButton, showStep } from "./path.js";
import { KIND, picture } from "./icons.js";

const NEW = { kind: "", at: "", busy: "", error: "", failed: "", sent: false, causes: null, needTeam: false, link: "", name: "", team: "", person: "", id: "", swap: "", here: false, left: [] };
// id: the channel this is about, once it is saved. here: it was saved in this visit. swap: the channel that
// "Paste another link" was pressed for. Only that one is ever replaced: another one may be a colleague's.
const g = { ...NEW };
let visit = 0; // an answer that comes after the guide was left belongs to nobody

export const reset = () => { visit++; Object.assign(g, NEW); };
export const started = () => Boolean(g.kind);

const CONSOLE = "https://console.aws.amazon.com/chatbot/"; // Amazon Q Developer in chat applications
const NAMES = { slack: "Slack", teams: "Microsoft Teams", email: "E-mail" };
const PATHS = { slack: ["connect", "invite", "paste", "arrived"], teams: ["open", "choose", "paste", "arrived"], email: ["send", "arrived"] };

const of = (kind) => (channels.now()?.channels || []).filter((c) => c.kind === kind);
const mine = () => channels.find(g.id);
const label = () => (mine() ? rules.channelName(mine()) : NAMES[g.kind]);
// Somebody said that messages arrive there, and none has failed since.
const works = (c) => Boolean(c.confirmedAt && !c.problem);
// Some Slack channel was confirmed, so Slack is connected to AWS.
const slackWorks = () => of("slack").some((c) => c.confirmedAt);
const pathOf = () => PATHS[g.kind].filter((x) => x !== "connect" || !slackWorks());
// Messages have to go somewhere: until a channel for everything works, the next one is for everything too.
const forAll = () => !channels.now().channels.some((c) => c.default && works(c));

const to = (at, focus = "") => { Object.assign(g, { at, error: "", failed: "" }); shell.render(); focusOn(focus || "#guide-title", { preventScroll: true }); showStep("messages"); };

function pick(kind) {
  reset();
  g.kind = kind;
  // One that is connected but does not work, or was never confirmed, only needs its test message. With several, a person says which.
  const waiting = pending(kind);
  if (waiting.length === 1) g.id = waiting[0].id;
  to(waiting.length > 1 ? "which" : g.id ? "arrived" : pathOf()[0]);
}

const pending = (kind) => of(kind).filter((c) => !works(c));
function another() { const { kind } = g; reset(); g.kind = kind; to(pathOf()[0]); }

function pasteAgain(team) {
  const now = mine();
  // Until a channel works, the workspace may be the wrong one, so it can be corrected here.
  if (g.kind === "slack" && !slackWorks()) Object.assign(g, { needTeam: true, team: g.team || team || "" });
  if (!g.name && now && now.id !== `slack-${now.name}`) g.name = now.name; // not when it only has its ID
  g.swap = g.id;
  to("paste", "[name=link]");
}

async function run(busy, fn, fail = (e) => { g.error = e.message; }) {
  if (g.busy) return false;
  const now = visit;
  g.busy = busy; g.error = ""; shell.render();
  let ok = true;
  try { await fn(); } catch (e) { ok = false; if (!e.signedOut && now === visit) fail(e); }
  if (now !== visit) return false;
  g.busy = "";
  shell.render();
  return ok;
}

async function save(event, team, room) {
  event.preventDefault();
  const { kind } = g, before = g.swap ? channels.find(g.swap) : null, name = g.name.trim(), address = g.link.trim();
  let answer = null;
  const ok = await run("save", async () => {
    // A Teams link that does not work is replaced; its channel stays the same one.
    if (kind === "teams" && before && !works(before)) { await api("PUT", `/api/channels/${before.id}`, { address, ...(name ? { name } : {}) }); await channels.changed(); return; }
    answer = await api("POST", "/api/channels", { kind, address, name, ...(team ? { slackTeamId: team } : {}), ...(forAll() || before?.default ? { default: true } : {}) });
    Object.assign(g, { id: answer.channel.id, here: true });
    // The wrong Slack channel this one was pasted for: no project uses it, so it goes.
    if (before && !works(before) && before.id !== g.id && !before.usedBy.length) await api("DELETE", `/api/channels/${before.id}`).catch(() => {});
    await channels.changed();
  }, (e) => {
    if (e.code === "need-team" && !g.needTeam) g.needTeam = true; // asked for, not a mistake
    else g.error = e.message;
  });
  if (!ok) { focusOn(g.needTeam && (!g.error || /workspace/i.test(g.error)) ? "[name=team]" : "[name=link]"); return; }
  Object.assign(g, { link: "", needTeam: false, swap: "" });
  if (!answer) { to("arrived"); await send(room); return; }
  // The server sent the test together with the channel.
  Object.assign(g, { sent: answer.tested, failed: "", causes: null });
  to("arrived");
  Object.assign(g, { failed: answer.tested ? "" : answer.problem });
  shell.render();
  if (answer.tested) say("We sent a test. Did it arrive?");
  focusOn('[data-keep="setup-main"]');
  room.look();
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
  save(event, team, room);
}

function saveTeams(event, room) {
  if (!g.link.trim() || !g.name.trim()) {
    event.preventDefault();
    g.error = g.link.trim() ? "Give the channel a name, so your team knows it." : "Paste the link from Teams first.";
    shell.render(); focusOn(g.link.trim() ? "[name=name]" : "[name=link]"); return;
  }
  save(event, "", room);
}

async function send(room) {
  Object.assign(g, { at: "arrived", sent: false, causes: null, failed: "" });
  const ok = await run("send", () => channels.sendTest(g.id), (e) => { g.failed = e.message; });
  if (ok) { g.sent = true; shell.render(); say("We sent a test. Did it arrive?"); focusOn('[data-keep="setup-main"]'); }
  if (room) room.look();
}

async function answer(arrived, room) {
  const { kind } = g;
  let causes = null;
  const ok = await run(arrived ? "yes" : "no", async () => { causes = await channels.sayArrived(g.id, arrived); }, (e) => { g.failed = e.message; g.sent = false; });
  if (!ok) return;
  if (!arrived) { Object.assign(g, { causes, sent: false }); shell.render(); focusOn("#guide-title"); room.look(); return; }
  // E-mail is only used without a channel, so one that nobody confirmed would still get everything.
  const all = (channels.now()?.channels || []).filter((c) => c.default);
  g.left = kind === "email" && !all.some(works) ? all : [];
  if (kind === "email" && !g.left.length) { toast(all.length ? "E-mail works." : "E-mail works. Everyone hears about everything there until you choose otherwise.", "good"); end(room); return; }
  to("after"); // on a phone the title of the step is shown again, too
}

const end = (room) => { reset(); room.finish(); };

// Nothing goes to these channels any more. One that a project chose stays connected for that project,
// unless everywhere is true: then it is taken off its projects too.
async function stopUsing(list, room, everywhere = false) {
  const names = rules.listed(list.map(rules.channelName)), kept = !everywhere && list.some((c) => c.usedBy.length);
  const ok = await run("stop", async () => {
    for (const c of list) {
      if (everywhere || !c.usedBy.length) await api("DELETE", `/api/channels/${c.id}`);
      else await api("PUT", channels.pathOf(""), { channels: channels.now().defaults.filter((id) => !list.some((x) => x.id === id)) });
    }
    await channels.changed();
  }, (e) => { g.failed = e.message; });
  if (!ok) return;
  toast(`${names} is not used ${kept ? "for every project " : ""}any more.`, "good");
  const more = g.kind !== "email"; // back to the choice of a way, or on when e-mail works
  end(room);
  if (more) { shell.render(); focusOn("#setup-messages h3"); }
}

// Where it is used already: for everything (""), or for some projects.
const places = () => [...(mine()?.default ? [""] : []), ...(mine()?.usedBy || [])];

async function saveMention(event, room) {
  event.preventDefault();
  if (!g.person.trim()) { g.error = "Paste the member ID, or press Not now."; shell.render(); focusOn("[name=person]"); return; }
  if (!rules.slackMember(g.person)) { g.error = "A member ID starts with U, like U0123ABCD."; shell.render(); focusOn("[name=person]"); return; }
  if (await run("mention", async () => { await channels.tag(g.id, places(), g.person.trim().toUpperCase()); await channels.changed(); })) end(room);
  else focusOn("[name=person]");
}

// ------------------------------------------------------------------ drawing

function field(name, label, hint, attrs = {}) {
  return h("label", { class: "field" }, h("strong", null, label), hint ? h("span", { class: "hint", id: `hint-${name}` }, hint) : null,
    h("input", { class: "input", name, value: g[name], "data-keep": `guide-${name}`, autocomplete: "off", spellcheck: "false", "aria-describedby": hint ? `hint-${name}` : null,
      oninput: (e) => { g[name] = e.target.value; }, ...attrs }));
}

const errorLine = () => (g.error ? [h("p", { class: "error-text", role: "alert" }, g.error), askAbout({ error: g.error, place: "setup.messages" })] : null);

function cards() {
  const { email } = channels.now();
  return h("ul", { class: "picks", "aria-label": "Ways to reach your team" }, Object.keys(PATHS).map((kind) => {
    const have = of(kind), on = kind === "email" ? email.set && works(email) : have.some(works);
    const state = kind === "email" ? (!email.set || email.confirmedAt ? rules.emailState(email) : "")
      : have.length > 2 ? `${have.length} connected` : rules.listed(have.map((c) => `${rules.channelName(c)}${works(c) ? "" : c.problem ? ", needs a look" : ", not confirmed yet"}`));
    return h("li", null, h("button", { class: `pick ${on ? "on" : ""}`, type: "button", "data-keep": `pick-${kind}`, onclick: () => pick(kind) },
      picture(KIND[kind], 56), h("strong", null, NAMES[kind]), state ? h("span", { class: "hint" }, state) : null));
  }));
}

const teamField = () => field("team", "Workspace ID", "It starts with T. AWS shows it on the page where you connected Slack.", { maxlength: 20, placeholder: "T0123ABCD", class: "input mono" });

const SLACK = {
  connect: (step) => ["Connect Slack to AWS, once",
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
  paste: (step, room) => [g.swap ? `Paste another link for ${label()}` : "Paste the channel's link",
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
    h("p", { class: "hint" }, "Preview: this is not proven in a real company's Teams yet. Keep the alert e-mail on."),
    pictures([["people", "Pick the channel"], ["list", "Open its … menu"], ["play", "Choose Workflows"]]),
    h("div", { class: "step-actions" }, mainButton("I see Workflows", () => to("choose")))],
  choose: () => ["Choose the right workflow",
    h("p", null, "Pick “Send webhook alerts to a channel” and press Save. Teams then shows a link. Copy it."),
    h("div", { class: "step-actions" }, mainButton("I have the link", () => to("paste", "[name=link]")))],
  paste: (step, room) => [g.swap ? `Paste another link for ${label()}` : "Paste the link",
    h("form", { class: "guide-form", novalidate: true, onsubmit: (e) => saveTeams(e, room) },
      field("link", "Link from Teams", "It is stored safely and never shown again.", { type: "password", maxlength: 2000, placeholder: "https://…" }),
      field("name", "What do you call the channel?", "", { maxlength: 60, placeholder: "Orders on call" }),
      errorLine(),
      h("div", { class: "step-actions" }, mainButton("Send a test message", null, { type: "submit", busy: g.busy === "save", busyLabel: "Saving…" })))],
};

const EMAIL = {
  send: (step, room) => (channels.now().email.set
    ? ["Send a test e-mail", h("p", null, "Alerts go to the address your admin set."), sendButton("Send a test", room)]
    : ["No address for alerts yet", h("p", null, "Your admin has to set one first."),
      h("div", { class: "step-actions" }, forThem(step.adminText.filter((t) => t.who === "admin"), { main: true }))]),
};

const sendButton = (label, room) => h("div", { class: "step-actions" }, mainButton(label, () => send(room), { busy: g.busy === "send", busyLabel: "Sending…" }));

function arrived(step, room) {
  const mail = g.kind === "email";
  const now = mine(), stop = now && (now.problem || (g.causes && !now.confirmedAt));
  if (g.sent) {
    return ["Did it arrive?",
      h("p", null, `We sent a test ${mail ? "e-mail" : `message to ${label()}`}. It can take a minute.`),
      h("div", { class: "step-actions" },
        mainButton("Yes, it arrived", () => answer(true, room), { busy: g.busy === "yes", busyLabel: "Saving…" }),
        busyButton({ busy: g.busy === "no", label: "No", busyLabel: "One moment…", "data-keep": "guide-no", onclick: () => answer(false, room) }))];
  }
  const sending = g.busy === "send";
  return [sending ? "Sending a test" : g.causes ? "This is what usually stops it" : g.failed ? "The test could not be sent" : "Send a test message",
    g.causes ? h("ol", { class: "causes" }, g.causes.map((c) => h("li", null, c))) : null,
    g.failed ? [h("p", { class: "error-text", role: "alert" }, g.failed), askAbout({ error: g.failed, place: "setup.messages" })] : null,
    !g.causes && !g.failed && !sending ? h("p", null, now?.problem || `Then we know that ${label()} works.`) : null,
    stop && now.usedBy.length ? h("p", { class: "hint" }, `Used by ${rules.listed(now.usedBy)}. It is taken off there too.`) : null,
    h("div", { class: "step-actions" }, mainButton(g.causes || g.failed ? "Send again" : "Send a test message", () => send(room), { busy: sending, busyLabel: "Sending…" }),
      mail ? null : quietButton("Paste another link", () => pasteAgain(step.data.slackTeamId), "guide-other"),
      mail || g.here ? null : quietButton("Connect another channel", another, "guide-another"),
      stop ? busyButton({ busy: g.busy === "stop", label: "Do not use this channel", busyLabel: "One moment…", kind: "ghost", "data-keep": "guide-stop", onclick: () => stopUsing([now], room, true) }) : null)];
}

function which() {
  return ["Which channel?", h("p", null, "We are not sure that messages arrive in these."),
    h("ul", { class: "picks", "aria-label": "Channels that wait for a test" }, pending(g.kind).map((c) => h("li", null,
      h("button", { class: "pick", type: "button", "data-keep": `which-${c.id}`, onclick: () => { g.id = c.id; to("arrived"); } }, picture(KIND[g.kind], 56), h("strong", null, `Test ${rules.channelName(c)}`))))),
    h("div", { class: "step-actions" }, quietButton("Connect another channel", another, "guide-another"))];
}

function after(room) {
  const good = h("p", { class: "notice" }, mine()?.default ? "It works. Everyone hears about everything here until you choose otherwise." : "It works.");
  if (g.kind === "email") {
    const names = rules.listed(g.left.map(rules.channelName));
    return [`Stop using ${names}?`, h("p", { class: "notice" }, "E-mail works."),
      h("p", null, `But everything still goes to ${names}, and we are not sure that it arrives there. E-mail is used only without a channel.`),
      g.failed ? [h("p", { class: "error-text", role: "alert" }, g.failed), askAbout({ error: g.failed, place: "setup.messages" })] : null,
      h("div", { class: "step-actions" }, mainButton(`Stop using ${names}`, () => stopUsing(g.left, room), { busy: g.busy === "stop", busyLabel: "One moment…" }),
        quietButton("Keep it and test it again", () => { const [{ kind, id }] = g.left; reset(); Object.assign(g, { kind, id }); to("arrived"); room.look(); }, "guide-keep"))];
  }
  const owner = g.kind === "teams" ? h("p", null, "Add a colleague as co-owner in Teams, so it keeps working when you leave.") : null;
  if (!places().length) {
    return [`${label()} is connected`, good, owner, h("p", null, "Now tick it on the agents whose news should go there."),
      h("div", { class: "step-actions" }, mainButton("Choose who uses it", () => { reset(); go("agents"); }), quietButton("Done", () => end(room), "guide-done"))];
  }
  if (g.kind === "teams") return ["Teams is connected", good, owner, h("div", { class: "step-actions" }, mainButton("Continue", () => end(room)))];
  return ["Who should Slack tag when a person is needed?", good, h("p", null, "Without a name, no phone rings."),
    h("form", { class: "guide-form", novalidate: true, onsubmit: (e) => saveMention(e, room) },
      pictures([["person", "Open their profile in Slack"], ["list", "Press ⋮"], ["ticket", "Copy member ID"]]),
      field("person", "Their member ID", "It starts with U.", { maxlength: 20, placeholder: "U0123ABCD", class: "input mono" }),
      errorLine(),
      h("div", { class: "step-actions" }, mainButton("Save", null, { type: "submit", busy: g.busy === "mention", busyLabel: "Saving…" }),
        quietButton("Not now", () => end(room), "guide-not-now")))];
}

export function render(step, room) {
  if (!channels.now()) return h("p", { class: "error-text", role: "status" }, "We could not look up your channels just now. We try again in a moment.");
  if (!g.kind) return cards();
  const path = pathOf();
  const at = Math.max(0, path.indexOf(g.at));
  const part = g.at === "after" ? after(room) : g.at === "arrived" ? arrived(step, room) : g.at === "which" ? which() : { slack: SLACK, teams: TEAMS, email: EMAIL }[g.kind][g.at](step, room);
  const [title, ...rest] = part;
  const back = () => {
    if (g.at === "arrived" && g.kind !== "email" && !g.here) { const { kind } = g; reset(); if (pending(kind).length > 1) { g.kind = kind; to("which"); } else { shell.render(); focusOn("#setup-messages h3"); } }
    else if (g.at === "arrived" && g.kind !== "email") pasteAgain(step.data.slackTeamId);
    else if (at > 0) to(path[at - 1]); else { reset(); shell.render(); focusOn("#setup-messages h3"); }
  };
  return h("section", { class: "guide", "aria-labelledby": "guide-title" },
    h("div", { class: "guide-head" },
      g.at === "after" ? null : h("button", { class: "btn ghost small", type: "button", "data-keep": "guide-back", "aria-disabled": g.busy ? "true" : null, onclick: () => { if (!g.busy) back(); } }, "Back"),
      h("span", { class: "hint" }, ["after", "which"].includes(g.at) ? NAMES[g.kind] : `${NAMES[g.kind]}, ${at + 1} of ${path.length}`)),
    h("h4", { id: "guide-title", tabindex: "-1" }, title), rest);
}
