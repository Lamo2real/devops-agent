// The model of an agent: "AWS chooses", or a named model in the customer's own AWS account. The section
// "Model" in the agent's panel, the figure an agent has in the room, and what the chat says about a model.
// With the switch off the board says nothing about models and none of this is drawn.

import { h } from "./dom.js";
import { agentSprite } from "./sprite.js";
import { characterSprite } from "./characters.js";
import { MODEL_SAYS as SAYS } from "./copy.js";
import { api, askAbout, box, busyButton, clear, focusOn, load, report, say, shell, when } from "./ui.js";

const look = box(); // the answer of GET /api/models
const s = {
  agentId: "",      // whose panel the list was last read for
  readAt: 0,
  company: "",      // the pressed company button, "" for All
  all: false,       // every card is shown, not only the first ones
  asking: null,     // {agentId, id}: a model without a known price waits for "Use it anyway"
  checked: new Set(), // the models whose check is under way: how it ends is told to a screen reader
  sending: new Set(), // the models whose check is being asked for, and "refresh"
  until: 0,         // asks again every 2 seconds until then, while something is being checked
  timer: 0,
  looked: 0,        // when this page last asked for a new list by itself
};
const DAY = 24 * 3600 * 1000;
const GOOD_FOR = 7 * DAY; // how long the server takes a good check as proof
const ASK_EVERY = 2000, ASK_FOR = 90000, OLD = 60000;
const FIRST = 5; // the cards shown before "Show all"

export function reset() {
  clearTimeout(s.timer);
  clear(look);
  Object.assign(s, { agentId: "", readAt: 0, company: "", all: false, asking: null, checked: new Set(), sending: new Set(), until: 0, timer: 0, looked: 0 });
}

// ------------------------------------------------------------ asking the server

const onScreen = () => Boolean(document.querySelector(".model-section"));
const underWay = () => Boolean(look.data && (look.data.refreshing || look.data.models.some((m) => m.status === "checking")));
const waiting = () => Date.now() < s.until;

async function read() {
  clearTimeout(s.timer);
  Object.assign(s, { timer: 0, readAt: Date.now() });
  const loading = load(look, () => api("GET", "/api/models"), { quiet: true });
  const { seq } = look;
  await loading;
  if (seq !== look.seq || !shell.state.board) return; // a newer read goes on with it, or signed out meanwhile
  const { data } = look;
  for (const m of data?.models || []) {
    if (m.status === "checking") s.checked.add(m.id);
    else if (s.checked.delete(m.id)) say(`${m.name}: ${m.statusText || SAYS.status[m.status] || ""}`);
  }
  if (data?.enabled && !look.error && !data.refreshing && !data.problem && Date.now() - data.refreshedAt > DAY && Date.now() - s.looked > DAY) {
    s.looked = Date.now();
    await start("refresh", "/api/models/refresh", {}, { quiet: true });
    return;
  }
  if (!underWay()) { s.until = 0; return; }
  if (!s.until) s.until = Date.now() + ASK_FOR; // someone else started it
  // Without its id the timer counts as over: renderModel asks on when the section is back.
  if (waiting()) s.timer = setTimeout(() => { s.timer = 0; if (onScreen()) read(); }, ASK_EVERY);
  else shell.render(); // "Check again" comes back
}

// Something that takes a moment: the server answers at once, and the list says when it is done.
async function start(what, path, body, { quiet = false } = {}) {
  if (s.sending.has(what)) return;
  s.sending.add(what);
  if (!quiet) shell.render();
  try {
    await api("POST", path, body);
    if (body.id) s.checked.add(body.id);
    s.until = Date.now() + ASK_FOR;
  } catch (e) { if (!quiet) report(e); }
  s.sending.delete(what);
  await read();
  if (shell.state.board) shell.render();
}

async function check(m) {
  await start(m.id, "/api/models/check", { id: m.id });
  // The button is gone while the check runs, so the status next to it keeps the keyboard's place.
  if (document.activeElement === document.body) focusOn(`[data-keep="model-state-${CSS.escape(m.id)}"]`, { preventScroll: true });
}

// ---------------------------------------------------------------- the section

