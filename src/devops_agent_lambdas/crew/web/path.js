// The path of Setup: one line a step, and the one to do now opened. An open step always has the same
// parts: a picture, what to do, one or two sentences, who can do it and how long it takes, one main button.

import { h, svg, ICON } from "./dom.js";
import { agentSprite } from "./sprite.js";
import * as fx from "./fx.js";
import * as rules from "./rules.js";
import * as guide from "./guide.js";
import { picture } from "./icons.js";
import { api, askAbout, banner, busyButton, copy, focusOn, go, report, say, shell, toast, when } from "./ui.js";

const s = { busy: "", showDone: false, showOptional: false, away: "" };

const agentName = (data) => stepOf(data, "agent")?.data.name || "Your agent";
const projectName = (data) => stepOf(data, "project")?.data.name || "your project";
const stepOf = (data, id) => data.steps.find((x) => x.id === id);
const minutes = (n) => `About ${n} ${n === 1 ? "minute" : "minutes"}.`;

// What each step is called and says, by its id. `line` is its name in the list, `title` what to do.
// main(step, data, room) gives the one main button of a step that is not done.
const STEPS = {
  aws: { pic: "cloud", line: "Your AWS account", title: () => "Your AWS account", text: () => "The crew room runs here. Nothing leaves this account." },
  github: {
    pic: "branch", line: "GitHub", title: () => "Let your agents read your code", time: minutes(5),
    text: () => "With the code, an agent can find the change that caused a problem.",
  },
  project: {
    pic: "folder", line: "Your first project", title: () => "Pick the project to start with", time: minutes(1),
    text: () => "A project is one repository on GitHub. You can add more later.",
  },
  agent: {
    pic: "robot", line: "Your first agent", title: (data) => `Give ${projectName(data)} an agent`, time: minutes(2),
    text: () => "It looks at every alarm of this project and tells you what is wrong.",
  },
  messages: {
    pic: "bubble", line: "Where your team hears it", title: () => "Choose where your team hears it", time: minutes(5),
    text: () => "Pick one. You can add more later.",
  },
  alarms: {
    pic: "bell", line: "Your alarms", title: () => "See which alarms belong to which project", time: minutes(2),
    text: () => "We look at every alarm in this account and find its project.",
  },
  try: {
    pic: "play", line: "Try it", title: () => "Let us try the whole thing", time: minutes(10),
    text: () => "It counts as one investigation today, and your team gets a message marked Test.",
  },
  servicenow: {
    pic: "ticket", line: "ServiceNow tickets", title: () => "Let an agent look at your tickets", time: minutes(15),
    text: () => "New tickets of the groups you choose are looked into, like alarms.",
  },
  jira: {
    pic: "board", line: "Jira tickets", title: () => "Get a Jira ticket when a person has to act", time: minutes(10),
    text: () => "The crew room makes the ticket and adds the news to it. A person closes it.",
  },
  tools: {
    pic: "plug", line: "Other tools", title: () => "Let agents read more places", time: minutes(5),
    text: () => "Like your docs or your monitoring. You need a key that can only read.",
  },
  accounts: {
    pic: "clouds", line: "More AWS accounts", title: () => "Do you use more than one AWS account?", time: minutes(5),
    text: () => "Connect it once. Its alarms become cases here, and the agents you choose can look there.",
  },
  "code-fixes": {
    pic: "wrench", line: "Fixes as pull requests", title: () => "Let agents suggest fixes", time: minutes(10),
    text: () => "An agent writes the change as a pull request. A person checks it and merges it.",
  },
};

export const isStep = (id) => Boolean(STEPS[id]);
export const titleOf = (id) => STEPS[id].line;
export const pictureOf = (id, size) => (STEPS[id].pic === "robot" ? agentSprite({ size, motion: "idle", seed: "setup" }) : picture(STEPS[id].pic, size));
// The person went to another place to do this step, so the page keeps looking.
export const away = (id) => Boolean(id) && s.away === id;

const WHO = { "github-owner": "an owner of your GitHub account", "aws-admin": "an AWS admin", "slack-admin": "a Slack admin", "servicenow-admin": "your ServiceNow admin",
  "atlassian-admin": "your Atlassian admin", "account-admin": "an admin of that account", admin: "the admin of this crew room" };
