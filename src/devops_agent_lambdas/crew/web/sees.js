// "What it can see and who hears it", on an agent: its AWS accounts, its channels and its other tools, as
// tiles with a tick. They are connected in Setup and only chosen here. The button that saves the agent
// saves them too; the channels go to its project.

import * as rules from "./rules.js";
import { h } from "./dom.js";
import { copy, shell } from "./ui.js";
import * as accounts from "./accounts.js";
import * as channels from "./channels.js";
import { channelRow, tiles } from "./picker.js";
import { picture } from "./icons.js";
import { TEXT_FOR_THEM } from "./path.js";

export const TOOLS_WAIT = "While an agent uses other tools, its fixes always wait for a person.";

const board = () => shell.state.board;
const swap = (ids, id, on) => (on ? [...ids, id].sort() : ids.filter((x) => x !== id));
const count = (n, one) => `${n} ${n === 1 ? one : `${one}s`}`;

// The names and what waits are read when an agent is opened, and when its window is looked at again.
export const refresh = () => Promise.all([channels.refresh(), accounts.refresh()]);

export const accountName = (id) => accounts.find(id)?.name || "a removed one";
export const toolName = (id) => (board().tools || []).find((t) => t.id === id)?.name || "a removed one";
export const waits = (agent) => (agent.accounts || []).some((a) => a.state === "waiting-admin");

function accountRow(agent, draft, set) {
  const have = accounts.all().filter((a) => a.state !== "removing" || draft.accounts.includes(a.id));
  if (!have.length) return null;
  const now = Object.fromEntries(agent.accounts.map((a) => [a.id, a]));
  const items = have.map((a) => {
    const on = draft.accounts.includes(a.id), link = now[a.id], waiting = on && link?.state === "waiting-admin";
    const note = link?.state === "failed" ? link.problem : waiting ? (agent.agentSpaceId ? rules.linkWords(a, { started: true }) : "Your AWS admin links it after the start")
      : on && link ? "The agent can look there" : on ? "Your AWS admin links it after you save" : "Not chosen";
    return { id: a.id, title: a.name, note, on, bad: link?.state === "failed", picture: picture("cloud", 32),
      action: waiting && accounts.adminPaste() ? { label: TEXT_FOR_THEM, run: () => copy(accounts.adminPaste()) } : null };
  });
  return [tiles({ label: "AWS accounts", toggle: (id, on) => set({ accounts: swap(draft.accounts, id, on) }),
    items: [{ id: "main", title: "Main", note: "Always", on: true, locked: true, picture: picture("cloud", 32) }, ...items] }), h("p", { class: "hint" }, accounts.FIXES_WAIT)];
}

function channelTiles(agent, draft, set) {
  const data = channels.now();
  if (!data?.channels.length || !draft.repos.length) return null;
  const { channels: chosen, mentions } = rules.hearsOf(draft, board().repos);
  return channelRow({ place: `agent-${agent.id}`, all: data.channels, defaults: data.defaults, email: data.email.set, chosen, mentions,
    change: (choice) => { rules.hear(draft, board().repos, choice); set({}); } });
}

function toolRow(agent, draft, set) {
  const now = Object.fromEntries((agent.tools || []).map((t) => [t.id, t]));
  const row = tiles({ label: "Other tools", toggle: (id, on) => set({ tools: swap(draft.tools, id, on) }), items: (board().tools || []).map((t) => (
    { id: t.id, title: t.name, note: now[t.id]?.problem || `${count(t.count, "tool")} from ${t.host}`, bad: Boolean(now[t.id]?.problem), on: draft.tools.includes(t.id), picture: picture("plug", 32) })) });
  return row && [row, h("p", { class: "hint" }, TOOLS_WAIT)];
}

export function render(agent, draft) {
  const set = (more) => { Object.assign(draft, more); shell.render(); };
  const rows = [accountRow(agent, draft, set), channelTiles(agent, draft, set), toolRow(agent, draft, set)].filter(Boolean);
  return h("section", { class: "section sees", "aria-labelledby": "sees-title" },
    h("header", null, h("h3", { id: "sees-title" }, "What it can see and who hears it")),
    rows.length ? rows : h("p", { class: "hint" }, "It reads your main AWS account. Messages go where Setup says."),
    h("a", { class: "link-btn", href: "#setup", "data-keep": "sees-more" }, "Connect more in Setup"));
}
