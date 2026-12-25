// What the agent may do on one project: look, suggest a fix, or fix by itself.

import { h } from "./dom.js";
import * as rules from "./rules.js";
import { MODEL_SAYS } from "./copy.js";
import { api, askAbout, banner, busyButton, drawerBack, focusOn, keepFocus, modal, shell, toast } from "./ui.js";

const s = { repo: "", picked: "", busy: false, error: "" };

const repoOf = (name) => shell.state.board.repos.find((r) => r.name === name);
const ceiling = () => shell.state.board.policyCeiling || "look";

export const isOpen = () => Boolean(s.repo);
export function reset() { Object.assign(s, { repo: "", busy: false, error: "" }); }

export function open(name) {
  Object.assign(s, { repo: name, picked: rules.policyNow(repoOf(name)?.policy, ceiling()), busy: false, error: "" });
  shell.render();
  focusOn(".policy-dialog input:checked");
}

export function close() {
  if (s.busy) return; // the answer belongs to this dialog
  const name = s.repo;
  s.repo = "";
  shell.render();
  focusOn(`[data-keep="policy-${CSS.escape(name)}"]`);
  keepFocus("#content h2[tabindex]", "#content"); // the project may be gone
}

// Set to go live by itself, but its agent reads other tools or accounts, so a person merges.
function waits(repo) {
  if (!repo.waitsForPerson) return null;
  const agent = shell.state.board.agents.find((a) => a.id === repo.agent);
  const what = agent?.tools?.length || !agent?.accounts?.length ? "uses other tools" : "reads other AWS accounts";
  return h("span", { class: "hint" }, `Waits for a person while ${agent?.name || "its agent"} ${what}.`);
}

// Looks like "Look and tell only", but nobody saved that: the server follows the admin's settings, and the disk fix still runs.
const diskStill = (repo) => repo.policy !== "look" && ceiling() === "look" && shell.state.board.skills.some((k) => k.acts === "fixes");

// The line on a project's card.
export function line(repo) {
  const now = rules.policyNow(repo.policy, ceiling());
  return h("div", { class: "owner-line" }, h("span", { class: "policy-now" }, h("span", null, rules.policyTitle(now), now === "auto" ? [" ", waits(repo)] : null),
    diskStill(repo) ? h("span", { class: "hint" }, "A full disk that your admin opted in is still made bigger.") : null),
    h("button", { class: "btn ghost small", type: "button", "data-keep": `policy-${repo.name}`, "aria-label": `Change what the agent may do on ${repo.name}`, onclick: () => open(repo.name) }, "Change"));
}

async function save(event) {
  event.preventDefault();
  if (s.busy) return;
  Object.assign(s, { busy: true, error: "" }); shell.render();
  try {
    const saved = await api("PUT", `/api/repos/${encodeURIComponent(s.repo)}/policy`, { policy: s.picked });
    Object.assign(repoOf(s.repo) || {}, saved);
    shell.changes++;
    toast(`Saved. On ${s.repo}: ${rules.policyTitle(s.picked).toLowerCase()}.`, "good");
    s.busy = false;
    close();
  } catch (e) {
    Object.assign(s, { busy: false, error: e.signedOut ? "" : e.message });
    shell.render();
  }
}

export function render() {
  const repo = repoOf(s.repo);
  if (!repo) { s.repo = ""; return null; }
  const { board } = shell.state;
  const model = board.agents.find((a) => a.deployedRepos.includes(repo.name))?.model;
  return drawerBack(close, h("div", { class: "drawer frame policy-dialog", role: "dialog", "aria-modal": modal(), "aria-labelledby": "policy-title" },
    h("header", null, h("h2", { id: "policy-title" }, `What may the agent do on ${repo.name}?`), h("button", { class: "btn ghost small", type: "button", onclick: close }, "Close")),
    h("form", { class: "drawer-body", onsubmit: save },
      h("fieldset", { class: "choices" }, h("legend", { class: "sr" }, "What the agent may do"),
        rules.POLICIES.map(([id, label, about]) => {
          const allowed = rules.policyAllowed(id, ceiling());
          return h("label", { class: `choice ${allowed ? "" : "off"}` },
            h("input", { type: "radio", name: "policy", value: id, checked: s.picked === id, disabled: !allowed, "data-keep": `policy-pick-${id}`,
              onchange: () => { s.picked = id; } }),
            h("span", null, h("strong", null, label), h("span", { class: "hint" }, about),
              allowed ? (id === "auto" ? waits(repo) : null) : h("span", { class: "hint why-off" }, "Your admin has not turned this on.")));
        })),
      model?.id ? h("p", { class: "hint" }, MODEL_SAYS.merges) : null,
      diskStill(repo) ? banner("", h("p", null, "Look and tell only is not saved for this project yet, so a full disk that your admin opted in is still made bigger. Press Save to stop that too.")) : null,
      s.error ? [h("p", { class: "error-text", role: "alert" }, s.error), askAbout({ error: s.error })] : null,
      h("div", { class: "foot-row" }, busyButton({ busy: s.busy, type: "submit", kind: "go", label: "Save", busyLabel: "Saving…", "data-keep": "policy-save" })))));
}
