// Who should hear about it: Slack and Microsoft Teams, for one project or as the default for
// everything without a channel of its own. A channel counts once somebody said a test arrived.

import { h, svg, ICON } from "./dom.js";
import * as rules from "./rules.js";
import { api, askAbout, banner, busyButton, drawerBack, exactly, focusOn, keepFocus, modal, shell, slackLinkHint } from "./ui.js";

const NOTHING = { slackChannel: "", slackLabel: "", slackTeamId: "", slackMention: "", teamsUrl: "", teamsLabel: "" };
const s = { on: false, repo: "", loading: false, loadError: "", saved: null, typed: { ...NOTHING }, busy: "", error: "", note: "", tests: {}, replacing: false, needTeam: false, stopping: "", visit: 0, from: "" };

const path = (rest = "") => (s.repo ? `/api/repos/${encodeURIComponent(s.repo)}/owner${rest}` : `/api/settings/notify${rest}`);
const repoOf = (name) => shell.state.board.repos.find((r) => r.name === name);
const agentById = (id) => shell.state.board.agents.find((a) => a.id === id);

export const isOpen = () => s.on;
export function reset() { Object.assign(s, { on: false, repo: "", saved: null, typed: { ...NOTHING }, busy: "", needTeam: false, stopping: "", visit: s.visit + 1 }); }

function take(row) {
  const slackChannel = row.slackChannel || "", slack = rules.channelOf(row, "slack")?.label || "";
  s.saved = { ...row, slackChannel, slackLabel: slack === slackChannel ? "" : slack, slackMention: row.slackMention || "", teamsLabel: rules.channelOf(row, "teams")?.label || "", channels: rules.channelsOf(row) };
  s.typed = { ...NOTHING, slackChannel, slackLabel: s.saved.slackLabel, slackMention: s.saved.slackMention, teamsLabel: s.saved.teamsLabel };
}

// name: a project, or "" for the default channel. from: the data-keep of the button that opened it.
// then: what to put the focus on once the default channel is read.
export function open(name, from = `channels-${name}`, then = "") {
  Object.assign(s, { on: true, repo: name, from, loading: false, loadError: "", saved: null, busy: "", error: "", note: "", tests: {}, replacing: false, needTeam: false, stopping: "", visit: s.visit + 1 });
  if (name) take(repoOf(name) || {});
  else readDefault().then(() => then && s.saved && focusOn(then));
  shell.render();
  focusOn(name ? ".channels-dialog input" : ".channels-dialog button");
}

async function readDefault() {
  const { visit } = s;
  Object.assign(s, { loading: true, loadError: "" });
  try {
    const row = await api("GET", "/api/settings/notify");
    if (visit !== s.visit) return;
    take(row);
  } catch (e) { if (visit === s.visit && !e.signedOut) s.loadError = e.message; }
  if (visit !== s.visit) return;
  s.loading = false;
  shell.render();
}

export function close() {
  if (s.busy) return; // the answer belongs to this dialog
  reset();
  shell.render();
  focusOn(`[data-keep="${CSS.escape(s.from)}"]`);
}

// Runs one request of this dialog. True when it worked; what went wrong goes to `fail`.
async function run(busy, fn, fail) {
  if (s.busy) return false;
  Object.assign(s, { busy, error: "", note: "" }); shell.render();
  let ok = true;
  try { await fn(); } catch (e) { ok = false; if (!e.signedOut) fail(e.message, e.code); }
  s.busy = "";
  shell.render();
  return ok;
}

// The workspace is asked for only when the link does not say it; that is not a mistake.
const sayError = (text, code) => {
  if (code === "need-team" && !s.needTeam) s.needTeam = true;
  else s.error = text;
};

// The answer is the new truth; what was typed but not sent (a half-filled Teams link) stays.
function keep(answer, sent = {}) {
  const { agentSlack, ...row } = answer;
  if (s.repo) {
    const repo = repoOf(s.repo);
    if (repo) Object.assign(repo, row);
    const agent = agentById(repo?.agent);
    if (agent && agentSlack === "linked") agent.slackChannel = row.slackChannel || "";
    if (agent && ["linked", "waiting"].includes(agentSlack)) agent.slackLinked = row.slackChannel || "";
    // The other answers do not say how the link is now.
    if (agent && agentSlack === "linked") agent.slackStatus = "";
    if (agent && agentSlack === "waiting") agent.slackStatus = "pending-confirmation";
  }
  shell.changes++;
  const { typed } = s;
  take(row);
  for (const field of Object.keys(NOTHING)) if (!(field in sent)) s.typed[field] = typed[field];
  return agentSlack;
}

