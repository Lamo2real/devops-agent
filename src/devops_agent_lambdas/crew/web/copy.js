// Plain-language wording for things the API names technically.

// How much a playbook lets the agent do, in a few honest words. A playbook never
// gives the agent more than read access; only "fixes" has automation behind it.
export const ACTS = {
  looks: ["Looks only", "investigates and explains, changes nothing"],
  suggests: ["Suggests changes", "also proposes a change for a person to approve"],
  fixes: ["Fixes automatically", "an automatic fix runs on its own, and the agent finds the cause"],
};

export const actsLabel = (s) => (s.acts === "fixes" ? `${ACTS.fixes[0]}: ${s.fix}` : ACTS[s.acts][0]);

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
  [/^title: use letters/i, "Give the playbook a name with letters or numbers in it."],
  [/^title: /i, "Give the playbook a name of up to 60 characters."],
  [/^when: /i, "Say when to use it, in up to 300 characters."],
  [/^steps: /i, "Write what to check and do, in up to 4000 characters."],
  [/^tell: /i, "Who to tell can be up to 300 characters."],
  [/a playbook called (.+) already exists/i, (m) => `There's already a playbook called ${m.match(/called (.+) already/)[1]}. Pick another name.`],
  [/playbooks of your own/i, (m) => `You can have up to ${m.match(/\d+/)[0]} playbooks of your own. Delete one to add another.`],
  [/^unknown skills/i, "One of the picked playbooks was deleted, maybe in another window. Reload the page to see the latest."],
  [/no such playbook/i, "That playbook was deleted, maybe in another window. Reload the page to see the latest."],
  [/comes with the app/i, "This playbook comes with the app, so it can't be changed or deleted here."],
  [/the crew is full/i, "Your team is full (12 agents). Remove one to add another."],
  [/already works on|another agent just took/i, "That project already has an agent, and each project has one."],
  [/not accessible to this GitHub App/i, "AWS can't see this project on GitHub yet. Ask your GitHub owner to add it to the AWS DevOps Agent app (GitHub settings, Installed GitHub Apps, Configure, Repository access). Then press Try again."],
  [/could not be deployed/i, (m) => `${m.split(" could not")[0]} couldn't get started. Please try again. If it keeps happening, ask your admin.`],
  [/could not be dismissed/i, (m) => `${m.split(" could not")[0]} couldn't be removed just now. Please try again.`],
  [/is already being deployed|is being deployed/i, "That agent is still starting up. Give it a moment."],
  [/is still answering/i, "This agent is still working on your last message."],
  [/has no Slack owner yet/i, "Choose a Slack channel first, then send a test message."],
  [/test message (to Slack )?could not be sent/i, "The test message couldn't be sent. Check that @Amazon Q is in the channel, or ask your admin."],
  [/channel ID looks like/i, "That doesn't look like a channel ID. It starts with C, like C0123ABCD."],
  [/need the workspace ID of your Slack/i, "Slack needs one more thing: the workspace ID. It starts with T, like T0123ABCD."],
  [/member ID looks like/i, "That doesn't look like a member ID. It starts with U, like U0123ABCD."],
  [/pick the channel first/i, "Choose the channel first, then the person to tag."],
  [/(may not|is not allowed to) set up Slack yet/i, "Slack can't be set up from here yet. Please ask your admin to finish the Slack setup."],
  [/Slack could not be set up for this channel right now/i, "Slack didn't answer just now. Please try again in a minute."],
  [/Slack could not be set up/i, "We couldn't connect that channel. Check that @Amazon Q is in the channel, or ask your admin."],
  [/secret could not be saved/i, "The secret couldn't be made just now. Please try again. If it keeps happening, ask your admin."],
  [/could not check your sign-in/i, "We couldn't check your sign-in just now. Please try again in a minute."],
  [/GITHUB_|project\.env|Terraform|Agent Space|\bARN\b|SLACK_TEAM_ID/i, "This needs a quick change by your admin. Please let them know."],
  // What only a broken page or a server problem would send.
  [/something broke|see the logs|\b[A-Z][A-Za-z]+Exception\b|^request too large|^body must be|must be a list of names|works on one repository|^acts: /i, GENERIC],
  [/^Request failed/i, "Something went wrong. Please try again."],
];

export function plain(message) {
  const m = String(message || "");
  const rule = RULES.find(([re]) => re.test(m));
  if (!rule) return m;
  return typeof rule[1] === "function" ? rule[1](m) : rule[1];
}
