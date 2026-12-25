// Plain-language wording for things the API names technically.

// How much a playbook lets the agent do, in a few honest words. A playbook never
// gives the agent more than read access; only "fixes" has automation behind it.
export const ACTS = {
  looks: ["Looks only", "investigates and explains, changes nothing"],
  suggests: ["Suggests changes", "also proposes a change for a person to approve"],
  fixes: ["Fixes automatically", "an automatic fix runs on its own, and the agent finds the cause"],
};

export const actsLabel = (s) => (s.acts === "fixes" ? `${ACTS.fixes[0]}: ${s.fix}` : ACTS[s.acts][0]);

// What Help says about the microphone and talking. help_voice.js picks the line by its state.
export const VOICE_SAYS = {
  asking: "Allow the microphone in your browser",
  listening: "Listening",
  cleaning: "Writing it down",
  thinking: "Thinking",
  speaking: "Speaking. Talk to interrupt.",
  speakingMuted: "Speaking",
  echo: "Speaking. Tap to interrupt.",
  muted: "Muted",
  unread: "Listening. That answer couldn't be read aloud.",
  refused: "The microphone is blocked. Allow it in your browser's settings for this page. In the Mac app: System Settings, Privacy & Security, Microphone. Then press again. You can still type.",
  "no-microphone": "No microphone found. You can still type.",
  "microphone-busy": "Another app may be using the microphone. Close it and press again. You can still type.",
  unsupported: "This browser can't listen here. You can still type.",
  lost: (button) => `The connection was lost. Press ${button} to go on.`,
  unreachable: "Voice can't connect. This network may block it. Try again in a minute, or type.",
  busy: "Voice is busy right now. Try again in a minute, or type.",
  silent: (button) => `Stopped listening. Press ${button} to go on.`,
  budget: "Help has reached today's limit.",
  failed: "Voice isn't working right now. You can still type.",
  notice: (place) => `Your voice is turned into text by AWS in ${place}. This app does not save the recording. AWS may use it to improve its services unless your organization opted out.`,
  noticePhone: "Your iPhone may ask for the microphone each time you open the app.",
};