async function save(event) {
  event.preventDefault();
  const body = rules.channelEdits(s.saved, s.typed);
  const repo = s.repo && repoOf(s.repo);
  if (!Object.keys(body).length && repo && rules.slackMoves(repo, agentById(repo.agent))) { // moving the agent failed: once more
    await send({ slackChannel: repo.slackChannel || "" }, false); // the newest one: a colleague may have changed it
    return;
  }
  if (!Object.keys(body).length && rules.channelOf(s.saved, "slack")?.problem) { await send({ slackChannel: s.saved.slackChannel }); return; } // set up once more in AWS
  if (!Object.keys(body).length) { Object.assign(s, { error: "", note: "Nothing was changed." }); shell.render(); return; }
  if (body.slackChannel && body.slackChannel !== s.saved.slackChannel) {
    const { error } = rules.slackAddress(body.slackChannel);
    if (error) { Object.assign(s, { error, note: "" }); shell.render(); focusOn("[name=channel]"); return; }
  }
  if (body.teamsUrl && !s.typed.teamsLabel.trim()) { Object.assign(s, { error: "Give the Teams channel a name, so your team knows it.", note: "" }); shell.render(); focusOn("[name=teamsLabel]"); return; }
  if (body.teamsLabel && !body.teamsUrl && !s.saved.teamsLabel) { Object.assign(s, { error: "Paste the link from Teams first.", note: "" }); shell.render(); focusOn("[name=teamsUrl]"); return; }
  await send(body);
}

async function send(body, tryIt = true) {
  let news = "Saved.";
  const other = "slackChannel" in body && (body.slackChannel !== s.saved.slackChannel || !tryIt); // a new name is not a new channel
  const ok = await run("save", async () => {
    const agentSlack = keep(await api("PUT", path(), body), body);
    Object.assign(s, { replacing: false, needTeam: false, stopping: "" });
    if (other && tryIt) s.tests.slack = null;
    if ("teamsUrl" in body) s.tests.teams = null;
    if (s.repo && other) news = rules.ownerNews(s.repo, body.slackChannel, agentSlack, agentById(repoOf(s.repo)?.agent)?.name || "Your agent");
  }, sayError);
  if (!ok) { if (s.needTeam && !s.error) focusOn("[name=team]"); return; }
  // A new channel is tried at once; the person says whether it arrived.
  for (const kind of tryIt ? ["slack", "teams"] : []) if (kind === "slack" ? other && body.slackChannel : body.teamsUrl) await test(kind);
  s.note = news;
  shell.render();
  keepFocus(...("slackChannel" in body ? ['[data-keep="ch-slackChannel"]'] : "teamsUrl" in body ? ["[name=teamsUrl]"] : []), ".channels-dialog header button");
}

async function test(kind) {
  s.tests[kind] = null;
  let setAt; // which channel was tried: somebody else may choose another one before the answer
  const ok = await run(`test-${kind}`, async () => { setAt = (await api("POST", path("/test"), { kind })).setAt?.[kind]; }, (text) => { s.tests[kind] = { failed: text }; });
  if (ok) s.tests[kind] = { sent: true, setAt };
  shell.render();
  if (ok) focusOn(`[data-keep="yes-${kind}"]`);
}

async function confirm(kind, arrived) {
  await run(`confirm-${kind}`, async () => {
    const answer = await api("POST", path("/confirm"), { kind, arrived, setAt: s.tests[kind]?.setAt });
    if (arrived) { keep(answer); s.tests[kind] = null; } else {
      s.tests[kind] = { causes: answer.causes || [] };
      const channel = rules.channelOf(s.saved, kind);
      if (channel) channel.confirmedAt = 0;
      if (kind === "email") s.saved.emailConfirmedAt = 0;
      if (kind === "slack") s.needTeam = true; // the workspace may be the wrong one
      if (!s.repo) { // without a channel that works, e-mail is turned on again
        const now = await api("GET", "/api/settings/notify").catch(() => null);
        if (now) s.saved.alwaysEmail = now.alwaysEmail;
      }
    }
  }, (text) => { s.tests[kind] = { failed: text }; });
  focusOn(`[data-keep="test-${kind}"]`);
}

