// What the room allows and what it may say, as pure functions: where a failed sign-in
// step leads, who works where, what a save would change, which playbooks to offer and
// what to warn about, what a Slack save set up, where GitHub Actions failures go, how
// much time is left.
// No DOM here, so tests/test_crew_web.py runs these in Node.

// The sign-in steps that answer a Cognito challenge; their session lasts a few minutes.
const CHALLENGE_STEPS = ["newpw", "mfasetup", "mfa"];

// The account is not named in reset errors (Cognito hides whether it exists), so a
// wrong email shows up as a code that does not match.
const RESET_ERRORS = {
  CodeMismatchException: "That code didn't match. Use the newest code we emailed, and check that the email address is right.",
  ExpiredCodeException: "That code has expired. Press Send a new code.",
};

// Where a failed sign-in step leaves the person, and what it tells them.
export function signInFailure(step, error) {
  if (CHALLENGE_STEPS.includes(step) && error.type === "NotAuthorizedException") {
    return { step: "signin", error: "Your sign-in timed out. Please enter your email and password again." };
  }
  return { step, error: (step === "reset" && RESET_ERRORS[error.type]) || error.message };
}

export const GITHUB_FIRST = "Projects can't be linked until your admin connects GitHub.";

// Adding a project by name. `privateVisible`: the server reads GitHub with the key for
// code fixes, so private projects are listed and found by name too. Without it GitHub
// shows public projects only, and a private one is added with its number. Null until
// the list has come.
export function addByNameHint(privateVisible) {
  if (privateVisible == null) return "Type the project's name and press Add.";
  return privateVisible
    ? "Private projects are listed too. Type a project's name and press Add."
    : "Private projects aren't listed. Type the name and press Add; if GitHub can't find it, you'll be asked for its number.";
}

export function noProjectsText(privateVisible) {
  return privateVisible
    ? "We didn't find any projects. Type a project's name below and press Add."
    : "We didn't find any public projects. Private ones aren't listed: type the name below and press Add.";
}

// Only the server knows whether it reads GitHub with the key, so only its answer for
// a project it can't show (app.not_found without the key) asks for the number.
export function asksForNumber(error) {
  return error.status === 400 && /wasn't found on GitHub\. If it's private, add it with its number\.$/.test(error.message);
}

export function numberCommand(owner, name) {
  return `gh api repos/${owner}/${name.trim() || "PROJECT-NAME"} --jq .id`;
}

// One agent per project: the other agent that wants or still holds this project.
// `wants` gives an agent's projects as the map draws them (with any unsaved draft).
export function holderOf(agents, repo, exceptId, wants) {
  return agents.find((a) => a.id !== exceptId && (wants(a).includes(repo) || a.deployedRepos.includes(repo)));
}

export function takenMessage(holder, repo, wants) {
  return wants(holder).includes(repo)
    ? `${repo} already has ${holder.name}, and each project has one agent. To swap, open ${holder.name}, take it off this project and press Save changes.`
    : `${holder.name} is still moving away from ${repo}. Open ${holder.name}, press Save changes, then try again.`;
}

// Why this agent can't go to this project right now (a stamp for the map and a sentence
// for a toast), or null when it can.
export function refusal(board, repo, agentId, wants) {
  if (!board.github.connected) return { stamp: "Not yet", note: "GitHub isn't connected", message: GITHUB_FIRST };
  const holder = holderOf(board.agents, repo, agentId, wants);
  return holder ? { stamp: "Taken", note: `${holder.name} is here`, message: takenMessage(holder, repo, wants) } : null;
}

// What pressing Start or Save changes would do, compared with what is running now.
export function changes(agent, draft) {
  const deployedRepos = new Set(agent.deployedRepos);
  const deployedSkills = new Set(agent.deployedSkills);
  const c = {
    addRepos: draft.repos.filter((r) => !deployedRepos.has(r)),
    dropRepos: agent.deployedRepos.filter((r) => !draft.repos.includes(r)),
    addSkills: draft.skills.filter((s) => !deployedSkills.has(s)),
    dropSkills: agent.deployedSkills.filter((s) => !draft.skills.includes(s)),
    updateSkills: agent.staleSkills.filter((s) => draft.skills.includes(s)),
    orders: draft.orders !== agent.orders,
    review: draft.codeReview !== agent.codeReview,
    name: draft.name.trim() !== agent.name,
  };
  c.any = agent.status !== "ready" || Boolean(c.addRepos.length || c.dropRepos.length || c.addSkills.length
    || c.dropSkills.length || c.updateSkills.length || c.orders || c.review || c.name);
  return c;
}

