// Cases: every alarm and every ticket, what became of it, and what a person has to do.
// The list for an IT manager, and one case with its story.

import { h } from "./dom.js";
import * as fx from "./fx.js";
import { agentSprite } from "./sprite.js";
import { renderMarkdownLite } from "./markdown.js";
import { config, session } from "./auth.js";
import * as rules from "./rules.js";
import { api, askAbout, banner, box, busyButton, clear, exactly, focusOn, go, keepFocus, load, put, report, shell, show, stateCard, toast, when } from "./ui.js";

const summary = box(), list = box(), one = box();
// more: the request for older cases that is on its way. older: from where the next refresh reads one older page.
// busy: case id -> what was pressed on it. asking: "Done" was pressed on a case that a colleague has.
const start = () => ({ show: "all", more: null, older: "", id: "", busy: {}, asking: false });
const s = start();

const casePath = (id, action = "") => `/api/cases/${encodeURIComponent(id)}${action}`;

// ------------------------------------------------------------------- loading

const loadSummary = (quiet) => load(summary, () => api("GET", "/api/cases/summary?days=30"), { quiet });

async function readPage(show, before = "") {
  const got = await api("GET", `/api/cases?show=${show}${before ? `&before=${encodeURIComponent(before)}` : ""}`);
  return { rows: got.cases, next: got.next };
}

// The first page, and one of the older pages that are open, each time the next one: a case that
// somebody else closed leaves the list on every page, and a long list costs no more than a short one.
async function readList() {
  const first = await readPage(s.show);
  const all = rules.withPage(list.data, first);
  const from = s.older || first.next;
  if (!from || from <= all.next) { s.older = ""; return all; }
  const older = await readPage(s.show, from);
  s.older = older.next;
  return rules.withPage(all, older, from);
}
const loadList = (quiet) => load(list, readList, { quiet });

const loadOne = (quiet) => load(one, async () => {
  const now = await api("GET", casePath(s.id));
  noteInList(now);
  return now;
}, { quiet });

// What is known now about one case, also for its line in the list.
function noteInList(now) {
  if (!list.data) return;
  put(list, { ...list.data, rows: list.data.rows.map((c) => (c.id === now.id ? { ...c, ...now } : c)).filter((c) => c.id !== now.id || rules.inFilter(s.show, c.shown)) });
}

export function open(id) {
  if (id) {
    if (s.id !== id) {
      Object.assign(s, { id, asking: false });
      clear(one);
      const row = list.data?.rows.find((c) => c.id === id);
      if (row) put(one, row); // the list knows nearly all of it, so the page opens at once
    }
    loadOne(Boolean(one.data));
  } else {
    s.id = "";
    loadSummary(Boolean(summary.data));
    loadList(Boolean(list.data));
  }
}

export const refresh = () => (s.id ? loadOne(true) : loadList(true)); // the numbers of 30 days change slowly: read when the screen opens

export function reset() {
  Object.assign(s, start());
  [summary, list, one].forEach(clear);
}

export const title = () => (s.id ? one.data?.title || "Case" : "Cases");

function choose(show) {
  if (s.show === show) return;
  Object.assign(s, { show, more: null, older: "" });
  clear(list);
  loadList(false);
}

async function more() {
  if (s.more) return;
  const from = list.data.next;
  const mine = s.more = {};
  shell.render();
  let got = null;
  try { got = await readPage(s.show, from); } catch (e) { report(e); }
  if (s.more !== mine) return; // another filter was chosen since
  s.more = null;
  if (got) put(list, rules.withPage(list.data, got, from));
  shell.render();
  const to = got?.rows[0] || (list.data.next ? null : list.data.rows.at(-1)); // the button may be gone
  if (to) focusOn(`[data-keep="case-${to.id}"]`);
}

// Only in make crew-dev: something to watch from start to end.
const testButton = (kind) => h("button", { class: "btn", type: "button", "data-keep": `test-${kind}`, onclick: async () => {
  try { go(`cases/${encodeURIComponent((await api("POST", `/api/dev/${kind}`, {})).id)}`); } catch (e) { report(e); }
} }, `Send a test ${kind}`);

// ------------------------------------------------------------------- the list

export const render = () => (s.id ? renderOne() : renderList());