const SAME = (a, b) => a.toLowerCase().startsWith(b.toLowerCase());
const fullName = (x) => (!x.company || SAME(x.name, x.company) ? x.name : `${x.company} ${x.name}`);
const listed = (id) => look.data?.models.find((m) => m.id === id);
const chosenId = (agent, draft) => (s.asking?.agentId === agent.id ? s.asking.id : draft.model || "");

// What a model is called, for the line above Save.
export const nameOf = (id, agent) => (!id ? SAYS.aws[0] : listed(id)?.name || (agent?.model?.id === id ? agent.model.name : "") || "another model");

// The status as this page may use it: a check that is too old counts as none.
const stateOf = (m, saved) => (m.status === "ready" && m.id !== saved && Date.now() - m.checkedAt > GOOD_FOR ? "unchecked" : m.status);

function choose(agent, draft, m, onChange) {
  s.asking = null;
  if (m && m.price === "unknown" && m.id !== agent.model.id) s.asking = { agentId: agent.id, id: m.id };
  else Object.assign(draft, { model: m ? m.id : "", priceUnknownOk: false });
  onChange();
  shell.render();
}

function answerPrice(agent, draft, ok, onChange) {
  const { id } = s.asking;
  s.asking = null;
  if (ok) Object.assign(draft, { model: id, priceUnknownOk: true });
  onChange();
  shell.render();
  focusOn(`[data-keep="model-${CSS.escape(ok ? id : draft.model || "aws")}"]`, { preventScroll: true });
}

// Save and Discard end the question: the card shows what is really chosen.
export const forget = (agentId) => { if (s.asking?.agentId === agentId) s.asking = null; };

function priceQuestion(agent, draft, onChange) {
  return h("div", { class: "model-ask", role: "group", "aria-label": SAYS.priceAsk },
    h("p", { role: "status" }, SAYS.priceAsk),
    h("div", { class: "foot-row" },
      h("button", { class: "btn go small", type: "button", "data-keep": "model-price-yes", onclick: () => answerPrice(agent, draft, true, onChange) }, SAYS.priceYes),
      h("button", { class: "btn ghost small", type: "button", "data-keep": "model-price-no", onclick: () => answerPrice(agent, draft, false, onChange) }, SAYS.priceNo)));
}

// The status of a model: one sentence, one step, one button.
function statusOf(m, state) {
  const checking = state === "checking";
  const text = ["ready", "unchecked", "checking"].includes(state) ? SAYS.status[state] : m.statusText || SAYS.status[state] || "";
  const button = state === "ready" || ["gone", "not-here"].includes(m.status) || (checking && waiting()) ? null
    : busyButton({ busy: s.sending.has(m.id), label: state === "unchecked" ? SAYS.check : SAYS.checkAgain, busyLabel: SAYS.status.checking, kind: "small",
        "data-keep": `model-check-${m.id}`, "aria-label": `${state === "unchecked" ? SAYS.check : SAYS.checkAgain}: ${m.name}`, onclick: () => check(m) });
  return h("div", { class: `model-state is-${state}`, id: `model-state-${m.id}`, tabindex: "-1", "data-keep": `model-state-${m.id}` },
    h("p", null, h("b", null, text)),
    state !== "ready" && state !== "unchecked" && !checking && m.step ? h("p", { class: "hint" }, m.step) : null,
    button);
}

function card(agent, draft, m, onChange) {
  const saved = agent.model.id;
  const picked = chosenId(agent, draft) === m.id;
  const state = stateOf(m, saved);
  const mark = (text, kind = "") => text ? h("span", { class: `mark ${kind}` }, text) : null;
  return h("div", { class: `model-card ${picked ? "picked" : ""} ${state === "ready" || picked ? "" : "off"}`, "data-model": m.id },
    h("label", null,
      h("input", { type: "radio", name: "model", value: m.id, checked: picked, disabled: state !== "ready" && !picked && m.id !== saved, "data-keep": `model-${m.id}`,
        "aria-labelledby": `model-name-${m.id}`, "aria-describedby": `model-about-${m.id} model-state-${m.id}`, onchange: () => choose(agent, draft, m, onChange) }),
      characterSprite({ figure: m.figure, outfit: m.outfit, size: 48, motion: "", seed: m.id }),
      h("span", null,
        h("strong", { id: `model-name-${m.id}` }, m.name),
        h("span", { id: `model-about-${m.id}` },
          m.about ? h("span", { class: "hint" }, m.about) : null,
          h("span", { class: "marks" },
            m.suggested ? mark(SAYS.suggested, "team") : null,
            mark(SAYS.price[m.price]), mark(m.whereText), m.investigates === false ? mark(SAYS.can) : null),
          m.mostPerDay ? h("span", { class: "hint" }, SAYS.mostPerDay(m.mostPerDay)) : null))),
    statusOf(m, state),
    s.asking?.agentId === agent.id && s.asking.id === m.id ? priceQuestion(agent, draft, onChange) : null,
    picked ? h("div", { class: "model-notes hint" }, m.investigates === false ? h("p", null, SAYS.untested) : null,
      look.data && !look.data.readsCode ? h("p", null, SAYS.noCode) : null, m.id === saved ? null : h("p", null, SAYS.applies)) : null);
}

