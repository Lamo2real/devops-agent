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
    const kept = /turned off|^Too many tries/.test(error.message);
    return { step: "signin", error: kept ? error.message : "Your sign-in timed out. Please enter your email and password again." };
  }
  return { step, error: (step === "reset" && RESET_ERRORS[error.type]) || error.message };
}

export const GITHUB_FIRST = "Projects can't be linked until your admin connects GitHub.";

// Adding a project by name. `privateVisible`: the server reads GitHub with the key for
// code fixes, so private projects are listed and found by name too. Without it GitHub
// shows public projects only, and a private one is added with its number. Null until
// the list has come. `keyRefused`: there is a key, but GitHub does not take it.
const KEY_REFUSED = "GitHub refused the key for code fixes, so private projects are not listed. Ask your admin to put in a new key.";

export function addByNameHint(privateVisible, keyRefused = false) {
  if (keyRefused) return KEY_REFUSED;
  if (privateVisible == null) return "Type the project's name and press Add.";
  return privateVisible
    ? "Private projects are listed too. Type a project's name and press Add."
    : "Private projects are not listed. Type the name.";
}

export function noProjectsText(privateVisible, keyRefused = false) {
  if (keyRefused) return `We didn't find any public projects. ${KEY_REFUSED}`;
  return privateVisible
    ? "We didn't find any projects. Type a project's name below and press Add."
    : "We didn't find any public projects. Private ones are not listed: type the name and press Add.";
}

// Only the server knows whether it reads GitHub with the key, so only its answer for
// a project it can't show (app.not_found without the key) asks for the number.
export function asksForNumber(error) {
  return error.status === 400 && /wasn't found on GitHub\. If it's private, add it with its number\.$/.test(error.message);
}

export function numberCommand(owner, name) {
  return `gh api repos/${owner}/${name.trim() || "PROJECT-NAME"} --jq .id`;
}

// One agent per project: the other agent that wants or still holds this project. What is saved
// counts like what runs, as on the server: a project taken off is free only after Save changes.
// `wants` gives an agent's projects as the map draws them (with any unsaved draft).
export function holderOf(agents, repo, exceptId, wants) {
  return agents.find((a) => a.id !== exceptId && (wants(a).includes(repo) || a.repos.includes(repo) || a.deployedRepos.includes(repo)));
}

export function takenMessage(holder, repo, wants) {
  return wants(holder).includes(repo)
    ? `${repo} already has ${holder.name}, and each project has one agent. To swap, open ${holder.name}, take it off this project and press Save changes.`
    : `${holder.name} is still moving away from ${repo}. Open ${holder.name}, press Save changes, then try again.`;
}

// Why this project can't be removed yet.
export const removeFirst = (holder, repo, wants) => (wants(holder).includes(repo)
  ? `Open ${holder.name}, take it off ${repo} and press Save changes. Then you can remove ${repo}.`
  : `${holder.name} is still moving away from ${repo}. Open ${holder.name} and press Save changes first.`);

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
    againRepos: (agent.staleRepos || []).filter((r) => draft.repos.includes(r)),
    updateOrders: Boolean(agent.staleOrders),
    orders: draft.orders !== agent.orders,
    review: draft.codeReview !== agent.codeReview,
    name: draft.name.trim() !== agent.name,
    model: (draft.model ?? "") !== (agent.model?.id ?? ""),
    addTools: (draft.tools || []).filter((t) => !toolsOf(agent).includes(t)),
    dropTools: toolsOf(agent).filter((t) => !(draft.tools || []).includes(t)),
    addAccounts: (draft.accounts || []).filter((a) => !accountsOf(agent).includes(a)),
    dropAccounts: accountsOf(agent).filter((a) => !(draft.accounts || []).includes(a)),
    againAccounts: (agent.accounts || []).some((a) => a.state === "failed"),
    hears: Boolean(draft.channels || draft.mentions),
    againTools: (agent.tools || []).some((t) => t.state === "problem" || t.state === "leaving"),
  };
  c.other = Boolean(c.addRepos.length || c.dropRepos.length || c.addSkills.length
    || c.dropSkills.length || c.updateSkills.length || c.againRepos.length || c.updateOrders || c.orders || c.review || c.name
    || c.addTools.length || c.dropTools.length || c.againTools
    || c.addAccounts.length || c.dropAccounts.length || c.againAccounts || c.hears);
  c.any = agent.status !== "ready" || c.model || c.other;
  return c;
}