// ------------------------------------------------------------------ editing together

// What an operator can change about an agent, and what each is called in a sentence.
const LOADOUT = { name: "name", skills: "playbooks", orders: "special instructions", codeReview: "“Check every change”", repos: "project" };

const plainValue = (v) => JSON.stringify(Array.isArray(v) ? [...v].sort() : typeof v === "string" ? v.trim() : v);
const same = (a, b) => plainValue(a) === plainValue(b);

// A playbook deleted elsewhere has no row to untick, so it is left out.
const loadoutOf = (agent, known) => ({ name: agent.name, skills: agent.skills.filter((s) => known.has(s)), orders: agent.orders,
  codeReview: agent.codeReview, repos: [...agent.repos] });

const namesOf = (skills) => new Set(skills.map((s) => s.name));

// An open edit: the values it started from (`base`, at `revision`), what is typed now
// (`draft`), what this window last saved (`sent`), and what others changed meanwhile:
// `took` was updated here, `theirs` was changed on both sides.
export function openEdit(agent, skills) {
  const known = namesOf(skills);
  return { base: loadoutOf(agent, known), draft: loadoutOf(agent, known), revision: agent.revision, sent: {}, took: [], theirs: {} };
}

// Only the fields this operator changed: a save sends nothing else.
export function edits(edit) {
  const changed = Object.keys(LOADOUT).filter((f) => !same(edit.draft[f], edit.base[f]));
  return Object.fromEntries(changed.map((f) => [f, f === "name" ? edit.draft.name.trim() : edit.draft[f]]));
}

export const unsaved = (edit) => Boolean(edit) && Object.keys(edits(edit)).length > 0;

// Brings an open edit up to date with the agent as the server has it now. Fields the
// operator did not touch follow the server; a field changed on both sides keeps the
// operator's value. Returns the fields that came in (`took`) and those that clash (`kept`).
// The draft object stays the same one: the page's fields write to it.
export function rebase(edit, agent, skills) {
  const { base, draft, sent } = edit;
  const known = namesOf(skills);
  const now = loadoutOf(agent, known);
  const took = [], kept = [];
  for (const f of Object.keys(LOADOUT)) {
    if (same(base[f], now[f])) continue;
    if (same(sent[f], now[f])) delete sent[f]; // our own save; what was typed since stays an edit
    else if (same(draft[f], now[f])) { /* both made the same change */ }
    else if (same(draft[f], base[f])) { draft[f] = now[f]; took.push(f); }
    else if (f === "skills") { // playbooks are picked one by one, so both sides' picks fit together
      draft.skills = [...new Set([...now.skills.filter((s) => draft.skills.includes(s) || !base.skills.includes(s)),
        ...draft.skills.filter((s) => !base.skills.includes(s))])];
      took.push(f);
    } else { edit.theirs[f] = now[f]; kept.push(f); }
    base[f] = Array.isArray(now[f]) ? [...now[f]] : now[f];
  }
  draft.skills = draft.skills.filter((s) => known.has(s));
  edit.revision = agent.revision;
  if (unsaved(edit)) edit.took = [...new Set([...edit.took, ...took])];
  return { took, kept };
}

export function forgetNews(edit) { edit.took = []; edit.theirs = {}; }

export function discard(edit) {
  Object.assign(edit.draft, structuredClone(edit.base));
  forgetNews(edit);
}

// What others changed while this operator was editing, or null when there is nothing to say.
export function editNews(edit, name) {
  if (!unsaved(edit)) return null;
  const kept = Object.keys(edit.theirs).filter((f) => !same(edit.draft[f], edit.theirs[f]));
  const took = edit.took.filter((f) => !kept.includes(f));
  const list = (fields) => fields.map((f) => LOADOUT[f]).join(", ");
  const shown = (f) => (f === "codeReview" ? (edit.theirs[f] ? "on" : "off") : f === "repos" ? edit.theirs[f].join(", ") : edit.theirs[f]) || "none";
  const text = [
    took.length ? `Someone else changed ${name} while you were editing. Updated here: ${list(took)}.` : "",
    kept.length ? `You and someone else both changed: ${list(kept)}. Your version is kept here and replaces theirs when you save.` : "",
  ].filter(Boolean).join(" ");
  return text ? { text, theirs: kept.map((f) => [LOADOUT[f], shown(f)]) } : null;
}

// ------------------------------------------------------------------ playbooks