function renderList() {
  return [
    h("header", { class: "page-head" }, h("div", null,
      h("h2", { tabindex: "-1" }, "Cases"),
      h("p", null, "Every alarm in this AWS account and Region, and every ticket you chose to take in, becomes a case. It ends fixed, with you, or closed with a reason.")),
      config.dev ? h("div", { class: "page-actions" }, testButton("alarm"), testButton("ticket")) : null),
    renderSummary(),
    shell.state.board.today ? h("p", { class: "hint used-today" }, rules.usedToday(shell.state.board.today)) : null,
    h("section", { class: "case-list", "aria-label": "Cases", dataset: { place: "cases.list" } },
      h("div", { class: "filters", role: "group", "aria-label": "Show" }, rules.CASE_FILTERS.map(([id, label]) =>
        h("button", { class: "filter", type: "button", "aria-pressed": String(s.show === id), "data-keep": `filter-${id}`, onclick: () => choose(id) },
          label, id === "waiting" && shell.state.board.waiting ? h("span", { class: "count num" }, String(shell.state.board.waiting)) : null))),
      show(list, () => loadList(false), drawRows, { rows: 5 })),
  ];
}

function renderSummary() {
  if (!summary.data) return summary.error ? null : h("div", { class: "bone summary-bone", "aria-hidden": "true" }); // the list says what is wrong
  const sum = summary.data;
  if (!sum.total) return null;
  const parts = rules.summaryParts(sum);
  return h("section", { class: "summary frame", "aria-labelledby": "summary-title" },
    h("div", { class: "summary-total" },
      h("strong", { class: "num" }, String(sum.total)),
      h("h3", { id: "summary-title" }, `case${sum.total === 1 ? "" : "s"} in the last 30 days`)),
    h("div", { class: "summary-main" },
      h("div", { class: "split", "aria-hidden": "true" }, parts.filter((p) => p.count).map((p) => h("span", { class: p.key, style: `flex-grow:${p.count}` }))),
      h("ul", { class: "split-key" }, parts.map((p) => h("li", { class: p.key }, h("strong", { class: "num" }, String(p.count)), " ", h("span", null, p.label))))),
    h("dl", { class: "summary-facts" },
      sum.medianMinutesToAnswer != null ? h("div", null, h("dt", null, "Usual time to an answer"), h("dd", { class: "num" }, rules.howLong(sum.medianMinutesToAnswer))) : null,
      sum.nobodyReached ? h("div", { class: "bad" }, h("dt", null, "Nobody was reached"), h("dd", { class: "num" }, `${sum.nobodyReached} case${sum.nobodyReached === 1 ? "" : "s"}`)) : null));
}

const EMPTY = {
  all: ["No cases yet", "When an alarm goes off or a ticket comes in, it appears here with what became of it."],
  waiting: ["Nothing is waiting for you", "When the agent needs a person, the case appears here."],
  working: ["The agent is not working on anything", "New alarms and tickets appear here while they are looked at."],
  done: ["Nothing is finished yet", "Fixed and closed cases appear here, for 90 days."],
};

function drawRows({ rows, next }) {
  if (!rows.length && !next) {
    const [head, text] = EMPTY[s.show];
    return stateCard({ wide: true, eyes: s.show === "waiting" ? "happy" : "hollow", title: head, text,
      action: s.show === "all" ? h("a", { class: "btn", href: "#setup", "data-keep": "to-setup" }, "See what is set up") : null });
  }
  return [
    rows.length ? h("ul", { class: "rows" }, rows.map(caseRow)) : null, // a page can be empty and still have a next one
    next ? h("div", { class: "more-row" }, busyButton({ busy: Boolean(s.more), label: "Show older cases", busyLabel: "Loading…", "data-keep": "more-cases", onclick: more })) : null,
  ];
}

// A ticket's title starts with its number. The words behind it keep their own reading direction.
function named(title) {
  const cut = String(title).match(/^\S*\d: /)?.[0].length || 0;
  return [String(title).slice(0, cut), h("bdi", null, String(title).slice(cut))];
}

const statePill = (c) => h("span", { class: `case-state ${rules.lookOf(c.shown).tone}` }, c.shown);

function caseRow(c) {
  const marks = rules.caseMarks(c, session.email);
  return h("li", null, h("a", { class: "case-row", href: `#cases/${encodeURIComponent(c.id)}`, "data-keep": `case-${c.id}` },
    statePill(c),
    h("span", { class: "case-what" },
      h("strong", null, named(c.title)),
      h("span", { class: "case-why", dir: "auto" }, rules.whyOf(c)),
      c.happened && !c.found ? h("span", { class: "case-why", dir: "auto" }, c.happened) : null,
      marks.length ? h("span", { class: "case-marks" }, marks.map((m) => h("span", { class: m.bad ? "bad" : null }, m.text))) : null),
    h("span", { class: "case-repo" }, c.repo || "No project"),
    h("span", { class: "case-age num" }, when(c.createdAt))));
}

// ------------------------------------------------------------------- one case

