// What is connected, once the path is done: one card each. A card with a problem comes first, with one
// sentence and one button.

import * as rules from "./rules.js";
import { h } from "./dom.js";
import { askAbout, focusOn, go, shell } from "./ui.js";
import * as channels from "./channels.js";
import { TEXT_FOR_THEM, forThem, pictureOf } from "./path.js";

const SHOWN = 3;
const opened = new Set(); // the cards that show everything they have
const NAMES = { aws: "AWS accounts", github: "GitHub", agent: "Agents", messages: "Channels", alarms: "Alarms", servicenow: "ServiceNow", jira: "Jira", tools: "Other tools", "code-fixes": "Pull requests" };

const count = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
const button = (label, run) => ({ label, run });
const toStep = (id) => () => go(`setup/${id}`);

// Every channel, those that need a look first, then the alert e-mail.
function channelThings() {
  const data = channels.now(), everything = (from) => channels.openAll(from);
  if (!data) return [{ text: "We could not look up the channels", wrong: true, open: everything }];
  const { email } = data;
  return [
    ...[...data.channels].sort((a, b) => Boolean(b.problem) - Boolean(a.problem))
      .map((c) => ({ text: `${rules.channelName(c)}${c.confirmedAt ? "" : ", not confirmed"}`, wrong: Boolean(c.problem), open: (from) => channels.openOne(c.id, from) })),
    ...(email.set ? [{ text: email.confirmedAt ? "E-mail" : "E-mail, not confirmed", wrong: Boolean(email.problem), open: everything }] : []),
  ];
}

// The main account and the others, on one card.
function awsCard(step, data) {
  const more = data.steps.find((x) => x.id === "accounts"), page = toStep("accounts");
  const card = { things: [{ text: "Main account" }], note: step.proof.split(". ")[0] };
  if (!more) return card;
  const waits = more.state === "waiting" && more.adminText.length;
  return { ...card, problem: more.state === "problem" || waits ? more.help : "", place: "accounts",
    things: [...card.things, ...more.data.accounts.map((a) => ({ text: `${a.name}${rules.accountLine(a).tone === "ok" ? "" : `: ${rules.accountLine(a).text}`}`, wrong: rules.accountLine(a).tone === "warn", open: page }))],
    button: button(more.state === "problem" ? "Fix this" : "Add another", page), ...(waits ? { text: more.adminText, label: TEXT_FOR_THEM } : {}) };
}

// The first project has no card of its own.
function noProject(github, data) {
  const project = data.steps.find((x) => x.id === "project");
  return github.state === "done" && project && project.state !== "done" ? project.help || "There is no project yet." : "";
}

const CARDS = {
  aws: awsCard,
  github: (step, data) => ({
    problem: noProject(step, data),
    things: [{ text: step.data.owner || "Not connected" }, { text: count(shell.state.board.repos.length, "project"), open: () => go("agents") }],
    button: button("Add a project", () => shell.addProject()),
  }),
  agent: () => ({
    things: shell.state.board.agents.filter((a) => a.deployedRepos.length).map((a) => ({ text: `${a.name}, on ${a.deployedRepos[0]}`, open: () => shell.openAgent(a.id) })),
    button: button("Open Agents", () => go("agents")),
  }),
  messages: () => ({ things: channelThings(), button: button("Add another", toStep("messages")), second: button("For every project", (from) => channels.openAll(from)) }),
  alarms: (step) => {
    const { total, unplaced } = step.data;
    const missing = step.state === "done" && unplaced ? `${count(unplaced, "alarm has", "alarms have")} no project.` : "";
    return { note: step.state === "done" ? step.help : "", things: [{ text: step.proof || (total ? count(total, "alarm") : "Not checked yet") }], problem: missing,
      button: button(missing ? `Choose for ${count(unplaced, "alarm")}` : "Open Alarms", () => go("alarms")) };
  },
  servicenow: (step) => ({ things: [{ text: step.proof || step.help }], off: step.state !== "done" && !step.details.length, button: button(step.state === "done" ? "Change" : "Set up", toStep("servicenow")) }),
  jira: (step) => ({ things: step.data.routes.filter((r) => r.projectKey).map((r) => ({ text: `${r.repo} to ${r.projectName}`, open: toStep("jira") })), note: step.data.site ? step.help : "Tickets when a person has to act",
    off: !step.data.site, button: button(step.data.site ? "Change" : "Set up", toStep("jira")) }),
  tools: (step) => ({ things: step.data.names.map((name) => ({ text: name, open: toStep("tools") })), note: step.data.names.length ? "" : "Let agents read your docs or your monitoring",
    off: !step.data.names.length, button: button(step.data.names.length ? "Add another" : "Set up", toStep("tools")) }),
  "code-fixes": (step) => ({ things: [{ text: step.proof || step.help }], off: step.state !== "done", button: step.state === "done" ? null : button("Set up", toStep("code-fixes")) }),
};