function awsCard(agent, draft, onChange) {
  const [name, about, more] = SAYS.aws;
  const picked = !chosenId(agent, draft);
  return h("div", { class: `model-card ${picked ? "picked" : ""}`, "data-model": "" },
    h("label", null,
      h("input", { type: "radio", name: "model", value: "", checked: picked, "data-keep": "model-aws", "aria-labelledby": "model-name-aws", "aria-describedby": "model-about-aws",
        onchange: () => choose(agent, draft, null, onChange) }),
      agentSprite({ size: 48, motion: "", seed: "aws" }),
      h("span", null, h("strong", { id: "model-name-aws" }, name), h("span", { id: "model-about-aws" }, h("span", { class: "hint" }, about), h("span", { class: "hint" }, more)))));
}

// The agent's own model has a card even when AWS's list does not hold it any more.
function cardsFor(agent, draft) {
  const keep = [agent.model.id, chosenId(agent, draft)];
  const models = look.data.models.filter((m) => !(m.legacy || m.other) || keep.includes(m.id));
  const { model } = agent;
  return model.id && !listed(model.id) ? [{ about: "", price: "", whereText: "", step: "", checkedAt: 0, ...model }, ...models] : models;
}

function companyButtons(companies) {
  const press = (name) => {
    Object.assign(s, { company: name, all: false });
    shell.render();
    say(name || SAYS.all);
  };
  return h("div", { class: "model-companies", role: "group", "aria-label": "Company" }, ["", ...companies.map((c) => c.name)].map((name) =>
    h("button", { class: "chip-ask", type: "button", "aria-pressed": String(s.company === name), "data-keep": `model-company-${name || "all"}`, onclick: () => press(name) }, name || SAYS.all)));
}

function problem(data) {
  const text = data.problemText || SAYS.listFailed;
  return h("div", { class: "banner", role: "note" }, h("p", null, text),
    busyButton({ busy: s.sending.has("refresh") || data.refreshing, label: SAYS.checkAgain, busyLabel: SAYS.status.checking, kind: "small", "data-keep": "model-refresh",
      onclick: () => start("refresh", "/api/models/refresh", {}) }), askAbout({ error: text }));
}