function whoLine(step) {
  const others = step.who.filter((w) => WHO[w]).map((w) => WHO[w]);
  if (step.who.includes("admin")) return "This is for the admin of this crew room. Send them the message.";
  const time = STEPS[step.id].time || "";
  if (!others.length || step.id === "messages") return `${time} You can do this yourself.`;
  return `${time} It needs ${others.join(" and ")}.`;
}

async function run(what, fn) {
  if (s.busy) return;
  s.busy = what; shell.render();
  try { await fn(); } catch (e) { report(e); }
  s.busy = "";
  shell.render();
}

// ------------------------------------------------------------------ the parts of a step

export const mainButton = (label, onclick, more = {}) => busyButton({ label, kind: "go main", "data-keep": "setup-main", onclick, ...more });
export const quietButton = (label, onclick, keep, more = {}) => h("button", { class: "btn ghost", type: "button", "data-keep": keep, onclick, ...more }, label);

// The message somebody else gets. It can be read before it is sent.
export function forThem(texts, { main = false, room = null, key = "setup", label = "Copy a message for them" } = {}) {
  const t = texts[0];
  if (!t) return null;
  const copyIt = async () => {
    if (room) { s.away = room.id; room.keepLooking(); }
    if (!(await copy(t.text))) document.querySelector(`[data-keep="${key}-message"]`)?.setAttribute("open", ""); // to copy it by hand
  };
  return [
    main ? mainButton(label, copyIt) : quietButton(label, copyIt, `${key}-copy`),
    h("details", { class: "more message", "data-keep": `${key}-message` }, h("summary", null, "Read the message"), h("p", { class: "message-text", tabindex: 0 }, t.text)),
  ];
}

export const pictures = (list) => h("ol", { class: `pictures ${list.length > 3 ? "many" : ""}` }, list.map(([pic, text]) => h("li", null, h("span", { class: "shot" }, picture(pic, 48)), h("span", null, text))));

// One small step of a page of its own, drawn like the open step of the path. at, of: "2 of 4".
export const backButton = (keep, onclick, busy = false) => h("button", { class: "btn ghost small", type: "button", "data-keep": keep, "aria-disabled": busy ? "true" : null, onclick: () => { if (!busy) onclick(); } }, "Back");
export function part({ id, pic, title, at = 0, of = 0, back = null, name = "" }, ...children) {
  return h("section", { class: `path-step open part ${name}`, "aria-labelledby": id },
    h("div", { class: "step-picture" }, picture(pic, 72)),
    h("div", { class: "step-main" }, at ? h("div", { class: "guide-head" }, back, h("span", { class: "hint" }, `${at} of ${of}`)) : null,
      h("h3", { id, tabindex: "-1" }, title), children));
}

function lookAgain(step, room) {
  return busyButton({ busy: s.busy === "look", label: "Look again", busyLabel: "Looking…", kind: "ghost", "data-keep": "setup-look",
    onclick: () => run("look", () => room.look(true)) });
}

const actions = (...buttons) => h("div", { class: "step-actions" }, buttons);

