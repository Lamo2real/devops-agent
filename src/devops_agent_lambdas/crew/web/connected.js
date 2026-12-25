// What is connected, once the path is done: one card each. A card with a problem comes first, with one
// sentence and one button.

import * as rules from "./rules.js";
import { h } from "./dom.js";
import { askAbout, go, shell } from "./ui.js";
import * as channels from "./channels.js";
import { forThem, pictureOf } from "./path.js";

const SHOWN = 3;
const NAMES = { aws: "AWS account", github: "GitHub", agent: "Agents", messages: "Channels", alarms: "Alarms", servicenow: "ServiceNow", "code-fixes": "Pull requests" };

const count = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
const button = (label, run) => ({ label, run });
const toStep = (id) => () => go(`setup/${id}`);

// Every channel in use: those for everything first, then those of a project.
function channelThings(notify) {
  const { board } = shell.state;
  const thing = (c, repo) => ({ text: `${c.kind === "teams" ? "Teams: " : ""}${c.label}${repo ? `, for ${repo}` : ""}${c.confirmedAt ? "" : ", not confirmed"}`, wrong: Boolean(c.problem),
    open: (from) => channels.open(repo, from) });
  return [
    ...(notify ? [] : [{ text: "We could not look up the channels", wrong: true, open: (from) => channels.open("", from) }]),
    ...(notify?.channels || []).map((c) => thing(c, "")),
    ...(notify?.emailsSet ? [{ text: notify.emailConfirmedAt ? "E-mail" : "E-mail, not confirmed", wrong: Boolean(notify.emailProblem), open: (from) => channels.open("", from) }] : []),
    ...board.repos.flatMap((r) => rules.channelsOf(r).map((c) => thing(c, r.name))),
  ];
}

const CARDS = {
  aws: (step) => ({ things: [{ text: "Main account" }], note: step.proof.split(". ")[0] }),
  github: (step) => ({
    things: [{ text: step.data.owner || "Not connected" }, { text: count(shell.state.board.repos.length, "project"), open: () => go("agents") }],
    button: button("Add a project", () => shell.addProject()),
  }),
  agent: () => ({
    things: shell.state.board.agents.filter((a) => a.deployedRepos.length).map((a) => ({ text: `${a.name}, on ${a.deployedRepos[0]}`, open: () => shell.openAgent(a.id) })),
    button: button("Open Agents", () => go("agents")),
  }),
  messages: (step, data) => ({ things: channelThings(data.notify), button: button("Add another", toStep("messages")) }),
  alarms: (step) => {
    const { total, unplaced } = step.data;
    const missing = step.state === "done" && unplaced ? `${count(unplaced, "alarm has", "alarms have")} no project.` : "";
    return { note: step.state === "done" ? step.help : "", things: [{ text: step.proof || (total ? count(total, "alarm") : "Not checked yet") }], problem: missing,
      button: button(missing ? `Choose for ${count(unplaced, "alarm")}` : "Open Alarms", () => go("alarms")) };
  },
  servicenow: (step) => ({ things: [{ text: step.proof || step.help }], off: step.state !== "done" && !step.details.length, button: button(step.state === "done" ? "Change" : "Set up", toStep("servicenow")) }),
  "code-fixes": (step) => ({ things: [{ text: step.proof || step.help }], off: step.state !== "done", button: step.state === "done" ? null : button("Set up", toStep("code-fixes")) }),
};

function describe(step, data) {
  const card = { id: step.id, problem: "", note: "", off: false, button: null, text: null, ...CARDS[step.id](step, data) };
  if (step.state === "problem") {
    card.problem = step.help;
    if (step.adminText.length && !step.who.includes("you")) card.text = step.adminText;
    else {
      const agent = step.id === "agent" && step.data.id;
      card.button = button("Fix this", agent ? () => shell.openAgent(agent) : step.id === "messages" ? (from) => channels.open("", from) : step.id === "alarms" ? () => go("alarms") : toStep(step.id));
    }
  }
  if (step.id === "servicenow" && step.state !== "done" && step.who.includes("admin")) card.text = step.adminText;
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

function draw(card) {
  const more = card.things.length - SHOWN;
  const keep = `card-${card.id}`;
  return h("li", { class: `conn frame ${card.problem ? "problem" : ""} ${card.off ? "off" : ""}`, id: `setup-${card.id}`, "data-place": `setup.${card.id}` },
    h("div", { class: "conn-head" }, pictureOf(card.id, 48), h("h3", null, NAMES[card.id])),
    card.problem ? [h("p", { class: "conn-problem" }, card.problem), askAbout({ error: card.problem, place: `setup.${card.id}`, label: NAMES[card.id] })] : null,
    h("ul", { class: "things" }, card.things.slice(0, SHOWN).map((t, i) => thingLine(card, t, i)),
      more > 0 ? h("li", null, h("span", { class: "hint" }, `and ${more} more`)) : null),
    card.note ? h("p", { class: "hint" }, card.note) : null,
    card.text ? h("div", { class: "conn-foot" }, forThem(card.text, { key: `card-${card.id}` }))
      : card.button ? h("div", { class: "conn-foot" }, h("button", { class: `btn ${card.problem ? "go" : ""}`, type: "button", "data-keep": keep,
        "aria-label": `${card.button.label}: ${NAMES[card.id]}`, onclick: () => card.button.run(keep) }, card.button.label)) : null);
}

export function render(data) {
  const cards = cardsOf(data);
  const order = (c) => (c.problem ? 0 : c.off ? 2 : 1);
  return h("section", { "aria-labelledby": "connected-title", "data-place": "setup.steps" },
    h("h3", { id: "connected-title", class: "path-more-title" }, "What is connected"),
    h("ul", { class: "conns" }, [...cards].sort((a, b) => order(a) - order(b)).map(draw)));
}
