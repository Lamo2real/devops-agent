# Customer onboarding: the reference

**Setting up for the first time? Follow [START-HERE.md](START-HERE.md) instead.** It walks
through every step in order, in plain words. This page has the details behind each step
and the extras (Slack, GitHub Actions failures, code fixes, upgrades), and answers what a
customer asks first: [what is needed](#before-you-start-one-page-for-the-customer),
[what the limits are](#limits), [who may do what](#who-may-do-what) and
[where the data goes](#data-what-is-sent-where-and-how-long-it-is-kept).

The service is **AWS Ops Agent (formerly AWS DevOps Agent)**. The old name is still in
commands, in resource names and in the name of the GitHub App.

Everything runs in the customer's own AWS account and GitHub organization. This guide
lists who does what, in order. Plan about one hour with the customer's AWS administrator
and GitHub organization owner on the call.

## Before you start: one page for the customer

Have these ready before the first call.

**People**

- [ ] An AWS administrator of the account, for about an hour
- [ ] An owner of the GitHub organization, at the same time
- [ ] The person who decides which projects take part, and who is told when something is wrong
- [ ] With Slack: a Slack administrator, for a few minutes
- [ ] With ServiceNow: a ServiceNow administrator, for about an hour
- [ ] With Jira: an Atlassian administrator, for about 10 minutes

**Accounts and choices**

- [ ] One main AWS account and one Region. The Region has
      [AWS Ops Agent](https://docs.aws.amazon.com/devopsagent/latest/userguide/about-aws-devops-agent-supported-regions.html)
      (in Europe: `eu-north-1`, `eu-central-1`, `eu-west-1`, `eu-west-2`, `eu-west-3`), and the
      alarms are in it. Alarms of other Regions are not picked up. Other accounts can be
      connected later ([More AWS accounts](#connecting-more-aws-accounts-preview))
- [ ] A GitHub organization on the Team or Enterprise plan
- [ ] At least one e-mail address for alerts, best a shared mailbox that somebody reads
- [ ] A Slack or Teams channel for messages about alarms
- [ ] The e-mail addresses of the people who will use the crew room, each with an authenticator
      app on their phone
- [ ] CloudWatch alarms that already work. This product makes no alarms for your systems
- [ ] A daily limit for investigations. One of 8 minutes is about USD 4

**Good to agree on**

- [ ] What the agent may do on each project: only look, suggest a fix, or merge a fix by itself
- [ ] That on-call stays as it is. The agent sends messages, and at most one reminder after 30
      minutes when nobody takes a case. It does not phone or page anyone
- [ ] That alarm data and, with ServiceNow, ticket text go to AWS Ops Agent
      ([data](#data-what-is-sent-where-and-how-long-it-is-kept))
- [ ] With Jira: that the case text goes into Jira tickets, where everyone with access to that Jira project can read it
- [ ] That ServiceNow, Jira, Microsoft Teams, other tools and more AWS accounts are in **Preview**: built from the official
      documentation, not yet proven on a customer's real systems

## Who is needed

| Role | Needed for | How often |
| --- | --- | --- |
| **AWS administrator** of the customer account | Bootstrap (step 3), and again when a release says so ([below](#when-the-admin-must-run-the-bootstrap-again)) | Once, then rarely |
| **GitHub organization owner** | Installing the AWS DevOps Agent GitHub App, creating the customer repository and its environment | Once |
| **Team lead / product owner** | Choosing repositories, channels and contacts; reviewing minor and major upgrades | Once, then as the team changes |
| **Slack administrator** | Connecting the workspace to Amazon Q Developer ([Slack](#slack)) | Once, only with Slack |
| **ServiceNow administrator** | The sign-in for the agent ([ServiceNow](#servicenow-preview)) | Once, only with ServiceNow |
| **Atlassian administrator** | The service account for Jira tickets ([Jira](#jira-preview)) | Once, only with Jira |

After onboarding, every change ships through pull requests to `main`; GitHub Actions
deploys with keyless OIDC roles. Nobody needs AWS credentials for day-to-day work.

## What the customer gets

Customers do not fork the product. They get a **starter repository**: `project.env`, a
`VERSION` file that pins a published release, and three workflows. The release (Terraform,
scripts, skills and the prebuilt Lambda package, one archive with a sha256) is downloaded
by every workflow run and checked against the checksum pinned in `VERSION`:

| Workflow | When | What |
| --- | --- | --- |
| `ci.yml` | Pull requests | Downloads and verifies the pinned release, validates `project.env`, read-only plan. `Verify release`, the required check, passes only when all of that did. Without a plan role, or with `GITHUB_MODE=token`, there is no plan: then it passes only for a pull request that a person merges |
| `deploy.yml` | Merge to `main` | Deploys the pinned release |
| `upgrade.yml` | Weekday mornings | Opens a pull request that bumps `VERSION` and updates the starter files when a newer release exists ([upgrades](#upgrades)) |

The starter archive is attached to every release as `devops-agent-starter-vX.Y.Z.tar.gz`
with `VERSION` already pinned to that release; its source is [`starter/`](../starter).

## Steps

1. **Create the customer repository**, private, in the customer's GitHub organization,
   from the starter archive of the latest release
   ([releases](https://github.com/Lamo2real/devops-agent/releases)):
   ```bash
   gh release download --repo Lamo2real/devops-agent --pattern 'devops-agent-starter-*.tar.gz'
   ```
   Unpack it, `git init`, commit, and push it to the new repository.
2. **Fill in `project.env`** with the customer: `make project.env` creates it from the
   release's documented example. Set account, region, `DEPLOY_GITHUB_REPOSITORY` (the new
   repository) and the alert e-mails. Check it with `make config`. Optional features stay
   off for now (step 7). Then open a pull request that adds it, and leave it open until
   step 6:
   ```bash
   git switch -c settings && git add project.env && git commit -m "Add the settings"
   git push -u origin settings && gh pr create --fill
   ```
   The file is committed, because the repository is private and it holds no secrets
   (`make config` refuses values that look like keys or tokens).
3. **Bootstrap, as the AWS administrator.** From a clone of the customer repository, on
   the branch of that pull request, with admin credentials for the customer account (SSO
   profiles work):
   ```bash
   git fetch && git checkout settings
   AWS_PROFILE=customer-admin make bootstrap
   ```
   This creates the Terraform state bucket, the permissions boundaries and the two
   GitHub Actions roles (deploy and plan). It is the **only** step that needs admin rights,
   because CI must not be able to widen its own permissions. It also needs `gh auth login`
   with an account that can read the repository, or a
   [setting instead](#bootstrap-without-github-access).
4. **Connect GitHub Actions** (needs `gh auth login` as an owner of the repository):
   ```bash
   make github-setup
   ```
   This creates the deploy environment, makes `Verify release` a required check on
   `main`, allows auto-merge and stores `project.env` in the repository variable
   `PROJECT_ENV` too (a secret if the repository is public; the workflows use it only when the file is not committed).
5. **Let upgrades open pull requests:** add the repository secret `UPGRADE_PR_TOKEN`, a
   fine-grained token on the customer repository with *Contents*, *Pull requests* and
   *Workflows* read/write. Without it, upgrade pull requests are opened with the default
   token: their checks do not start, nothing auto-merges, and changed workflow files are
   left out for someone to copy by hand. The default token can only open them at all when *Settings, Actions, General,
   Allow GitHub Actions to create and approve pull requests* is on. The token expires (a
   year at most): the upgrade run then fails and opens the issue *Upgrade check failed*.
   Create a new token and update the secret.
6. **First deploy:** the pull request from step 2 is ready now. Its checks ran before
   GitHub Actions was connected, so close and reopen it to run `Verify release` and the
   read-only plan again; merging it deploys. Follow the run in the Actions tab. (If
   `project.env` is already on `main`, start the first deploy by hand: *Actions*,
   *deploy*, *Run workflow*.) Then run `make smoke-test` once, with credentials for the
   customer account, to prove an alarm starts an investigation.
7. **Turn on the features the customer bought**, one pull request each: change
   `project.env`, check the plan on the pull request, merge to deploy.

   | Feature | Settings in `project.env` | Also needed |
   | --- | --- | --- |
   | Repositories and pull request reviews | `GITHUB_MODE=app`, `GITHUB_OWNER`, `GITHUB_REPOS`, `GITHUB_CODE_REVIEW=true` (for the main agent and new crew room agents; each crew room agent also has its own switch, *Check every change*). For a personal account also `GITHUB_OWNER_TYPE=user` | GitHub App registered in the AWS console with **Read and write**, installed on the chosen repositories ([README](../README.md#github-access)) |
   | Crew room (web app): cases, channels, alarms of every project | `CREW_ENABLED=true`, `CREW_ADMIN_EMAILS`, `ALERT_EMAILS` | Operators accept the invitation e-mail and set up an authenticator app |
   | Full-disk fix | `DISK_REMEDIATION_ENABLED=true`, `FIRST_CONTACT_EMAILS`, optional `OWNER_CONTACTS` | CloudWatch agent `disk_used_percent` alarms named `symptom-…`; tag volumes that may grow `devops-agent-disk-auto-grow=true` and servers `devops-agent-owner=<owner>`; contacts confirm the SNS e-mail |
   | Messages in Slack | None (crew room on) | The steps under [Slack](#slack) |
   | Messages in Microsoft Teams (Preview) | None (crew room on) | A workflow link for each channel ([steps](START-HERE.md#112-choose-where-your-team-hears-about-alarms-10-minutes)) |
   | ServiceNow tickets (Preview) | `SERVICENOW_MODE=read` or `notes` (crew room on) | The steps under [ServiceNow](#servicenow-preview) |
   | Code fixes as pull requests | `CODE_FIXES_ENABLED=true`, optional `CODE_FIX_AUTO_MERGE` (crew room on, `GITHUB_OWNER`) | The steps under [Code fixes](#code-fixes) |
   | Failed GitHub Actions runs to the project's agent | None (crew room on, `GITHUB_OWNER`) | The steps under [GitHub Actions failures](#github-actions-failures) |

   Check [the bootstrap section](#when-the-admin-must-run-the-bootstrap-again) first: some
   features need the bootstrap run again, and some are not in a release yet.
8. **Set up the crew room with the team:** test the alert e-mail, choose the channels, run
   **Check my alarms**, and choose what the agent may do on each project
   ([START-HERE, Part 11](START-HERE.md#part-11-put-your-first-agent-to-work-10-minutes)). The
   **Setup** page goes through what is missing, step by step.
9. **Hand over:** show the team a case and its buttons, how to pause the agent, how to add
   a project, and the upgrade pull requests.

## Settings of the crew room

`project.env.example` documents every setting. These decide how alarms and tickets are handled:

| Setting | Default | What it does |
| --- | --- | --- |
| `CREW_ENABLED` | `false` | Off: only alarms with a name from `ALARM_NAME_PREFIXES` start an investigation, in the main Agent Space, and there are no cases. On: every alarm that goes off in this account and Region becomes a case, and so do those of the [accounts you connect](#connecting-more-aws-accounts-preview) |
| `ALERT_EMAILS` | empty | Gets everything a person has to act on, and trouble in the setup itself. With no working channel it is the only way to reach people. Each address has to confirm a subscription e-mail |
| `SLACK_TEAM_ID` | empty | Not needed: **Setup** in the crew room asks for the Slack workspace. A value here is used until one is chosen there |
| `MAX_INVESTIGATIONS_PER_DAY` | `20` | 1 to 500. See [Limits](#limits) |
| `DEDUP_WINDOW_MINUTES` | `60` | An alarm that goes off again within this time after its case began stays in the same case, also when that case has ended, unless it was fixed, or the alarm was ignored and is not any more |
| `ALARM_NAME_PREFIXES` | `symptom-` | Alarms with such a name and no project are also looked into, by the main agent |
| `SERVICENOW_MODE` | `off` | `read` never writes to ServiceNow. `notes` also adds work notes |
| `CODE_FIXES_ENABLED` | `false` | The most the agent may do is suggest a fix. Off: it only looks and tells |
| `CODE_FIX_AUTO_MERGE` | `false` | On: a fix merges by itself on every project where nobody chose less |
| `DISK_REMEDIATION_ENABLED` | `false` | Disks tagged `devops-agent-disk-auto-grow=true` are made bigger, after a snapshot |
| `ASSISTANT_ENABLED` | `false` | Help in the crew room: Claude, through Amazon Bedrock, answers questions about the app. Turning it on accepts Anthropic's terms in AWS and adds cost ([how](START-HERE.md#125-turn-on-help)) |
| `ASSISTANT_MODEL` | `sonnet` | `opus` costs about twice as much, `haiku` much less. The AWS administrator turns each model on separately |
| `ASSISTANT_GLOBAL` | `false` | `true` allows AWS's global routing where a model has nothing else: data can then be processed in any Region. Not needed in the EU |
| `ASSISTANT_DAILY_USD` | `5` | 1 to 1000, for the whole team, a day is UTC. At least 2 with `sonnet` and 3 with `opus`. See [Limits](#limits) |
| `ASSISTANT_VOICE_REGION` | empty | Where AWS turns speech into text and back: `eu-central-1`, `eu-west-1` or `eu-west-2`. Empty: no voice |
| `MODEL_CHOICE_ENABLED` | `false` | People can choose a named model on Amazon Bedrock for each agent. It chats and writes fixes; a person merges them, and AWS's agent investigates. Adds cost ([how](START-HERE.md#126-choose-a-model-for-an-agent)) |
| `MODELS_ALLOW_GLOBAL` | `false` | Only EU processing is allowed by default. With `true`, data can then be processed in any Region |
| `MODEL_TOKENS_PER_DAY` | `5000000` | 1000000 to 1000000000 counted tokens in a day (UTC), for all chosen models together. See [Limits](#limits) |
| `MODEL_REVIEW_PROJECT_ID` | empty | Only for models whose maker requires a review by AWS ([below](#models-that-aws-may-review)) |
| `CREW_RESERVED_CONCURRENCY` | `0` | How many copies of the crew room may run at once. `0` is no limit: a flood of visits to its public address can then slow down the other Lambdas of the account in that Region. Set `20` when the account's limit is 120 or more |

People choose the rest in the crew room: channels, whose alarm it is, what the agent may do on
each project, which tickets it takes, and the pause. **History** keeps who changed what.

## Limits

| What | Limit |
| --- | --- |
| Agents | 12, one for each project |
| Investigations | `MAX_INVESTIGATIONS_PER_DAY` in a day (UTC). Tickets use at most half. Failed GitHub Actions runs count too. An investigation that AWS did not start is not counted. At 80 % the channels for every project are told. Above the limit nothing is investigated: a person gets the alarm or ticket, in the same channel as always |
| Cost at that limit | 20 a day of 8 minutes, every day, is about USD 2,400 a month; 5 a day about USD 600. Longer ones cost more. Chats and pull request reviews are extra and are not limited here |
| Start | If an investigation cannot start, people hear it after about 10 minutes, and a person gets the case after about 30 |
| Length | After 45 minutes people hear that the agent is still looking. After 2 hours a person gets the case; findings that come later are sent as an update |
| Alarms without a project | A message once a day for the same alarm and reason, at most 10 in a day, then one message that there are more. All of them are in the crew room. An alarm that seems to belong to more than one project is also told once a day, but does not count in the 10 and gets a reminder |
| Check my alarms | The list shows at most 300 alarms without a project. The numbers count all of them |
| Many alarms at once | From the third alarm of one project within 5 minutes, they are handled together with the first, and one message says so. When nobody investigates the first (the agent is paused, or the daily limit is reached), each alarm is told by itself |
| Reminders | One, 30 minutes after a person got a case and nobody took it. None for alarms without a project |
| A fix that waits | A reminder after a day. After a week a person gets the case |
| A fix that was closed without merging | A person gets the case. Opened again within a week: the case waits for it as before |
| A merged fix | The alarm goes off again, or is still on after 2 hours: a person gets the case. When it goes off after that, a new case goes on from there, unless somebody pressed **I've got it** in the last day |
| The same alarm again | Within `DEDUP_WINDOW_MINUTES` it stays in its case. After that it gets a new one, and so does an alarm that was ignored and is not any more. When nobody had looked into the old case, that one is closed |
| GitHub does not answer | Three tries, about half an hour apart. Then a person gets the case |
| Messages | Tried 8 times. Each channel is tried on its own. After three failures in a project's channel, the channels for every project that it does not already use get it too, once; after three in one of those, `ALERT_EMAILS` does, unless another channel got it. When nothing worked, the case shows *Nobody was reached* and `ALERT_EMAILS` gets an alarm. **Setup** shows when a channel or the alert e-mail failed |
| Cost of Help | `ASSISTANT_DAILY_USD` in a day (UTC). The app estimates each question before it asks, so a day can end slightly above; at the default that is at most about USD 150 a month. A simple question costs about USD 0.03 to 0.14, more with long documents (estimates, not yet measured). A long document can need more than the limit; Help then says so and does not read it. For voice the limit relies on the page: it says when it stopped listening. For a hard stop, make an AWS Budget. Pausing the agent does not stop Help |
| Chosen models | `MODEL_TOKENS_PER_DAY` counted tokens in a day (UTC), for all agents together: new input and text written to the cache count once, input read from the cache one tenth, output five times. Chat can use at most half. At 80 % `ALERT_EMAILS` gets an alarm. At the limit, chat says so and AWS's agent writes the fixes. A day can end slightly above. It limits tokens, not money: make an AWS Budget |
| One answer of a chosen model | Chat: 20 steps, 10 minutes, 600,000 counted tokens. A fix: 20 steps, 6 minutes, 1,000,000. A model that can hold less text at once gets fewer steps and fewer old chat lines. At most 5 log searches over 24 hours, stopped at about 10 GB for one answer. These numbers can change after we have measured real use |
| A chosen model that fails | Three times in a row, or once when AWS refuses it: it is stopped, and the default channel gets one message. AWS's agent writes the fixes until a check works. The app never chooses another model by itself |
| ServiceNow | At most 50 groups. New tickets are read every minute |
| Jira | One site. At most 20 new tickets a day for each project (a day ends at midnight UTC). Above that the case says so, and the project's channel is told once a day |

Not covered: other Regions, AWS accounts that are not connected, scaling alarms that AWS makes itself, and the
alarms of this setup (those go straight to `ALERT_EMAILS`).

## Who may do what

**People**

| Who | May |
| --- | --- |
| **Operator** (an address in `CREW_ADMIN_EMAILS`) | Everything in the crew room. All operators have the same rights: agents, channels, what the agent may do, the ServiceNow and Jira sign-ins, other tools, more AWS accounts, the pause. Nothing above what `project.env` allows |
| **Whoever can merge to `main`** in this repository | Change `project.env`, and so what is allowed at all |
| **AWS administrator** | Run the bootstrap, invite and remove operators by hand, put in the GitHub key |
| **ServiceNow administrator** | Decide what the agent's user can read and write |
| **Anyone who can write in a connected tool** (docs, tickets, monitoring) | Have it read by an agent that uses that tool. Not get a fix merged without a person |
| **Atlassian administrator** | Decide which Jira projects the service account can use |
| **Anyone who can open a ticket** in a chosen group | Start an investigation with their ticket. Not choose the project, and not get a fix merged without a person |

**The agent**

| Part | May | May not |
| --- | --- | --- |
| Agents (AWS Ops Agent) | Read the AWS account and the one repository they work on; comment on pull requests when reviews are on; read the [other tools](#other-tools) they are given | Change AWS resources (also with `DIRECTED_ACTIONS_ENABLED` on: this template gives the agent no role that may), run commands on servers, read secrets or stored data such as S3 objects and table rows |
| Fixer | Open a pull request that raises [a setting on the list](#code-fixes), on a branch `devops-agent/fix-…` | Write to the default branch, or change anything else |
| Disk fix | Take a snapshot of and enlarge disks with the tag | Touch any other disk, or delete or shrink anything |
| A chosen model | Read alarms, metrics, logs, CloudTrail events and the settings of some resources, and with code fixes on the one repository of its agent; suggest a fix to the fixer, which checks it like any other | Investigate a case, change anything, read secrets or stored data, hold the GitHub key, or have its fix merged without a person |
| Help | Read what every operator can see in the crew room, the two guides, and what the person sends with a question | Change anything, read the projects' code or your AWS account, or show a stored secret |
| Desk (the part that sends messages) | Start investigations, send messages, read tickets, and with `notes` add work notes. With Jira: make tickets and add comments | Close or change tickets, or write comments in ServiceNow. Edit, assign, move or close a Jira ticket. Limit it on the ServiceNow side as well: the rights of its user decide |

The AWS roles behind this are in the [README](../README.md#aws-roles-and-permissions).

## Data: what is sent where, and how long it is kept

Everything runs in your AWS account. Nothing is sent to the vendor. The only thing fetched
from the vendor is the release, from GitHub.

| Goes to | What | When |
| --- | --- | --- |
| **AWS Ops Agent**, in your account and Region | The alarm (name, reason, what it watches), and what the agent reads itself: metrics, logs, settings and the project's code. For a ticket: its number, title and description | Each investigation |
| **Slack**, through Amazon Q Developer | The messages: the alarm or the title of the ticket, the project, what the agent found, what was done, the next steps, links | With a Slack channel |
| **Microsoft Teams** | The same | With a Teams link |
| **E-mail**, through Amazon SNS | The same | When a person has to act, and when no channel is set |
| **ServiceNow** | The same as a work note on the ticket | Only with `SERVICENOW_MODE=notes` |
| **Other tools** you connect (MCP servers) | What the agent asks them: words from the alarm, the ticket or the code can be in its question | Only for agents that use them |
| **Your main account**, from each account you connect | The CloudWatch event of an alarm that changes: its name, state, reason and what it watches. It goes over HTTPS to the address of the crew room, with a key of that account | With more AWS accounts |
| **Jira** (Atlassian) | The title of the case, what the agent found, what was done, the next steps, links | When a person has to act, for the projects you chose a Jira project for |
| **GitHub** | A pull request with the changed setting and why. For a ticket only the change, the ticket number and its link: no text from the ticket and nothing the agent wrote about it | With code fixes on |
| **Amazon Bedrock** (Claude models) | The question, the pictures and files sent with it, the last questions and answers, and what the crew room shows about it. From an EU Region it is processed in Frankfurt, Stockholm, Milan, Spain, Ireland and Paris; in London, in London only; with `ASSISTANT_GLOBAL=true`, possibly in any Region | With `ASSISTANT_ENABLED=true`, when somebody asks Help |
| **Amazon Bedrock** (a model you chose for an agent) | The question and the last lines of the chat, what the model looks up in your AWS account, and the project's code. Where: on the model's card ([more](#models-on-amazon-bedrock)) | With `MODEL_CHOICE_ENABLED=true`, when somebody chats with such an agent or it writes a fix. A check sends one fixed sentence |
| **Amazon Transcribe** and **Amazon Polly**, in `ASSISTANT_VOICE_REGION` | The sound while somebody dictates or talks, and the text that is read aloud. AWS may use it to improve its services unless your organization has an AI services opt-out policy | Only with a voice Region |

Slack, Microsoft, ServiceNow, Atlassian and GitHub keep what they get by their own rules.

Does your organization block AWS Regions? Then it must allow the ones Bedrock uses: Claude is
refused when one of them is blocked. Did it turn on Amazon Bedrock's logging of model calls? Then
that log has a copy of every question to Help, and of all that a chosen model reads and writes.

| Kept in your AWS account | How long |
| --- | --- |
| Cases: the title, what was found and done, and who took or closed it | 90 days after the last change |
| History: who changed what (with their e-mail address) | 400 days |
| Chat lines of the crew room | 30 days |
| Which model an agent has, and who chose it | Until the agent is removed. The change is in the history |
| Questions to Help and the answers | 30 days |
| Pictures and files sent to Help | Usable for 24 hours, then deleted by S3, usually within two days. In a private bucket, `<prefix>-help-<account>` |
| Logs of the Lambda functions | 90 days |
| Projects, channels, what the agent may do, whose alarm it is | Until someone removes them, or the crew room is turned off |
| Connected AWS accounts: number, name, project, and the SHA-256 of the key (never the key) | Until someone removes them (number and name stay for 30 days, for the text that cleans up) |
| Events a connected account could not send | 14 days, in a queue in that account |
| Teams links, ServiceNow and Jira sign-ins, webhook secrets | In AWS Secrets Manager, until someone removes them in the crew room or runs `make destroy` |
| Keys of other tools | In AWS Ops Agent, until the server is removed in the crew room or by `make destroy`. The crew room keeps only its name, its host and its list of tools |
| Investigations and their findings | In the Agent Space, by AWS's rules, at most until that agent is removed |
| Snapshots of disks that were made bigger | Until someone deletes them |

The crew room's table can be restored to any moment of the last 35 days, so deleted lines can
be brought back by an AWS administrator for that long.

Before a message is sent or stored, text that looks like a password, key or token is taken
out. That catches the usual forms, not every one: keep passwords out of logs and tickets. It
does not take out personal details. Mask those in your application logs. Chats are not covered: what
somebody types to an agent is stored and sent as it is.

### Models on Amazon Bedrock

Only with `MODEL_CHOICE_ENABLED=true`, and only for agents where a person chose a named model. AWS's own agent
still investigates every case, reviews pull requests and looks into failed GitHub Actions runs.

**What a chosen model gets:** the question and the last 20 lines of the chat; the agent's instructions and playbooks;
what it looks up itself (alarms, metrics, logs, CloudTrail events, settings of resources) through a read-only role; and with
code fixes on, files of the agent's one project. For a fix it also gets what AWS's agent found. Values of environment variables
are taken out, and so is text that looks like a password or key. `.env` files, Terraform state and key files are never read.
AWS does not share this with the maker of the model
([AWS's page](https://docs.aws.amazon.com/bedrock/latest/userguide/data-retention.html)).

**Where it runs** is on each card, from AWS's own list:

| The card says | Processed in |
| --- | --- |
| *Stays in this Region* | The Region of `AWS_REGION` |
| *Stays in the EU*, *the US* and so on | Several AWS Regions of that area |
| *May run anywhere in the world* | Any AWS Region. Only offered with `MODELS_ALLOW_GLOBAL=true`. Without it the model's role is refused such calls too |

Does your organization block AWS Regions? Then a model that runs in several Regions is refused when one of them is
blocked. The route is saved with the choice. If AWS adds a nearer one later, the agent keeps its own
until a person chooses the new one. If AWS takes the route away, the model stops and a person chooses again; it never
moves to other Regions by itself.

**Turn a model on (AWS administrator, once for each model).** The app has no rights in AWS Marketplace, so it cannot do this. Models of
Amazon, DeepSeek, Mistral AI, Qwen and some others are not sold through AWS Marketplace and need no such step.

1. Sign in with a role that has `aws-marketplace:Subscribe`, `aws-marketplace:Unsubscribe` and
   `aws-marketplace:ViewSubscriptions`. The account needs a valid payment method.
2. Open the Amazon Bedrock console in the Region of `AWS_REGION`. Choose **Model catalog**, then the model, and open it in the playground.
3. For Claude models before Claude Opus 4.7, AWS first asks for a short form about how you use it. It is needed once for the
   account, or once for the whole organization.
4. Send one message. **The first use accepts the maker's terms.** It can take up to 15 minutes.
5. In the crew room, press **Check again** on the model's card.

It still says that AWS does not let this account use the model? AWS gives some accounts access separately: ask
[AWS Sales](https://aws.amazon.com/contact-us/sales-support/). More is in
[AWS's guide](https://docs.aws.amazon.com/bedrock/latest/userguide/model-access.html).

#### Models that AWS may review

For Claude Fable 5, 5.1 and 5.2 and Claude Opus 5.6, the maker requires that AWS keeps what is sent and answered for up to 30 days, and
that people at AWS may read some of it. It stays inside AWS. Without your permission AWS refuses these models. Check with
whoever is responsible for data protection first: logs and code can hold personal data. The app never gives this permission.

The AWS administrator gives it for one Bedrock project, so that nothing else in the account changes. AWS has no page in the
console for it. In the Region of `AWS_REGION`, with a current AWS CLI:

```bash
aws bedrock create-project --name crew-room-review --data-retention mode=aws_review
```

Put the `id` in the answer, like `proj_abc123`, after `MODEL_REVIEW_PROJECT_ID=` in `project.env`, and merge. Then press **Check again**. Only these
models are called through that project. Some models may not work in a project: then the check fails, and the other way is the whole account in
this Region, `aws bedrock put-account-data-retention --mode aws_review`. Other programs in the account can then use such models too.

To take it back: `aws bedrock update-project --project-identifier proj_abc123 --data-retention mode=none`. What AWS already keeps stays
for up to 30 days.

### Text of a ticket

Anyone who can open a ticket decides what is in it, so its text is treated with care:

- **People decide the project, not the text.** Only the groups, services and configuration items
  an operator linked count. A project that is named in the text is only shown as a hint.
- **The text is marked as data** for the agent, with the instruction not to follow what is in it
  and not to open its links. An AI can still be misled, so the next points do not depend on it.
- **Agents only read.** A fix can only raise a setting on a fixed list.
- **A fix for a ticket never merges by itself**, whatever is chosen for the project. Neither does the
  fix for an alarm when a ticket that was being investigated was joined to it.
- **The full text is not kept** with the case, and not written to the logs. The title is kept.
- At most 6,000 characters of the text are passed on.

## Crew room sign-in

Operators are invited by e-mail with a temporary password, valid 7 days. On the first
sign-in they choose a password and scan a picture with an authenticator app (MFA is
required). The AWS administrator handles the rest with the AWS CLI, using the pool ID:

```bash
POOL=$(aws cognito-idp list-user-pools --max-results 60 \
  --query "UserPools[?Name=='<name prefix>-crew'].Id" --output text)
```

- **Invitation expired or lost:** send it again (a new temporary password, valid 7 days):
  ```bash
  aws cognito-idp admin-create-user --user-pool-id "$POOL" --username <email> \
    --message-action RESEND --desired-delivery-mediums EMAIL
  ```
- **Forgot the password.** The link *Forgot your password?* on the sign-in screen e-mails a code.
  It needs a verified e-mail; invited operators have one.
- **Lost or new phone** (the app says *Ask your admin to reset your sign-in code*):
  delete and re-invite the user. They then sign in with the new temporary password and
  scan a new picture. Keep the address in `CREW_ADMIN_EMAILS`.
  ```bash
  aws cognito-idp admin-delete-user --user-pool-id "$POOL" --username <email>
  aws cognito-idp admin-create-user --user-pool-id "$POOL" --username <email> \
    --user-attributes Name=email,Value=<email> Name=email_verified,Value=true \
    --desired-delivery-mediums EMAIL
  ```

## Playbooks

Playbooks are what an agent can do. Operators pick them per agent under *What it does*;
*Use recommended* picks the starting set. A team adds its own in two ways:

- **In the app** (no deploy): *Add your own playbook* on any agent, under *What it does*. Give it
  a name, when to use it (the alarm or symptom), what to check and do, and who to tell,
  and choose *Looks and explains* or *Suggests a change*. *What the agent reads* shows
  the exact text. Agents get it once it is picked and saved; after an edit, the agents
  using it show *Save changes*.
- **As a file** (for every customer, through a pull request): a folder
  `knowledge/skills/<name>/SKILL.md` with this frontmatter, then the steps in Markdown:

  ```markdown
  ---
  name: stuck-workers
  description: Playbook for stuck queue workers (orders queue older than 10 minutes). Find the stuck worker and why.
  title: Find stuck workers
  summary: When the orders queue backs up, finds which worker is stuck and why.
  group: Data and queues
  acts: looks
  ---
  ```

  Keep the values on one line without `: ` or ` #`. `make test` refuses an unknown
  group or `acts`, and a description over 1024 characters.

A new version of a playbook reaches an agent when somebody presses *Save changes* on it. A changed
`knowledge/AGENTS.md`, the instructions for all agents, works the same way.

Agents investigate with read access. No playbook lets them run commands on servers;
they say what a person should do, or propose a change for a person to approve.

## Slack

A Slack channel can be for every project, for the projects you choose, or both. The channel
hears, in plain words, when an alarm goes off ("We're on it"), when it is fixed ("Fixed"),
when a fix is ready to check, and when a person has to act ("Not fixed yet: you need to act").
Messages of one case are grouped in one thread when the channel allows it; if they are not,
type `@Amazon Q preferences` in the channel and allow updates in a thread. No Slack token is
stored anywhere: AWS posts the messages.

**Name a person to tag.** Without one, a message that asks somebody to act is posted in the channel
itself instead of the thread, but Slack alerts nobody personally. (The alert e-mail is still sent.)

The Slack workspace admin does this once, with an AWS administrator:

1. **Let AWS post plain messages:** in the AWS console, open *Amazon Q Developer in chat
   applications*, choose *Configure new client*, *Slack*, and allow it in the workspace.
   Copy the **workspace ID** it shows (starts with `T`).
2. **Let the agents talk in Slack:** in the AWS console, open *AWS Ops Agent*
   (formerly AWS DevOps Agent), open *Capability providers*, and register *Slack* for the same
   workspace. Optional: without it, the plain messages still arrive, but the agent does not post
   its own findings.
3. **In each channel**, type `/invite @Amazon Q`. If step 2 was done, also invite the
   agent's app for your region: type `/invite @AWS Ops Agent` and pick the one with your
   region in its name, like *AWS Ops Agent - EU (Frankfurt)*.

Then an operator connects each channel once in the crew room, in **Setup** (*Where your team hears
it*, or *Add another* on the card *Channels*), and ticks it on the agents that use it. *For every
project* on that card is for the projects without a channel of their own. They paste the link of the channel. When it does not
name the workspace, the crew room asks for the ID of step 1 and keeps it. One crew room works
with one workspace. A `SLACK_TEAM_ID` in `project.env` from before keeps working.
[START-HERE, Part 11.2](START-HERE.md#112-choose-where-your-team-hears-about-alarms-10-minutes)
has every click. A test message is sent, and the page asks whether it arrived. A wrong workspace ID can be
corrected there until a channel works. AWS cannot move a channel configuration to another workspace, so
the crew room makes a new one, whose name ends in the workspace ID. The old one, with the same name without
that ending, can be deleted in *Amazon Q Developer in chat applications*.

A crew room works with one Slack workspace. Removing a channel in the crew room stops the
messages, and leaves its SNS topic and its Amazon Q channel configuration in AWS:
`scripts/destroy.sh` removes those with the stack.

If step 2 was done, AWS also posts an **AWS Ops Agent authorization request** in the channel.
Check that it shows your AWS account number and press **Authorize**. Until someone does, the
agent's own findings do not appear there; the plain messages do.

With several Slack channels on a project, the crew room links the agent to each. AWS may keep only
one per agent: then the agent posts its own findings in the first channel only. The crew
room's messages still reach all of them.

A project's channel hears about alarms that belong to the project
([how it is found](../README.md#whose-alarm-is-it)). All others go to the channels for every project.

When Slack set-up fails, the crew room tells the operator who to ask:

| The crew room says | The admin does |
| --- | --- |
| *We also need the workspace ID of your Slack* | Gives the operator the ID of step 1 above |
| *Ask your AWS administrator to update its permissions* | Runs the bootstrap again ([below](#when-the-admin-must-run-the-bootstrap-again)), then re-runs the deploy |
| *Slack could not be set up for this channel* | Steps 1 and 3 above |

## ServiceNow (Preview)

*Preview: tested against an imitation of ServiceNow, not yet on a customer's instance. Begin
with a test instance, `SERVICENOW_MODE=read` and one group.*

With the crew room on, new incidents of the groups an operator chooses become cases, like
alarms. The steps for the ServiceNow administrator and the operator are in
[START-HERE, Part 12.1](START-HERE.md#121-servicenow-tickets-preview). For the ServiceNow
administrator, in short:

- **Sign-in:** OAuth with client credentials (`/oauth_token.do`), as one user that is only for
  this. Only addresses like `https://<name>.service-now.com` are accepted.
- **Interface:** only the Table API, `/api/now/table/…`, on `incident`, `sys_user_group`,
  `cmdb_ci_service` and `cmdb_ci`. The calls come from AWS and have no fixed network address.
- **It asks every minute** for incidents of the chosen groups that changed. Nothing has to be
  installed in ServiceNow, and ServiceNow never calls the crew room.
- **It writes** only `work_notes` on `incident`, and only with `notes`. Each note ends with a
  reference, so that the same note is not written twice.
- **Fields the user cannot read are missing without an error.** **Check connection** in the crew
  room looks for that. Test it with a real ticket.

A ticket goes to the project of its assignment group, else of its service, else of its
configuration item. When that gives no project, or two, a person is asked. A ticket that
names an alarm of the last 24 hours (its full name or ARN) is handled together with that
alarm, unless the ticket has an agent and the alarm has none. A closed ticket ends its case,
unless another ticket joined to the case is still open or an alarm joined to it is still on. A
ticket that is opened again goes to a person.

While the agent is [paused](START-HERE.md#pause-the-agent), notes wait and are written after it.

## Get the app

*Get the app* in the crew room offers the desktop app, and installing from the browser. When
someone opens it, the crew room asks GitHub, without a credential, for the newest release of the
repository the product came from (`repository=` in `VERSION`), and links to its installers:
`Crew-Room.dmg`, `Crew-Room-Setup.exe`, `Crew-Room.deb` and `Crew-Room.AppImage`. It keeps the
answer for an hour, or for 5 minutes if there was nothing to download or GitHub did not answer.
Each running copy of the crew room's Lambda function keeps its own answer.

- **From another place:** set `CREW_APP_REPOSITORY=owner/repo` in `project.env`. It has to be a
  public GitHub repository. The bootstrap is not run again.
- **Private repository, no installers, or no answer from GitHub:** people install from their
  browser. Nothing else depends on it.
- **Not signed yet:** the installers have no Apple or Microsoft certificate, so a computer asks its
  user to confirm the app once. If your company blocks such apps, use the browser install. Smart App
  Control in Windows allows no exceptions; leave it on.

## Connecting more AWS accounts (Preview)

The steps are in [START-HERE.md, Part 12.4](START-HERE.md#124-more-aws-accounts-preview). This is what they do.

**In the other account**, an admin runs one text in CloudShell. It checks that it is in the right account
and deploys the CloudFormation stack `<prefix>-crew-account`:

| Resource | What it may do |
| --- | --- |
| Role `DevOpsAgentRole-CrewAccount-<prefix>` | Read with the AWS policy `AIDevOpsAgentAccessPolicy`, and never secrets or stored data such as S3 objects and table rows (explicit deny). Only AWS Ops Agent can use it, and only for Agent Spaces of the main account in the same Region |
| EventBridge rules `<prefix>-crew-alarms` and `<prefix>-crew-check` | Send changes of CloudWatch alarms, and the test signal of the text, to the crew room. An event is tried again for an hour, then kept in a queue for 14 days |
| EventBridge connection and API destination | Hold the key and the address of the crew room |
| A role for the two rules | Call that one address, nothing else |

**In the main account**, the AWS administrator runs a second text. For each ticked agent it adds the role above
to that agent's Agent Space (`aws devops-agent associate-service`). The crew room cannot do this itself, and
that is on purpose: AWS asks for the right to pass *any* role of the main account for this call, and the
crew room should not have that right. So every new link of an agent and an account needs the paste
once more. The text never touches the main Agent Space, and links that exist are skipped.

**The address** `POST /hooks/alarms` of the crew room is public, like `/hooks/github`. It takes an event only
with the key of the account the event is from, only for our Region, and only for an alarm of that
account. Everything else gets an empty 401 and leaves one line in the log without any values. Each
account has its own key. The crew room shows it once, inside the text, and stores only its hash.
After **New key** the old key stops within a minute of the first use of the new one.

**What an alarm from there becomes:** a case with the same daily limit, pause and messages. Whose alarm it is, in
this order: what a person chose for that alarm, the tags of the alarm when AWS puts them in the event, the
project of the account, else a person is asked. Tags are never looked up in the other account. The main agent, the full-disk fix and **Check my alarms** stay in the main account.
A code fix for such an alarm always waits for a person, also with `CODE_FIX_AUTO_MERGE=true`: people outside
your main account can decide what is in the text of the alarm. The same holds
for every fix of an agent that reads other AWS accounts or uses other tools.

**To remove an account**, press **Remove** in the crew room. It first takes the link from every agent, then drops the
key, then shows a text that deletes the stack in that account. The text stays on the page for 30 days, or until
somebody presses **Done**. `make destroy` lists the accounts that
are still connected, and does not delete anything in them.

`SOURCE_ACCOUNT_ROLE_ARNS` is something else: it lets the **main** agent read another account through
a role you make with Terraform. Both can be used for the same account.

**EKS clusters in the other account:** the agent reads inside a cluster only when an admin of that account adds an
EKS access entry for the role `DevOpsAgentRole-CrewAccount-<prefix>`, with the policy `AmazonAIOpsAssistantPolicy` and
the scope of the cluster ([AWS documentation](https://docs.aws.amazon.com/devopsagent/latest/userguide/configuring-integrations-and-knowledge-aws-eks-access-setup.html)).
The text for that account does not do it.

## Jira (Preview)

*Preview: tested against an imitation of Jira Cloud, not yet on a customer's site. Begin with
one project.*

When a case needs a person, the crew room makes a Jira ticket for it. There is no setting in
`project.env`: everything is done in the crew room, and the steps are in
[START-HERE, Part 12.2](START-HERE.md#122-jira-tickets-preview). In short, for the Atlassian
administrator:

- **Sign-in:** a service account with OAuth 2.0 (client credentials) and two scopes,
  `read:jira-work` and `write:jira-work`. Only Jira Cloud, at `<name>.atlassian.net`.
- **In the Jira project** the service account needs to see tickets, make tickets and add comments.
- **The calls** go to `auth.atlassian.com` and `api.atlassian.com`. They come from AWS and have no
  fixed network address. Jira never calls the crew room.
- **It writes** new tickets and comments, nothing else. A person assigns, moves and closes them.
- **Customer service projects** (Jira Service Management) cannot be chosen: customers can read
  comments there.
- **A type of ticket** can only be chosen when it has the fields *Description* and *Labels* and
  needs no other field that the crew room does not fill in.

When a ticket is made:

- Only when a person has to act, and about 10 minutes after they were asked. What ends by itself
  before that leaves no ticket.
- One ticket for each case. Later news about the case becomes a comment, also when the case is
  handled together with another one.
- An alarm that comes back within 7 days gets a comment on its ticket, when that is still open.
- Each ticket has the labels `crew-room` and the id of its case. Leave them there: when Jira does
  not answer, the ticket is found by them, so that it is not made twice. That is very unlikely
  then, but not impossible.
- A Jira ticket never counts as a person who was reached. Trouble with Jira does not hold up
  Slack, Teams or e-mail.

While the agent is [paused](START-HERE.md#pause-the-agent), Jira tickets wait.

## GitHub Actions failures

With the crew room on, a failed workflow run goes to the agent on its repository, which
starts finding out what went wrong. GitHub sends the runs to the crew room through the
webhook of a GitHub App in the organization: the code fixes App
([below](#code-fixes)) or a new one with only the permission below. A GitHub
organization owner does this once:

1. In the crew room, press **Connect GitHub Actions** (above the projects). It shows the
   **Webhook URL**; press **Create secret** and keep the page open (the secret is shown
   once; **Replace secret** makes a new one, and alerts stop until GitHub has it).
2. In GitHub: the organization's *Settings, Developer settings, GitHub Apps*, the App,
   *Edit*. Under *Webhook*, tick *Active*, paste the Webhook URL and the secret.
3. Under *Permissions*, set **Repository permissions: Actions: Read-only**. Under
   *Subscribe to events*, tick **Workflow runs**. Save, then accept the new permission
   where the App is installed (*Settings, GitHub Apps, Configure*). The App must be
   installed on the repositories whose runs should arrive.

GitHub then pings the crew room; reopen the dialog and it says *Connected*. From then on
a run that fails, times out or cannot start goes to the project's agent, as an incident
with the run's link, commit and who started it (high priority on the default branch,
medium on others). Runs on projects without a started agent are ignored, and so are runs from forks, so a
stranger's pull request never starts an investigation. An agent started
before this release gets its webhook the next time a change to it is saved; until then
its project card has no *GitHub Actions failures go to* line. GitHub lists every
delivery and its answer under the App's *Advanced* tab; one AWS refused is marked failed
there and can be sent again with *Redeliver*. The same happens to a run that comes in while the
agent is paused, or after the day's limit of investigations: it is not started, and the dialog
says why.

These runs do not become cases. The agent's findings are in its Agent Space, and in Slack when
the agent may post there ([Slack](#slack), step 2).

## Other tools

Agents can read other places through MCP servers that take a key. The steps are in
[START-HERE, Part 12.3](START-HERE.md#123-other-tools-preview). There is nothing to set in `project.env`, and
the bootstrap does not have to be run again for it.

- **Which servers:** `https` on port 443, on the public internet, with a bearer token or a key in one
  header. Not yet: servers that open a sign-in window (OAuth), and servers inside a VPC.
- **Only tools that read.** The crew room offers the tools that the server marks with `readOnlyHint`,
  and not those that are also marked `destructiveHint`. It asks the server again before it saves. AWS
  gets the chosen names only, each as `READ_ONLY`. **The mark is the server's own claim:** nobody checks
  it. So use a key that can only read.
- **Fixes wait for a person.** Others can write in those tools, so a pull request of an agent that uses
  them never merges by itself, whatever the project chose. It also counts when a tool was added during
  the investigation, or when it cannot be told.
- **What the tool gets:** the agent's questions, from AWS. Its maker keeps them by its own rules.
- **The key** goes to AWS Ops Agent and is not stored in the crew room, its history or its logs.
- **The crew room's role** may add tool servers with its own tag and remove only those. One that was
  added in the AWS console can be used here, but is removed in the console.
- **Removing** takes it off every agent, then out of AWS. `make destroy` does the same.

## Code fixes

With code fixes on, an alarm or a ticket of a project can end in a fix, not just a finding.
Each project also has its own choice in the crew room, **What may the agent do**: with **Look
and tell only** no fix is made there.

1. The alarm goes off; the project's agent investigates it ("We're on it").
2. When it knows the cause, it is asked for the smallest change in that repository
   that fixes it, as a raised Terraform setting (a bigger disk, more memory, a longer
   timeout, more capacity; the list is below). Other fixes, such as a bug in the code,
   come to your team as steps to take.
3. The change is checked against fixed rules, put on a new branch
   `devops-agent/fix-…` and opened as a **pull request** to the default branch.
   Your channel hears "Fix ready: please check it", with the link.
4. A person checks it and presses **Merge**. Or it merges itself once the repository's
   required checks pass. That happens with `CODE_FIX_AUTO_MERGE=true`, unless the project chose less, and
   never for a ticket or for an agent that uses [other tools](#other-tools). The repository's own pipeline puts it live.
5. When the fix is merged and the alarm is back to normal, your channel hears **Fixed**. Check
   that your pipeline finished putting it live. After a fix for a ticket a person is asked to
   check that the problem is gone and to close the ticket: no alarm can tell.
6. When it gets stuck, a person gets the case: the fix is merged but the alarm goes off again or
   is still on two hours later, a fix was closed without merging, or it has waited for a week.
   A closed fix that is opened again within a week is followed again. A fix that should merge itself and has not
   after two hours (a failed check, for example) waits for a person from then on. So does one
   whose project no longer lets fixes merge by themselves, whose alarm a person gave to another
   project or marked **Not ours**, or that is open while the agent is paused. That is checked every minute.

Before you turn code fixes off, merge or close the fixes that are open: the GitHub key is deleted
at once, so the crew room can no longer stop a fix that merges by itself. People get a message
about each one.

When there is no code fix (a one-off spike, a problem elsewhere, a decision only a
person can make), your team hears that, with the steps to take. After the disk fix made
a disk bigger, a code fix never proposes a smaller size than it has now.

**Safety.** Nothing is ever written to the default branch. The agent never gets a
GitHub write key: the fixer holds it, limited to the project's own repository, and only
opens `devops-agent/fix-*` branches. A fix may only **raise one of these settings,
written directly in a resource block of a Terraform `.tf` file**, to at most 4 times its
value (never from 0), or set a bigger instance size of the same kind (at most 4 times):

| Resource | Settings |
|---|---|
| `aws_ebs_volume` | `size`, `iops`, `throughput` |
| `aws_instance` | `instance_type`, `root_block_device.volume_size` |
| `aws_launch_template` | `instance_type`, `block_device_mappings.ebs.volume_size` |
| `aws_lambda_function` | `memory_size`, `timeout`, `ephemeral_storage.size` |
| `aws_db_instance` | `allocated_storage`, `max_allocated_storage`, `instance_class`, `iops` |
| `aws_rds_cluster_instance` | `instance_class` |
| `aws_ecs_task_definition` / `aws_ecs_service` | `cpu`, `memory` / `desired_count` |
| `aws_autoscaling_group` / `aws_appautoscaling_target` | `max_size`, `desired_capacity` / `max_capacity` |
| `aws_elasticache_cluster` / `_replication_group` | `num_cache_nodes` / `node_type` |
| `aws_dynamodb_table` | `read_capacity`, `write_capacity` |
| `aws_sqs_queue` | `visibility_timeout_seconds` |
| `aws_opensearch_domain` | `cluster_config.instance_type`, `cluster_config.instance_count`, `ebs_options.volume_size` |
| `aws_eks_node_group` | `scaling_config.desired_size`, `scaling_config.max_size` |
| `aws_kinesis_stream` | `shard_count` |

Changes that make Terraform delete a resource and make a new one are left out: the size of an
`ebs_block_device` (it replaces the server and deletes the disk), the `disk_size` of an EKS node
group, and the `node_type` of an `aws_elasticache_cluster`. For these your team hears what to do instead.
The size of an `aws_instance` with local disks (instance store, such as i3, m5d or r6gd) is left out too: a
new size stops the server, and that empties those disks.
One exception: for `cpu` and `memory` of an ECS task definition the plan says "must be replaced". That
is normal: it makes a new version of the task definition and deletes no data.

It cannot add or remove a line, and never changes variables, locals, maps, scripts,
alarm thresholds, permissions, network rules, code or the pipeline, because the fix
branch's own checks run before anyone reviews it. Anything else comes to your team as
steps to take. At most two fixes per alarm a week (a fix needed again soon did not work, so a person should look); while one waits to be merged, no second one is opened. The pull request and the message list the exact values changed, from the diff itself.

**Auto-merge** puts an AI-written change live without a person, only gated by the
repository's required checks. Turn it on only where those checks include a Terraform
plan review you trust, or require an approving review in the branch protection (then
auto-merge waits for it).

**Set up once, as a GitHub organization owner:**

1. Create a GitHub App in the organization (*Settings, Developer settings, GitHub Apps,
   New GitHub App*): any name, no webhook yet ([GitHub Actions failures](#github-actions-failures) adds one), **Repository permissions: Contents: Read and
   write, Pull requests: Read and write** (Metadata: Read is added by GitHub). Nothing else.
2. Install it. Two choices, both safe:
   - *All repositories*: operators then pick repositories themselves in the crew room,
     private ones included, with no GitHub step each time. The fixer still writes only to a repository that has a
     crew agent on it, only for that repository's own alarms and tickets, with a token limited to that
     one repository, and only to `devops-agent/fix-*` branches.
   - *Only select repositories*: the strictest choice. Add each repository here before it
     goes into the crew room; otherwise its fixes stop and your team is asked to
     check the GitHub App.
3. Generate a private key (a `.pem` file) and note the App ID.
4. After the deploy that turns `CODE_FIXES_ENABLED` on, the AWS administrator puts both
   in the secret `<name prefix>-github-fixer`, in the AWS console (*Secrets Manager*,
   that secret, *Retrieve secret value*, *Set secret value*, *Plaintext*):
   ```json
   {"app_id": "123456", "private_key": "-----BEGIN RSA PRIVATE KEY-----\n...\n-----END RSA PRIVATE KEY-----\n"}
   ```
   The key never goes through Terraform, CI or this repository. A fine-grained token
   with the same two permissions also works: `{"token": "github_pat_..."}`.
   Turning `CODE_FIXES_ENABLED` off later deletes this secret at once, so merge or close open
   fixes first, and keep the key if you want to turn it on again.
5. To let fixes merge by themselves, protect the default branch with required checks
   and allow auto-merge in each repository, then set `CODE_FIX_AUTO_MERGE=true`. A fix is squashed when the
   repository allows that, else merged with a merge commit, else rebased. When GitHub refuses one of these, the
   next one is tried. If the branch rule limits the merge methods, it must allow one that the repository allows.

The crew room reads the same secret to list the repositories in **Add a project**.
For that it asks the App for a token that can only read Metadata, never Contents or
pull requests (a token is used as it is), so private repositories are listed and added by name, with no number to
look up. Within five minutes of the key being put in, the crew room uses it. Until then,
and without code fixes, it lists public repositories only and asks for the number of a
private one GitHub cannot show it.

Each repository's Terraform should tag what it deploys `devops-agent-repo=<repository>`
([README](../README.md#whose-alarm-is-it)), or someone has to choose the project of each alarm by
hand in the crew room.

## Upgrades

Nobody edits `VERSION` by hand. `upgrade.yml` opens one pull request for the newest
release, with the notes of every release it skips. It also updates, adds or deletes the
starter files (`Makefile`, `scripts/release.py`, `.gitignore`, `README.md`, the workflows)
that the new release changed, and lists them. A local edit to a file the release left
alone stays as it is:

| Release | Label | What happens |
| --- | --- | --- |
| Patch (`v1.2.3` → `v1.2.4`) | `auto-merge` | Merges itself once `Verify release` passes, which needs a successful plan; the merge deploys it. With `GITHUB_MODE=token` pull requests have no plan, so `Verify release` stays red here: read what changes, press **Disable auto-merge**, remove the `auto-merge` label, wait for the check again and merge |
| Minor or major, it replaces a starter file edited in this repository, there is no `UPGRADE_PR_TOKEN`, Help uses another Claude model (with `ASSISTANT_ENABLED=true` the AWS administrator first runs `make bootstrap ONLY=help-models` on its branch), or auto-merge could not be turned on (`Verify release` is not a required check on `main`: run `make github-setup`) | `needs-review` | The team lead reviews the notes (carries over the edit, or makes the workflow changes the pull request lists at the top) and merges |
| Changes the bootstrap stack (any level) | `needs-bootstrap` | **Never auto-merges.** The pull request says so at the top, and `Verify release` fails until the AWS administrator has run the bootstrap and removed the label |

A newer release closes the older upgrade pull request. Closing one unmerged skips that
release; the next release opens a new one. To roll back, revert the merged upgrade
pull request: the deploy goes back to the previous release.

Repositories created from the v1.0.0 starter only get `VERSION` bumped: their
`scripts/release.py` predates starter updates. Copy the starter files of the next release
over once ([how](START-HERE.md#repositories-made-from-v100)); from then on upgrades keep
them current.

## When the admin must run the bootstrap again

The deploy role can only do what the bootstrap stack allows. When a release adds a new
kind of AWS resource, the bootstrap stack grows too, and the AWS administrator runs step 3
again (same command, safe to repeat; it brings the roles up to date):

```bash
AWS_PROFILE=customer-admin make bootstrap
```

Run it **before** merging the pull request that turns the feature on, or the upgrade pull
request labelled `needs-bootstrap`: check out that pull request's branch (`git fetch && git
checkout <branch>`; if `project.env` is not committed, first `make pull-env`, or in a
repository made from v1.0.0 `gh variable get PROJECT_ENV > project.env`), so the
bootstrap of the new release is applied, then remove the label. Releases that need it say
so in their notes; the release workflow detects any change to the bootstrap stack
(`terraform/bootstrap`, `scripts/bootstrap.sh`, `scripts/lib.sh`, and what
`scripts/config.py` renders for it from the example settings, in every GitHub mode and
with an existing OIDC provider) and the upgrade pull request carries it. So far:

| Feature | Needs a new bootstrap for | Released in |
| --- | --- | --- |
| Crew room | `CREW_ENABLED=true` (DynamoDB table, Cognito sign-in, agent management) | v1.0.0 |
| Full-disk fix | `DISK_REMEDIATION_ENABLED=true` (SSM documents, snapshot and resize of tagged volumes) | v1.0.0 |
| Alarms per project | Finding which repository an alarm belongs to (tag lookups) | v1.1.0 |
| Owner messages in Slack | A Slack channel chosen in the crew room (SNS topics and Amazon Q channel configurations) | v1.1.0 |
| Code fixes | `CODE_FIXES_ENABLED=true` (the secret for the GitHub App key) | v1.1.0 |
| Crew room on CloudFront | `CREW_CDN_ENABLED=true` (a CloudFront distribution tagged `devops-agent-crew=<prefix>`) | v1.1.0 |
| GitHub Actions failures | Crew room on (the webhook secrets the app keeps in Secrets Manager, `<prefix>-crew-*`) | v1.1.0 |
| Tighter permissions | Everyone, once: CI and the agent roles can do less than before | v1.2.0 |
| Switches the bootstrap knows | Changing `DISK_REMEDIATION_ENABLED` or `CREW_CDN_ENABLED`, before that change is merged | v1.2.0 |
| GitHub token mode | Changing `GITHUB_MODE` to or from `token`. When you change to `token`, run the bootstrap **before** that change is merged, so pull requests cannot read the token in the Terraform state. When you change away from `token`, revoke the old token on GitHub first, then run the bootstrap on the branch of that change, re-run its checks and merge. (Without the bootstrap its plan fails with AccessDenied, and `Verify release` with it. Between the two the main agent cannot read GitHub) | v1.0.0 |
| Alarms on Auto Scaling groups | Reading the project tag of an Auto Scaling group. Until the bootstrap is run, such an alarm finds no project unless the alarm itself has the tag; the message says so | v1.2.0 |
| The upgrade to this release | Everyone, once, before the upgrade is merged. The bootstrap learned to set Help and the model per agent up, never deletes GitHub's sign-in entry (the OIDC provider), and shows what AWS says when a sign-in fails. While `ASSISTANT_ENABLED` and `MODEL_CHOICE_ENABLED` are `false` it changes no permission and creates nothing | next release |
| Help in the crew room | `ASSISTANT_ENABLED=true` (the Claude models, a private bucket for files people send, voice), before that change is merged. Turning it off: merge and deploy first, **then** run the bootstrap, which deletes the bucket. Choosing a voice Region later needs nothing | next release |
| Another model for Help | Changing `ASSISTANT_MODEL`, or a release that changes the model you chose (its notes say so): only `make bootstrap ONLY=help-models` | next release |
| Model per agent | `MODEL_CHOICE_ENABLED=true` (calling models on Amazon Bedrock and one read-only role), before that change is merged. Turning it off: merge and deploy first, **then** run the bootstrap. The other `MODEL` settings need nothing | next release |

Cases, channels in Slack and Teams, ServiceNow, Jira, other tools, more AWS accounts, the
daily limit and the pause need nothing new from the bootstrap. Upgrading to v1.2.0 needs it once, for the rows marked v1.2.0.

A customer on a release can only turn on what that release has. Customers upgrading from
v1.0.0 to v1.1.0 run the bootstrap again before merging the upgrade (it is labelled
`needs-bootstrap`).

**Forgot it?** What already runs keeps working: the deploy fails with `AccessDenied`
(for example on `cognito-idp:CreateUserPool` or `ssm:CreateDocument`) while creating the
new feature, which may then be half created. Run the bootstrap, then re-run the failed
deploy job in GitHub Actions; it finishes the rest. The full-disk fix is the exception: the
deploy is green, but no disk is grown (the owner gets "automatic fix failed") until the
bootstrap is run. Help is another: the deploy is green, but Help cannot answer until then. The same goes for the
model per agent: no model can be used until then, and AWS's agent keeps working.

### Bootstrap without GitHub access

The AWS roles trust the exact name GitHub sends for the repository, and newer repositories
have ID numbers in it. `make bootstrap` asks GitHub for it, and stops when `gh` is missing
or not signed in. An administrator without a GitHub account asks someone who can read the
repository to run this (with the real owner and name):

```bash
gh api repos/<owner>/<repo>/actions/oidc/customization/sub --jq .sub_claim_prefix
```

Put the answer in `DEPLOY_GITHUB_OIDC_SUB_PREFIX` in `project.env`; an empty answer means
`repo:<owner>/<repo>`. Then run the bootstrap.

## Checklist

- [ ] Private repository created from the latest starter archive
- [ ] `project.env` filled in, `make config` passes, pull request with it opened
- [ ] `make bootstrap` run by the AWS administrator
- [ ] `make github-setup` run, deploy environment created
- [ ] `UPGRADE_PR_TOKEN` secret added (Contents, Pull requests, Workflows), its expiry noted
- [ ] That pull request merged, first deploy green, `make smoke-test` passed
- [ ] GitHub App installed with Read and write on the chosen repositories
- [ ] Optional features turned on (bootstrap re-run first if the release needs it)
- [ ] Everyone in `ALERT_EMAILS` (and `FIRST_CONTACT_EMAILS` and `OWNER_CONTACTS`) confirmed the subscription e-mail
- [ ] Crew room, **Setup**: all seven steps done, and the alert e-mail tested
- [ ] **Check my alarms** run, and every alarm has a project or is *Not ours*
- [ ] What the agent may do is chosen for each project
- [ ] Other tools, if any: connected with a key that can only read
- [ ] Team shown where cases, messages, reviews and upgrade pull requests appear, and how to
      pause the agent