const BODY = {
  aws: (step, data, room) => actions(lookAgain(step, room)),

  github: (step, data, room) => {
    if (step.state === "done") return actions(lookAgain(step, room));
    const forAdmin = step.who.includes("admin");
    if (forAdmin) return actions(forThem(step.adminText, { main: true, room: { ...room, id: "github" } }), lookAgain(step, room));
    const open = h("a", { class: "btn go main", href: step.data.consoleUrl, target: "_blank", rel: "noopener noreferrer", "data-keep": "setup-main",
      onclick: () => { s.away = "github"; room.keepLooking(); } }, "Open AWS to connect GitHub", h("span", { class: "sr" }, " (opens a new tab)"));
    return [
      actions(open),
      h("p", null, "In AWS and then on GitHub, one after the other:"),
      pictures([["cloud", "Open Capability providers"], ["list", "Choose GitHub, then press Register"], ["ticket", `Choose App registration and ${step.data.kind || "Organization"}`],
        ["person", `Type ${step.data.owner} and choose Read and write`], ["button", "Press Submit. GitHub opens"], ["branch", `Pick ${step.data.owner} and press Install`]]),
      actions(lookAgain(step, room), forThem(step.adminText)),
    ];
  },

  project: (step, data, room) => {
    const choose = () => shell.addProject(() => room.look());
    if (step.state === "done") return actions(quietButton("Add another project", choose, "setup-more"));
    return actions(mainButton("Choose a project", choose, { "data-opens": "import" }));
  },

  agent: (step, data, room) => {
    const { id, name, repo } = step.data;
    if (step.state === "done") return actions(quietButton("Open Agents", () => go("agents"), "setup-more"));
    if (step.state === "waiting") return working(help(step), id);
    if (step.state === "problem") {
      return actions(mainButton("Try again", () => { shell.startAgent(id); room.keepLooking(); }), quietButton(`Open ${name}`, () => shell.openAgent(id), "setup-more"), forThem(step.adminText));
    }
    if (!repo) return actions(mainButton("Pick a project first", () => room.open("project")));
    return actions(mainButton("Choose its name", () => run("agent", () => shell.addAgent(repo, id)), { busy: s.busy === "agent", busyLabel: "One moment…" }));
  },

  messages: (step, data, room) => guide.render(step, room),

  alarms: (step, data, room) => {
    const check = () => run("alarms", async () => { await api("POST", "/api/alarms/check"); await room.look(); room.keepLooking(); });
    const { unplaced } = step.data;
    if (step.state === "waiting") return working(help(step));
    const choose = unplaced ? quietButton(`Choose for ${unplaced} ${unplaced === 1 ? "alarm" : "alarms"}`, () => go("alarms"), "setup-choose") : null;
    if (step.state === "done") return actions(choose, busyButton({ busy: s.busy === "alarms", label: "Check my alarms again", busyLabel: "Checking…", kind: "ghost", "data-keep": "setup-more", onclick: check }));
    return actions(mainButton("Check my alarms", check, { busy: s.busy === "alarms", busyLabel: "Checking…" }), choose);
  },

  try: (step, data, room) => {
    const { caseId, seen, looked, told, lost } = step.data;
    const repo = stepOf(data, "agent").data.repo;
    const start = () => run("try", async () => {
      const answer = await api("POST", "/api/setup/try", { repo });
      if (answer.caseId === caseId) toast(rules.sameTest(answer.againIn)); // no new one was started
      else if (step.state === "done") say("The test case has started.");
      await room.look(); room.keepLooking(); focusOn('[data-keep="setup-case"]');
    });
    const openCase = caseId ? quietButton("Open the case", () => go(`cases/${encodeURIComponent(caseId)}`), "setup-case") : null;
    const lines = caseId ? h("ol", { class: "live", "aria-label": "How far the test is" },
      [[seen, "We saw it"], [looked, `${agentName(data)} is looking`], [told, "Your team was told"]].map(([ok, text], i, all) =>
        h("li", { class: ok ? "ok" : i === all.findIndex(([x]) => !x) && step.state === "waiting" ? "next" : "" },
          h("span", { class: "step-dot", "aria-hidden": "true" }, ok ? svg(ICON.check) : null), text, h("span", { class: "sr" }, ok ? " (done)" : " (not yet)")))) : null;
    if (step.state === "waiting") return [lines, working(help(step)), actions(openCase)];
    // The message was lost, so the way to the team comes first.
    const repair = !lost ? null : quietButton("Send a test message", () => room.open("messages"), "setup-repair");
    if (step.state === "done") return [lines, realAlarms(step), actions(openCase, busyButton({ busy: s.busy === "try", label: "Start another test case", busyLabel: "Starting…", kind: "ghost", "data-keep": "setup-more", onclick: start }))];
    return [lines, actions(repo ? mainButton(step.state === "problem" ? "Try again" : "Start a test case", start, { busy: s.busy === "try", busyLabel: "Starting…" })
      : mainButton("Pick a project first", () => room.open("project")), repair, openCase)];
  },

  servicenow: (step, data, room) => (step.who.includes("admin") && step.state !== "done" ? forAdminOnly(step, room)
    : onItsPage(step, step.details.length ? "Open ServiceNow" : "Connect ServiceNow", "Open ServiceNow")),
  jira: (step) => onItsPage(step, step.data.site ? "Open Jira" : "Connect Jira", "Open Jira"),
  tools: (step) => onItsPage(step, step.data.names.length ? "Open other tools" : "Connect a tool", "Add another"),
  accounts: (step, data, room) => (step.state === "waiting"
    ? [working(step.help), actions(forThem(step.adminText, { main: true, room: { ...room, id: "accounts" }, label: TEXT_FOR_THEM }), quietButton("Open AWS accounts", () => go("setup/accounts"), "setup-more"), lookAgain(step, room))]
    : onItsPage(step, step.data.accounts.length ? "Open AWS accounts" : "Connect an account", "Add another")),

  "code-fixes": (step, data, room) => (step.state === "done" ? actions(lookAgain(step, room)) : forAdminOnly(step, room)),
};