// ------------------------------------------------------------------- drawing

export function line(repo) {
  const { missing, text } = rules.channelLine(repo);
  return h("div", { class: `owner-line ${missing ? "missing" : ""}` }, h("span", null, svg(ICON.bell), h("span", null, missing ? null : h("span", { class: "sr" }, "Messages go to "), text)),
    h("button", { class: "btn ghost small", type: "button", "data-keep": `channels-${repo.name}`, onclick: () => open(repo.name),
      "aria-label": `${missing ? "Choose" : "Change"} who hears about ${repo.name}` }, missing ? "Choose" : "Change"));
}

function status(kind, on, at, problem = "") {
  if (!on) return h("span", { class: "hint" }, "Not used");
  if (problem) return h("span", { class: "hint unproven" }, "Needs a look");
  return at ? h("span", { class: "notice" }, h("span", null, "Works, confirmed ", exactly(at))) : h("span", { class: "hint unproven" }, "Not confirmed yet");
}

// problem: why the last message to this channel did not go out.
function testArea(kind, on, problem = "") {
  if (!on) return null;
  const t = s.tests[kind];
  const name = rules.KINDS[kind];
  if (t?.sent) {
    return h("div", { class: "ask", role: "group", "aria-labelledby": `ask-${kind}` },
      h("p", { id: `ask-${kind}`, role: "status" }, h("strong", null, "Did it arrive? "), `We sent a test ${kind === "email" ? "e-mail" : `message to ${name}`}. It can take a minute.`),
      h("div", { class: "button-row" },
        busyButton({ busy: s.busy === `confirm-${kind}`, label: "Yes, it arrived", busyLabel: "Saving…", kind: "go small", "data-keep": `yes-${kind}`, onclick: () => confirm(kind, true) }),
        h("button", { class: "btn small", type: "button", "data-keep": `no-${kind}`, onclick: () => confirm(kind, false) }, "No, nothing came")));
  }
  return [
    problem && !t ? h("p", { class: "error-text", role: "alert" }, problem) : null,
    t?.failed ? h("p", { class: "error-text", role: "alert" }, t.failed) : null,
    t?.causes ? banner("", h("div", { role: "status" }, h("p", null, h("strong", null, "This is what usually stops it:")), h("ul", null, t.causes.map((c) => h("li", null, c))))) : null,
    h("div", null, busyButton({ busy: s.busy === `test-${kind}`, "aria-disabled": Boolean(s.busy), label: t ? "Send another test" : "Send a test", busyLabel: "Sending…", kind: "small",
      "aria-label": `Send a test ${kind === "email" ? "e-mail" : `to ${name}`}`, "data-keep": `test-${kind}`, onclick: () => test(kind) })),
  ];
}

const input = (field, attrs) => h("input", { class: "input", value: s.typed[field], "data-keep": `ch-${field}`, autocomplete: "off", spellcheck: "false",
  oninput: (e) => { s.typed[field] = e.target.value; }, ...attrs });

function slackPart() {
  const on = Boolean(s.saved.slackChannel);
  const now = rules.channelOf(s.saved, "slack");
  const connected = shell.state.board.slack.connected || on;
  const repo = s.repo && repoOf(s.repo);
  const gap = repo ? rules.slackGap(repo, agentById(repo.agent)) : "";
  return h("section", { class: "channel", "aria-labelledby": "slack-title" },
    h("header", null, h("h3", { id: "slack-title" }, "Slack"), status("slack", on, now?.confirmedAt, now?.problem)),
    connected ? null : banner("", h("p", null, "Slack has to be connected to AWS once. ", h("a", { href: "#setup/messages" }, "Setup shows how"), ".")),
    connected && gap ? banner("", h("p", null, gap)) : null,
    h("label", { class: "field" }, h("strong", null, "Link to the channel"),
      h("span", { class: "hint" }, `${slackLinkHint()} Type /invite @Amazon Q in that channel, too.`),
      input("slackChannel", { name: "channel", placeholder: "https://…", maxlength: 500 })),
    s.needTeam ? h("label", { class: "field" }, h("strong", null, "Workspace ID"),
      h("span", { class: "hint" }, "It starts with T. AWS shows it on the page where you connected Slack."),
      input("slackTeamId", { class: "input mono", name: "team", placeholder: "T0123ABCD", maxlength: 20 })) : null,
    h("label", { class: "field" }, h("strong", null, "What do you call it?"),
      input("slackLabel", { name: "label", placeholder: "#shop-oncall", maxlength: 60 })),
    h("label", { class: "field" }, h("strong", null, "Who to tag when a person is needed (optional)"),
      h("span", { class: "hint" }, "In Slack, open their profile, click ⋮, then Copy member ID. Without a person here, no phone rings."),
      input("slackMention", { class: "input mono", name: "mention", placeholder: "U0123ABCD", maxlength: 20 })),
    testArea("slack", on, now?.problem),
    on ? findings(repo && agentById(repo.agent)) : null,
    on ? stop("slack", "Slack", { slackChannel: "", slackMention: "" }) : null);
}