// Server messages that talk about repositories, deploys or settings files become plain
// sentences. First match wins, so the specific rules come before the general ones.
const GENERIC = "Something went wrong on our side. Please try again in a moment.";
const NEEDS_SETTING = /An admin can set ([A-Z][A-Z_]+(?:=[a-z]+)?)/;
const RULES = [
  // Already plain; the name of a project or an agent in it may look like jargon ("infra-terraform", "arn bot").
  [/^[A-Za-z0-9_.-]+ wasn't found on GitHub\. /, (m) => m],
  [/AWS cannot see [A-Za-z0-9_.-]+ on GitHub\. .*$/, (m) => m.match(/AWS cannot see .*$/)[0]],
  [/The workspace of this agent was deleted in AWS\. .*$/, (m) => m.match(/The workspace of this agent.*$/)[0]],
  [/^GitHub is connected with a token\. |^GitHub is connected, but to /, (m) => m],
  [new RegExp(["^This project is already here as ", "^.{1,24} is still linked to the old .+ off this project first, then add it again\\.$",
    "^.{1,24} still works on .+ off this project first\\.$", "^An agent was just sent to .+ off this project first\\.$", "^.{1,24} was changed while you were editing\\. ",
    "^.{1,24} uses this playbook\\. Turn it off ", "^Start .{1,24} first, then you can chat\\.$", " is not a project in the crew room\\. Add it first\\.$",
    "^Who hears about .+ was changed while you were editing\\. ", " was first saved under this name and keeps it\\. "].join("|")), (m) => m],
  [/rate limit/i, "GitHub is busy right now. Please try again in a few minutes."],
  [/^not found on GitHub/i, "GitHub couldn't find your account. Ask your admin to check its name, and whether it is an organization or a personal account."],
  [/belongs to another owner/i, "That project belongs to another GitHub account, so it can't be added here."],
  [/repository names use/i, "Project names can have letters, numbers, dots, - and _."],
  [/give the repository name and its numeric id/i, "Type the project's name and its number (digits only)."],
  [/GitHub answered \d+/i, "GitHub didn't answer as expected. Please try again in a few minutes."],
  [/GitHub could not be reached/i, "GitHub didn't answer us. Please try again in a few minutes."],
  [/GitHub's answer could not be read/i, "GitHub didn't answer as expected. Please try again in a few minutes."],
  [/the GitHub key in the secret/i, "The GitHub key for code fixes can't be used. Ask your admin to put it in again, on one line."],
  [/at most \d+ repositories/i, (m) => `You can have up to ${m.match(/\d+/)[0]} projects. Remove one to add another.`],
  [/import these repositories first|no such repository/i, "That project was removed, maybe in another window. Reload the page to see the latest."],
  [/^accounts must be a list/i, GENERIC],
  [/no such agent/i, "That agent was removed, maybe in another window. Reload the page to see the latest."],
  [/^name: 1 to 24/i, "Names can have the letters a to z, numbers, spaces, - and _ (up to 24 characters)."],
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
  [/ServiceQuotaExceededException/, "Your AWS account has reached a limit, so trying again does not help. Ask your admin to raise it in AWS."],
  [/could not be deployed/i, (m) => `${m.split(" could not")[0]} couldn't be started or changed. Please try again. If it keeps happening, ask your admin.`],
  [/could not be dismissed/i, (m) => `${m.split(" could not")[0]} couldn't be removed just now. Please try again. If it keeps happening, ask your admin to look in the log of the crew room.`],
  [/is already being deployed|is being deployed/i, "That agent is still starting up. Give it a moment."],
  [/is still answering/i, "This agent is still working on your last message."],
  [/secret could not be saved/i, "The secret couldn't be made just now. Please try again. If it keeps happening, ask your admin."],
  [/could not check your sign-in/i, "We couldn't check your sign-in just now. Please try again in a minute."],
  [NEEDS_SETTING, (m) => `Your admin has to change a setting first: ${m.match(NEEDS_SETTING)[1]}. Please let them know.`],
  [/GITHUB_|project\.env|Terraform|Agent Space|\bARN\b/i, "This needs a quick change by your admin. Please let them know."],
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

// ----------------------------------------------------------------- models

// What the page says about the model of an agent. The sentence and the step of a problem come from the server.
export const MODEL_SAYS = {
  title: "Model",
  aws: ["AWS chooses", "AWS picks the model and keeps it up to date.", "Made by AWS for this work. We suggest it if you are not sure."],
  all: "All",
  showAll: (n) => `Show all ${n} models`,
  suggested: "Our suggestion",
  price: { low: "Price: low", medium: "Price: medium", high: "Price: high", unknown: "We do not know the price" },
  mostPerDay: (n) => `At most about ${n} USD a day, for all agents together`,
  priceAsk: "We do not know the price. Use it anyway?",
  priceYes: "Use it anyway",
  priceNo: "Cancel",
  can: "Chat and fixes only",
  untested: "Not tested by us for finding causes. It can chat and write fixes, and a person merges them. AWS's agent still investigates.",
  merges: "A person merges the fixes of this model.",
  noCode: "Cannot read your code yet.",
  applies: "It applies from the next message and the next fix.",
  status: { ready: "Works", unchecked: "Not checked yet", checking: "Checking…", busy: "Busy", stopped: "Stopped" },
  check: "Check",
  checkAgain: "Check again",
  refresh: "Look for new models",
  loading: "Loading the models…",
  looking: "Looking for models…",
  none: "No other models found.",
  listFailed: "We could not get the list of models.",
  notHere: "Not available here",
  used: ({ used, most }) => `Used today: ${used.toLocaleString("en-US")} of ${most.toLocaleString("en-US")} tokens, for all agents together. Tokens are how AWS counts text.`,
  useAws: "Use AWS's agent",
  writtenBy: (name) => `Written by ${name}`,
  ends: (name, day, agents) => `${name} stops on ${day}. Choose another model for ${agents}.`,
  retiring: (name, agents) => `AWS is retiring ${name}. Choose another model for ${agents}.`,
  stopped: (name, agents) => `${name} is stopped. Choose another model for ${agents}, or check it again.`,
  gone: (name, agents) => `${name} is no longer offered. Choose another model for ${agents}.`,
};

// ------------------------------------------------------------------- Help

// What the assistant is called on the screen. Another name is this one line.
export const HELP_NAME = "Help";

// Every sentence Help says by itself. help.js picks the line by the state or code of the answer.
export const HELP_SAYS = {
  who: "Knows this app. Your agents know your projects.",
  careful: "Don't send passwords or keys. Your questions are answered by Claude, through your company's AWS.",
  "model-access": `${HELP_NAME} is not turned on yet. Ask your admin.`,
  permission: `${HELP_NAME} is not turned on yet. Ask your admin.`,
  starting: "AWS is still turning this on. It can take 15 minutes.",
  busy: "AWS is busy. Try again in a minute.",
  offline: "No connection. Your question is kept. Try again when you are online.",
  refused: "I can't help with that one.",
  stopped: "Stopped.",
  failed: "That didn't work. Try again in a moment.",
  length: `This is more than ${HELP_NAME} can read at once. Send a smaller part of it.`,
  cut: "This answer was cut off.",
  queue: `${HELP_NAME} is answering others. Your question is sent as soon as it can.`,
  answering: `${HELP_NAME} is still answering. Send your next question after that.`,
  budget: (limit, time) => `${HELP_NAME} has reached today's limit of ${limit} USD. It works again at ${time}.`,
  low: (left, limit) => `About ${left} of ${limit} USD left today.`,
  switchedOff: (kept) => `${HELP_NAME} was switched off for everybody.${kept ? " Your question is kept until you close this page." : ""}`,
  confirm: (usd, limit) => `This is a long document. Reading it costs about ${usd} of today's ${limit} USD. Send it?`,
  leave: "This closes the open window. Your text there is lost.",
  notDrawn: (label) => `Press this when it appears: ${label}`,
  hidden: `Take the picture with your phone's buttons. Then come back and add it here.`,
  noScreen: `Hide ${HELP_NAME}, take a screenshot with your phone's buttons, then come back and add it here.`,
  noPicture: "Asking about an error needs no picture. Press Ask about this next to it.",
  noGuide: "The guide can't be shown right now. Ask your admin.",
};

// For the admin, when AWS does not let Help use its model.
export const helpForAdmin = (model) => [
  `${HELP_NAME} in the crew room can't use its model yet: ${model || "the Claude model chosen in ASSISTANT_MODEL"}.`,
  "1. In project.env, check ASSISTANT_ENABLED=true and ASSISTANT_MODEL. To change one, make a branch and a pull request, and don't merge it yet.",
  "2. As the AWS administrator, run on that branch (or on main, if nothing changed): make bootstrap",
  "   Answer y when it asks to turn the models on. To run only that step: make bootstrap ONLY=help-models",
  "3. Merge the pull request, if there is one, and wait for the deploy.",
  `4. Wait up to 15 minutes, then press Try again in ${HELP_NAME}.`,
  "Does AWS still refuse after that? AWS gives some accounts access to these models separately. Contact AWS Sales.",
].join("\n");

// What a file card says. The codes are the server's, and the page uses the same ones for what it finds itself.
export const FILE_SAYS = {
  size: "This file is over 4.5 MB. Send a smaller part of it, or a picture of the page.",
  together: "These files are over 14 MB together. Remove one, or send them in two messages.",
  pictures: "20 pictures is the most for one message. Remove one, or send them in two messages.",
  documents: "5 documents is the most for one message. Remove one, or send them in two messages.",
  password: "This file has a password. Save a copy without it and add that.",
  heic: "This picture format can't be read. Take a screenshot of it and add that.",
  folder: "Add the files in it, not the folder.",
  program: "This kind of file can't be added. Send a picture, a PDF or a text file.",
  unreadable: "This file can't be read. Open it, save it again and add the new one.",
  encoding: "The letters in this file can't be read. Save it as UTF-8 and add the new one. In Excel, choose CSV UTF-8.",
  empty: "This file is empty.",
  length: `This is more than ${HELP_NAME} can read at once, like a PDF of over 600 pages. Send a smaller part of it.`,
  waiting: "Too many files are waiting. Remove some you don't need, then try again.",
  lost: "The connection was lost.",
  secret: "This looks like it has a password in it. Remove it, or send it anyway?",
  long: `Long file. ${HELP_NAME} reads the start, the end and the lines around errors.`,
  limits: "20 pictures. 5 documents, up to 4.5 MB each. 14 MB together.",
  works: "Works: pictures, PDF, Word, Excel, CSV and text files.",
  refused: "Doesn't work: zip files, programs, files with macros.",
};