function renderOne() {
  return [
    h("a", { class: "back", href: "#cases", "data-keep": "back" }, "All cases"),
    one.data ? null : h("h2", { class: "sr", tabindex: "-1", "data-keep": "case-title" }, "Case"),
    show(one, () => loadOne(false), drawCase, { rows: 3 }),
  ];
}

const SAID = { take: "You have it. No more reminders are sent.", done: "Closed.", investigate: "The agent looks at it again." };

async function act(what, body) {
  const { id, busy } = s;
  if (busy[id]) return;
  const { title } = one.data;
  const about = () => (s.id === id ? "" : `${title}: `); // another case, or the list, is open by now
  busy[id] = what; shell.render();
  try {
    const now = await api("POST", casePath(id, `/${what}`), body);
    if (s.id === id) put(one, { ...one.data, ...now });
    noteInList(now);
    toast(about() + SAID[what], "good");
    if (what === "done") fx.sound("pick");
  } catch (e) { report(e, about()); }
  delete busy[id];
  if (s.id === id) s.asking = false;
  shell.render();
  if (s.id === id) keepFocus("#content h2"); // the button that was pressed is gone
  if (s.id === id) loadOne(true); // also after a refusal: somebody else was faster
  shell.refreshBoard();
}

function renderActions(c) {
  const can = rules.caseActions(c, Boolean(shell.state.board.paused?.on), session.email);
  const busy = s.busy[c.id] || "";
  const button = (what, label, busyLabel, kind, { blocked = "", run = () => act(what), ...attrs } = {}) => busyButton({ busy: busy === what, label, busyLabel, kind, "data-keep": `act-${what}`,
    "aria-disabled": Boolean(blocked) || Boolean(busy), title: blocked || null, onclick: () => (blocked ? toast(blocked) : run()), ...attrs });
  if (can.over && s.asking) {
    return h("div", { class: "case-actions" }, h("div", { class: "ask", role: "group", "aria-labelledby": "close-text" },
      h("p", { id: "close-text" }, `${c.takenBy} has this case. Close it anyway?`),
      h("div", { class: "button-row" },
        h("button", { class: "btn small", type: "button", "data-keep": "act-leave", onclick: () => { if (busy) return; s.asking = false; shell.render(); focusOn('[data-keep="act-done"]'); } }, "Leave it open"),
        button("done", "Close the case", "Closing…", "small", { "data-keep": "act-done-now" }))));
  }
  const links = rules.safeLinks(c.links);
  // A person is asked to look at the fix: it waits, or it waited too long, was closed, or we lost sight of it.
  const back = c.state === "HANDED_OVER" && ["fix-waiting", "fix-closed", "no-github-access"].includes(c.reason);
  const fix = ((c.state === "PR_OPEN" && !c.autoMerge) || back) && links.find(([, url]) => /\/pull\/\d+/.test(url));
  const place = rules.placeToChoose(c), placed = rules.placedSince(c);
  const lead = fix || place || placed; // one main button
  const buttons = [
    fix ? h("a", { class: "btn go", href: fix[1], target: "_blank", rel: "noopener noreferrer", "data-keep": "act-fix" }, back && c.reason === "fix-closed" ? "Open the fix" : "Review the fix") : null,
    place ? h("a", { class: "btn go", href: place, "data-keep": "act-project" }, "Choose its project") : null,
    placed ? button("investigate", "Investigate again", "Starting…", "go", { blocked: can.againBlocked, "data-place": "cases.investigate" }) : null,
    can.take ? button("take", "I've got it", "One moment…", lead ? "" : "go", { "data-place": "cases.take" }) : null,
    can.over ? button("take", "Take it over", "One moment…", "", { run: () => act("take", { from: c.takenBy }), "data-place": "cases.take" }) : null,
    can.done ? button("done", "Done", "Closing…", c.takenBy && !can.over && !lead ? "go" : "",
      can.over ? { run: () => { s.asking = true; shell.render(); focusOn('[data-keep="act-leave"]'); } } : {}) : null,
    can.again && !placed ? button("investigate", "Investigate again", "Starting…", "ghost", { blocked: can.againBlocked, "data-place": "cases.investigate" }) : null,
  ].filter(Boolean);
  if (!buttons.length) return null;
  return h("div", { class: "case-actions" }, h("div", { class: "button-row" }, buttons),
    can.take ? h("p", { class: "hint" }, "“I've got it” stops the reminders and shows your team that you are on it. “Done” closes the case.") : null);
}

const part = (heading, ...body) => h("section", { class: "case-part" }, h("h3", null, heading), body);