export const onlyModel = (c, agent) => agent.status === "ready" && c.model && !c.other;

// The project whose alarms still go to an agent that shows a problem, "" for none.
export const stillWatches = (agent) => (/workspace of this agent was deleted/.test(agent.error) ? "" : agent.repos.find((r) => agent.deployedRepos.includes(r)) || "");

// The first free name for an agent: "Pixel", "Pixel 2", "Pixel 3". The server takes a name once.
export function freeName(name, agents) {
  const taken = new Set(agents.map((a) => a.name.toLowerCase()));
  for (let n = 1; ; n++) {
    const next = n === 1 ? name : `${name} ${n}`;
    if (!taken.has(next.toLowerCase())) return next;
  }
}

// How much of the daily limit is gone; "" when the server does not say.
export const usedToday = (today) => (today ? `${today.used} of ${today.limit} investigations used today` : "");

// ------------------------------------------------------------------ editing together

// What an operator can change about an agent, and what each is called in a sentence.
// channels and mentions belong to the project: null here means "as the project has them".
const LOADOUT = { name: "name", skills: "playbooks", orders: "special instructions", codeReview: "“Check every change”", repos: "project", model: "model", tools: "other tools",
  accounts: "AWS accounts", channels: "channels", mentions: "people to tag" };

const plainValue = (v) => JSON.stringify(Array.isArray(v) ? [...v].sort() : typeof v === "string" ? v.trim() : v);
const same = (a, b) => plainValue(a) === plainValue(b);

// The tool servers chosen for an agent. One that is being taken off is not chosen any more.
export const accountsOf = (agent) => (agent.accounts || []).filter((a) => a.chosen !== false).map((a) => a.id);
export const toolsOf = (agent) => (agent.tools || []).filter((t) => t.state !== "leaving").map((t) => t.id);

// A playbook deleted elsewhere has no row to untick, so it is left out.
const loadoutOf = (agent, known) => ({ name: agent.name, skills: agent.skills.filter((s) => known.has(s)), orders: agent.orders,
  codeReview: agent.codeReview, repos: [...agent.repos], model: agent.model?.id ?? "", tools: toolsOf(agent), accounts: accountsOf(agent), channels: null, mentions: null });

const projectOf = (draft, repos) => repos.find((r) => r.name === draft.repos[0]);

// Who hears about the project of an open edit: what was ticked here, or what the project has.
export function hearsOf(draft, repos) {
  const now = hears(projectOf(draft, repos));
  return { channels: draft.channels || now.channels, mentions: draft.mentions || now.mentions };
}

// Stores a choice in an open edit. The same as the project has is no change, and so is null.
export function hear(draft, repos, choice = null) {
  const now = hears(projectOf(draft, repos));
  const people = (who) => JSON.stringify(Object.entries(who).sort());
  const kept = !choice || (same(choice.channels, now.channels) && people(choice.mentions) === people(now.mentions));
  Object.assign(draft, kept ? { channels: null, mentions: null, heard: null }
    : { channels: choice.channels, mentions: choice.mentions, heard: { repo: draft.repos[0], ...now } });
}