function named(agent, draft, onChange) {
  const { data } = look;
  if (!data) {
    return look.error
      ? h("div", { class: "banner bad", role: "alert" }, h("p", null, look.error), h("button", { class: "btn small", type: "button", "data-keep": "model-retry", onclick: read }, "Try again"), askAbout({ error: look.error }))
      : h("p", { class: "hint", role: "status" }, SAYS.loading);
  }
  const every = cardsFor(agent, draft);
  const companies = data.companies.filter((c) => every.some((m) => m.company === c.name));
  if (s.company && !companies.some((c) => c.name === s.company)) s.company = ""; // its last model is gone
  const mine = chosenId(agent, draft);
  const found = every.filter((m) => !s.company || m.company === s.company);
  const shown = s.all || s.company || found.length <= FIRST + 1 ? found : found.filter((m, i) => i < FIRST || m.id === mine);
  const looking = data.refreshing && waiting();
  return [
    data.problem ? problem(data) : null,
    companies.length > 1 ? companyButtons(companies) : null,
    shown.map((m) => card(agent, draft, m, onChange)),
    shown.length < found.length ? h("button", { class: "btn small", type: "button", "data-keep": "model-all", onclick: () => {
      const next = found.find((m) => !shown.includes(m));
      s.all = true;
      shell.render();
      focusOn(`.model-card[data-model="${CSS.escape(next.id)}"] :is(input:enabled, button)`);
    } }, SAYS.showAll(found.length)) : null,
    every.length || data.problem ? null : h("p", { class: "hint", role: "status" }, looking || s.sending.has("refresh") ? SAYS.looking : SAYS.none),
    data.notHere.length ? h("details", { class: "more", "data-keep": "models-not-here" }, h("summary", null, SAYS.notHere),
      h("ul", { class: "not-here" }, data.notHere.map((x) => h("li", null, h("b", null, fullName(x)), ` ${x.why}`)))) : null,
    data.problem ? null : h("div", { class: "model-tools" },
      busyButton({ busy: s.sending.has("refresh") || looking, label: SAYS.refresh, busyLabel: SAYS.looking, kind: "ghost small", "data-keep": "model-refresh",
        onclick: () => start("refresh", "/api/models/refresh", {}) }),
      data.refreshedAt ? h("span", { class: "hint" }, "Last looked ", when(data.refreshedAt)) : null),
    data.tokens?.most ? h("p", { class: "hint num" }, SAYS.used(data.tokens)) : null,
  ];
}

export function renderModel(agent, draft, onChange) {
  if (!agent.model) return null;
  if (s.agentId !== agent.id) Object.assign(s, { agentId: agent.id, asking: null, all: false, readAt: look.error ? 0 : s.readAt });
  // After this drawing: an answer that is there at once must not draw the room inside itself.
  const since = Date.now() - s.readAt;
  if (since > OLD || (since > ASK_EVERY && !s.timer && waiting() && underWay())) { s.readAt = Date.now(); setTimeout(read); }
  return h("section", { class: "section model-section", "aria-labelledby": "model-title" },
    h("header", null, h("h3", { id: "model-title" }, SAYS.title)),
    renderDoes(agent),
    h("fieldset", { class: "choices" }, h("legend", { class: "sr" }, SAYS.title),
      awsCard(agent, draft, onChange),
      named(agent, draft, onChange)));
}

export const renderDoes = (agent) => (agent.does ? h("p", { class: "does" }, agent.does) : null);

// ---------------------------------------------------------- the figure in the room

// An agent on "AWS chooses" is the orange creature, and one with a named model the figure of its company.
export const figure = (agent, options = {}) => (agent.model?.id
  ? characterSprite({ ...options, figure: agent.model.figure, outfit: agent.model.outfit })
  : agentSprite(options));

// -------------------------------------------------------------------- the chat

// Under an answer: who wrote it. Under a failure: what to do, and AWS's agent for this one question.
export function renderChatNote(line, onAskAws) {
  if (!line.modelName || !line.done) return null;
  if (line.role === "agent") return h("p", { class: "written-by" }, SAYS.writtenBy(line.modelName));
  if (line.role !== "system" || !line.code) return null;
  return h("div", { class: "model-failed" },
    line.step ? h("p", { class: "hint" }, line.step) : null,
    onAskAws ? h("button", { class: "btn small", type: "button", "data-keep": `use-aws-${line.key}`, onclick: onAskAws }, SAYS.useAws) : null);
}

// ------------------------------------------------------------- models that stop

const and = (names) => (names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`);
const dayOf = (at) => new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "long", timeZone: "UTC",
  ...(new Date(at).getUTCFullYear() === new Date().getUTCFullYear() ? {} : { year: "numeric" }) }).format(at);

// What the room says until another model is chosen: one sentence for each model.
export function warnings(board) {
  const users = new Map();
  for (const a of board.agents) if (a.model?.id) users.set(a.model.id, [...(users.get(a.model.id) || []), a]);
  return [...users.values()].map((agents) => {
    const { model } = agents[0];
    const who = and(agents.map((a) => a.name));
    if (model.status === "gone") return SAYS.gone(model.name, who);
    if (model.status === "stopped") return SAYS.stopped(model.name, who);
    if (model.endsAt) return SAYS.ends(model.name, dayOf(model.endsAt), who);
    return model.legacy ? SAYS.retiring(model.name, who) : "";
  }).filter(Boolean);
}