function drawCase(c) {
  const look = rules.lookOf(c.shown);
  const text = (words) => h("div", { class: "prose" }, renderMarkdownLite(words, { links: false }));
  const did = [c.did, c.disk?.text && !String(c.did).includes(c.disk.text) ? c.disk.text : ""].filter(Boolean).join("\n\n");
  const parent = c.state === "JOINED" && c.joinedTo;
  return h("article", { class: "case", "aria-labelledby": "case-title" },
    h("header", { class: "case-head frame" },
      agentSprite({ size: 72, eyes: look.eyes, motion: look.motion, ghost: look.tone === "closed", seed: c.id }),
      h("div", null, statePill(c),
        h("h2", { id: "case-title", tabindex: "-1", "data-keep": "case-title" }, named(c.title)),
        h("p", { dir: "auto" }, rules.whyOf(c)),
        c.state === "HANDED_OVER" && c.takenBy ? h("p", { class: "case-owner" }, c.takenBy === session.email ? "You have it, taken " : `${c.takenBy} has it, taken `, when(c.takenAt), ".") : null,
        parent ? h("p", null, h("a", { href: `#cases/${encodeURIComponent(parent)}`, "data-keep": "parent" }, "Open the case it is handled with")) : null,
        c.shown === "Waiting for you" ? askAbout({ item: c.id, question: "What should I do with this case?" }) : null),
      renderActions(c)),
    c.delivery === "failed" ? banner("bad", h("p", null, h("strong", null, "Nobody was reached. "), "No message about this case could be sent. ",
      h("a", { href: "#setup" }, "Check who hears about it"), "."), askAbout({ error: "Nobody was reached.", item: c.id })) : null,
    c.ticketDelivery === "failed" ? banner("bad", h("p", null, "The note on the ServiceNow ticket could not be sent. ", h("a", { href: "#setup/servicenow" }, "Check the connection"), ".")) : null,
    c.jiraDelivery === "failed" ? banner("", h("p", null, "The Jira ticket of this case could not be made or updated. ", h("a", { href: "#setup/jira" }, "Check the connection"), ".")) : null,
    h("div", { class: "case-body" },
      h("div", { class: "case-main frame" },
        c.happened ? part("What went off", h("p", { dir: "auto" }, c.happened)) : null,
        ["Waiting for you", "Fixed"].includes(c.shown) && !rules.placedSince(c) && c.todo?.length ? part("What to do next", h("ol", { class: "next-steps" }, c.todo.map((t) => h("li", { dir: "auto" }, t)))) : null,
        c.found ? part("What the agent found", text(c.found)) : null,
        did ? part("What was done", text(did)) : null,
        part("What happened", h("ol", { class: "story" }, (c.timeline || []).map((line) =>
          h("li", null, h("span", { class: "story-at num" }, exactly(line.at)), h("span", { dir: "auto" }, line.text)))))),
      h("aside", { class: "case-side frame", "aria-label": "About this case" }, facts(c), renderLinks(c),
        c.also?.length ? part("Handled together with", h("ul", { class: "also" }, c.also.map((t) => h("li", null, named(t))))) : null)));
}

function facts(c) {
  const you = (who) => (who === session.email ? "You" : who);
  const rows = [
    ["From", c.source === "ticket" ? ["ServiceNow ticket", c.ticket?.groupName ? `, ${c.ticket.groupName}` : ""] : "CloudWatch alarm"],
    ["Project", rules.placedSince(c) || c.repo || "Not known yet"],
    c.agentName ? ["Agent", c.agentName] : null,
    ["Started", exactly(c.createdAt)],
    c.firedCount > 1 ? ["Went off", [`${c.firedCount} times, last `, when(c.lastFiredAt)]] : null,
    c.source === "alarm" && c.state === "HANDED_OVER" ? ["Alarm", c.okAt ? ["Back to normal since ", exactly(c.okAt)] : "We have not heard that it is back to normal."] : null,
    c.attempt > 1 ? ["Investigated", `${c.attempt} times`] : null,
    c.takenBy ? ["Taken by", [you(c.takenBy), ", ", when(c.takenAt)]] : null,
    c.closedBy ? ["Closed by", [you(c.closedBy), ", ", when(c.closedAt)]] : null,
  ].filter(Boolean);
  return h("dl", { class: "facts" }, rows.map(([name, value]) => h("div", null, h("dt", null, name), h("dd", null, value))));
}

function renderLinks(c) {
  const links = rules.safeLinks(c.links);
  return links.length ? part("Links", h("ul", { class: "links" }, links.map(([label, url]) =>
    h("li", null, h("a", { href: url, target: "_blank", rel: "noopener noreferrer", "data-keep": `link-${label}` }, label))))) : null;
}