// Brings such a choice up to date with the board. `heard` is what the project had when it was made. Channels
// and people to tag fit together one by one, as playbooks do; a choice for another project is over.
export function rehear(draft, repos) {
  const { heard, channels, mentions } = draft;
  if (!channels || !heard) return;
  if (draft.repos[0] !== heard.repo) { hear(draft, repos); return; }
  const project = projectOf(draft, repos);
  if (!project) return;
  const now = hears(project);
  const ids = [...now.channels.filter((id) => channels.includes(id) || !heard.channels.includes(id)),
    ...channels.filter((id) => !heard.channels.includes(id) && !now.channels.includes(id))];
  const who = (id) => ((mentions[id] || "") === (heard.mentions[id] || "") ? now : { mentions }).mentions[id];
  hear(draft, repos, { channels: ids, mentions: Object.fromEntries(ids.filter(who).map((id) => [id, who(id)])) });
}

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
  edit.theirModel = agent.model?.name;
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
  const shown = (f) => (f === "codeReview" ? (edit.theirs[f] ? "on" : "off") : f === "repos" ? edit.theirs[f].join(", ") : f === "model" ? edit.theirModel : ["tools", "accounts"].includes(f) ? edit.theirs[f].length && `${edit.theirs[f].length} chosen` : edit.theirs[f]) || "none";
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
// what the agent itself now does there; only that is promised. chosen and
// everyone: how many channels it has now, and every project without its own.
export function ownerNews(repo, chosen, agentSlack, agentName, everyone = 1, email = true) {
  const saved = chosen ? `Saved. Updates about ${repo} go to ${chosen === 1 ? "this channel" : "these channels"}.`
    : !everyone && !email ? `Saved. Nobody hears about ${repo} now: ${NOBODY}`
    : `Saved. Updates about ${repo} go to ${everyone ? "the channels for every project" : "the alert e-mail"}.`;
  const agentNews = {
    waiting: `${agentName} posts there too once somebody presses Authorize on the message from AWS in the channel.`,
    later: `${agentName} follows after you next press Save changes on ${agentName}.`,
    unavailable: `${agentName} can't post there itself until your admin sets up Slack for agents.`,
    failed: `${agentName} couldn't be moved in Slack just now. Press Save again to try once more.`,
    "one-only": `AWS lets an agent post in one Slack channel only: ${agentName} posts in the first one.`,
  };
  return [saved, agentNews[agentSlack]].filter(Boolean).join(" ");
}

// The Slack links the agent itself has, against the channels of its project: those left to make, and to take away.
function slackLinks(repo, agent) {
  const links = agent.slackLinks || [], linked = links.map((l) => l.channel);
  const wanted = (repo.channels || []).filter((c) => c.kind === "slack").map((c) => c.id.replace(/^slack-/, ""));
  const missing = wanted.filter((c) => !linked.includes(c));
  return { extra: linked.filter((c) => !wanted.includes(c)), invalid: links.some((l) => l.status === "invalid"),
    missing: agent.slackOne && missing.length < wanted.length ? [] : missing }; // AWS keeps only one
}

// What Save changes would still do about Slack, or "". Without Slack for agents it would do nothing.
export function slackLeft(repo, agent) {
  if (!repo || !agent?.agentSpaceId) return "";
  const { extra, missing, invalid } = slackLinks(repo, agent);
  if (extra.length) return "It is still linked to a Slack channel you took off.";
  return (missing.length || invalid) && !agent.slackOff ? "A Slack channel of its project isn't linked yet." : "";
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
  const kept = { paused: "The agent is paused, so it was not started.", "daily-limit": "The limit of investigations for that day was reached, so it was not started." }[alert.why];
  if (kept) return { tone: "bad", text: `Last alert: ${ago(alert.at, now)}, from ${alert.repo}. ${kept} GitHub shows it as failed and can send it again.` };
  return alert.forwarded
    ? { tone: "good", text: `Last alert: ${ago(alert.at, now)}, forwarded to ${alert.agent}.` }
    : { tone: "bad", text: `Last alert: ${ago(alert.at, now)}, from ${alert.repo}. It couldn't be passed to ${alert.agent}, so GitHub shows it as failed and can send it again.` };
}