// The board lists playbooks in order (by group, then title); groups keep that order.
export function groupSkills(skills) {
  const groups = new Map();
  for (const s of skills) groups.set(s.group, [...(groups.get(s.group) || []), s]);
  return [...groups].map(([group, list]) => ({ group, skills: list }));
}

// Every word typed must appear in the playbook's title, summary, group or description,
// which names the alarms and services (RAM, OOM, SQS, ...) people search for.
export function filterSkills(skills, needle) {
  const words = needle.toLowerCase().split(/\s+/).filter(Boolean);
  return skills.filter((s) => {
    const text = `${s.title} ${s.summary} ${s.group} ${s.description}`.toLowerCase();
    return words.every((w) => text.includes(w));
  });
}

// The recommended starting set added to what is picked; nothing picked is dropped.
export function withRecommended(picked, skills) {
  return [...picked, ...skills.filter((s) => s.recommended && !picked.includes(s.name)).map((s) => s.name)];
}

// What the operator should know about the playbooks picked, in plain sentences.
export function setupWarnings(picked, skills, codeFixes) {
  if (!picked.length) {
    return ["No playbooks picked. This agent will only answer questions in chat, with no steps of its own to follow."];
  }
  const suggesting = skills.some((s) => picked.includes(s.name) && s.acts === "suggests");
  return suggesting && !codeFixes
    ? ["Code fixes are off, so the changes this agent suggests arrive as a GitHub issue on the project or in its findings, for a person to make, not as pull requests. Your admin can turn code fixes on."]
    : [];
}

// Who still has this playbook, so it can't be deleted yet ("" when no one).
export function playbookInUse(agents, name) {
  const user = agents.find((a) => !a.pending && (a.skills.includes(name) || a.deployedSkills.includes(name)));
  return user ? `${user.name} uses this playbook. Turn it off for ${user.name} and press Save changes first.` : "";
}

// A team playbook's fields as the server keeps them: one line each, steps trimmed.
export const PLAYBOOK_LIMITS = { title: 60, when: 300, steps: 4000, tell: 300 };
const oneLine = (text) => String(text || "").split(/\s+/).filter(Boolean).join(" ");

export function playbookFields(p) {
  return { title: oneLine(p.title), when: oneLine(p.when), steps: String(p.steps || "").replace(/\r\n/g, "\n").trim(),
    tell: oneLine(p.tell), acts: p.acts };
}

// Whether the form holds something its opening values did not.
export const playbookChanged = (p, opened) => JSON.stringify(playbookFields(p)) !== JSON.stringify(playbookFields(opened));

// What is missing or too long, by field, before anything is sent.
export function playbookProblems(fields) {
  const problems = {};
  if (!/[a-z0-9]/i.test(fields.title.normalize("NFKD"))) problems.title = "Give it a name, like Find stuck order workers.";
  else if (fields.title.length > PLAYBOOK_LIMITS.title) problems.title = `Keep the name to ${PLAYBOOK_LIMITS.title} characters.`;
  if (!fields.when) problems.when = "Say when the agent should use it.";
  else if (fields.when.length > PLAYBOOK_LIMITS.when) problems.when = `Keep this to ${PLAYBOOK_LIMITS.when} characters.`;
  if (!fields.steps) problems.steps = "Write what the agent should check and do.";
  else if (fields.steps.length > PLAYBOOK_LIMITS.steps) problems.steps = `Keep this to ${PLAYBOOK_LIMITS.steps} characters.`;
  if (fields.tell.length > PLAYBOOK_LIMITS.tell) problems.tell = `Keep this to ${PLAYBOOK_LIMITS.tell} characters.`;
  return problems;
}

// What the agent reads: the same text as playbook_body in crew/skills.py.
export function playbookBody(p) {
  const act = p.acts === "suggests"
    ? "When a change would fix the cause, name the exact file, its current value and the new value."
    : "Explain what you found and what a person should do next. Do not propose code changes for this playbook.";
  return [
    `# ${p.title}`, "", "A playbook written by the operations team.", "",
    "## When to use it", "", p.when, "",
    "## What to check and do", "", p.steps, "",
    "## Who to tell", "", p.tell || "The owner of the affected project, in your findings.", "",
    "## Limits", "",
    "- You have read access. Do not change, restart or delete anything yourself; say what a person should do.",
    `- ${act}`, "",
  ].join("\n");
}