// The agent's own app in Slack is a second one from AWS, so it is never part of the main way.
const FINDINGS = {
  "": "Not set up", "pending-confirmation": "Waiting: press Authorize in the channel", invalid: "AWS says this link does not work", ok: "The agent posts its findings here",
};
function findings(agent) {
  const state = !agent?.slackLinked ? "" : FINDINGS[agent.slackStatus] ? agent.slackStatus || "ok" : "ok";
  return h("details", { class: "more", "data-keep": "agent-in-slack" }, h("summary", null, "Let the agent post its findings here"),
    h("div", { class: "findings" }, agent ? h("p", { class: state === "ok" ? "notice" : "unproven" }, FINDINGS[state]) : null,
      h("p", { class: "hint" }, "This is a second app from AWS. The messages of the crew room arrive without it."),
      h("ol", { class: "how" },
        h("li", null, "In AWS Ops Agent, under Capability providers, register Slack. An AWS admin and a Slack admin do that once."),
        h("li", null, "In the channel, type /invite @AWS Ops Agent and pick the one with your Region in its name."),
        h("li", null, s.repo ? "Press Save here. Then press Authorize on the message that AWS posts in the channel." : "Give a project a channel on its card under Agents. Then press Authorize on the message that AWS posts there."))));
}

// Nothing stops at one press: the way to people is gone afterwards.
function stop(kind, name, body) {
  if (s.stopping !== kind) {
    return h("div", null, h("button", { class: "link-btn", type: "button", "data-keep": `stop-${kind}`, onclick: () => { s.stopping = kind; shell.render(); focusOn(`[data-keep="stay-${kind}"]`); } }, `Stop using ${name} here`));
  }
  return h("div", { class: "ask", role: "group", "aria-label": `Stop using ${name} here` },
    h("p", null, h("strong", null, `Stop using ${name} here? `), kind === "teams" ? "The link is deleted. To use it again you paste a new one." : s.repo ? "Messages then go to the default channel." : "Messages then go to your other channels or by e-mail."),
    h("div", { class: "button-row" },
      h("button", { class: "btn small", type: "button", "data-keep": `stay-${kind}`, onclick: () => { s.stopping = ""; shell.render(); focusOn(`[data-keep="stop-${kind}"]`); } }, "Keep it"),
      busyButton({ busy: s.busy === "save", label: `Stop using ${name}`, busyLabel: "Saving…", kind: "small danger", "data-keep": `stop-now-${kind}`, onclick: () => send(body) })));
}