// Monthly agent hours AWS bills per account, in the order the HUD shows them.
export const ALLOWANCES = [
  ["monthlyAccountOnDemandHours", "Chat", "Time agents spend answering you in chat"],
  ["monthlyAccountInvestigationHours", "Investigations", "Time agents spend finding out what went wrong after an alarm"],
  ["monthlyAccountEvaluationHours", "Prevention", "Time agents spend looking for ways to prevent the next problem"],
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

// ------------------------------------------------------------------ times

// Milliseconds from what the server sends: seconds, milliseconds, or a date in text. 0 = no time.
export function ms(at) {
  if (!at) return 0;
  if (typeof at === "number") return at < 1e11 ? at * 1000 : at;
  const time = Date.parse(String(at).replace(/([+-]\d\d)(\d\d)$/, "$1:$2")); // CloudWatch writes +0000
  return Number.isNaN(time) ? 0 : time;
}

// "14:32" today, with the date on every other day.
const CLOCK = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit" });
const DAY_AND_CLOCK = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
export const shortTime = (at, now = Date.now()) => (new Date(ms(at)).toDateString() === new Date(now).toDateString() ? CLOCK : DAY_AND_CLOCK).format(ms(at));

// "14 min", "2 h 5 min", "3 days".
export function howLong(minutes) {
  const n = Math.round(minutes);
  if (n < 1) return "under a minute";
  if (n < 60) return `${n} min`;
  if (n < 24 * 60) return `${Math.floor(n / 60)} h${n % 60 ? ` ${n % 60} min` : ""}`;
  const days = Math.round(n / (24 * 60));
  return days === 1 ? "1 day" : `${days} days`;
}

const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

// ------------------------------------------------------------------ cases

// The filters of the Cases screen; the server knows them by the same names.
export const CASE_FILTERS = [["all", "All"], ["waiting", "Waiting for you"], ["working", "Working on it"], ["done", "Finished"]];

// The four states people see, as the server words them, and how each is drawn.
const LOOKS = {
  "Waiting for you": { tone: "waiting", eyes: "square", motion: "idle wave" },
  "Working on it": { tone: "working", eyes: "happy", motion: "walk" },
  Fixed: { tone: "fixed", eyes: "happy", motion: "idle" },
  Closed: { tone: "closed", eyes: "hollow", motion: "" },
};
export const lookOf = (shown) => LOOKS[shown] || LOOKS["Working on it"];

// The bar over the last 30 days: how many cases ended or stand in each state, without empty parts.
export function summaryParts(sum) {
  return [["fixed", "Fixed"], ["waiting", "Waiting for you"], ["working", "Working on it"], ["closed", "Closed"]]
    .map(([key, label]) => ({ key, label, count: sum[key] || 0, share: sum.total ? (100 * (sum[key] || 0)) / sum.total : 0 }));
}

// The order of the lists: the newest id first, and every id is before this one.
const NEWEST = "~";

// A list with one more answer of the server in it. `got` has every row below `from` down to its own
// `next`; the rows outside that stretch stay. '' as next: there is nothing older.
export function withPage(have, got, from = NEWEST) {
  const fresh = from === NEWEST && got.rows.length && !got.rows.some((x) => have?.rows.some((y) => y.id === x.id));
  if (!have || fresh) return got; // so much is new that rows between the two would be missing
  return {
    rows: [...have.rows.filter((x) => x.id >= from), ...got.rows, ...have.rows.filter((x) => got.next && x.id < got.next)],
    next: have.next < got.next ? have.next : got.next,
  };
}

// The filter a case is under, by what people see of it.
export const inFilter = (show, shown) => show === "all" || (show === "done" ? ["Fixed", "Closed"].includes(shown) : CASE_FILTERS.some(([id, label]) => id === show && label === shown));

// What a person can press on a case. A joined case is handled through the case it follows.
export function caseActions(c, paused = false, me = "") {
  const joined = c.state === "JOINED";
  const waits = c.state === "HANDED_OVER";
  const ended = ["HANDED_OVER", "FIXED", "SETTLED", "IGNORED"].includes(joined ? c.outcome : c.state);
  return { take: waits && !c.takenBy, over: waits && Boolean(c.takenBy) && c.takenBy !== me, done: waits, again: ended, againBlocked: ended && paused ? "The agent is paused, so nothing is investigated now." : "" };
}

// The project somebody chose for the alarm after its case was handed over without one.
export const placedSince = (c) => (c.state === "HANDED_OVER" && c.decidedRepo) || "";

// Why a case is where it is, in one sentence. Open cases have no reason of their own yet.
const OPEN_WORDS = { NEW: "The agent starts in a moment.", INVESTIGATING: "The agent is finding out what is wrong.",
  PR_OPEN: "A fix is ready. Review it and merge it.", MERGED: "The fix is merged. Now the alarm has to calm down." };
// A muted alarm, or one that another alarm holds back, is looked at later.
const heldWords = (c, now) => (c.state === "NEW" && c.holdUntil * 1000 > now
  ? `This alarm is muted or held back in CloudWatch. The agent looks at ${shortTime(c.holdUntil, now)} if it is still on.` : "");
export const whyOf = (c, now = Date.now()) => (placedSince(c) ? `It belongs to ${placedSince(c)} now. Press Investigate again to have it looked at.` : "") || c.reasonText || heldWords(c, now) || (c.state === "PR_OPEN" && c.autoMerge ? "A fix is ready. It is merged when your checks pass." : OPEN_WORDS[c.state] || "");

// The case misses a project, which is chosen on the Alarms screen.
export const wantsProject = (c) => c.source === "alarm" && c.state === "HANDED_OVER" && !c.decidedRepo
  && ["no-project", "conflict", "not-on-board", "lookup-failed"].includes(c.reason);

// Where the missing project of a case is chosen. "" = it has one, or it has to be added first.
export const placeToChoose = (c) => (wantsProject(c) ? "#alarms"
  : c.source === "ticket" && c.state === "HANDED_OVER" && ["no-project", "conflict"].includes(c.reason) ? "#setup/servicenow" : "");

// Quiet facts on the line of a case.
export function caseMarks(c, me = "") {
  return [
    c.firedCount > 1 ? { text: `Went off ${c.firedCount} times` } : null,
    c.state === "HANDED_OVER" && c.takenBy ? { text: c.takenBy === me ? "You have it" : `${c.takenBy} has it` } : null,
    c.delivery === "failed" ? { text: "Nobody was reached", bad: true } : null,
    c.ticketDelivery === "failed" ? { text: "Note on the ticket not sent", bad: true } : null,
  ].filter(Boolean);
}

// Only https addresses become links.
export const safeLinks = (links) => (links || []).filter(([, url]) => /^https:\/\/[^\s<>"]+$/.test(url));

// ------------------------------------------------------------------ alarms

// Alarms that need a project: those that went off, and those only the last check found.
export function needsProject(data) {
  const known = new Set([...data.needsProject, ...data.ignored, ...data.decided].map((a) => a.arn));
  return [...data.needsProject, ...(data.lastCheck?.unplaced || []).filter((a) => !known.has(a.arn))];
}

export function checkWords(check) {
  if (!check?.state) return { tone: "quiet", text: "Your alarms have not been checked yet." };
  if (check.state === "running") return { tone: "busy", text: "Checking your alarms. This can take a few minutes." };
  if (check.state === "failed") return { tone: "bad", text: "The last check did not finish. Try again. If it happens again, ask your admin to look at the log of the crew room." };
  const alone = check.ignored || 0;
  if (!check.total && alone) return { tone: "quiet", text: `No alarm here needs a project. ${alone} ${alone === 1 ? "is" : "are"} left alone.` };
  if (!check.total) return { tone: "quiet", text: "There are no alarms in this account and Region yet." };
  return { tone: check.placed === check.total && !check.noAgent?.length ? "good" : "quiet",
    text: `${check.placed} of ${plural(check.total, "alarm")} ${check.total === 1 ? "has" : "have"} a project.${alone ? ` ${alone} more ${alone === 1 ? "is" : "are"} left alone.` : ""}` };
}

// Alarms with a project nobody would look at: it has no started agent. "" when there are none.
export function noAgentWords(check) {
  const without = check?.state === "done" ? check.noAgent || [] : [];
  const n = without.reduce((sum, x) => sum + x.count, 0);
  return n ? `${n} ${n === 1 ? "alarm belongs" : "alarms belong"} to a project without an agent at work: ${without.map((x) => x.name).join(", ")}. Start one on Agents.` : "";
}

// The projects to choose from, the likely ones first.
export function projectChoices(repos, candidates = []) {
  const likely = candidates.filter((name) => repos.includes(name));
  return { likely, others: repos.filter((name) => !likely.includes(name)) };
}

// ------------------------------------------------------- what an agent may do here

export const POLICIES = [
  ["look", "Look and tell only", "Finds out what is wrong and tells your team. Nothing is changed, also not a full disk."],
  ["suggest", "Suggest a fix", "Opens a pull request when a safe fix is known. A person merges it."],
  ["auto", "Fix by itself after your checks pass", "Merges a safe fix when your checks pass. Fixes that start from a ticket always wait for a person."],
];
const ORDER = POLICIES.map(([id]) => id);
export const policyTitle = (id) => POLICIES[Math.max(0, ORDER.indexOf(id))][1];
export const policyAllowed = (id, ceiling) => ORDER.indexOf(id) <= ORDER.indexOf(ceiling);
// No choice, or one above what the admin allows, means what the admin allows.
export const policyNow = (policy, ceiling) => (policy && policyAllowed(policy, ceiling) ? policy : ceiling);

// ------------------------------------------------------------- who hears about it

export const KINDS = { slack: "Slack", teams: "Microsoft Teams", email: "e-mail" };

// "a, b and c"
export const listed = (names) => (names.length > 1 ? `${names.slice(0, -1).join(", ")} and ${names.at(-1)}` : names[0] || "");

// everyone: the channels of every project without its own.
export function channelLine(repo, everyone = []) {
  const own = repo.channels || [], have = own.length ? own : everyone;
  if (!have.length) return { missing: true, text: "No channel chosen" };
  const untested = have.some((c) => !c.confirmedAt);
  const names = [...new Set(have.map(shortName))];
  const text = names.length > 3 ? `${names.slice(0, 2).join(", ")} and ${names.length - 2} more` : names.join(" and ");
  return { missing: false, text: `${text}${own.length ? "" : ", as for every project"}${untested ? ", not confirmed" : ""}` };
}

const SLACK_ID = /^[CG][A-Z0-9]{8,12}$/;
const shortName = (c) => (c.name && c.name !== "Teams channel" && !SLACK_ID.test(c.name) ? (c.kind === "teams" ? `Teams: ${c.name}` : c.name) : c.kind === "teams" ? "Teams" : KINDS[c.kind]);

// What a channel is called on its own. One without a name shows the id Slack gives it.
export const channelName = (c) => (c.kind === "slack" ? c.name : c.name === "Teams channel" ? c.name : `Teams: ${c.name}`);

export const MAX_CHANNELS = 10; // of one project

// What a tile says under the name, and whether it needs a look. Only a valid link means the agent posts there.
export function tileState(c, on = false) {
  if (c.problem) return { bad: true, note: c.problem };
  if (!c.confirmedAt) return { bad: true, note: "Nobody has confirmed that messages arrive here." };
  const agent = on && c.kind === "slack" ? {
    valid: " The agent posts its findings here.",
    "pending-confirmation": " Press Authorize on the message from AWS in this channel, and the agent posts there too.",
    "one-only": " The agent itself posts in the first channel only.",
    invalid: " The agent's own link to Slack does not work. Send a test in Setup to make it again." }[c.agentPosts] || "" : "";
  return { bad: false, note: `Messages arrive here.${agent}` };
}

// The choice after one tile was pressed. The person to tag goes with the channel.
export function withChannel(chosen, mentions, id, on) {
  const channels = on ? [...new Set([...chosen, id])] : chosen.filter((c) => c !== id);
  return { channels, mentions: Object.fromEntries(Object.entries(mentions).filter(([c]) => channels.includes(c))) };
}

// email: is an alert e-mail set?
const NOBODY = "no channel is chosen, and no alert e-mail is set.";
export function defaultsLine(all, defaults, email = true) {
  const names = all.filter((c) => defaults.includes(c.id)).map(channelName);
  return names.length ? `Messages go to the channels for every project: ${names.join(", ")}.` : email ? "Messages go to the alert e-mail." : `Nobody hears it: ${NOBODY}`;
}

// What a project of the board has chosen, as withChannel() and the server take it.
export const hears = (repo) => ({ channels: (repo?.channels || []).map((c) => c.id), mentions: repo?.mentions || {} });

export const emailState = (email) => (!email.set ? "No address yet" : email.problem ? "Needs a look" : email.confirmedAt ? "Works" : "Not confirmed yet");

// The people to tag of one place: a project, or "" for every project. The server takes them all at once.
export const mentionsOf = (all, place) => Object.fromEntries(all.filter((c) => c.mentions?.[place]).map((c) => [c.id, c.mentions[place]]));

// What a person pasted as "the channel": every link Slack gives, or the bare ID. The server reads it the
// same way (slack.py parse_address), and the tests give both the same texts.
export const slackTeam = (text) => /^T[A-Z0-9]{8,12}$/i.test(String(text || "").trim());

export const slackMember = (text) => /^[UW][A-Z0-9]{8,12}$/i.test(String(text || "").trim());

export function slackAddress(text) {
  const given = String(text || "").trim();
  const link = given.match(/^https:\/\/app\.slack\.com\/client\/([TE][A-Z0-9]{8,12})\/([CGD][A-Z0-9]{8,12})(?:[/?#]\S*)?$/);
  const archive = given.match(/^https:\/\/[a-z0-9-]+(?:\.enterprise)?\.slack\.com\/archives\/([CGD][A-Z0-9]{8,12})(?:[/?#]\S*)?$/);
  const bare = given.toUpperCase().match(/^[CGD][A-Z0-9]{8,12}$/);
  const channel = link ? link[2] : archive ? archive[1] : bare ? bare[0] : "";
  if (channel.startsWith("D")) return { channel: "", team: "", error: "This is a direct message. Open a channel." };
  if (!channel) return { channel: "", team: "", error: "This is not a Slack channel. Copy the channel's link in Slack and paste it here." };
  return { channel, team: link?.[1].startsWith("T") ? link[1] : "", error: "" };
}

// ------------------------------------------------------------------ Setup

const closed = (step) => ["done", "skipped"].includes(step.state);

// The step to do now: the first of the path that is neither done nor skipped, "" when none is left.
export const openStep = (steps) => steps.find((s) => !s.optional && !closed(s))?.id || "";

// How far the path is. Optional steps do not count.
export function progress(steps) {
  const path = steps.filter((s) => !s.optional);
  const done = path.filter((s) => s.state === "done").length;
  return { done, total: path.length, text: `${done} of ${path.length} done` };
}

// What to say when "Start a test case" gave the test that is there already. minutes: until a new one can start.
export const sameTest = (minutes) => (minutes
  ? `A test ran a few minutes ago. You can start another one in ${minutes} ${minutes === 1 ? "minute" : "minutes"}.`
  : "The test before this one is still running.");

// What is true once Setup is done: an alarm without a project has no agent.
export function readyText(total, unplaced) {
  const start = "Your agents look at the alarms of your projects from now on.";
  if (!unplaced) return `${start} Your team hears about them.`;
  return `${start} ${unplaced} of ${total} alarms ${unplaced === 1 ? "has" : "have"} no project yet: your team hears about ${unplaced === 1 ? "it" : "them"}, but no agent of yours looks.`;
}

// ------------------------------------------------------------------ ServiceNow

export const PRIORITIES = [[1, "Critical only"], [2, "Critical and high"], [3, "Critical, high and moderate"], [4, "All but planning"], [5, "All tickets"]];

// The mapping with this group, service or item sent to a project; no project takes it out.
export function withRoute(routes, kind, item, repo) {
  const rest = routes.filter((r) => !(r.kind === kind && r.sysId === item.sysId));
  return repo ? [...rest, { kind, sysId: item.sysId, name: item.name, repo }] : rest;
}
export const routeFor = (routes, kind, sysId) => routes.find((r) => r.kind === kind && r.sysId === sysId)?.repo || "";

// ------------------------------------------------------------------ history

const FIELDS = { name: "Name", skills: "Playbooks", repos: "Project", codeReview: "Check every change", orders: "Special instructions", host: "Address", tools: "Tools", teamId: "Slack workspace", id: "Account", slackChannel: "Slack channel", slackMention: "Person to tag", teamsLabel: "Teams channel", policy: "What the agent may do",
  alwaysEmail: "Always e-mail", repo: "Project", minPriority: "Lowest priority", groups: "Ticket groups", routes: "Which project",
  instanceUrl: "Address", channelsConfirmedAt: "Messages arrive", emailConfirmedAt: "E-mail arrives", ignore: "Not ours", site: "Address", jira: "Jira tickets" };
const HIDDEN = ["by", "at", "on", "state", "enabledAt", "doneAt", "connectedAt", "problem", "problemAt", "addedAt", "addedBy", "leftOut"]; // said by the line itself, or only for our code

function sayValue(field, v) {
  if (v === null || v === undefined || v === "" || v === 0) return "nothing";
  if (v === true || v === false) return v ? "yes" : "no";
  if (field === "policy") return policyTitle(v);
  if (field === "jira") return v.projectKey ? `${v.projectName}, ${v.typeName}` : "nothing";
  if (/At$/.test(field)) return typeof v === "object" ? Object.entries(v).filter(([, at]) => at).map(([kind]) => KINDS[kind] || kind).join(", ") || "nothing" : "yes";
  if (Array.isArray(v)) return v.map((x) => (x?.repo ? `${x.name} to ${x.repo}` : x?.title || x?.name || String(x))).join(", ") || "nothing";
  return typeof v === "object" ? JSON.stringify(v) : String(v);
}

function parsed(text) { try { const v = JSON.parse(text); return v && typeof v === "object" && !Array.isArray(v) ? v : null; } catch { return null; } }

// What changed in one line of the history: [what, before, after].
export function historyChanges(line) {
  const old = parsed(line.old), now = parsed(line.new);
  if (!old && !now) return line.old || line.new ? [["", line.old || "nothing", line.new || "nothing"]] : [];
  return [...new Set([...Object.keys(old || {}), ...Object.keys(now || {})])].filter((k) => !HIDDEN.includes(k))
    .map((k) => [FIELDS[k] || k, sayValue(k, old?.[k]), sayValue(k, now?.[k])]).filter(([, a, b]) => a !== b);
}

// ------------------------------------------------------------------- chat

export const MESSAGE_MAX = 8000;

// Said near the end of the box, before it stops taking what is typed or pasted.
export function roomLeft(text) {
  const left = MESSAGE_MAX - text.length;
  if (left <= 0) return "This is the most for one message.";
  return left < 500 ? `${left} character${left === 1 ? "" : "s"} left` : "";
}

// ------------------------------------------------------------------- more AWS accounts

export const accountNumber = (typed) => String(typed).replace(/[\s-]/g, "");

// What is wrong with the form, and where: null when it can be sent.
export function accountProblem({ id, name }, main = "") {
  if (!/^[0-9]{12}$/.test(accountNumber(id))) return { field: "account", text: "An account number has 12 digits." };
  if (accountNumber(id) === main) return { field: "account", text: "This is your main account. It is connected already." };
  return name.trim() ? null : { field: "name", text: "Give the account a name, for example Production." };
}

export const linkWords = (account, agent) => (agent.started === false ? "Starts reading it when the agent is started"
  : account.seenAt ? "Waiting for your AWS admin" : "Waits for the first signal");

// One line about an account, and how it looks: ok, wait, or warn when a person has to do something.
export function accountLine(a) {
  if (a.state === "removing") return { text: "Not fully removed", tone: "warn" };
  if (a.agents.some((x) => x.chosen === false)) return { text: "An agent can still read it", tone: "warn" };
  if (a.agents.some((x) => x.state === "failed")) return { text: "An agent cannot read it", tone: "warn" };
  if (!a.seenAt) return { text: "Waits for the first signal", tone: "wait" };
  if (a.agents.some((x) => x.state !== "linked" && x.started !== false)) return { text: "Waiting for your AWS admin", tone: "wait" };
  return { text: "Alarms reach us", tone: "ok" };
}

// "Pixel is linked to Production." for every link that is new since the last answer.
export function newLinks(before, now) {
  if (!before) return [];
  const linked = (data) => data.accounts.flatMap((a) => a.agents.filter((x) => x.state === "linked").map((x) => [`${x.id} ${a.id}`, `${x.name} is linked to ${a.name}.`]));
  const had = new Set(linked(before).map(([key]) => key));
  return linked(now).filter(([key]) => !had.has(key)).map(([, text]) => text);
}