export const TEXT_FOR_THEM = "Copy the text for them"; // one to run, not to read

// A step with a page of its own: what is there already, and the way to it.
const onItsPage = (step, label, again) => [
  step.details.length && step.state !== "done" ? checks(step) : null,
  actions(step.state === "done" ? quietButton(again, () => go(`setup/${step.id}`), "setup-more") : mainButton(label, () => go(`setup/${step.id}`)), forThem(step.adminText)),
];

const forAdminOnly = (step, room) => actions(forThem(step.adminText, { main: true, room: { ...room, id: step.id } }), lookAgain(step, room));

const CHECKS = { "sign-in": "Sign-in", groups: "Groups", projects: "Projects", read: "Tickets are read" };
const checks = (step) => h("ul", { class: "live" }, step.details.map((d) => h("li", { class: d.ok ? "ok" : d.ok === false ? "bad" : "" },
  h("span", { class: "step-dot", "aria-hidden": "true" }, d.ok ? svg(ICON.check) : d.ok === false ? "!" : null),
  h("span", null, CHECKS[d.id] || d.id, h("span", { class: "sr" }, d.ok ? " (done)" : " (not yet)")))));

function realAlarms(step) {
  const at = step.data.lastRealAlarmAt;
  return h("p", { class: "hint" }, "Real alarms: ", at ? ["last one seen ", when(at)] : "none seen yet", ".");
}

const help = (step) => step.help;
const working = (text) => h("p", { class: "working", role: "status" }, h("span", { class: "dots", "aria-hidden": "true" }, h("i"), h("i"), h("i")), text);

// ------------------------------------------------------------------ the open step

// Known here before the server says it: this window just pressed "Start agent".
const starting = (step) => step.id === "agent" && step.state !== "done" && shell.state.deploying.has(step.data.id);

function openedStep(looked, data, room, number) {
  const step = starting(looked) ? { ...looked, state: "waiting", help: `${looked.data.name} is getting ready. This takes a minute or two.` } : looked;
  const about = STEPS[step.id];
  const done = step.state === "done", problem = step.state === "problem";
  const guided = step.id === "messages" && guide.started(); // the guide says what to do itself
  const spoken = step.help && step.state !== "waiting" && !guided;
  return h("li", { class: `path-step open ${step.state}`, id: `setup-${step.id}`, "data-place": `setup.${step.id}`, "aria-current": "step" },
    h("div", { class: "step-picture" }, pictureOf(step.id, 72)),
    h("div", { class: "step-main" },
      h("h3", { tabindex: "-1" }, number ? h("span", { class: "sr" }, `Step ${number}: `) : null, done ? about.line : about.title(data)),
      guided ? null : done ? h("p", { class: "notice" }, step.proof) : h("p", { class: "step-text" }, about.text(data)),
      done || step.state === "waiting" || guided ? null : h("p", { class: "step-who" }, whoLine(step)),
      spoken ? (problem ? banner("warn", h("p", null, step.help)) : h("p", { class: "step-help" }, step.help)) : null,
      BODY[step.id](step, data, room),
      done ? null : askAbout({ place: `setup.${step.id}`, label: about.line, ...(problem ? { error: step.help } : { question: `How do I get “${about.line}” done?` }) }),
      step.optional && !done && step.state !== "waiting" ? h("div", null, busyButton({ busy: s.busy === "skip", label: "Skip for now", busyLabel: "One moment…", kind: "ghost", "data-keep": "setup-skip", onclick: () => skip(step, true, room) })) : null));
}

const skip = (step, on, room) => run("skip", async () => {
  const answer = await api("PUT", "/api/setup/skip", { step: step.id, skip: on });
  room.take(answer);
  if (on) room.close(step.id);
});

// ------------------------------------------------------------------ the list

const MARK = { problem: "!", skipped: "–" };