function teamsPart() {
  const teams = rules.channelOf(s.saved, "teams");
  const form = !teams || s.replacing;
  return h("section", { class: "channel", "aria-labelledby": "teams-title" },
    h("header", null, h("h3", { id: "teams-title" }, "Microsoft Teams"), status("teams", teams, teams?.confirmedAt, teams?.problem)),
    teams ? h("p", null, "Messages go to ", h("b", null, teams.label), ". The link itself is stored safely and never shown again.") : null,
    form ? [
      h("ol", { class: "how" },
        h("li", null, "In Teams, open the channel's … menu and choose Workflows."),
        h("li", null, "Pick “Send webhook alerts to a channel” and press Save."),
        h("li", null, "Copy the link and paste it here."),
        h("li", null, "Add a colleague as co-owner of the workflow, so it keeps working when you leave.")),
      h("label", { class: "field" }, h("strong", null, "Link from Teams"),
        input("teamsUrl", { class: "input mono", name: "teamsUrl", type: "password", placeholder: "https://…", maxlength: 2000 })),
    ] : null,
    h("label", { class: "field" }, h("strong", null, "Name of the channel"),
      input("teamsLabel", { name: "teamsLabel", placeholder: "Orders on call", maxlength: 60 })),
    testArea("teams", teams && !s.replacing, teams?.problem),
    teams ? h("div", { class: "link-row" },
      h("button", { class: "link-btn", type: "button", "data-keep": "replace-teams", onclick: () => { s.replacing = !s.replacing; s.typed.teamsUrl = ""; shell.render(); if (s.replacing) focusOn("[name=teamsUrl]"); } }, s.replacing ? "Keep the link you have" : "Use another link")) : null,
    teams ? stop("teams", "Teams", { teamsUrl: "", teamsLabel: "" }) : null);
}

function emailPart() {
  const { emailsSet, emailConfirmedAt, emailProblem, alwaysEmail = true, channels } = s.saved;
  const proven = channels.some((c) => c.confirmedAt);
  return h("section", { class: "channel", "aria-labelledby": "email-title" },
    h("header", null, h("h3", { id: "email-title" }, "E-mail"), status("email", emailsSet, emailConfirmedAt, emailProblem)),
    emailsSet ? null : banner("bad", h("p", null, "No alert e-mail is set. Ask your admin to add ALERT_EMAILS in project.env. It is what still reaches people when a channel stops working."),
      askAbout({ place: "setup.messages", question: "How do I set the alert e-mail?" })),
    h("label", { class: "switch" },
      h("input", { type: "checkbox", checked: alwaysEmail, disabled: alwaysEmail && !proven, "aria-disabled": s.busy ? "true" : null, "data-keep": "always-email", "aria-describedby": "always-about",
        onchange: (e) => (s.busy ? shell.render() : send({ alwaysEmail: e.target.checked })) }),
      h("span", null, h("strong", null, "Always e-mail what needs a person"), h("span", { class: "hint", id: "always-about" },
        proven || !alwaysEmail ? "Also when it went to Slack or Teams." : "You can turn this off once a channel is confirmed."))),
    testArea("email", emailsSet, emailProblem));
}

export function render() {
  if (s.repo && !repoOf(s.repo)) { reset(); return null; }
  return drawerBack(close, h("div", { class: "drawer frame owner-dialog channels-dialog", role: "dialog", "aria-modal": modal(), "aria-labelledby": "owner-title", "aria-busy": s.busy || s.loading ? "true" : null },
    h("header", null, h("h2", { id: "owner-title" }, s.repo ? `Who should hear about ${s.repo}?` : "The default channel"),
      h("button", { class: "btn ghost small", type: "button", onclick: close }, "Close")),
    h("form", { class: "drawer-body", id: "channels-form", onsubmit: save, novalidate: true },
      h("p", null, s.repo
        ? "When something goes wrong with this project we post where your team already talks. You can use Slack, Teams or both. With neither, messages go to the default channel."
        : "Everything without a channel of its own comes here: alarms without a project, projects without a channel, and messages a project's channel refused."),
      s.loading ? h("p", { class: "hint", role: "status" }, "Looking up the channels…") : null,
      s.loadError ? [h("p", { class: "error-text", role: "alert" }, s.loadError), askAbout({ error: s.loadError }), h("div", null, h("button", { class: "btn small", type: "button", "data-keep": "channels-retry",
        onclick: async () => { const read = readDefault(); shell.render(); await read; keepFocus('[data-keep="channels-retry"]', '[data-keep="ch-slackChannel"]', ".channels-dialog header button"); } }, "Try again"))] : null,
      s.saved ? [slackPart(), teamsPart(), s.repo ? null : emailPart()] : null),
    s.saved ? h("footer", { class: "save-foot" },
      s.error ? h("div", null, h("p", { class: "error-text", role: "alert" }, s.error), askAbout({ error: s.error })) : h("p", { class: s.note ? "notice" : "", role: "status" }, s.note),
      busyButton({ busy: s.busy === "save", kind: "go", label: "Save", busyLabel: "Saving…", "data-keep": "channels-save", type: "submit", form: "channels-form" })) : null));
}
