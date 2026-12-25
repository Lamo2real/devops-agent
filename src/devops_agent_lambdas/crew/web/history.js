// History: who changed what in this crew room, newest first.

import { h } from "./dom.js";
import * as rules from "./rules.js";
import { session } from "./auth.js";
import { api, box, busyButton, clear, focusOn, load, put, report, shell, show, stateCard, when } from "./ui.js";

const lines = box();
const s = { more: null }; // the request for older lines that is on its way

async function readPage(before = "") {
  const got = await api("GET", `/api/history${before ? `?before=${encodeURIComponent(before)}` : ""}`);
  return { rows: got.lines, next: got.next };
}

// A line never changes, so a refresh only adds the new ones.
const read = async () => {
  const first = await readPage();
  return rules.withPage(lines.data, first);
};

export const open = () => load(lines, read, { quiet: Boolean(lines.data) });
export const refresh = () => load(lines, read, { quiet: true });
export const title = () => "History";
export function reset() { s.more = null; clear(lines); }

async function more() {
  if (s.more) return;
  const from = lines.data.next;
  const mine = s.more = {};
  shell.render();
  let got = null;
  try { got = await readPage(from); } catch (e) { report(e); }
  if (s.more !== mine) return; // signed out since
  s.more = null;
  if (got) put(lines, rules.withPage(lines.data, got, from));
  shell.render();
  if (got?.rows[0]) focusOn(`[data-keep="line-${got.rows[0].id}"]`);
}

export const render = () => [
  h("header", { class: "page-head" }, h("div", null, h("h2", { tabindex: "-1" }, "History"),
    h("p", null, "Who changed a setting, an agent, a project or a playbook, took a case or paused the agent. Kept for 400 days."))),
  show(lines, open, draw, { rows: 6 }),
];

function draw({ rows: all, next }) {
  if (!all.length) return stateCard({ wide: true, title: "Nothing has been changed yet", text: "Changes your team makes in the crew room appear here." });
  return [
    h("ul", { class: "lines frame history", dataset: { place: "history.list" } }, all.map((line) => {
      const changes = rules.historyChanges(line);
      const what = String(line.what);
      return h("li", { tabindex: "-1", "data-keep": `line-${line.id}` },
        h("div", null, h("strong", null, what.charAt(0).toUpperCase() + what.slice(1)),
          changes.map(([name, before, after]) => h("span", { class: "hint change" }, name ? `${name}: ` : "", before === "nothing" ? null : [h("s", null, h("span", { class: "sr" }, "before: "), before), " ", h("span", { class: "sr" }, "now: ")], h("b", null, after)))),
        h("div", { class: "hint who-when" }, h("span", null, line.by === session.email ? "You" : line.by), when(line.at)));
    })),
    next ? h("div", { class: "more-row" }, busyButton({ busy: Boolean(s.more), label: "Show older changes", busyLabel: "Loading…", "data-keep": "more-history", onclick: more })) : null,
  ];
}