function line(step, number, room) {
  const done = step.state === "done";
  const word = { done: "Done", problem: "Needs a look", waiting: "Working on it", skipped: "Skipped" }[step.state];
  const press = async () => {
    if (step.state === "skipped") await skip(step, false, room);
    room.open(step.id);
  };
  return h("li", { class: `path-step ${step.state}`, id: `setup-${step.id}`, "data-place": `setup.${step.id}` },
    h("button", { class: "path-line", type: "button", "data-keep": `setup-line-${step.id}`, "aria-expanded": "false", onclick: press },
      h("span", { class: "step-dot", "aria-hidden": "true" }, done ? svg(ICON.check) : MARK[step.state] || (number ? String(number) : "")),
      h("strong", null, STEPS[step.id].line),
      word ? h("span", { class: "sr" }, ` (${word})`) : null,
      h("span", { class: "path-proof" }, done ? step.proof : step.state === "problem" ? "Needs a look" : step.state === "skipped" ? "Set up" : "")));
}

export function render(data, openId, room, back) {
  const path = data.steps.filter((x) => !x.optional), optional = data.steps.filter((x) => x.optional);
  const { done, total, text } = rules.progress(data.steps);
  const showOptional = s.showOptional || optional.some((x) => x.id === openId);
  const row = (step, i) => (step.id === openId ? openedStep(step, data, room, i + 1) : line(step, i + 1, room));
  const hidden = back ? 0 : path.filter((x) => x.state === "done" && x.id !== openId).length; // all of them again: nothing is folded
  return h("div", { class: "path", "data-place": "setup.steps" },
    h("div", { class: "path-progress" },
      h("span", { id: "path-progress" }, h("strong", null, text)),
      h("div", { class: "bar-track", role: "progressbar", "aria-labelledby": "path-progress", "aria-valuemin": 0, "aria-valuemax": total, "aria-valuenow": done },
        h("div", { class: "bar-fill", style: `width:${(100 * done) / total}%` }))),
    // On a phone what is done is one line, so the open step is on the first screen.
    hidden ? h("button", { class: "done-fold", type: "button", "data-keep": "setup-done", "aria-expanded": String(s.showDone),
      onclick: () => { s.showDone = !s.showDone; shell.render(); } }, h("span", { class: "step-dot", "aria-hidden": "true" }, svg(ICON.check)), h("strong", null, `${hidden} done`), h("span", { class: "path-proof" }, s.showDone ? "Hide" : "Show")) : null,
    h("ol", { class: `path-steps frame ${s.showDone || !hidden ? "" : "fold"}` }, path.map(row)),
    showOptional
      ? h("section", { "aria-labelledby": "optional-title" }, h("h3", { id: "optional-title", class: "path-more-title" }, "Optional, whenever you like"),
          h("ul", { class: "path-steps frame" }, optional.map((x) => (x.id === openId ? openedStep(x, data, room, 0) : line(x, 0, room)))))
      : h("div", { class: "path-more frame" }, h("span", null, `Optional, whenever you like: ${optional.length} more`),
          h("button", { class: "btn ghost small", type: "button", "data-keep": "setup-optional", "aria-label": "Show the optional steps",
            onclick: () => { s.showOptional = true; shell.render(); focusOn(`[data-keep="setup-line-${optional[0].id}"]`); } }, "Show")),
    back ? h("div", null, h("button", { class: "btn", type: "button", "data-keep": "setup-back", onclick: back }, "Back to what is connected")) : null);
}

// One step on its own, opened from a card.
export function single(data, id, room) {
  return h("div", { class: "path" },
    h("a", { class: "back", href: "#setup" }, "Back to Setup"),
    h("ul", { class: "path-steps frame" }, openedStep(stepOf(data, id), data, room, 0)));
}

export const readyCard = ({ total, unplaced } = {}) => h("div", { class: "ready frame" }, agentSprite({ size: 64, eyes: "happy", motion: fx.still() ? "" : "cheer", seed: "setup" }),
  h("div", null, h("h3", null, "You are ready. The rest is optional."), h("p", { class: "hint" }, rules.readyText(total, unplaced))));

// Below a phone's header the open step may be out of sight.
export function showStep(id) {
  const el = document.getElementById(`setup-${id}`);
  if (!id) scrollTo(0, 0);
  // The nearest edge of a step that fills the screen can be its end, so its title is shown then.
  else if (el) el.scrollIntoView({ block: el.offsetHeight > innerHeight * 0.7 ? "start" : "nearest", behavior: fx.still() ? "auto" : "smooth" });
}