// The sheet of the channel with the problem; when it is the e-mail, what every project uses.
const fixMessages = (from) => { const bad = channels.now()?.channels.find((c) => c.problem); if (bad) channels.openOne(bad.id, from); else channels.openAll(from); };

// What Setup needs and is gone again, for the steps that say nothing themselves.
const GONE = { agent: "No agent is at work, so nobody looks into your alarms.", alarms: "Your alarms are not checked yet." };

function describe(step, data) {
  const card = { id: step.id, problem: "", note: "", off: false, button: null, second: null, text: null, label: undefined, place: "", ...CARDS[step.id](step, data) };
  const gone = !step.optional && step.state === "todo";
  if (step.state === "problem" || gone) {
    card.problem = step.help || GONE[step.id] || "This is not done yet.";
    if (step.adminText.length && !step.who.includes("you")) {
      card.text = step.adminText;
      if (step.id === "github") card.second = button("Show the steps", toStep("github"));
      if (step.id === "agent" && step.data.id) card.second = button(`Open ${step.data.name}`, () => shell.openAgent(step.data.id));
    } else if (!gone) {
      const agent = step.id === "agent" && step.data.id;
      card.button = button("Fix this", agent ? () => shell.openAgent(agent) : step.id === "messages" ? fixMessages : step.id === "alarms" ? () => go("alarms") : toStep(step.id));
    }
  }
  if (step.id === "servicenow" && step.state !== "done" && step.who.includes("admin") && step.adminText.length) card.text = step.adminText;
  return card;
}

const cardsOf = (data) => data.steps.filter((x) => CARDS[x.id]).map((x) => describe(x, data));

export function status(data) {
  const wrong = cardsOf(data).filter((c) => c.problem).length;
  return wrong ? h("p", { class: "unproven", role: "status" }, wrong === 1 ? "1 thing needs a look" : `${wrong} things need a look`) : h("p", { class: "notice", role: "status" }, "All working");
}

function thingLine(card, thing, i) {
  const keep = `thing-${card.id}-${i}`;
  return h("li", { class: thing.wrong ? "wrong" : "" }, thing.open
    ? h("button", { class: "thing", type: "button", "data-keep": keep, onclick: () => thing.open(keep) }, thing.text)
    : h("span", { class: "thing" }, thing.text));
}

// The main account and the others share a card, so what "Add another" belongs to has its own place there.
function foot(card, keep) {
  const place = card.place ? { id: `setup-${card.place}`, "data-place": `setup.${card.place}` } : {};
  const one = (b, more = {}) => h("button", { class: `btn ${card.problem && !more.quiet && !card.text ? "go" : more.quiet ? "ghost" : ""}`, type: "button", "data-keep": more.keep || keep, "aria-label": `${b.label}: ${NAMES[card.id]}`,
    onclick: () => b.run(more.keep || keep) }, b.label);
  if (!card.text && !card.button) return null;
  return h("div", { class: "conn-foot", ...place }, card.text ? forThem(card.text, { key: keep, ...(card.label ? { label: card.label } : {}) }) : one(card.button),
    card.text && card.place ? one(card.button, { quiet: true, keep: `${keep}-more` }) : null,
    card.second ? one(card.second, { quiet: true, keep: `${keep}-second` }) : null);
}

function draw(card) {
  const all = opened.has(card.id), more = card.things.length - SHOWN;
  const showAll = () => { opened.add(card.id); shell.render(); focusOn(`[data-keep="thing-${card.id}-${SHOWN}"]`); };
  return h("li", { class: `conn frame ${card.problem ? "problem" : ""} ${card.off ? "off" : ""}`, id: `setup-${card.id}`, "data-place": `setup.${card.id}` },
    h("div", { class: "conn-head" }, pictureOf(card.id, 48), h("h3", null, NAMES[card.id])),
    card.problem ? [h("p", { class: "conn-problem" }, card.problem), askAbout({ error: card.problem, place: `setup.${card.id}`, label: NAMES[card.id] })] : null,
    h("ul", { class: "things" }, card.things.slice(0, all ? undefined : SHOWN).map((t, i) => thingLine(card, t, i)),
      more > 0 && !all ? h("li", null, h("button", { class: "thing hint", type: "button", "data-keep": `more-${card.id}`, onclick: showAll }, `and ${more} more`)) : null),
    card.note ? h("p", { class: "hint" }, card.note) : null,
    foot(card, `card-${card.id}`));
}

export function render(data) {
  const cards = cardsOf(data);
  const order = (c) => (c.problem ? 0 : c.off ? 2 : 1);
  return h("section", { "aria-labelledby": "connected-title", "data-place": "setup.steps" },
    h("h3", { id: "connected-title", class: "path-more-title" }, "What is connected"),
    h("ul", { class: "conns" }, [...cards].sort((a, b) => order(a) - order(b)).map(draw)));
}
