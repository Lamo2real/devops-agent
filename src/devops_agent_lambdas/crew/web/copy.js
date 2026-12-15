// Plain-language wording for things the API names technically, and small formatters.

// The API speaks in technical terms; people see plain ones. The technical name stays in `details`.
export const SKILL_COPY = {
  "disk-space": ["Fix full disks", "Notices when a server runs out of space and safely makes room, without deleting anything you haven't approved."],
  "incident-investigation": ["Find out what went wrong", "When something breaks, looks into it step by step and explains what happened."],
  "platform-context": ["Know your setup", "Learns how your apps and services fit together, so answers fit your situation."],
  "pull-request-review": ["Check changes before they go live", "Reads each proposed change and tells you if it looks safe."],
  "repo-maintenance": ["Keep projects tidy", "Takes care of routine upkeep, like updating parts that are getting old."],
};

export const skillTitle = (s) => SKILL_COPY[s.name]?.[0] || s.name.replace(/-/g, " ").replace(/^./, (c) => c.toUpperCase());
export const skillText = (s) => SKILL_COPY[s.name]?.[1] || s.description;

// Server messages that talk about repositories, deploys or settings files become plain sentences.
export function plain(message) {
  const m = String(message || "");
  const rules = [
    [/rate limit/i, "GitHub is busy right now. Please try again in a few minutes."],
    [/not found on GitHub/i, "We couldn't find that project. Private projects need their number too."],
    [/could not be reached/i, "We couldn't reach GitHub. Please check your connection and try again."],
    [/^name: 1 to 24/i, "Names can have letters, numbers, spaces, - and _ (up to 24 characters)."],
    [/the crew is full/i, "Your team is full (12 helpers). Remove one to add another."],
    [/could not be deployed/i, `${m.split(" could not")[0]} couldn't get started. Please try again. If it keeps happening, ask your admin.`],
    [/could not be dismissed/i, `${m.split(" could not")[0]} couldn't be removed just now. Please try again.`],
    [/is already being deployed|is being deployed/i, "That helper is still starting up. Give it a moment."],
    [/is still answering/i, "This helper is still working on your last message."],
    [/GITHUB_|project\.env|Terraform|Agent Space|ARN|SLACK_TEAM_ID/i, "This needs a quick change by your admin. Please let them know."],
    [/something broke/i, "Something went wrong on our side. Please try again in a moment."],
    [/^Request failed/i, "Something went wrong. Please try again."],
  ];
  return rules.find(([re]) => re.test(m))?.[1] || m;
}

export function pct(used, limit) { return limit ? Math.min(100, Math.round((used / limit) * 100)) : 0; }
