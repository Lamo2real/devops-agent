// Plain-language wording for things the API names technically.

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

// Server messages that talk about repositories, deploys or settings files become plain
// sentences. First match wins, so the specific rules come before the general ones.
const GENERIC = "Something went wrong on our side. Please try again in a moment.";
const RULES = [
  // Already plain; the project's name in it may look like jargon ("infra-terraform").
  [/^[A-Za-z0-9_.-]+ wasn't found on GitHub\. /, (m) => m],
  [/rate limit/i, "GitHub is busy right now. Please try again in a few minutes."],
  [/^not found on GitHub/i, "GitHub couldn't find your account. Please ask your admin to check its name."],
  [/belongs to another owner/i, "That project belongs to another GitHub account, so it can't be added here."],
  [/repository names use/i, "Project names can have letters, numbers, dots, - and _."],
  [/give the repository name and its numeric id/i, "Type the project's name and its number (digits only)."],
  [/GitHub answered \d+/i, "GitHub didn't answer as expected. Please try again in a few minutes."],
  [/GitHub could not be reached/i, "We couldn't reach GitHub. Please check your connection and try again."],
  [/at most \d+ repositories/i, (m) => `You can have up to ${m.match(/\d+/)[0]} projects. Remove one to add another.`],
  [/import these repositories first|no such repository/i, "That project was removed, maybe in another window. Reload the page to see the latest."],
  [/no such agent/i, "That agent was removed, maybe in another window. Reload the page to see the latest."],
  [/^name: 1 to 24/i, "Names can have letters, numbers, spaces, - and _ (up to 24 characters)."],
  [/^orders: at most/i, "Special instructions can be up to 4000 characters."],
  [/the crew is full/i, "Your team is full (12 agents). Remove one to add another."],
  [/already works on|another agent just took/i, "That project already has an agent, and each project has one."],
  [/could not be deployed/i, (m) => `${m.split(" could not")[0]} couldn't get started. Please try again. If it keeps happening, ask your admin.`],
  [/could not be dismissed/i, (m) => `${m.split(" could not")[0]} couldn't be removed just now. Please try again.`],
  [/is already being deployed|is being deployed/i, "That agent is still starting up. Give it a moment."],
  [/is still answering/i, "This agent is still working on your last message."],
  [/has no Slack owner yet/i, "Choose a Slack channel first, then send a test message."],
  [/test message could not be sent/i, "The test message couldn't be sent. Check that @Amazon Q is in the channel, or ask your admin."],
  [/channel ID looks like/i, "That doesn't look like a channel ID. It starts with C, like C0123ABCD."],
  [/member ID looks like/i, "That doesn't look like a member ID. It starts with U, like U0123ABCD."],
  [/pick the channel first/i, "Choose the channel first, then the person to tag."],
  [/may not set up Slack yet/i, "Slack can't be set up from here yet. Please ask your admin to finish the Slack setup."],
  [/Slack could not be set up for this channel right now/i, "Slack didn't answer just now. Please try again in a minute."],
  [/Slack could not be set up/i, "We couldn't connect that channel. Check that @Amazon Q is in the channel, or ask your admin."],
  [/secret could not be saved/i, "The secret couldn't be made just now. Please try again. If it keeps happening, ask your admin."],
  [/could not check your sign-in/i, "We couldn't check your sign-in just now. Please try again in a minute."],
  [/GITHUB_|project\.env|Terraform|Agent Space|ARN|SLACK_TEAM_ID/i, "This needs a quick change by your admin. Please let them know."],
  // What only a broken page or a server problem would send.
  [/something broke|see the logs|\b[A-Z][A-Za-z]+Exception\b|^request too large|^body must be|must be a list of names|^unknown skills|works on one repository/i, GENERIC],
  [/^Request failed/i, "Something went wrong. Please try again."],
];

export function plain(message) {
  const m = String(message || "");
  const rule = RULES.find(([re]) => re.test(m));
  if (!rule) return m;
  return typeof rule[1] === "function" ? rule[1](m) : rule[1];
}