// The toast after saving who hears about a project. `agentSlack` is the server's word for
// what the agent itself now does there; only that is promised.
export function ownerNews(repo, channel, agentSlack, agentName) {
  const saved = channel
    ? `Saved. Updates about ${repo} will go to your Slack channel.`
    : `Saved. No one is notified about ${repo} any more.`;
  const agentNews = channel
    ? { linked: `${agentName} posts there too.`,
        later: `${agentName} starts posting there after you next press Save changes on ${agentName}.`,
        failed: `${agentName} couldn't be moved to that channel just now. Press Save again to try once more.`,
        unavailable: `${agentName} can't post there itself until your admin finishes setting up Slack for agents.` }
    : { later: `${agentName} stops posting there after you next press Save changes on ${agentName}.`,
        failed: `${agentName} couldn't be taken off its channel just now. Press Save again to try once more.` };
  return [saved, agentNews[agentSlack]].filter(Boolean).join(" ");
}

// The started agent on a project that does not post in the project's channel yet.
export function slackGap(repo, agent) {
  if (!repo.slackChannel || !agent?.agentSpaceId || agent.slackChannel === repo.slackChannel) return "";
  return `${agent.name} doesn't post in this channel yet. Messages from the Crew Room still arrive. `
    + `Press Save changes on ${agent.name}; if it still doesn't post, ask your admin to finish setting up Slack for agents.`;
}

// The quiet line on a project card: where its failed GitHub Actions runs go, or "".
export function actionsLine(board, repo) {
  if (!board.github.actionsHook) return "";
  const agent = board.agents.find((a) => a.webhook && a.deployedRepos.includes(repo));
  return agent ? `GitHub Actions failures go to ${agent.name}` : "";
}

// "3 min ago", for news from GitHub.
export function ago(at, now = Date.now()) {
  const minutes = Math.max(0, Math.round((now - at) / 60000));
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  const days = Math.round(hours / 24);
  return days === 1 ? "yesterday" : `${days} days ago`;
}

// What GitHub last sent, as the server noted it (null: nothing yet).
// What the dialog says about the last delivery, and its tone: quiet, good or bad.
export function lastDelivery(last, now = Date.now()) {
  if (!last) return { tone: "quiet", text: "Not connected yet. GitHub hasn't sent anything here." };
  const { alert } = last;
  if (!alert) return { tone: "good", text: `Connected. GitHub last checked in ${ago(last.at, now)}. No failed runs so far.` };
  return alert.forwarded
    ? { tone: "good", text: `Last alert: ${ago(alert.at, now)}, forwarded to ${alert.agent}.` }
    : { tone: "bad", text: `Last alert: ${ago(alert.at, now)}, from ${alert.repo}. It couldn't be passed to ${alert.agent}, so GitHub shows it as failed and can send it again.` };
}

// Monthly agent hours AWS bills per account, in the order the HUD shows them.
export const ALLOWANCES = [
  ["monthlyAccountOnDemandHours", "Chat", "Time agents spend answering you in chat"],
  ["monthlyAccountInvestigationHours", "Investigations", "Time agents spend finding out what went wrong after an alarm"],
  ["monthlyAccountEvaluationHours", "Prevention", "Time agents spend checking changes and your setup for problems before they happen"],
  ["monthlyAccountSystemLearningHours", "Learning", "Time agents spend learning how your apps and services fit together"],
];

export function pct(used, limit) { return limit > 0 ? Math.min(100, Math.round((used / limit) * 100)) : 0; }

const hours = (n) => `${Number(Math.max(0, n).toFixed(1))} h`;

// The meters to draw, or [] when AWS did not say (the HUD then says usage is unavailable).
// A limit of -1 means AWS sets none: the meter then counts hours used instead of left.
export function meters(usage) {
  return ALLOWANCES.filter(([key]) => usage?.[key]).map(([key, label, about]) => {
    const { used, limit } = usage[key];
    const unlimited = limit < 0;
    const left = unlimited ? null : 100 - pct(used, limit);
    return {
      key, label, about, used, limit, unlimited, left,
      amount: unlimited ? `${hours(used)} used` : `${hours(limit - used)} left`,
      exact: unlimited ? `${hours(used)} used, no monthly limit` : `${hours(used)} of ${hours(limit)} used`,
      level: unlimited ? "" : left <= 10 ? "bad" : left <= 30 ? "warn" : "",
    };
  });
}

// "Resets 1 Jan": from the end of AWS's usage period, else the first of next month.
export function resetWords(periodEnd, now = new Date()) {
  const end = periodEnd ? new Date(periodEnd) : new Date(now.getFullYear(), now.getMonth() + 1, 1);
  return Number.isNaN(end.getTime()) ? "" : `Resets ${new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short" }).format(end)}`;
}
