# Start here: set up AWS Ops Agent, step by step

This guide takes you from nothing to a working setup, one step at a time. Do the steps
in order and don't skip any. Most steps tell you three things:

- **Do this:** what to type or click.
- **You should see:** how you know it worked.
- **If not:** what to do instead.

Plan about **two hours** for Parts 1 to 10, and half an hour more for Part 11. Much of it
is waiting for things to finish.

> **AWS Ops Agent** was called **AWS DevOps Agent** until December 2026. You still see the
> old name in some places, such as commands and the GitHub app. They are the same thing.

**How to type a command:** copy the grey box, paste it in the Terminal, and press
**Enter**. When a box has several lines, you can paste them all at once. When a command
asks for a password, nothing appears while you type it. That is normal: type it and
press Enter.

---

## What you are building

Your AWS servers and apps send alarms when something goes wrong, like a full disk or a
slow website. With this set up, each alarm goes to an **agent**: an AI program from AWS
that looks into the problem and tries to find the cause. You manage your agents in the
**crew room**, a web page where you put an agent on a project and chat with it.

Every alarm of your systems that goes off becomes a **case** in the crew room. A case ends in one of these ways:

- **Fixed:** a change was made, and the alarm is back to normal.
- **With a person:** your team gets what the agent found and what to do next.
- **Closed:** nobody has to do anything, and the case says why.

Not included: alarms you marked **Not ours**, scaling alarms that AWS makes itself, and the alarms
of this setup.

Your team hears about it in Slack, Microsoft Teams or by e-mail. Tickets from ServiceNow
can become cases too (Part 12). The agent does not phone anyone, so keep the on-call
service you have.

Everything runs in **your own** AWS account and **your own** GitHub organization. The
crew room is a web page on the internet, so your team can open it from anywhere. Only
people you invite can sign in, with a password and a code from their phone.

---

## Part 1. Before you start (5 minutes)

### 1.1 Find the right people

You need two kinds of access. One person can have both.

| Who | Does | When |
| --- | --- | --- |
| **AWS administrator**: someone who can do everything in your AWS account | Parts 4, 6 and 9.1, fixing sign-in problems, and removing everything | Once, and sometimes after an update |
| **GitHub owner**: an owner of your company's GitHub organization | Parts 3, 4, 7 and 8 | Once |
| **Slack administrator**, only if your team uses Slack | A few minutes in Part 11.2 | Once |
| **ServiceNow administrator**, only if you want tickets looked into | Part 12.1 | Once |
| **Atlassian administrator**, only if you want Jira tickets | 10 minutes in Part 12.2 | Once |

If you are not both, book **one hour together** for Parts 4 to 9.1.

### 1.2 Check that you have everything

- [ ] An **AWS account** where your servers and apps run. You need its 12-digit
      number (Part 2.2 shows how to find it).
- [ ] A **region**: the place where AWS runs everything, such as Stockholm
      (`eu-north-1`), Frankfurt (`eu-central-1`) or Ireland (`eu-west-1`). Pick one now
      and use the same one everywhere in this guide. The examples use `eu-north-1`:
      wherever you see it, type your own region instead. AWS Ops Agent isn't in every
      region. In Europe it is in `eu-north-1`, `eu-central-1`, `eu-west-1`, `eu-west-2`
      and `eu-west-3` ([the full list](https://docs.aws.amazon.com/devopsagent/latest/userguide/about-aws-devops-agent-supported-regions.html)).
      Pick the one your alarms are in: alarms in other regions or other AWS accounts are
      not picked up.
- [ ] A **GitHub organization** for your company, on the **Team** or **Enterprise**
      plan. The free plan can't protect private repositories, and the setup needs that.
      Check it on GitHub under your organization's **Settings, Billing and licensing**.
- [ ] A **computer**: a Mac, a Linux computer, or a Windows computer (Part 2 sets up
      Linux inside Windows).
- [ ] The **e-mail addresses** of the people who will use the crew room.
- [ ] An **authenticator app** on your phone, such as Google Authenticator, Microsoft
      Authenticator or 1Password. Install it now: you need it to sign in to the crew
      room.
- [ ] A **budget**: AWS bills about USD 30 for each hour an agent works, so an 8-minute
      investigation is about USD 4 ([AWS prices](https://aws.amazon.com/devops-agent/pricing/)).
      The setup starts at most 20 investigations a day, about USD 80. You can change that
      number (`MAX_INVESTIGATIONS_PER_DAY` in Part 5). Longer investigations cost more, and chats and
      reviews of pull requests are extra. AWS has said that it bills those reviews from
      1 February 2027. Fill in `ALERT_EMAILS` in Part 5 to
      get an e-mail when a month passes the hours set in `project.env`.

---

## Part 2. Install the tools (20 minutes)

Who: **everyone who types commands** in this guide, on their own computer.

You need six small programs: `git`, `gh`, `aws`, `terraform`, `python3` and `make`.
Follow the part for your computer, then check them all at the end.

### 2.0 Only on Windows: set up Linux

**Do this:**

1. Click **Start**, type **PowerShell**, right-click **Windows PowerShell** and choose
   **Run as administrator**.
2. Type `wsl --install` and press Enter. When it is done, restart the computer.
3. After the restart, click **Start**, type **Ubuntu** and open it.
4. It asks for a **user name** and a **password** for Linux. Choose them and write the
   password down: Linux asks for it when you install things.

**You should see:** a line like `ana@PC:~$`. This window is your **Terminal**: type
every command in this guide here. Then follow **On Linux** below.

**If not:** if it says *virtualization is not enabled*, turn on virtualization in the
computer's BIOS settings (search the web for your computer model and "enable
virtualization"), then try again.

### On a Mac

**Do this.** Open the **Terminal** app (press **Cmd+Space**, type *Terminal*, press
Enter). First install Apple's developer tools (they include `git` and `make`):

```bash
xcode-select --install
```

A window pops up: click **Install** and wait until it is done. If it says *already
installed*, that is fine.

Then install [Homebrew](https://brew.sh), the Mac's app installer for the Terminal:

```bash
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
```

It asks for your Mac password (nothing appears while you type it). At the end it shows
**Next steps** with two or three lines that start with `echo` or `eval`. **Copy those
lines from your Terminal and run them.** Then close the Terminal and open a new one.

Check it with `brew --version`. **You should see** `Homebrew` and a
version number. Then install the
rest:

```bash
brew tap hashicorp/tap
brew install gh awscli python hashicorp/tap/terraform
```

(Use `hashicorp/tap/terraform`, not plain `terraform`: the plain one is too old.)

### On Linux (and Windows, in Ubuntu)

**Do this.** Run these four boxes one after the other. Linux asks for your password once.

The basics:

```bash
sudo apt update && sudo apt install -y git make python3 python3-venv unzip curl wget gpg
```

The GitHub CLI (from GitHub, not the older Ubuntu one):

```bash
sudo mkdir -p -m 755 /etc/apt/keyrings \
&& wget -qO- https://cli.github.com/packages/githubcli-archive-keyring.gpg | sudo tee /etc/apt/keyrings/githubcli-archive-keyring.gpg > /dev/null \
&& sudo chmod go+r /etc/apt/keyrings/githubcli-archive-keyring.gpg \
&& echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" | sudo tee /etc/apt/sources.list.d/github-cli.list > /dev/null \
&& sudo apt update && sudo apt install -y gh
```

The AWS CLI (version 2, from AWS):

```bash
cd ~ && curl -fsSL "https://awscli.amazonaws.com/awscli-exe-linux-$(uname -m).zip" -o awscliv2.zip \
&& unzip -q -o awscliv2.zip && sudo ./aws/install --update && rm -rf aws awscliv2.zip
```

Terraform (from HashiCorp):

```bash
wget -qO- https://apt.releases.hashicorp.com/gpg | sudo gpg --dearmor --yes -o /usr/share/keyrings/hashicorp-archive-keyring.gpg \
&& echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/hashicorp-archive-keyring.gpg] https://apt.releases.hashicorp.com $(lsb_release -cs) main" | sudo tee /etc/apt/sources.list.d/hashicorp.list > /dev/null \
&& sudo apt update && sudo apt install -y terraform
```

Don't use `sudo apt install gh awscli` from Ubuntu's own list instead: those versions
are too old and break the setup later.

### Check all six

**Do this.** Run each line and compare the answer:

| Type this | You should see something like | It must be at least |
| --- | --- | --- |
| `git --version` | `git version 2.45.0` | any |
| `gh --version` | `gh version 2.60.0` | 2.50 |
| `aws --version` | `aws-cli/2.30.0` | 2, and new enough for the next line |
| `aws devops-agent help` | a help page about DevOps Agent (press **q** to leave it) | no `Invalid choice` |
| `terraform version` | `Terraform v1.10.0` | 1.10 |
| `python3 --version` | `Python 3.12.0` | 3.10 |
| `make --version` | `GNU Make 3.81` (Mac) or `GNU Make 4.3` (Linux) | any |

**If not:**
- `command not found` or `… is required but not installed`: it isn't installed yet.
  Run its install box again, then close the Terminal and open a new one.
- **A version that is too low**, or `Invalid choice` for `aws devops-agent`: on a Mac,
  `brew upgrade gh awscli terraform python`. On Linux, run that tool's install box again.
  If you once installed it with `sudo apt install gh awscli`, first run
  `sudo apt remove -y gh awscli`, then its install box.
- **Python lower than 3.10 on Ubuntu:** your Ubuntu is too old. On Windows, install a
  newer one with `wsl --install -d Ubuntu-24.04` (in PowerShell) and start again at 2.0,
  step 3.

### 2.1 Sign in to GitHub

**Do this:**

```bash
gh auth login
```

Choose **GitHub.com**, **HTTPS**, **Yes** and **Login with a web browser**. It shows a
code like `ABCD-1234`. Write it down or copy it (in a Linux Terminal, copy with
**Ctrl+Shift+C**: **Ctrl+C** alone stops the command). Press Enter. The browser opens:
type the code, then press **Authorize github**. If the page lists your organization with
a **Grant** button, press **Grant** first (or **Request**: an owner then approves it).

**You should see:** `Logged in as <your-name>`.

**If not:**
- **No browser opened** (common on Windows and Linux): open
  https://github.com/login/device in your browser yourself and type the code.
- **Later, a command says `Could not resolve to a Repository` or `HTTP 404` about your
  organization:** the **Grant** above was skipped. Run `gh auth login` again and press
  **Grant**.

Then tell `git` who you are, once per computer (use your own name and e-mail):

```bash
git config --global user.name "Ana Berg"
git config --global user.email ana@acme.com
```

### 2.2 Sign in to AWS

Ask your AWS administrator for two things: the **start URL** (looks like
`https://acme.awsapps.com/start`) and the **SSO region** (it can differ from the region
in Part 1.2). This works when your company signs in to AWS with IAM Identity Center
(single sign-on). If it doesn't, ask the administrator to set you up a profile called
`customer-admin` another way.

**Do this:**

```bash
aws configure sso
```

It asks eight questions. Answer them like this:

| It asks | You type |
| --- | --- |
| SSO session name | `customer-admin` |
| SSO start URL | the start URL from your administrator |
| SSO region | the SSO region from your administrator |
| SSO registration scopes | nothing, just press Enter |
| *(a browser opens)* | press **Allow access** |
| *(a list of accounts)* | pick the account with your 12-digit number, with the arrow keys and Enter |
| *(a list of roles)* | the AWS administrator picks **AdministratorAccess**. Everyone else picks the role they usually use |
| CLI default client Region | your region from Part 1.2, like `eu-north-1` |
| CLI default output format | nothing, just press Enter |
| Profile name | `customer-admin` |

From now on, the commands in this guide use that profile name.

**If not:** if no browser opens, press **Ctrl+C** and run
`aws configure sso --use-device-code`. It prints an address and a code: open the address
in your browser and type the code.

**Then check it:**

```bash
aws sts get-caller-identity --profile customer-admin
```

**You should see** a short text with `"Account": "123456789012"`, your AWS account
number. Write it down, you need it in Part 5.

**If not:** `Token has expired` means you need to sign in
again with `aws sso login --profile customer-admin`. Do this whenever you see that,
also later on.

---

## Part 3. Make your own repository (10 minutes)

Who: the **GitHub owner**.

Your setup lives in a private GitHub repository of your own. It holds your settings,
and GitHub uses it to install and update everything.

**Do this.** Replace `your-org` with your GitHub organization's name. The first line
goes to your home folder (on Windows, don't work in a folder under `/mnt/c`: it is
slow there). Copy the whole box: it stops by itself at the first line that fails.

```bash
cd ~ &&
gh repo create your-org/devops-agent --private --clone &&
cd devops-agent &&
gh release download --repo Lamo2real/devops-agent --pattern 'devops-agent-starter-*.tar.gz' &&
tar -xzf devops-agent-starter-*.tar.gz --strip-components=1 &&
rm devops-agent-starter-*.tar.gz &&
git add -A &&
git commit -m "Start from the starter" &&
git branch -M main &&
git push -u origin main
```

**You should see:** a line `* [new branch]      main -> main`. On GitHub, your new
repository now has the files `Makefile`, `README.md`, `VERSION` and a `.github` folder.

**If not:**
- `already exists`: the repository name is taken. Pick another name, such as
  `ops-agent`, and use it in three places: in `gh repo create`, in `cd`, and in
  `DEPLOY_GITHUB_REPOSITORY` (Part 5).
- `release not found` or `HTTP 404`: check that `gh auth login` (Part 2.1) worked.

From now on, always run the commands **inside this folder**. When you open a new
Terminal, first type `cd ~/devops-agent`.

**Give the others access.** If the AWS administrator isn't a member of your GitHub
organization, add them: in the repository, **Settings**, **Collaborators and teams**,
**Add people**, with the role **Write**.

---

## Part 4. Connect GitHub to AWS (10 minutes)

Who: the **AWS administrator** and the **GitHub owner** together.

This lets the agents read your code, so they can find the cause of a problem in it.

**Do this:**

1. Open the [AWS console](https://console.aws.amazon.com) and sign in to your account.
2. At the top right, choose your **region** from Part 1.2, for example
   *Europe (Stockholm)*.
3. In the search bar at the top, type **Ops Agent** and open **AWS Ops Agent**.
4. In the menu on the left, choose **Capability providers**, then **GitHub**, then
   **Register**.
5. Fill in the form, from top to bottom:
   - Connection type: **App registration**.
   - **Organization**, and its name exactly as in its GitHub address
     (`github.com/your-org` is `your-org`). For a personal account, choose **User**, and
     also set `GITHUB_OWNER_TYPE=user` in Part 5.
   - Permissions: **Read and write**. The agent needs it to comment on pull requests. It
     never pushes code.
   - Leave the verification as it is (*Browser-based callback*) and press **Submit**.
6. GitHub opens. Sign in, press **Authorize**, choose your organization and install the
   app. Choose **All repositories** (simplest), or **Only select repositories** and pick
   the ones your team works on. With **Only select repositories**, every project you add
   later must also be added here, or its agent can't start.

**You should see:** back in the AWS console, GitHub is listed as **registered**, with
your organization's name.

**If not:**
- **AWS Ops Agent** is not in the search results: check that your region is on the list in
  Part 1.2, and that it is the one chosen at the top right.
- You need to be an owner of the GitHub organization to install the app. Ask the GitHub
  owner to do step 6.
- It shows the wrong organization, or says it failed: remove GitHub under **Capability
  providers** and start again at step 4.
- Not sure if it worked? After Part 10, **Setup** in the crew room looks at the connection
  itself, names what is wrong, and has a message you can send to the GitHub owner.

---

## Part 5. Fill in your settings (15 minutes)

Who: anyone, best the GitHub owner.

**Do this.** Create the settings file:

```bash
make project.env
```

The first time it downloads the product and prints some text. That is normal.

**You should see**, at the end: `created project.env: fill it in, then run make config`.

**If not:**
- `project.env is up to date`: that is fine, you made it before. Go on.
- An `error: GET …` line with `HTTP 401`, `403` or `404`: run `gh auth login` again
  (Part 2.1). Any other `error: GET` line: check your internet connection.

**Open the file.** On a Mac, type `open -e project.env`: it opens in TextEdit. On Linux
or Windows, type `nano project.env`. (In nano, move with the arrow keys. Save with
**Ctrl+O** and Enter, then leave with **Ctrl+X**.)

Every setting has lines above it that explain it, starting with `#`. Change **only
these lines** for now (and maybe `CREATE_GITHUB_OIDC_PROVIDER`, below), and leave
everything else as it is. Write the value right after the `=`, with no spaces and no
quotes:

| Setting | What to write | Example |
| --- | --- | --- |
| `PROJECT_NAME` | A short name. Small letters, numbers and `-` only. Starts with a letter. Together with `ENVIRONMENT` at most 35 characters | `acme-ops` |
| `CUSTOMER_NAME` | Your company's name. Letters, numbers, spaces and `_ . : / = + - @` only | `Acme AB` |
| `AWS_ACCOUNT_ID` | The 12-digit number from Part 2.2 | `123456789012` |
| `AWS_REGION` | Your region from Part 1.2 | `eu-north-1` |
| `ENVIRONMENT` | A short word for this setup, in small letters | `prod` |
| `DEPLOY_GITHUB_REPOSITORY` | Your repository from Part 3, as `org/name` | `acme-ab/devops-agent` |
| `GITHUB_MODE` | `app` | `app` |
| `GITHUB_OWNER` | Your GitHub organization's name | `acme-ab` |
| `GITHUB_REPOS` | **Delete the example names**, so the line reads exactly `GITHUB_REPOS=`. You pick projects in the crew room later | `GITHUB_REPOS=` |
| `ALERT_EMAILS` | Who gets an e-mail when a person has to act, when something in the setup itself breaks, or when a month passes its agent hours. It is also what still reaches you when no Slack or Teams channel works, so don't leave it empty | `ops@acme.com` |
| `CREW_ENABLED` | `true` | `true` |
| `CREW_ADMIN_EMAILS` | The e-mail addresses of everyone who uses the crew room, with a comma between them | `ana@acme.com,li@acme.com` |
| `MAX_INVESTIGATIONS_PER_DAY` | The most investigations in one day. Above it, a person gets the alarm instead. For a trial, `5` is a good number | `20` |
| `CREW_RESERVED_CONCURRENCY` | See **One number to look up**, below | `20` |

**One number to look up.** The crew room's address is public. Without a limit, a flood of
visits could slow down everything else that runs on AWS Lambda in your account. In the
[AWS console](https://console.aws.amazon.com), in your region, open **Lambda**, then
**Dashboard**, and read **Full account concurrency**:

- **120 or more:** write `CREW_RESERVED_CONCURRENCY=20`.
- **Less:** leave it at `0`, or the install fails. Ask AWS for a higher limit (in the
  console: **Service Quotas**, **AWS Lambda**, **Concurrent executions**), and set it to
  `20` later (Part 12 shows how to change a setting).

**Choose these five well: they stay the same after the install.** `PROJECT_NAME`,
`ENVIRONMENT`, `AWS_ACCOUNT_ID`, `AWS_REGION` and `TF_STATE_BUCKET` say where the setup is and
where it keeps its records. Changing one later does not move the setup. The next deploy stops,
or starts a second, empty one.

Save the file and close it.

**One more check, only before the first install.** Type:

```bash
aws iam list-open-id-connect-providers --profile customer-admin
```

If the answer contains `token.actions.githubusercontent.com`, open `project.env` again
and set `CREATE_GITHUB_OIDC_PROVIDER=false`. If it doesn't, leave it as `true`. If you
get `AccessDenied`, or you have no `customer-admin` profile, ask the AWS administrator
to run this one line and tell you the answer.

**Leave this setting alone after Part 6.** After a change from `true` to `false`, the
next Part 6 stops: it would delete GitHub's sign-in entry in AWS, also for other repositories that
use it. Set it back to `true`.

**Then check your settings:**

```bash
make config
```

The first time it takes a minute and prints a lot of text. That is normal.

**You should see**, at the end: `project.env is valid (acme-ops-prod, eu-north-1)`.

**If not:** it says `Configuration error in project.env:` and names each line that is
wrong, like `AWS_ACCOUNT_ID: '12345' has an invalid format (12 digits)`. Fix those
lines and run `make config` again until it says *valid*.

Read the `warning:` lines too. *Still has the value of the example* means that you have not
filled in that setting yet: the file is *valid*, but the install will fail.

**Then save the settings as a pull request:**

```bash
git switch -c settings
git add project.env
git commit -m "Add the settings"
git push -u origin settings
gh pr create --fill
```

**You should see:** a link to the new pull request. Leave it **open**. You merge it in
Part 9.

The file is safe to save in your private repository: it holds no passwords or keys.
`make config` refuses the most common kinds (GitHub and Slack tokens, AWS access keys and
private keys). It does not know every kind, so never put a password in this file.

---

## Part 6. Give the setup its permissions (10 minutes)

Who: the **AWS administrator**. This is the only step that needs full AWS rights.

This creates the **state bucket** (where the setup keeps its records in AWS), and two
limited roles that GitHub uses from now on, so nobody needs AWS passwords for everyday
work. This step is also called the **bootstrap**.

**Not the person who did Part 5?** Do Part 2 first on your own computer (all of it,
`gh auth login` too), then get a copy of the repository:

```bash
cd ~
gh repo clone your-org/devops-agent
cd devops-agent
```

**Did you do Part 3 on this computer?** Then you already have the folder: type `cd ~/devops-agent`
instead of the lines above.

**Do this:**

```bash
git fetch && git switch settings
AWS_PROFILE=customer-admin make bootstrap
```

It takes a few minutes and prints a lot of text. That is normal.

Near the end it lists what it will create and asks
**Do you want to perform these actions? … Enter a value:**. Type `yes` and press Enter.

**You should see**, at the end:

```
Bootstrap done.
  AWS_DEPLOY_ROLE_ARN = arn:aws:iam::123456789012:role/...
  AWS_PLAN_ROLE_ARN   = arn:aws:iam::123456789012:role/...

Next: connect GitHub Actions in your-org/devops-agent:
  make github-setup      (uses the gh CLI; Part 7 of docs/START-HERE.md)
```

**If not:**
- `cannot get credentials for profile` or `Token has expired`: the line that starts with
  *AWS says* gives the reason. Sign in again with
  `aws sso login --profile customer-admin`, then run the command again. Still the same
  after signing in: update the AWS CLI (Part 2).
- `cannot ask GitHub for the OIDC subject format`: `gh` isn't signed in on this computer,
  or can't see the repository. Run `gh auth login`, press **Grant** for your organization
  (Part 2.1), then run the command again. No GitHub account? Set
  `DEPLOY_GITHUB_OIDC_SUB_PREFIX` by hand ([how](ONBOARDING.md#bootstrap-without-github-access)).
- `GitHub answered, but did not say how it names …`: do what the lines below it say.
- `CREATE_GITHUB_OIDC_PROVIDER is false, but this bootstrap made GitHub's sign-in entry`: nothing
  was changed. Set it back to `true` in `project.env`, and run the command again.
- `AccessDenied`: your AWS role isn't an administrator. Ask one to run this part.
- `credentials are for account … but project.env says AWS_ACCOUNT_ID=…`: you are
  signed in to another account. Sign in to the right one, or fix `AWS_ACCOUNT_ID`.
- `project.env not found`: run `git fetch && git switch settings` first.
- `cannot check the state bucket`: the rest of the line is AWS's own answer. Mostly you are
  signed in to another account, or your role isn't an administrator.
- `EntityAlreadyExists` about an OIDC provider: GitHub's sign-in entry is already in this AWS
  account. Set `CREATE_GITHUB_OIDC_PROVIDER=false` in `project.env` on this branch, and run
  the command again.
- **It stopped halfway the first time:** run it again **on the same computer**, and don't delete
  the folder `.release`. Until the end, the records of what was made are only there.

**Running this again after Part 9?** Don't use the `settings` branch, it is old by then. Use
`git switch main && git pull`, then `AWS_PROFILE=customer-admin make bootstrap`. Is it for an open
pull request (an upgrade, or a setting you change)? Use the branch of that pull request instead:
`git fetch && git switch <branch name>`. On the right branch it is safe to run this again at any
time. It only changes what is missing.

---

## Part 7. Connect GitHub Actions (5 minutes)

Who: the **GitHub owner**.

GitHub Actions is the robot in your repository that installs and updates everything.

**Not the person who did Part 5?** Do Part 2 first, then get a copy:
`cd ~ && gh repo clone your-org/devops-agent && cd devops-agent`.
**Did you do Part 3 on this computer?** Then you already have the folder: type `cd ~/devops-agent`
instead of the lines above.

**Do this:**

```bash
git fetch && git switch settings
make github-setup
```

**You should see**, at the end: `GitHub Actions is connected.` On GitHub, your
repository's **Settings, Environments** now shows an environment with the name from
`ENVIRONMENT`.

**If not:**
- `project.env not found`: you aren't on the settings branch. Run `git fetch && git switch settings`.
- `HTTP 403` or `Resource not accessible`: you aren't an owner of the repository. Ask
  the GitHub owner to run it.
- `Upgrade to GitHub Pro or make this repository public`: your organization is on the
  free plan. It needs the **Team** plan (Part 1.2).

---

## Part 8. Let updates arrive on their own (5 minutes)

Who: the **GitHub owner**.

New versions arrive as pull requests in your repository. For them to check and install
themselves, GitHub needs a key, called a **token**.

**Do this:**

1. On GitHub, click your picture at the top right, then **Settings**, **Developer
   settings**, **Personal access tokens**, **Fine-grained tokens**,
   **Generate new token**.
2. **Token name:** `devops-agent upgrades`. **Expiration:** 1 year. Write the date in
   your calendar: the token stops working then.
3. **Resource owner:** your organization. **Repository access:** *Only select
   repositories*, and pick your repository from Part 3.
4. Under **Repository permissions**, set **Contents**, **Pull requests** and
   **Workflows** to **Read and write**.
5. Click **Generate token** and copy it. It is shown only once.
6. In your repository: **Settings**, **Secrets and variables**, **Actions**,
   **New repository secret**. Name: `UPGRADE_PR_TOKEN`. Paste the token. **Add secret**.

**You should see:** `UPGRADE_PR_TOKEN` in the list of repository secrets.

**If not:** if your organization needs approval for tokens, the token shows *Pending*
until an organization owner approves it under the organization's **Settings, Personal
access tokens, Pending requests**.

In a year, the update check fails and opens an issue called **Upgrade check failed**.
Then make a new token the same way and replace the secret.

**Without this token** updates do not install themselves. GitHub can then only open them when
**Allow GitHub Actions to create and approve pull requests** is on, in your repository under
**Settings**, **Actions**, **General**.

---

## Part 9. Install it (20 minutes, mostly waiting)

Who: anyone with access to the repository.

**Do this:**

1. Open the pull request from Part 5 on GitHub (the repository's **Pull requests** tab).
2. It was made before GitHub Actions was connected, so its checks must run again. Click
   **Close pull request**, then **Reopen pull request**.
3. Wait until the checks at the bottom of the pull request show a **green tick**
   (about 5 minutes). **Verify release** is the one that counts. It is green only when the
   settings are right and the plan worked, and GitHub does not let you merge before that.
4. Click **Merge pull request**, then **Confirm merge**.
5. Open the **Actions** tab. Click the **newest deploy** run at the top of the list,
   named like *Merge pull request #1 from your-org/settings*. (An older deploy run from
   Part 3 is also there. It did nothing, because there were no settings yet.) Wait for
   its **green tick** (10 to 15 minutes).

**You should see:** at the top of the finished deploy run, a box called **Deployed**
with the **Crew room** address. **Copy it and send it** (by chat or e-mail) to everyone
in `CREW_ADMIN_EMAILS`: they sign in there.

**If not:**
- **The checks fail (red cross):** click **Details** next to the failed check and read
  the last red lines. Find the message in [When something goes wrong](#when-something-goes-wrong).
- **The deploy run waits** with *Waiting for review*: someone set up approval for the
  environment. Click **Review deployments** and approve it.
- **The deploy fails with `AccessDenied`:** run Part 6 again, then on the failed run
  click **Re-run jobs**, **Re-run failed jobs**.
- **The deploy is red with `Nothing was deployed`:** the line says why. Mostly Part 7 was not
  done, or `DEPLOY_GITHUB_BRANCH` names another branch.
- **The deploy is red with `live check: …`:** everything was installed, but the crew room does
  not answer as it should. Wait 5 minutes and click **Re-run failed jobs**. The same again: the
  AWS administrator looks in CloudWatch, at the log of the function whose name ends in `-crew`.
- **No Deployed box:** the box appears when everything was installed, also on a run that is
  red because of the live check. Look in the run's **Deploy** step instead, for the
  line `crew_url = "https://…"`.

### 9.1 Test it

Who: the **AWS administrator**. It starts one short investigation, which costs about
as much as a coffee.

**Do this:**

```bash
git switch main && git pull
AWS_PROFILE=customer-admin make smoke-test
```

This sets off a test alarm once, and checks that an agent starts looking into it.

**You should see:** a list of `[PASS]` lines, ending with `RESULT: PASS`.

**If not:** a `[FAIL]` line says what didn't work. Wait 5 minutes and run it once more:
right after the first install, AWS can need a moment. An `error:` line says what is
missing, like an install that has not finished.

**What it does not test:** the test alarm goes to the main agent. It makes no case, is not on
the **Alarms** page, and sends nothing to Slack, Teams or e-mail. Parts 11.1 and 11.2 test
those. To try the whole way, let a harmless alarm of a real project go off, and look for it under
**Cases**.

### 9.2 Confirm the e-mails

Who: everyone in `ALERT_EMAILS`, and with the full-disk fix (Part 12) everyone in
`FIRST_CONTACT_EMAILS` and `OWNER_CONTACTS`.

**Do this:** find the e-mail from **AWS Notifications** and click
**Confirm subscription** in it. Without that, you get no alerts.

**You should see:** a page that says *Subscription confirmed!*.

**If not:** look in the spam folder. Still nothing: the AWS administrator opens the
**SNS** page in the AWS console, **Subscriptions**, selects the one that says *Pending
confirmation*, and clicks **Request confirmation**.

---

## Part 10. Sign in to the crew room (5 minutes per person)

Who: **everyone** in `CREW_ADMIN_EMAILS`.

Before you start, have the authenticator app on your phone (Part 1.2). This sign-in has
to be finished within 15 minutes.

**Do this:**

1. Find the e-mail **Your crew room account**. It has your user name and a
   **temporary password**. It is valid for 7 days.
2. Open the crew room address. The person who did Part 9 sends it to you.
3. Press **Get started**. Type your e-mail address and the temporary password, and press
   **Sign in**.
4. Choose your own password. It needs at least 12 characters, with a capital letter, a small
   letter and a number. Press **Save password**.
5. The page shows a square picture (a QR code). Open your authenticator app, tap
   **+** or **Add**, and scan the picture. (On the phone itself? Press **Can't scan? Type a
   code instead**. There is also a link that opens the authenticator app.) Did you scan a picture
   before? Delete that entry first: only the newest one works.
6. Type the 6-digit code from the app and press **Finish setting up**.

**You should see:** the crew room, with **Your agents** and your projects.

**Good to know:** a sign-in lasts at most 7 days, and ends when you close the last tab of the
crew room. (The [downloaded app](#get-the-app-optional) keeps it until you sign out.) The code always comes from the app on your phone, never by text message or e-mail.
**Getting a new phone?** Move the entry to it in the authenticator app before you wipe the old one.

**If not:** find the message in [Sign-in problems](#sign-in-problems).

### Get the app (optional)

The crew room can have its own icon and window. Press **Get the app**: on a computer it is
next to **History** at the top, on a phone it is under the row with **Agents** and **Cases**.
It shows the steps for the device you are on. **Other devices** has the steps for the others,
and a picture that a phone's camera opens.

| Device | The shortest way |
| --- | --- |
| **iPhone** | In Safari, tap the sign at the bottom of the screen (three lines or three dots), then **Share**, then **Add to Home Screen**. Leave **Open as Web App** on, tap **Add**. **Share** already there? Tap it |
| **iPad** | In Safari: **Share**, **View More** (three dots on an older iPad), **Add to Home Screen**. Leave **Open as Web App** on, tap **Add** |
| **Android** | Press **Install**. No such button? In Chrome: the three dots, **Install and create shortcut**, **Install** |
| **Mac, Windows, Linux** | Download the app and open the file. Or install it from your browser: nothing to download, and no extra questions |

On a phone every step has a picture of what to tap. If you opened the crew room from Slack, Teams or
a mail on an iPhone, it first sends you to Safari.

**Get the app goes away** once the app is on the phone. An iPhone does not tell us, so press **Yes, it
is there** under the steps. Removed the app, or pressed it by mistake? Press **Not there any more?** at
the end of **Setup**. On a computer, **Yes, it is there** shows only after that.

An app from the home screen or from your browser forgets your sign-in when you close it. You sign
in again the next time.

**The app you download keeps you signed in**, for at most 7 days, also after you close it. On a
computer that others use too, press **Sign out** before you close it. **Change address** in its menu
signs you out as well. To make the text larger, use **Larger text** in its menu.

**Sounds:** every press makes a soft tap, and something that does not work makes a low double buzz.
To turn all sounds off or on, press the loudspeaker at the top. The browser or app remembers it.

**If you download it:** the app has no paid certificate from Apple or Microsoft yet, so your
computer asks you to confirm it, once:

- **Mac:** drag Crew Room into Applications and open it. In the message press **Done**, not
  *Move to Trash*. Then open **System Settings**, **Privacy & Security**, scroll down to
  Security, press **Open Anyway**, confirm, and type the password of your Mac. The button is
  there for about an hour after you tried to open the app.
- **Windows:** if Edge holds the file back, choose **Keep**, **Show more**, **Keep anyway**.
  If you see *Windows protected your PC*, press **More info**, then **Run anyway**.
- **Linux:** open the `.deb` file and press **Install** (Ubuntu, Debian). For another Linux,
  take the `.AppImage` file and turn on **Executable as Program** in its **Properties**. The
  `.AppImage` does not update itself: download it again every few months to stay safe, or
  install from your browser instead.

The first time, the app asks for the address of your crew room. **Get the app** shows it with
a **Copy** button.

**You should see:** the crew room in its own window. The button **Get the app** is gone there.

**If not:** see [The app](#the-app).

---

## Part 11. Put your first agent to work (10 minutes)

Who: anyone who can sign in to the crew room. **Setup** says at each step when somebody else
has to help, and has a message to copy for them.

In the menu, open **Setup**. It is one path of seven steps. The step to do now is open, with
one orange button. Steps that are done have a green tick and what proves it. You can stop at
any time: the next time, also for a colleague, it goes on where you left. Until the path is done,
the page **Agents** says *Setup is not finished yet* and leads there.

| Step | What you press | It is done when |
| --- | --- | --- |
| 1. **Your AWS account** | Nothing | You are signed in |
| 2. **GitHub** | **Open AWS to connect GitHub**, when Part 4 isn't done yet. Then **Look again** | It says *Connected to* and your organization |
| 3. **Your first project** | **Choose a project**, then **Add** next to it. A project is one of your GitHub repositories. Private projects are only listed with [code fixes](ONBOARDING.md#code-fixes) set up, and archived ones never are: type the name exactly as on GitHub, capital letters too | The project's name is there |
| 4. **Your first agent** | **Choose its name**. Everything is filled in. Change the name if you like (the letters a to z, numbers, spaces, `-` and `_`, up to 24 characters. Letters such as å, ä, ö and é do not work), and press **Start agent**. It takes a minute or two | The agent works on the project |
| 5. **Where your team hears it** | **Slack**, **Microsoft Teams** or **E-mail** ([Part 11.2](#112-choose-where-your-team-hears-about-alarms-10-minutes)) | Somebody pressed **Yes, it arrived** |
| 6. **Your alarms** | **Check my alarms** ([Part 11.3](#113-give-every-alarm-a-project-15-minutes)) | The check has finished |
| 7. **Try it** | **Start a test case** | The agent has answered, and its message, marked *Test*, went where somebody confirmed that a test arrived |

The test case is a made-up alarm. It counts as one investigation of the day, and nobody has
to act on it. It shows that the way from a case to your team works. That AWS sends us your
real alarms is a different thing: the finished step says when the last real one was seen. After a
test that worked, you can start another one 10 minutes later. One that failed can be tried again at once.

Under the path is **Optional, whenever you like**: ServiceNow tickets, Jira tickets, other
tools, more AWS accounts and fixes as pull requests ([Part 12](#part-12-extras-only-what-you-need)).
Press **Show** to see them. **Skip for now** puts one away until you press **Set up**. One that
waits for an admin stays in sight.

**You should see:** *You are ready. The rest is optional.* From then on, **Setup** shows cards
with **What is connected**. A card with an orange edge needs a look. It comes first, says
what is wrong, and has one button. When somebody else has to help, the button copies a message for
them. A second one, like **Show the steps**, leads to the place. To add something, press the button on its card, like
**Add a project** or **Add another**. You connect an AWS account, a channel or a tool once here,
and then choose on each agent which ones it uses. Press a channel or an agent to open it. **Go through the
steps again** shows the path once more.

**If not:**
- **GitHub is connected, but to another account**, or **with a token**. The step says so. Press
  **Copy a message for them** and send it to your admin.
- *AWS cannot see … on GitHub*: the GitHub owner adds the project to the AWS app. The step has
  the message for them. Then press **Try again**. After Setup is finished, that button is on the agent:
  on the card **Agents**, press **Open** with the agent's name.
- The agent says *… couldn't be started or changed*, or shows **Needs a hand**: see
  [In the crew room](#in-the-crew-room).
- *We could not reach your team* at the last step: send a test message under **Where your team
  hears it**, then press **Try again**.
- *Nobody has said that messages arrive where it went* at the last step: send a test message where
  the step says, and answer **Yes, it arrived**. The step is then done by itself.

**Talk to your agent.** On the page **Agents**, press the agent and open **Chat**. Ask
something, like *"What happened in the last 24 hours?"*. Everyone shares one chat with each agent,
and each line of a colleague has their name. **New conversation** clears the chat for everybody, so
the page asks first. One message at a time, text only, up to 8,000 characters. An answer can take up
to 15 minutes. Lines are kept for 30 days. An agent only looks and answers: it cannot carry
out a change you ask for, and a question makes no case. Chatting counts as agent hours. Never type
a password or personal details in a chat.

**More agents and projects.** On the page **Agents**, press **Add a project** and **Add an
agent**. Drag the agent onto the project card. (On a phone or tablet, or without a mouse: tap
or click the agent, then press **Send <agent> here** on the project.) Every agent needs its own
name. Under **What it does** are the playbooks, the jobs the agent knows. A new agent already has
the recommended ones. **Use recommended** picks them again.
Each playbook says what it lets the agent do: **Looks only**, **Suggests changes** (for a
person to approve), or **Fixes automatically** (an automatic fix runs on its own). Then press
**Start agent**.

**Changes you haven't saved** stay with the agent while you look at something else, and
its card says **Unsaved**. Press **Save changes** to keep them, or **Discard** to drop
them. Reloading the page or signing out drops them too.

**Your own playbooks:** under **What it does**, press **Add your own playbook**. Write
when to use it, what to check, and who to tell. **What the agent reads** shows the
exact text the agent gets. After you change a playbook, press **Save changes** on each agent that
uses it.

**Also under What it does:** **Special instructions** are for things only this agent should keep in
mind. **Check every change** lets the agent review the pull requests of its project (AWS does it by
itself on private projects only). Turn it off there to stop those reviews. A new agent starts with
what `GITHUB_CODE_REVIEW` in `project.env` says; agents that exist keep their own choice.

The rest of this part makes sure that every alarm reaches the right agent, and that a
person hears about it. The menu at the top of the crew room has five pages: **Agents**,
**Cases**, **Alarms**, **Setup** and **History**.

### 11.1 Test the alert e-mail (2 minutes)

Who: anyone who can sign in, together with someone in `ALERT_EMAILS`.

The alert e-mail is what still reaches you when a Slack or Teams channel stops working.

**Do this:**

1. In the menu, open **Setup**. During the first steps, press **E-mail** at **Where your team
   hears it**. Later, press **For every project** on the card **Channels** and look under **E-mail**.
2. Press **Send a test**, or later **Send a test e-mail**.
3. Look in the mailbox. It can take a minute. Then answer the question **Did it arrive?**.

**You should see:** *Works* next to **E-mail**, in the window that **For every project** opens.

**If not:**
- **No address for alerts yet**, or later **No address yet**: `ALERT_EMAILS` is empty. Fill it in (Part 12 shows how to change
  a setting), then do Part 9.2.
- **Nothing came:** the crew room lists the usual causes. Most often nobody confirmed the
  subscription yet (Part 9.2), or the message is in the spam folder.

### 11.2 Choose where your team hears about alarms (10 minutes)

Who: anyone who can sign in to the crew room.

You connect a channel once, in **Setup**. Then you choose who uses it. You can connect up to 50
channels: Slack, Microsoft Teams, or both.

- **For every project:** these channels get everything about projects without a channel of their
  own, and alarms without a project. The first channel you connect is one of them.
- **A project's own channels** get the messages about that project. A project can have up to 10,
  and each of them gets every message.

The first channel is step 5 of **Setup**, **Where your team hears it**. Without any channel,
everything goes to the alert e-mail.

#### Connect Slack

Press **Slack** in **Setup**. It takes you through four small steps:

1. **Connect Slack to AWS, once.** Who: the **AWS administrator** and the **Slack
   administrator** together. Press **Open Amazon Q in AWS**. Under **Configure a chat client**,
   choose **Slack**, then **Configure**. Slack opens: check that it shows your workspace, and
   press **Allow**. AWS then shows a **workspace ID** that starts with `T`. Copy it, paste it at
   **Workspace ID** and press **Next**. Is this somebody else's work? Press **Copy a message for them**. Was it done before? Press **It is
   already connected**.
2. **Invite Amazon Q to the channel.** In Slack, open the channel and type
   `/invite @Amazon Q`.
3. **Paste the channel's link.** In Slack, right-click the channel, then **Copy**, then **Copy
   link**. Every link that Slack gives works, and so does the channel ID. Type what your team
   calls the channel, like `#shop-oncall`. Did you leave the workspace ID empty in step 1, and the
   link doesn't name the workspace? Then the page asks for it here. Press **Send a test message**.
4. **Did it arrive?** Answer **Yes, it arrived** or **No**. After **No** the page lists what
   usually stops it. **Paste another link** puts another channel in the place of this one, and also lets you correct
   the workspace ID. **Do not use this channel** takes it away again, for example to use e-mail instead.
   Does a project use the channel? The page names it, and the channel is taken off there too.

Then the page asks who Slack should tag when a person is needed. Without a name, no phone
rings. In Slack, open the person's profile, press **⋮**, then **Copy member ID**.

Nothing has to be set in `project.env`, and no Slack password or key is stored anywhere: AWS
posts the messages. One crew room works with one Slack workspace. A direct message can't be the
channel, and answers typed in Slack are not read.

**Is there already a channel that nobody confirmed, or one where the last message failed?** Then **Slack** or **Microsoft Teams** opens that one,
or asks **Which channel?** when there are more. Press **Connect another channel** for a new one. The
others stay as they are. A new channel is for every project when no other one works.

**E-mail instead of a channel?** While a channel for every project is saved, messages go there and not by e-mail,
also when nobody can read them there. So when you confirm the e-mail and the channel was never
confirmed, or does not work any more, the page asks if you want to stop using that channel. A project that
chose the channel itself keeps it.

**The agent's own findings** can also come in the channel. That is a second app from AWS, so it
is optional. The channel's window has the steps under **Let the agent post its findings here**.
AWS then posts a message in the channel. Check that it shows your own AWS account number before
anyone presses **Authorize**.

#### Microsoft Teams: choose a channel (Preview)

*Preview: built from Microsoft's documentation, and not yet proven in a real company's
Teams. Keep the alert e-mail on.* Teams needs no setting in `project.env`.

1. In Teams, open the channel's **…** menu and choose **Workflows**.
2. Pick **Send webhook alerts to a channel** and press **Save**.
3. Copy the link it shows.
4. In the crew room, open **Setup** and press **Microsoft Teams**. The same steps are there, one
   at a time. Paste the link, and type what your team calls the channel.
5. Press **Send a test message**. Answer **Did it arrive?**.
6. In Teams, add a colleague as **co-owner** of the workflow. Otherwise it stops when the
   person who made it leaves the company.

The link works like a password. Anyone who has it can post in the channel. Don't share it.
The crew room stores it in AWS and never shows it again.

#### Add another channel

1. Open **Setup**. On the card **Channels**, press **Add another**, and pick **Slack** or
   **Microsoft Teams**.
2. Follow the same small steps. Send the test message, and answer **Did it arrive?**.
3. Press **Choose who uses it**, and tick the channel on the agents whose news should go there.

#### Choose who uses a channel

- **For one project:** open **Agents**, press the agent, and look at **What it can see and who
  hears it**. Tick its channels, press **Tag someone** if a phone should ring, and press **Save
  changes**. A project without an agent has the button **Choose** or **Change** on its card.
- **For every project:** on the card **Channels**, press **For every project**, tick the
  channels and press **Save**.

**You should see:** the channel on the project's card. *As for every project* there means that
the project has no channel of its own.

#### Change or remove a channel

Press the channel on the card **Channels**. It shows who uses it and when a message was last sent
there. The buttons are **Send a test**, **Tag someone** (Slack), **Rename**, **Use another
link** (Teams) and **Remove**. **Remove** first says who loses the channel. A project that had no
other one then uses the channels for every project, and without any of those, the alert e-mail.
Is no alert e-mail set or confirmed either? Then **Setup** says that nobody hears it.

**It says that the channel is not fully removed?** An agent was busy, or AWS did not answer. The channel stays
in the list. Press **Remove** again in a moment.

**If not:**
- *This is not a Slack channel*: copy the link of the channel, not of the workspace or a file.
- *This channel is in another Slack workspace*: one crew room works with one workspace.
- **Nothing came in Slack:** `@Amazon Q` isn't in the channel, the link is of another channel,
  or Slack isn't connected to AWS yet.
- *This is an old Teams link*: the link comes from an older kind of Teams connection. Make
  a new one with the steps above.
- **Nothing came in Teams:** open **Workflows** in Teams and check that the workflow is
  turned on. If it was deleted, make a new one and press **Use another link**.

**Which messages come by e-mail?** Everything a person has to act on is also sent to
`ALERT_EMAILS`. Once a channel for every project is confirmed, you can turn that off under **For
every project**, with **Always e-mail what needs a person**. It turns itself on again when none of those channels is confirmed any more. When a project's channel fails three
times, the message also goes to the channels for every project that the project does not already
use. When one of those fails three times, and no other one got the message, it goes to
`ALERT_EMAILS`. The other channels are not held up.

**A channel or the alert e-mail stops working?** When a message could not be sent, the card
**Channels** on the **Setup** page comes first and shows why. Press **Fix this**, send a new
test message, and answer that it arrived.

**Good to know:**
- *Sent* means that AWS or Teams accepted the message. Only the question **Did it arrive?** proves
  that people see it, so test again after you change something in Slack or Teams.
- The agent does not read answers in Slack, Teams or e-mail. Use the buttons on the case.
- The channel has to be a channel. A direct message or a user group in Slack does not work, and in
  Teams nobody is tagged.

### 11.3 Give every alarm a project (15 minutes)

Who: whoever knows which alarm belongs to which project.

An alarm goes to the agent of the project it belongs to. The crew room finds the project
with a **tag**: a small label in AWS. The tag is called `devops-agent-repo`, and its value
is the repository's name without the organization, for example
`devops-agent-repo=orders-service`. It can be on the alarm itself, or on what the alarm
watches, like a server or a database.

We can tell what most alarms watch ([the list](../README.md#whose-alarm-is-it)). For anything else,
such as a REST API in API Gateway, put the tag on the alarm itself.

**Do this:**

1. In the crew room, open **Alarms** and press **Check my alarms**. It takes a few minutes.
   You can leave the page. Press it again after you changed tags in AWS.
2. Read the result, like *8 of 12 alarms have a project.* It can add *3 more are left alone*:
   alarms that are not ours, or that AWS made for scaling.
3. Go through the list **Needs a project**. For each alarm, choose the project next to
   **Belongs to** and press **Save**. Is nobody in your team responsible for it? Press
   **Not ours**: the agent leaves it alone from then on, and the full-disk fix does too.
   **Undo** takes either choice back. If you undo **Not ours** while the alarm is on, it gets a
   case again.

**You should see:** *Every alarm we know has its place*. That means each alarm has a project. Does
the page say *… belong to a project without an agent at work*? Nobody looks at those alarms as a
project's own yet: start an agent for the projects it names, on the **Agents** page.

**Placed by your team** lists the alarms that somebody gave a project here. **Not ours** also holds
alarms with the ignore tag, scaling alarms that AWS makes itself, and the alarms of this setup.
Those have no **Undo**.

Did the alarm already go off? Its case then says *It belongs to … now*. Press **Investigate
again** there to have it looked at. Or press **Investigate now** on the alarm's card.

**Better for the long run: put the tag in your code.** A choice in the crew room is lost
when the alarm is deleted and made again under another name. A tag in Terraform stays.
Each alarm in the list has **Or add a tag in your code**, with the tag to copy. To tag
everything a project deploys at once:

```hcl
provider "aws" {
  default_tags { tags = { "devops-agent-repo" = "orders-service" } }
}
```

Terraform doesn't put these default tags on Auto Scaling groups
(`aws_autoscaling_group`). Add a `tag` block with `propagate_at_launch = true` there, or tag
the alarm.

No Terraform? Add the tag in the AWS console: **CloudWatch**, **Alarms**, open the alarm,
**Tags**, **Manage tags**, **Add new tag**.

Should the agent never look at an alarm? Press **Not ours**, or give the alarm the tag
`devops-agent-ignore=true`. Nobody hears about it any more, also when it is about a full disk.

An alarm that is muted in CloudWatch waits: the agent looks 3 minutes after the mute ends, if the
alarm is still on. One that is held back by another alarm waits 5 minutes. The crew room itself has
no mute for a time.

**If not:**
- **It names a project that is not in the crew room:** add the project (Part 11, step 1), or
  correct the spelling of the tag. Upper and lower case count.
- **It seems to belong to more than one project:** the things it watches have different tags.
  Put the tag on the alarm itself, or choose the project here.
- *Your team gave it to …, which is not in the crew room any more*: the project was removed.
  Choose another project, or add that one again.
- **An alarm is not in the list:** the check reads the alarms in your main AWS account and this
  region only. An alarm of another account you connected (Part 12.4) comes in when it goes off.

**What happens to an alarm without a project?** It is not lost. Your team gets a message
that says so, at most once a day for the same alarm. After ten such alarms in a day, one
message says that there are more, and the crew room shows them all. When the alarm's name
starts with `symptom-`, the main agent looks into it anyway. The main agent works for the
whole setup, not for one project. It never looks into an alarm of another account.

### 11.4 Decide what the agent may do (2 minutes for each project)

Who: the person who is responsible for the project.

**Do this:** the project's card shows what the agent may do now, for example **Look and tell
only**. Press **Change** next to it, pick one, and press **Save**:

| Choice | What it means |
| --- | --- |
| **Look and tell only** | It finds out what is wrong and tells your team. Nothing is changed, also not a full disk |
| **Suggest a fix** | When it knows a safe fix, it opens a pull request. A person checks and merges it |
| **Fix by itself after your checks pass** | The same, but the pull request merges by itself once the project's checks on GitHub pass. A fix for a ticket always waits for a person, and so does a fix for an alarm that is handled together with a ticket the agent looked into |

Next to a choice it can say *Your admin has not turned this on.* The second needs
`CODE_FIXES_ENABLED=true` and the third also `CODE_FIX_AUTO_MERGE=true` ([Code
fixes](ONBOARDING.md#code-fixes)). Start with one of the first two. When you choose nothing,
the agent may do what `project.env` allows. **With `CODE_FIX_AUTO_MERGE=true` that means that fixes
merge by themselves on every project where nobody chose less.** So choose for each project first.
The card can say **Look and tell only** before anybody saved it. Then a full disk with the tag is
still made bigger, and the card says so: press **Change** and **Save** to stop that too.

Fixes that merge by themselves need two things on GitHub, in each project: a protected default
branch with required checks, and **Allow auto-merge** in its settings. If the rule for that branch limits
how to merge, it must allow a way that the repository allows too.

A "safe fix" is a short list of settings that are made bigger, like a disk, memory or a
timeout ([the list](ONBOARDING.md#code-fixes)). For everything else, such as a mistake in
the code, a person gets the steps. The agent makes at most two fixes for the same alarm or ticket in
a week. After that a person gets the case, also after **Investigate again**.

### 11.5 Read a case

Who: everyone in the team.

Open **Cases**. Each alarm that goes off has one line there, and each case is in one of
four states:

| State | What it means | What you do |
| --- | --- | --- |
| **Working on it** | The agent is looking, or a fix is going live | Nothing |
| **Waiting for you** | A person has to act, or a fix is ready to check | Open it. For a fix, press **Review the fix** and merge it on GitHub. Otherwise follow **What to do next** |
| **Fixed** | A change was made and the alarm is back to normal | Check that your own pipeline finished. Does the case show **What to do next**? Do that too, for example set the new disk size in Terraform |
| **Closed** | Nobody has to act. The case says why | Nothing |

**Finished** holds the cases that are Fixed or Closed. There is no search. *Sent to Slack* means
that AWS took the message. Only a person can say that it arrived.

The buttons on a case that a person has to handle:

- **I've got it** stops the reminder and shows your team that you are on it. If the alarm goes off
  again within a day, it stays in this case.
- **Take it over** appears when a colleague has the case. It is yours from then on.
- **Done** closes the case. When a colleague has it, you are asked first. If the alarm is still on,
  you hear nothing until it was normal and goes off again. The facts next to the case say if the alarm
  is back to normal. If its fix was closed on GitHub and somebody opens it again later, this case does
  not follow it any more.
- **Investigate again** starts a new investigation. It counts for the daily limit. When it
  cannot start or finds nothing, or when AWS skips it, the case shows what was found before.
- **Choose its project** appears when the crew room doesn't know whose alarm or ticket it is.
  For an alarm it opens **Alarms**, for a ticket the ServiceNow page.

A case with a fix that waits has only **Review the fix**. After a week, or when we can no longer see
the fix on GitHub, it has the other buttons too. When the fix was closed on GitHub, **Open the fix**
leads to it. Merge the fix on GitHub, or close it there if
you don't want it. The case follows within about 15 minutes. For merging you need rights on the
project on GitHub, and the link to the investigation needs your own access to AWS.

**Which cases close by themselves?** When the alarm is back to normal, a case closes if nobody had
looked into it or nothing was found. A case with findings, or with a decision for you, stays until
somebody presses **Done**. When you repaired something by hand, press **Done** too: the case is then
**Closed**. **Fixed** is only for changes the agent made.

**Several alarms at once** can be one problem. From the third alarm of a project within 5 minutes,
they are handled together with the first case, and the others point to it.

A link in a message opens its case. It opens directly when the crew room is open and signed in
in another tab of the same browser. Otherwise you sign in first. Signing out in one tab also
signs out the tabs that share its sign-in.

**How long things take.** The first message, *We're on it*, normally comes within a few
minutes. When an investigation takes longer than 45 minutes your team hears that the agent is
still looking. After 2 hours a person gets the case. When nobody presses **I've got it**
within 30 minutes, one reminder is sent. After that it stays in the list, in silence.

**A case can close by itself** when its alarm is back to normal and the agent did not find
anything: it was paused, the daily limit was reached, it could not start, or it had no project or
agent. A case with findings stays until a person presses **Done**.

Cases are kept for 90 days after their last change.

---

## Part 12. Extras (only what you need)

Each extra is optional. Do them in any order, at any time later.

| Extra | What it does | How |
| --- | --- | --- |
| **ServiceNow tickets** (Preview) | The agent looks into new tickets of the groups you choose | Part 12.1, below |
| **Jira tickets** (Preview) | You get a Jira ticket when a person has to act | Part 12.2, below |
| **Other tools** (Preview) | Agents can also read your docs, your monitoring or your tickets, through a tool server (MCP) that takes a key | Part 12.3, below |
| **More AWS accounts** (Preview) | Alarms of your other AWS accounts become cases too, and the agents you choose can look there | Part 12.4, below |
| **Help** | People ask how this app works, or what an error means, and Claude answers from this guide | Part 12.5, below |
| **A model for each agent** | You choose which model an agent chats and writes fixes with, like one from Anthropic, OpenAI, Amazon or Mistral AI. AWS's agent still investigates | Part 12.6, below |
| **Failed GitHub Actions runs** | A failed build or deploy goes to the project's agent, which finds out why | [GitHub Actions failures](ONBOARDING.md#github-actions-failures) |
| **Code fixes** | The agent opens a pull request that fixes the cause, like a bigger disk, for a person to merge | [Code fixes](ONBOARDING.md#code-fixes) |
| **Full-disk fix** | A full disk is made bigger on its own, after a snapshot | Set `DISK_REMEDIATION_ENABLED=true` and `FIRST_CONTACT_EMAILS` (see the lines in `project.env`). Tag each volume that may grow `devops-agent-disk-auto-grow=true`. You make the alarm yourself, and its name must start with one of your `ALARM_NAME_PREFIXES`. [Full disks](../README.md#full-disks-fixed-or-escalated) has the alarm, what the server needs, how far a disk may grow, and what to change in Terraform afterwards. Each time a snapshot is kept, which costs money: delete the old ones |

**Before you merge an extra**, look it up in
[this table](ONBOARDING.md#when-the-admin-must-run-the-bootstrap-again). The full-disk fix,
Help and a model for each agent always need Part 6 run again first, on the branch with the change. The others need it only
when Part 6 was last run with an older version than the table says.

If a button or setting in this guide isn't in your crew room yet, your version is
older: it arrives with the next update (Part 13).

**To change any setting:** make a branch, edit `project.env`, run `make config`, open a
pull request, wait for the green tick, and merge. Merging installs the change.

**Who is "your admin"?** The crew room says this when a setting in `project.env` has to change. It
means anyone who may merge to `main` in this repository. Only when it says *AWS administrator* does
it mean the person who did Part 6.

```bash
git switch main && git pull
git switch -c change-settings
```

Now edit `project.env` as in Part 5 (`open -e project.env` or `nano project.env`), then:

```bash
make config
git commit -am "Change the settings" && git push -u origin change-settings
gh pr create --fill
```

Is the setting not in your file? Then your file is from an older version. Add it as a new line at the
end, like `SERVICENOW_MODE=read`. After `make config`, the file `.release/project.env.example`
explains every setting.

Next time, use another branch name than `change-settings`, like `change-settings-2`.

### 12.1 ServiceNow tickets (Preview)

*Preview: tested against a copy of ServiceNow's interface that we made ourselves, not yet
against a real company's ServiceNow. Start with a test instance of ServiceNow and one group.*

The agent reads new tickets (incidents) of the groups you choose, looks into them, and tells
your team what it found. **A person always closes the ticket.** The agent never changes its
state and never writes a comment the person who opened the ticket can see.

Do these four steps in order.

#### Step 1. Turn it on

Who: anyone who can change `project.env`.

Set `SERVICENOW_MODE` and merge the change, as described above:

| Value | What it does |
| --- | --- |
| `off` | ServiceNow is not used |
| `read` | Tickets are read and looked into. Nothing is ever written to ServiceNow |
| `notes` | The same, and what was found is added to the ticket as a **work note**. Work notes are for the people who work on the ticket |

**This works for incidents only,** not for change requests, service requests or problems.

**Start with `read`.** Change it to `notes` when you trust the answers.

**You should see:** in the crew room, **Setup** has **ServiceNow**, with a button to connect it.

#### Step 2. Make a sign-in for the agent

Who: the **ServiceNow administrator**. The names of the menus differ a little between
versions of ServiceNow.

1. **Make a user** only for this, such as `ops.agent`. It needs to be active. Nobody signs in
   with it by hand.
2. **Let it read** these tables and fields. Try the role `sn_incident_read` first:
   - `incident`: `sys_id`, `number`, `short_description`, `description`, `priority`, `state`,
     `active`, `assignment_group`, `cmdb_ci`, `business_service`, `sys_created_on`,
     `sys_updated_on` and `sys_mod_count`
   - `sys_user_group`: the names of the groups
   - `cmdb_ci_service` and `cmdb_ci`: the names of services and configuration items
3. **Only for `notes`:** let it also write `work_notes` on `incident`, and best read them too.
   Try the role `sn_incident_write`. With reading, the agent can check that its note is there.
4. **Allow this kind of sign-in.** Set the system property
   `glide.oauth.inbound.client.credential.grant_type.enabled` to `true`. (Type
   `sys_properties.list` in the menu's search box to see the properties.) If it doesn't exist,
   make it, with the type *true | false*.
5. **Make the integration.** Open the list of OAuth integrations (in many versions: **System
   OAuth**, **Application Registry**, **New**) and choose **OAuth - Client credentials
   grant**. Choose the user from step 1 as its **OAuth application user**. If it asks for a
   scope, it needs the Table API.
6. Give the crew room operator three things: the address, like
   `https://acme.service-now.com`, the **client ID** and the **client secret**. The secret is
   a password. Use your password manager, not a chat or an e-mail.

Does your ServiceNow only let in certain network addresses? The agent calls from AWS and has
no fixed address, so that rule has to let this sign-in through.

#### Step 3. Connect it in the crew room

Who: anyone who can sign in to the crew room.

1. Open **Setup** and press **Set up** on the card **ServiceNow**. (Still on the seven steps?
   Press **Show** at **Optional, whenever you like**, then **ServiceNow tickets** and **Connect ServiceNow**.)
2. **Sign in:** fill in **Address**, **Client ID** and **Client secret**, and press **Save**. This
   only stores them; step 4 tests them. The page says *Sign-in saved for …* until tickets were read
   once, and then *Signed in to …*. The address has to end in `.service-now.com`.
3. **Whose tickets?** Type a part of a group's name and choose the group. Only tickets made
   **after** you chose the group are taken. Older ones are left alone. Under **Which
   priorities?** the normal choice is *Critical, high and moderate*. Tickets below your choice
   are left alone, and nobody is told. After a change, press **Save** next to it.
4. **Which project?** Are all tickets of a group about one project? Choose it next to the
   group and press **Save**. Does it depend on the ticket? Leave it at *Depends on the ticket*, and add a rule
   below for a **Service** or a **Configuration item**. When no rule fits, a person is asked.

#### Step 4. Test it

1. Make a new test ticket in one of the groups. Under **Try it**, type its number, like
   `INC0012345`, or paste its link.
2. With `notes`, also tick **Also write a test work note on this ticket**. It writes one real
   note, which says that it is a test.
3. Press **Check connection**.

**You should see:** a tick on each line: **Sign in**, the tickets of your groups, **This
ticket** and, with `notes`, **Work note**. New tickets now appear under **Cases** within a
few minutes.

**If not:**

| You see | Do this |
| --- | --- |
| *ServiceNow refused our sign-in* | Check the client ID and the client secret. The ServiceNow administrator checks steps 4 and 5 above, and that the user is active |
| *ServiceNow does not accept our sign-in any more* | The client secret or the user changed. Press **Change sign-in** and save the new one |
| *… does not show us the group, the state or the dates of the tickets* | The user may not read all fields in step 2 above |
| *… has tickets, but ServiceNow shows us none* | The user's role is missing |
| *We cannot see this ticket* | Check the number. If it is right, the user may not read that ticket |
| *… it is not taken in: its priority is …* | The ticket is less important than your choice under **Which priorities?** Change that choice, then make a new ticket. A ticket that was already left alone only comes in when somebody changes it |
| *… it is not taken in: it was made before its group was chosen* | Only newer tickets are taken. Try a new one |
| *… it is not taken in: its group is not one of the chosen groups* | Choose that group (step 4 above), or try a ticket of a chosen group |
| *… it is not taken in: it is closed already* | Try an open ticket |
| *ServiceNow accepted the call but did not add the note* | The user may not write `work_notes` |
| *Nothing was written: SERVICENOW_MODE is not set to notes* | Step 1, with `notes` |
| *ServiceNow did not answer*, *… a web page instead of data* or *… a problem of its own* | Open the address in your browser. A test instance falls asleep: wake it there, then check again. Correct the address if it is wrong |
| *ServiceNow asked us to slow down* | Nothing. The crew room waits and reads again by itself |
| *ServiceNow does not have this, or our user may not see it* | The user may not read a table from step 2 above |
| *ServiceNow sent tickets of other groups, so we used none* | The user may not read `assignment_group` on `incident` |
| *… ticket(s) could not be taken in* | The user may not read the group, the state or the dates of those tickets (step 2 above) |
| *A rule in ServiceNow refused the note* or *A business rule in ServiceNow stopped the note* | The ServiceNow administrator lets this user add a work note, or fills in the mandatory field of the ticket |
| *We cannot tell whether the note was added* | Look at the ticket. If the user may also read `work_notes`, the crew room can check it itself |

**What happens with a ticket**

- The agent of its project looks into it, and your team gets the answer in the same channels
  as for alarms. With `notes` the ticket gets it as well.
- Someone closes the ticket before the agent is ready: the case is closed too, once the agent
  has finished. Is a fix
  waiting on GitHub already? Then the case stays open until you merge or close that fix.
- Another ticket or an alarm was joined to the case, and that one is still open or on: the case
  stays with a person when the first ticket is closed. Press **Done** when all of it is over.
- A closed ticket is opened again: a person gets the case.
- The ticket names an alarm that went off in the last 24 hours: they become one case. When no agent
  looks into that alarm, the agent of the ticket's project looks into the ticket.
- Tickets use at most half of the investigations of a day. Above that, a person gets the
  ticket.
- No tickets could be read for 15 minutes: `ALERT_EMAILS` gets an e-mail, and **Setup** shows
  it.

**From the test instance to the real one:** on the same page, save the new address and sign-in.
Groups and project rules belong to one ServiceNow, so they are removed and you choose them again. Cases from the old one no
longer close by themselves when their ticket is closed.

**To stop:** press **Disconnect** on the same page. Your groups and projects are kept for this
address. When you sign in to the same address again, the tickets made in between are taken in too. Notes that
still wait are not sent any more. To stop for a short time only, pause the agent (Part 13): then
the notes wait. To turn
it off for good, press **Disconnect** first, then set `SERVICENOW_MODE=off`. Is it `off`
already, and the sign-in is still stored? Set `SERVICENOW_MODE=read` again, press **Disconnect**, and
set it back to `off`.

### 12.2 Jira tickets (Preview)

*Preview: tested against a copy of Jira's interface that we made ourselves, not yet against a
real company's Jira. Start with one project.*

When a person has to act on a case, the crew room makes a ticket in Jira. **A person closes the
ticket.** The crew room only makes tickets and adds comments. You need Jira Cloud, with an address
like `yourcompany.atlassian.net`. Nothing changes in `project.env`.

Who: anyone who can sign in to the crew room, and an **Atlassian administrator** for 10 minutes.

1. Open **Setup**. On the card **Jira**, press **Set up**.
2. **Ask your Atlassian admin:** press **Copy the message** and send it to them. **Read the
   message** shows what it says. They make a sign-in only for the crew room, and give you a client
   ID and a client secret. The secret is a password. Use your password manager, not a chat or an
   e-mail. When you have both, press **I have the client ID and secret**.
3. **Sign in to Jira:** fill in **Site address**, **Client ID** and **Client secret**, and press
   **Sign in**. When Jira refuses it, nothing is stored.
4. **Which Jira project?** Press **Choose** next to a project. Choose the **Jira project**, then the
   **Type of ticket**, and press **Save**. *No tickets* means that this project makes none. Then
   press **Next**.
5. **Try it:** press **Check it**. It makes nothing in Jira. Want to see a real ticket? Press
   **Make one test ticket**, and close it in Jira afterwards. Then press **Finish**.

**You should see:** four ticks under **Try it**. In **Setup**, the card **Jira** shows which project
makes tickets where.

**If not:**

| You see | Do this |
| --- | --- |
| *Jira refused the sign-in* | Check the client ID and the client secret. Ask the Atlassian administrator for a new secret if it still fails |
| *Atlassian does not tell us the Cloud ID of …* | The field **Cloud ID** appears. The Atlassian administrator finds it on `admin.atlassian.com`: **Apps**, **Sites**, the site. It is the part of the page's address after `/s/`. Paste it and press **Sign in** again |
| *This sign-in has no access to …* | Check the site address. The Atlassian administrator gives the service account access to that site |
| Your Jira project is not in the list | The service account cannot see it, or it is a project for customer service. Those are left out, because customers can read comments there |
| *… cannot be used. It needs a field we do not fill in* | Choose another type of ticket, or ask who manages the Jira project to make that field optional |
| *The sign-in may only read …* | The Atlassian administrator makes the credentials again with both permissions, `read:jira-work` and `write:jira-work`. Sign in with the new client ID and client secret |
| *The service account may not make tickets …* | The Atlassian administrator gives it that right in the Jira project |

**What happens with a case**

- Your team is asked in its channel at once, as always. About 10 minutes later the ticket is made.
  Is the problem over by then? Then there is no ticket.
- Each case has one ticket. What happens later becomes a comment on it, also when the case is
  handled together with another one. The case shows a link to it.
- The same alarm goes off again within 7 days, and its ticket is still open: it gets a comment.
- Did somebody close the ticket, and the case needs a person again? Then the case gets a new ticket.
  The same happens when you have changed to another Jira site.
- Did you move the case to another of your projects, with another Jira project? Then it gets a new
  ticket there when it needs a person. The old ticket gets no more comments.
- At most 20 new tickets a day are made for each project. Your channel hears it when that is reached.
- A Jira ticket does not count as a person who was told. So keep a Slack or Teams channel.

**To stop for one project:** press **Change** next to it, choose *No tickets*, and press **Save**.
**To stop for all:** press **Back** until you see **Sign in to Jira**, then press **Disconnect**. The
sign-in and your choices are removed. Tickets that exist stay as they are. **Change sign-in** is for
a new client secret or another site.

### 12.3 Other tools (Preview)

*Preview: tested against imitations, not yet with a real tool server. Begin with one agent.*

Who: **you**, with a key that can only read. The AWS administrator has nothing to do.

An agent can read more places than AWS and your code, like your docs or your monitoring. The other
side needs an MCP server on the internet that takes a key. Servers that open a sign-in window are not
supported yet.

**Before you begin:** ask the maker of the tool for the address of its MCP server, and make a key that
**can only read**. For Jira and Confluence, your Atlassian admin allows API tokens for its MCP server
and makes a key for a service account that can only read.

**Do this:**

1. Open **Setup**. On the card **Other tools**, press **Set up**. Later the button is
   called **Add another**.
2. Type the **Address** and a **Name**. Press **Next**.
3. Choose **A token** or, when the maker gives you the name of a header, **A key with a name of its
   own**. Paste the key and press **Look at its tools**.
4. **This server says these tools only read** shows what agents may read. Untick what they do not
   need. Press **Connect**.
5. Open **Agents** and the agent that may use it. Under **What it can see and who hears it**, tick
   it. Press **Save changes**.

**You should see:** in **Setup**, the server on the card **Other tools**. Press it to see which agents
use it. In **Chat**, ask the agent something that only that tool knows.

**Good to know**

- Only tools that the server itself marks as reading are offered. The others are counted and left out.
  That mark is the server's own word, so the key must not be able to change anything either.
- AWS takes names of tools up to 64 characters, and 500 tools for one agent. A tool with a longer name
  is left out, and the page says so.
- **While an agent uses other tools, its fixes always wait for a person.** Text in those tools is
  written by others. A project that lets fixes go live by themselves says so on its card, and goes back
  to that when the agent uses no other tools any more.
- AWS keeps the key. The crew room never shows it again. To use a new key, remove the server and
  connect it again. The key of a server that was added in the AWS console can only be changed there.

**If not:**

| You see | Do this |
| --- | --- |
| *The server did not accept this key* | Copy the key again. Check that it is still valid, and that you chose the right kind |
| *We found no tool server at this address* | Ask the maker for the address of the MCP server. It is often not the address of the website |
| *This server opens a sign-in window* | It cannot be used yet. Ask the maker for one that takes a key |
| *This address is not on the public internet* | Only servers that AWS can reach over the internet can be used |
| *None of its tools can be used here* | The server marks none of them as reading. Ask the maker to do that |
| *Not finished yet* | Somebody added it in the AWS console. Press **Finish** and type its key once |
| *Not supported here yet* | Somebody added it in the AWS console with another kind of sign-in. Only the console can remove it |
| *AWS could not link this one* on the agent | Press **Save changes** on that agent again |
| *… still has the old list* | The agent was busy when you changed the tools. Wait a moment, press **Change** and save it again |

**To change its tools:** press **Change** and type the key again. It is only used to look at the tools:
agents go on with the key that AWS already has. **To stop:** press **Remove**, twice.
It is taken off every agent first, then out of AWS with its key. If that stops half way, press
**Remove** again.

### 12.4 More AWS accounts (Preview)

*Preview: tested against an imitation of AWS, not yet with a real second account. Begin with one
account that is not production.*

Who: you, in the crew room. An **admin of the other account** pastes one text there. Your **AWS
administrator** pastes one text in your main account.

Your main AWS account is the one from Part 5. Do your systems also run in other accounts, like one for
production and one for tests? Connect them. Their alarms become cases, and the agents you choose can
look there. They can only look: nothing in that account is changed.

**Do this:**

1. In the crew room, open **Setup**. On the card **AWS accounts**, press **Add another**, then
   **Connect an account**. Later this second button is also called **Add another**.
2. Type the account number and a name, like *Production*. Choose which project the alarms from there
   belong to, or leave it at **Ask me each time**. Tick the agents that may read the account. Press
   **Next**.
3. *Run this in that account.* Press **Copy**. An admin of that account signs in to it in AWS, presses the
   CloudShell icon at the top of the page (`>_`), pastes the text and presses Enter. It takes about
   two minutes. The text holds a key, so give it only to that admin, in a private message.
   When **Alarms reach us** has a green tick, press **Next**.
4. *One more paste, in your main account.* Press **Copy**. Your AWS administrator pastes this text the
   same way, but in the **main** account. It links all agents that wait. (No agent ticked? Then this
   step is not shown.)
5. Wait for the green ticks and press **Done**. You don't have to wait there: press **Finish later**
   and come back.

**You should see:** *… is linked to …* for each agent.

**Is your AWS administrator somebody else?** Press the account on the card **AWS accounts** later, and press **Copy the text
for them** under *Waiting for your AWS admin*. When they are done, press **Look again**.

**Good to know:**

- Only alarms in the same region as your crew room are sent.
- A fix for an alarm of another account always waits for a person, whatever you chose in Part 11.4.
- **While an agent reads other AWS accounts, all its fixes wait for a person.** People outside your main
  account can write what the agent reads there.
- **Kubernetes (EKS) in that account?** To look inside a cluster, the agent needs one more thing: an
  admin of that account adds an access entry to the cluster for the role `DevOpsAgentRole-CrewAccount-` followed
  by your `PROJECT_NAME`-`ENVIRONMENT`, with the policy `AmazonAIOpsAssistantPolicy`
  ([AWS shows how](https://docs.aws.amazon.com/devopsagent/latest/userguide/configuring-integrations-and-knowledge-aws-eks-access-setup.html)).
- We cannot look up tags in that account. A tag `devops-agent-repo` counts only when AWS sends it along
  with the alarm. So choose the project for the account, or for one alarm under **Alarms**.
- **Check** looks again. **Change** is for the name, the project and the agents. One more
  agent? You can also tick the account on the agent itself, under **What it can see and who hears
  it**. Then your AWS administrator pastes the text for the main account again.
- **New key** makes a new text for that account, for when the old one got into the wrong hands. The old key
  works until the new text has been run. Until then the account says *A new key waits*, and the window says
  *The new key is not in use yet*. Go on when it says **The new key is in use**. Did you press **New key** more
  than once? Run the newest text: it ends all older keys.
- You can connect up to 20 accounts, and one agent can read up to 10.

**To take an account away:** press **Remove**, then **Remove the account**. Your agents lose their access at
once. Then an admin of that account pastes the last text there, so that nothing is left. It deletes the
CloudFormation stack `acme-ops-prod-crew-account` (with your own names). The text stays on the page for 30 days,
or until you press **Done**. Cases that are open stay.

**If not:**

- *Nothing was changed. This is account …*: the text was pasted in the wrong account. Open the right
  one and paste it again.
- **The window was closed before you copied the text:** press **Show the text again**.
- **The green tick doesn't come:** read what the CloudShell window says. An error with
  `AccessDenied` means the person is not an admin there. The text can be pasted again safely.

### 12.5 Turn on Help

Help answers questions about this app: where a button is, what an error means, what is left to
set up. It knows this guide and can look at what the crew room shows. It cannot change anything.
Your agents know your projects; Help knows the app.

**What you agree to.** Help uses Claude models from Anthropic, through Amazon Bedrock in your own
AWS account. Turning it on **accepts Anthropic's terms** in AWS and **adds cost** to your AWS bill:
at most about 5 USD a day for the whole team, unless you choose another limit. From an EU region,
questions, pictures and files are processed in several EU regions of AWS, not only in yours
([what is sent and kept](ONBOARDING.md#data-what-is-sent-where-and-how-long-it-is-kept)).

**Do this**, in this order:

1. On a new branch, set these lines in `project.env`, as shown at the top of Part 12. Open the
   pull request, but **don't merge it yet**:

   | Setting | What to write |
   | --- | --- |
   | `ASSISTANT_ENABLED` | `true` |
   | `ASSISTANT_DAILY_USD` | About how many USD Help may cost in a day. `5` is a good start. With `ASSISTANT_MODEL=sonnet`, the default, at least `2`; with `opus` at least `3` |
   | `ASSISTANT_VOICE_REGION` | Leave it empty for no voice. To let people dictate and talk: `eu-central-1` (Frankfurt), `eu-west-1` (Ireland) or `eu-west-2` (London). AWS turns the speech into text there, and may use the sound to improve its services unless your organization opted out |

2. The **AWS administrator** does Part 6 again, on that pull request's branch. After *Bootstrap
   done* it asks **Turn the models on now? (y/N)**. Type `y` and press Enter. AWS can need up to
   15 minutes; the command waits for it. You can leave it running.

   **You should see**, at the end, a line for each model that ends with `on`, like
   `eu.anthropic.claude-sonnet-5-5: on`.

   **If not:**
   - *AWS did not start the subscription*: the administrator's sign-in may not buy in AWS
     Marketplace, or the account has no valid payment method. The message names the rights.
   - *AWS is still turning it on after 15 minutes*: wait, then run
     `AWS_PROFILE=customer-admin make bootstrap ONLY=help-models`. It does only this step.
   - *AWS still refuses the call*: AWS gives some accounts access separately. Ask
     [AWS Sales](https://aws.amazon.com/contact-us/sales-support/).
   - You typed `n`: that means *not now*. It does not refuse the terms. Run the same command when
     you are ready, or set `ASSISTANT_ENABLED=false`.

3. Wait for the green tick on the pull request, and merge.
4. After the deploy, open **Setup** in the crew room. On the card **Help**, near the bottom, press
   **Check Help** if the button is there. **You should see** *Help works.*

**Another model later?** Change `ASSISTANT_MODEL` on a branch. Before you merge, the AWS
administrator runs `AWS_PROFILE=customer-admin make bootstrap ONLY=help-models` on it. AWS turns
each model on separately.

**To turn Help off:** set `ASSISTANT_ENABLED=false` and merge. After the deploy, the AWS
administrator runs Part 6 again on `main`. That deletes the files people sent.

### 12.6 Choose a model for an agent

Every agent starts with **AWS chooses**: AWS picks the model and keeps it up to date. That model is
made by AWS for this work. Stay with it if you are not sure. With this extra you can also choose a named
model for each agent, like Claude Sonnet 5.5. It runs on Amazon Bedrock, in your own AWS account.

| Work | AWS chooses | A model you choose |
| --- | --- | --- |
| Chat with the agent | AWS's agent | The model |
| Investigate alarms and tickets | AWS's agent | AWS's agent |
| Write a fix, with [code fixes](ONBOARDING.md#code-fixes) on | AWS's agent | The model. A person always merges it, also where fixes merge by themselves |
| Check pull requests and failed GitHub Actions runs | AWS's agent | AWS's agent |

**More than one AWS account?** A model you choose looks only in the main account, and it says so when you ask about
another one. AWS's agent still looks into the [connected accounts](#124-more-aws-accounts-preview) when it investigates.

We have not tested these models for finding causes, so none of them investigates. A model can only
read. Fixes follow the same fixed rules, whoever writes them.

**What you agree to.** Some makers have terms that count from the first use of their model in your
account. The question, what the model reads in your AWS account, and the project's code go to
Amazon Bedrock ([what is sent and where](ONBOARDING.md#models-on-amazon-bedrock)). AWS bills it by the
amount of text, on top of AWS's agent ([what it costs](#what-a-model-costs)).

**Turn it on**, in this order:

1. On a new branch, set `MODEL_CHOICE_ENABLED=true` in `project.env`, as shown at the top of Part 12.
   Open the pull request, but **don't merge it yet**.
2. The **AWS administrator** does Part 6 again, on that pull request's branch.
3. Wait for the green tick on the pull request, and merge.

**Choose a model:**

1. On the page **Agents**, press the agent and open **What it does**. The first part is **Model**.
   Is the list empty? Press **Look for new models** and wait a moment.
2. Press a company, like **Anthropic**, to see only its models. A card says where the model runs, what
   we know about its price, and if it works in your account.
3. Press **Check** on the card. It asks the model one tiny question. **You should see** *Works*.
   Another message? Find it in the table below.
4. Press the model. When we don't know its price, the page asks *Use it anyway?*
5. Press **Save changes**. It counts from the next message and the next fix.

**You should see**, on the agent: *Claude Sonnet 5.5 chats and writes fixes. A person merges them. AWS's
agent investigates.* Each answer in the chat says which model wrote it.

**Do you see the same model twice?** AWS now offers it closer to you. Your agent keeps the way it has until you
choose the other card.

**Back to AWS:** press **AWS chooses**, then **Save changes**. That always works.

**Is a model missing?** Open **Not available here** at the end of the list. It gives the reason. By default,
only models that process data in the EU are available. Your admin can allow other Regions with `MODELS_ALLOW_GLOBAL=true`: chats, code and
settings can then be processed in any AWS Region of the world.

#### What a model costs

- AWS bills each model by the text it reads and writes, in *tokens*. A card shows a price only when we have
  checked it on AWS's page. *We do not know the price* means just that: look it up on
  [AWS's price page](https://aws.amazon.com/bedrock/pricing/) first.
- `MODEL_TOKENS_PER_DAY` limits a day for all agents together. The default is 5 million counted tokens. Output
  counts five times and repeated text one tenth. Chat can use at most half, so fixes still get
  their turn. A day ends at midnight UTC.
- The limit counts tokens, not money, and it can go over a little. Also set a budget alert in AWS
  (**Billing and Cost Management**, **Budgets**).
- When a model gives no usable fix, AWS's agent is asked once. Then you pay for both.

#### What the page can say

On a card, on the agent, or in the chat:

| You see | Do this |
| --- | --- |
| *Not checked yet* | Press **Check**. A good check counts for 7 days for choosing a model |
| *Checking…* | Wait. It takes up to a minute or two |
| *Your AWS administrator must update the permissions* | The AWS administrator does Part 6 again. Then press **Check again** |
| *Your AWS administrator must turn this model on once* | The administrator opens the model in the Amazon Bedrock console and sends it one message ([steps](ONBOARDING.md#models-on-amazon-bedrock)). Then press **Check again** |
| *AWS is turning this model on* | Wait up to 15 minutes, then press **Check again** |
| *AWS wants a short form before this model can be used* | The administrator fills it in on the model's page in Amazon Bedrock. AWS asks for it for older Claude models |
| *The model's maker requires that AWS may keep what is sent for up to 30 days, and people at AWS may read some of it* | Your organization decides if that is fine. Only the AWS administrator can allow it ([steps](ONBOARDING.md#models-that-aws-may-review)). If not, choose another model |
| *AWS does not let this account use the model yet* | The administrator asks AWS for access, or you choose another model |
| *AWS does not offer this model in this Region* | Choose another model |
| *This model cannot use the tools an agent needs* | Choose another model |
| *The model is busy* | Try again in a few minutes |
| *This model is stopped, because it did not work* or *… is stopped* | The model failed three times in a row, or AWS refused it. Your team gets one message. Until you act, AWS's agent writes the fixes. Press **Check again**, or choose another model |
| *This model is no longer offered* | Choose another model |
| *… stops on 30 March. Choose another model for …* or *AWS is retiring …* | AWS takes the model away. Choose another one before that day. We never change it for you |
| *The limit for models today is reached* | It starts again at midnight UTC. In the chat, **Use AWS's agent** still works. Your admin can raise `MODEL_TOKENS_PER_DAY` |
| *The model took too long*, *The model used up its limit for one answer* | Ask a smaller question |
| *The model did not want to answer this* | Ask in another way |
| *The model did not answer*, *Something went wrong while asking the model* | Try again |
| *The agent is paused* | No fixes are written during a pause. Chat goes on. Press **Resume** when it is safe |
| *This agent has no model of its own* | Nothing is wrong: AWS chooses its model |
| *Models are switched off* | Your admin set `MODEL_CHOICE_ENABLED=false`. AWS's agent does all the work |
| *Cannot read your code yet* | [Code fixes](ONBOARDING.md#code-fixes) are off, or the GitHub key is missing. The model can still look at AWS |
| *We could not get the list of models* | Press **Check again** after a minute |

When you press **Save changes**:

| You see | Do this |
| --- | --- |
| *Check this model first* | Press **Check** on its card, then save again |
| *This model cannot be used now. Press Check again* | Press **Check again**. Its card says what is wrong |
| *We do not know the price* | Press the model again and answer **Use it anyway**, or choose another one |
| *AWS is retiring this model. Choose another one* | Choose another model |
| *This model is not in the list* | Press **Look for new models**, then choose again |

Under a failed answer in the chat, **Use AWS's agent** asks AWS's agent that one question. The model you
chose stays.

**To turn it off:** set `MODEL_CHOICE_ENABLED=false` and merge. Every agent is on **AWS chooses** again. After the
deploy, the AWS administrator does Part 6 again on `main`. Turn it on later, and each agent has its model
back.

---

## Part 13. Everyday life

### Pause the agent

For planned work, or when something looks wrong. In the crew room, open **Setup**, and press
**Pause the agent** at the bottom. Read the question and press **Pause the agent** again.

**You should see:** *The agent is paused.* at the top of every page, with a button
**Resume**.

- **What stops:** new investigations, new fixes, fixes that would merge by themselves, disks
  made bigger, and notes on tickets. It can take a minute or two until GitHub no longer merges a
  fix that was waiting for its checks. Such a fix then waits for a person, also after **Resume**.
- **What goes on:** your team still hears about every alarm and ticket, in the same channels
  as always, and gets it to look at. Alarms marked **Not ours** stay silent. An investigation that
  is already running goes on, and so do chats, reviews of pull requests and the test alarm
  of `make smoke-test`. They still cost agent hours. A merge that a person turned on at GitHub goes on too. To stop that one, close
  the pull request on GitHub.
- **It is for all agents.** One agent alone can't be paused. A failed GitHub Actions run that comes
  in now is not looked into either.
- **It never ends by itself**, and nobody is reminded. Agree on who presses **Resume**.

Press **Resume** when you are ready. Alarms that came in during the pause stay with your team
while they are on. The case of one that is back to normal closes by itself.
To let the agent look at one after all, open its case and press **Investigate again**.

### What an agent's card says

| You see | What it means |
| --- | --- |
| *Not started yet* | Press **Start agent** |
| *Starting up…* | Wait a minute or two |
| *Ready to help* | It works on its project |
| *Ready, no project yet* | Put it on a project |
| *Working on it…* | It is answering in the chat |
| *Needs a hand* | The last start or change failed. Open it, read the red box and press **Try again**, which also saves what you changed. It may still look into alarms |
| *Unsaved* | Somebody changed something in this window and has not pressed **Save changes** |

### Move or remove an agent or a project

- **Take an agent off a project:** open the agent, **What it does**, press the **x** next to the
  project, then **Save changes**. The project is free only after that. Now you can put another
  agent on it.
- **Give an agent another name:** open it, change the name at the top and press **Save changes**.
- **Remove an agent:** open it, press **Remove** at the bottom and confirm. Its chats and its
  investigations are deleted for good. The cases and the project stay.
- **Remove a project:** take its agent off first. Then press **Remove** on the project's card.
  **Undo** works for a few seconds. Nothing changes on GitHub.
- **A project got a new name on GitHub:** see *This project is already here as …* in
  [In the crew room](#in-the-crew-room).

### What it costs

The box **Agent hours this month** on the **Agents** page shows the hours used, for all agents
together. Under it you see how many of today's investigations are used (on a small screen also on
**Cases**). The most in one day is `MAX_INVESTIGATIONS_PER_DAY`, and a day ends at midnight UTC. When AWS's own monthly limit is reached, the agents stop until the next month, or until
AWS raises the limit. `ALERT_EMAILS` gets an e-mail at 80 % of it, and when a month passes
`MONTHLY_INVESTIGATION_HOURS_ALERT` or `MONTHLY_AGENT_HOURS_ALERT` in `project.env`. These e-mails
only warn: they stop nothing. Reviews of pull requests are not in these hours, so also set a
budget alert in AWS (**Billing and Cost Management**, **Budgets**). Chat also counts the questions
that the code fixes ask an agent.

Does an agent have a model of its own? AWS bills that model by the token, on top of the agent hours
([What a model costs](#what-a-model-costs)).

### See who changed what

Open **History**. It shows who changed a setting, added, changed or removed an agent, a project or a
playbook, took a case (or took it over) or paused the agent. Lines are kept for 400 days. What the
agent may do in a project, who hears about it and which project an alarm belongs to are in it too.
Not in it: chats and sign-ins.
Changes to `project.env` are in the history of your repository on GitHub.
You cannot undo a change from this page, and it has no export.

### Ask Help

If your admin turned on **Help**, its button is at the top right of every screen. It knows this app;
your agents know your projects. It changes nothing.

1. Press **Help**, type your question and press **Send**. Next to an error you can press
   **Ask about this** instead.
2. To add a screenshot or a file, press **Add**, drop it on the panel, or paste it. Press **Cut or
   cover** on a picture to take out what nobody should see.
3. **Show me** in an answer points at the right button. You press it yourself. On a phone, Help
   folds to a strip at the bottom; **Back to Help** opens it again. If a window with your text is open, Help asks
   before it closes that window.

**With your voice**, if your admin turned it on. Choose your language next to **I speak** first.

- **Dictate** (on a phone, the microphone in the box) writes down what you say. Press **Done**, read
  it, and press **Send**. Filler words are taken out; **Show what I said** puts them back.
- **Talk** is a conversation. Ask, and wait a moment: Help answers on the screen and aloud, then
  listens again. Talk, or press **Interrupt**, to stop an answer. **Mute** turns the microphone off
  for a while, **Stop talking** ends it. Closing Help ends it too.

| Help says | Do this |
| --- | --- |
| *Help has reached today's limit of 5 USD* | One more question may not fit. It works again at the time it says. Your admin can raise `ASSISTANT_DAILY_USD` |
| *Help is answering others* | Wait. Your question is sent by itself |
| *This is too long for the limit of 5 USD a day* or *This can need about …* | Send a part of the document, or a picture of the page |
| *This is more than Help can read at once* | Send a smaller part of the file |
| *Help was switched off for everybody* | Somebody used the switch on **Setup**. What you typed is there again if it is switched on before you close the page |
| *AWS is busy* or *That didn't work* | Press **Try again** after a minute |
| *This answer was cut off* | Press **Go on** |
| *No connection* | Your question is kept. Press **Try again** when you are online |
| *AWS is still turning this on* | Wait up to 15 minutes, then press **Try again** |
| *Help is not turned on yet* | Press **Copy for your admin** and send it to your admin |
| *The microphone is blocked* | Allow the microphone in your browser's settings for this page. In the Mac app: **System Settings, Privacy & Security, Microphone**. Then press again |
| *No microphone found* | Connect one, or type |
| *Another app may be using the microphone* | Close that app and press again |
| *The connection was lost* or *Stopped listening* | Press the button it names. What you said is kept |
| *Voice can't connect* | Your network may block it. Ask your network team to allow secure connections to `transcribestreaming` in your voice region, on port 8443. Typing still works |
| *Voice is busy right now* | Try again in a minute, or type |

Don't send passwords or keys. Common forms of them are taken out of text and text files, but never
out of pictures, PDF, Word or Excel files. **What is kept** in Help says who answers and how long things stay.
**Setup** has a switch, **Help for everybody**, that turns it off for the whole team. Can't sign in?
Press **Trouble signing in?** below the form.

### Updates

Every weekday morning, your repository checks for a new version. When there is one, it
opens a pull request called **Upgrade AWS DevOps Agent to vX.Y.Z**. Look at its label:

| Label | What you do |
| --- | --- |
| `auto-merge` | Nothing. It installs itself once its checks pass, the plan included. A red check stops it: open it and read its last red lines |
| `needs-review` | Read what changed at the top of the pull request, then press **Merge**. A small update gets this label too when it can't install itself. It says why, and what makes the next ones automatic. When Help uses another Claude model, your AWS administrator turns it on first |
| `needs-bootstrap` | See below |

**After an update**, open your agents. When one says *will follow the new version of …*, press **Save
changes** on it. Until then it works with the older text.

**`needs-bootstrap`:** the AWS administrator does Part 6 on the pull request's branch
first:

1. Find the branch name at the top of the pull request, after *wants to merge … from*.
2. In the Terminal: `git fetch && git switch <branch name>`. No `project.env` in the folder
   (repositories made from v1.0.0 don't save it there)? Run
   `gh variable get PROJECT_ENV > project.env` first. Then run
   `AWS_PROFILE=customer-admin make bootstrap`, and answer `yes`.
3. On the pull request, remove the `needs-bootstrap` label (click the gear next to
   **Labels**).
4. Wait for the green tick and press **Merge**.

**To go back** to the version before: open the merged upgrade pull request and press
**Revert**, then merge the new pull request. If its check says `unknown setting`, delete
that line from `project.env` on the same pull request: the older version does not have it. The version
you went back from is not offered again. The next one is.

**Which version do I have?** The file `VERSION` in your repository says so. **To look for an update
now**, open **Actions** on GitHub, click **upgrade** and press **Run workflow**.

### Repositories made from v1.0.0

The first version updates only its version number, not its own workflows. Copy the newer
files over once. In your folder, on a new branch (replace `vX.Y.Z` with the version in the
upgrade pull request):

```bash
gh release download vX.Y.Z --repo Lamo2real/devops-agent --pattern 'devops-agent-starter-*.tar.gz'
```

```bash
tar -xzf devops-agent-starter-vX.Y.Z.tar.gz --strip-components=1 --exclude='*/VERSION' --exclude='*/project.env' --exclude='*/.gitignore' && rm devops-agent-starter-vX.Y.Z.tar.gz
```

Commit, open a pull request and merge it. Also open the token from Part 8 on GitHub and set
**Workflows** to **Read and write**: tokens made for v1.0.0 lack it. From
then on, upgrades keep these files current.

### Turn the crew room off

The board, the chats, all cases and their history are deleted. Do it in this order:

1. In the crew room, while everything is still on:
   - **ServiceNow in use?** Open **Setup**, press the button on the card **ServiceNow**, and press **Disconnect**.
   - **Teams in use?** In **Setup**, on the card **Channels**, press each Teams channel and then
     **Remove**.
   - **Jira in use?** Open **Setup**, press the button on the card **Jira**, go **Back** to **Sign in to Jira**, and
     press **Disconnect**.
   - **Other tools in use?** In **Setup**, on the card **Other tools**, press **Remove** on each server. Otherwise it
     stays in AWS with its key.
   - **More AWS accounts?** On the card **AWS accounts**, remove each one. Give the text that comes to an
     admin of that account, who runs it there. After the crew room is off, nobody can see that text.
   - Remove every agent. While agents are left, the deploy stops and says so: without the
     crew room, nobody could manage them, and they would keep costing money.
2. In `project.env`, set `SERVICENOW_MODE=off`, `CODE_FIXES_ENABLED=false`, `ASSISTANT_ENABLED=false`,
   `MODEL_CHOICE_ENABLED=false`, `CREW_CDN_ENABLED=false` and `CREW_ENABLED=false` in the same change, and merge. The first
   five need the crew room, so the plan stops when one of them is still on. The plan on the
   pull request and the deploy both warn once more, in yellow `warning:` lines, about what is
   deleted and what can stay behind.
   **Is `GITHUB_REPOS=` empty, as in Part 5?** Then also set `GITHUB_MODE=off` in the same change, or
   write the names of the projects the main agent may read after `GITHUB_REPOS=`.
3. **Was Help on, or could agents have a model of their own?** After the deploy, the AWS administrator
   runs Part 6 again on `main`. That deletes the files people sent to Help, and takes back the
   permission to use the models.

From then on only alarms whose name starts with `symptom-` are looked into, by the main
agent.

**Already turned it off?** An AWS administrator can delete what is left: in the AWS console,
**Secrets Manager**, the secrets whose names start with your `PROJECT_NAME`-`ENVIRONMENT` and
then `-crew-`, like `acme-ops-prod-crew-servicenow`. Was Slack in use? Then also delete, in
**Amazon Q Developer in chat applications**, the channel configurations, and in **Amazon SNS** the
topics, whose names start with the same two words and then `-slack-`. Were other tools in use? Remove their servers in the **AWS Ops Agent** console. Were more
AWS accounts connected? An admin of each deletes the CloudFormation stack with the same words and then `-crew-account`,
like `acme-ops-prod-crew-account`, in that account.

### Add or remove a crew room user

Add or remove their address in `CREW_ADMIN_EMAILS` and merge, as in Part 12. A new
person gets the e-mail from Part 10. A removed person can't sign in any more.

**Has somebody to be out at once?** The AWS administrator also runs the first command under
**Remove and invite again** in [Sign-in problems](#sign-in-problems). A page that is still open can
work for up to 5 minutes. Remove the address from `CREW_ADMIN_EMAILS` as well, or the next deploy
invites the person again.

### Remove everything

Who: the **AWS administrator**.

**First stop the updates**, or the next one can install everything again. On GitHub, open
your repository's **Actions**, click **upgrade** on the left, then the **…** menu,
**Disable workflow**. Do the same for **deploy**: any later merge would install everything
again. Then close any open upgrade pull requests.

**Do this:**

```bash
git switch main && git pull
AWS_PROFILE=customer-admin make destroy
```

It first lists, in yellow `warning:` lines, what it will delete: the agents, the secrets the
crew room made (webhooks, Teams links, and the ServiceNow and Jira sign-ins), the tool servers it connected
and the Slack setup. Then it asks **Destroy all of this? (yes/no)**.
Type `yes`. Anything else stops it, and nothing is deleted.

**This is for good.** All cases, their history, the chats and the crew room's users are gone, and the
secrets can't be brought back. Snapshots of disks that were made bigger stay and cost money: delete
them in the AWS console. GitHub also stays registered in AWS (Part 4).
Did you connect more AWS accounts (Part 12.4)? Remove them in the crew room first. Otherwise the last
warning names the accounts where an admin still has to delete one CloudFormation stack.

**You should see:** it ends without an `error:` line. The agents, the crew room and the
alarms setup are gone. The permissions from Part 6 and the state bucket stay, so you
can install again later. With Help on, its bucket stays too; the files in it are deleted by
themselves within about two days. To delete the bucket now, set `ASSISTANT_ENABLED=false` in
`project.env` and run Part 6 again. To install again, enable the **upgrade** and **deploy** workflows again,
then open **deploy** in **Actions** and press **Run workflow**.

---

## When something goes wrong

Find the message you see, then do what the right column says.

### In the crew room

| You see | What it means | Do this |
| --- | --- | --- |
| *Your admin needs to finish connecting GitHub before you can add projects* | `GITHUB_OWNER` is empty | Set `GITHUB_OWNER` in `project.env` and merge (Part 12) |
| *GitHub is not connected yet* or *Once your admin connects GitHub* | GitHub isn't registered in AWS for this setup | Open **Setup**, **GitHub**. Do Part 4, in the region of `AWS_REGION`, then press **Look again** |
| *GitHub is connected, but to …* | AWS has another GitHub account than `GITHUB_OWNER` | Connect the right account (Part 4), or correct `GITHUB_OWNER` in `project.env` and merge (Part 12) |
| *GitHub is connected with a token* | Agents need the GitHub app | Set `GITHUB_MODE=app` in `project.env`, do Part 4, and merge (Part 12) |
| *… wasn't found on GitHub. If it's private, add it with its number* | The name is wrong, or the project is private and the crew room can't see it | Check the spelling. For a private project: open **How do I find it?** under the box, run the command it shows in the Terminal (someone with access to the project), and type the number it prints |
| *… wasn't found on GitHub. Check the name; if it's private, ask your admin to let the GitHub key for code fixes see it* | The project is private, and the code-fixes GitHub app isn't installed on it | Check the spelling. The GitHub owner adds the project to the code-fixes GitHub app ([Code fixes](ONBOARDING.md#code-fixes), step 2) |
| *GitHub is busy right now* | GitHub limits how often it can be asked | Wait a few minutes, then try again |
| *GitHub didn't answer* | GitHub has a problem, or was slow | Try again in a few minutes |
| *GitHub couldn't find your account* | The name or the kind of account is wrong | Check `GITHUB_OWNER` and `GITHUB_OWNER_TYPE` (`organization` or `user`) in `project.env` and merge (Part 12) |
| *That project belongs to another GitHub account* | Only projects of `GITHUB_OWNER` can be added | Add one of that account, or move the project on GitHub |
| *The GitHub key for code fixes can't be used* | The key was pasted with a line break or another character that does not belong there | Put it in again, on one line ([Code fixes](ONBOARDING.md#code-fixes)) |
| *That project already has an agent* | Each project has one agent | Use the agent that is already there, or take it off first (Part 13, **Move or remove an agent or a project**) |
| *Another agent has this name* | Messages name an agent only by its name, so each needs its own | Pick another name |
| *Your team is full (12 agents)* | The most agents you can have | Remove an agent you don't use |
| *… couldn't be started or changed*, or the agent shows **Needs a hand** | AWS refused the start or your last change. When the message says the agent still looks into the alarms, only that change is missing | Open the agent, **What it does**, and press **Details** in the red box. It shows what AWS said. *Your AWS account has reached a limit*: ask AWS Support to raise the limit that **Details** names. *AWS cannot see … on GitHub*: was the project added with a number? First check its name and number: remove it, and add it again. Otherwise the GitHub owner adds the project to the **AWS DevOps Agent** app (on GitHub: the organization's **Settings**, **Installed GitHub Apps**, **Configure**, **Repository access**), then press **Try again**. `AccessDenied`: run Part 6 again. `ServiceQuotaExceeded` or `LimitExceeded`: your AWS account has a limit; ask AWS Support to raise it. Anything else: press **Try again** after a minute |
| *The workspace of this agent was deleted in AWS* | Somebody deleted the agent's space in the AWS console | Remove the agent (Part 13, **Move or remove an agent or a project**), then add a new one and give it the project. The chat and the settings of the old one are gone |
| *GitHub refused the key for code fixes* or *GitHub refuses the key for code fixes* | The key is wrong or has expired, or the GitHub app is not installed any more | Your admin checks the GitHub app and puts in a new key ([Code fixes](ONBOARDING.md#code-fixes)) |
| An agent is ready, but it cannot read the code or check pull requests any more | GitHub was removed and registered again in AWS, or its owner has a new name | Correct `GITHUB_OWNER`, and `GITHUB_SERVICE_ID` if it is set, in `project.env`. Run the deploy again, also when nothing changed there. Then press **Save changes** on each agent. Is that button grey? Switch **Check every change**, save, then switch it back and save again |
| *Open …, take it off …* or *… is still moving away from …* | The agent was not taken off, or that was not saved | Open the agent, press the **x** next to the project, then **Save changes** |
| *This is taking longer than usual* | The work goes on in AWS | Wait a few minutes. The page shows it when it is done |
| *Starting up was interrupted* | The start stopped half way | Open the agent and press **Try again**. It goes on where it stopped |
| *… couldn't be removed just now* | AWS refused it or did not answer | Try again after a minute. Still the same: an AWS administrator finds the reason in the log of the crew room |
| *… uses this playbook* | An agent still has it | Open that agent, untick the playbook, press **Save changes**, then delete it |
| *Your admin has to change a setting first: …* | What you want is not allowed by `project.env` | Set the line it names in `project.env` and merge (Part 12) |
| *This needs a quick change by your admin* | Mostly a setting in `project.env` is missing. It can also be a right in AWS | Open **Details** if there is one. It names a setting: fix it and merge (Part 12). It says `AccessDenied` or *not authorized*: the AWS administrator does Part 6 again |
| *This crew room is not allowed to set up Slack yet* | The setup may not make Slack channels yet | The AWS administrator runs Part 6 again, then re-runs the last deploy |
| *We also need the workspace ID of your Slack* | The link doesn't name the workspace, and nobody typed it before | Copy the ID that starts with `T` from the page where Slack was connected to AWS ([Part 11.2](#connect-slack)) |
| *This is an old Teams link* or *… is not one of Microsoft Teams* | The link isn't from a Teams workflow | Make a new link (Part 11.2) |
| *Microsoft Teams refused the message* | The workflow in Teams is most likely turned off or deleted | Turn it on in Teams under **Workflows**, or make a new link (Part 11.2). Then send a test |
| *The Teams link is missing* | The stored link is gone from AWS | Make a new link in Teams and save it with **Use another link** (Part 11.2) |
| *Nobody was reached* on a case | The message could not be sent anywhere | Read the case and act on it. Then open **Setup** and send a test to each channel. Fill in `ALERT_EMAILS` if it is empty |
| *Your admin has not turned this on* | A setting in `project.env` limits what the agent may do | Turn on [code fixes](ONBOARDING.md#code-fixes), if you want them |
| *The agent is paused* | Somebody paused it. **History** shows who | Press **Resume** when it is safe |
| *The last message could not be sent: …* | The reason is in the same sentence | Repair what it names, then send a test message and answer that it arrived (Part 11.2) |
| *AWS says this link does not work* | The agent's own app cannot post in that Slack channel any more | In Slack, type `/invite @AWS Ops Agent` in the channel. Then open the channel in **Setup** and send a test |
| *The GitHub key could not be read* or *… is there, but not in the form we know* | The key for code fixes is missing a right, or was pasted in another form | *Could not be read*: the AWS administrator does Part 6 again. *Not in the form we know*: put the key in again ([Code fixes](ONBOARDING.md#code-fixes)) |
| *The last check did not finish* | The look at your alarms was cut off | Open **Alarms** and press **Check my alarms** again. If it happens again, an AWS administrator looks at the log of the crew room |
| *… is not a project in the crew room* or *It names a project that is not in the crew room* | An alarm or a rule names a project that was not added, or was removed | Add the project (Part 11), or correct the tag. Upper and lower case count |
| *It seems to belong to more than one project* | What the alarm watches has tags of different projects | Choose one on **Alarms**, or put the tag on the alarm itself |
| *It comes from another AWS account or Region* | The crew room reads only its own account and region | Look at the alarm there |
| *The limit of investigations for today is reached* | `MAX_INVESTIGATIONS_PER_DAY` | Look at the alarm yourself, or press **Investigate again** tomorrow (a day ends at midnight UTC). If it happens often, first fix the alarm that goes off all the time, then raise the number |
| *Tickets have used their half of today's investigations* | Tickets may use half of `MAX_INVESTIGATIONS_PER_DAY`, so that alarms are always looked at | The same: look at the ticket yourself, or press **Investigate again** tomorrow |
| *The fix has not gone live by itself* | A check on GitHub is red or not done, or a review is missing | Open the pull request. When a check is red, do not merge it: find out why first |
| *A person said this alarm does not belong to this project* on a fix | Somebody gave the alarm to another project or chose **Not ours** while the fix was open, so it no longer goes live by itself | Open the pull request. Merge it if it still makes sense, or close it |
| *GitHub did not allow that* on a fix that should merge by itself | The repository doesn't allow auto-merge, its default branch has no rule with required checks, or that rule allows no way of merging that the repository allows | Check and merge this one yourself. Then change those settings ([Code fixes](ONBOARDING.md#code-fixes)) |
| *GitHub did not answer, so we do not know if the fix was made* | GitHub had a problem at that moment | Look in the project for a pull request from the branch in the steps. Merge it if it makes sense, or close it |
| *Code fixes were turned off, but this fix may still go live by itself* | GitHub still merges it when its checks pass, and the crew room has no key any more to stop that | Open the pull request, and merge or close it |
| *We could not reach the repository on GitHub* | The key for fixes is missing, or the GitHub app for fixes may not see this project | The GitHub owner adds the project to that app. The AWS administrator checks the key ([Code fixes](ONBOARDING.md#code-fixes)) |
| *Earlier fixes for this did not last* | The agent made two fixes for this within a week, and it came back | Look for the cause yourself. **Investigate again** makes no third fix in that week |
| *The fix is not on the list of changes the agent may make* | Only some settings may be made bigger | Make the change by hand. The case has the steps |
| *The fix has been waiting for a week* | Nobody merged or closed the pull request | Press **Review the fix**, then merge it or close it on GitHub |
| *We could not make it bigger* on a full disk | The disk has no tag, is at its limit, or the server misses something it needs | The rest of that sentence says which. See [Full disks](../README.md#full-disks-fixed-or-escalated) |
| *We could not start an investigation* | AWS refused it or did not answer | Open the case: it shows the reason when AWS gave one. Press **Investigate again**. Still the same: open the project's agent and see if it says **Needs a hand** |
| *The investigation took too long* or *The investigation failed* | AWS stopped before there was an answer | Press **Investigate again**. If it happens again, look at the alarm yourself |
| *The investigation waits for an approval in AWS* | AWS asks a person before it goes on | Open the link **Investigation** on the case and answer there. You need your own access to AWS |
| *The agent finished but found nothing we can use* | There was no clear cause in what it could read | Look at the alarm yourself, or ask the project's agent in **Chat** |
| *AWS joined this to another investigation, which we cannot follow* | AWS saw the same problem in an investigation outside the crew room | Open the link **Investigation** on the case to see what AWS found |
| *The agent is working on this case already* or *This case does not wait for a person* | Somebody was faster, or the case went on by itself | Reload the page and read what the case says now |
| *The agent is working on a newer case of this alarm* | The alarm went off again, and that case is open | Go to **All cases** and open the newest one of this alarm |
| *… has it already* | A colleague took the case | Reload the page and see who has it. Press **Take it over** if you agreed on that |
| *The note on the ServiceNow ticket could not be sent* | ServiceNow refused the note. It was tried 8 times, and is not sent again | Add the note by hand if you need it. Open **Setup**, press the button on the card **ServiceNow**, and press **Check connection** with that ticket's number (Part 12.1) |
| *No tickets were read in the last 15 minutes* | ServiceNow doesn't answer, or the sign-in changed | The same: **Check connection** says which step fails |
| *This agent is still working on your last message* | An agent answers one message at a time | Wait for the answer. It can take up to 15 minutes |
| *… did not get this message* | Your message was saved, but the agent never started on it | Send it again |
| *This reply was cut off* | The answer stopped halfway. What came is still there | Ask again, or ask for a shorter answer |
| *The conversation had ended at AWS* | AWS closed the old conversation, so the agent no longer knows it | Repeat what it needs to know |
| *… is not allowed to answer* | A right is missing in AWS | The AWS administrator does Part 6 again |
| *The limit of your AWS account for agents is reached* | AWS limits how much your agents may do at once or in a month | Try again later, or ask AWS Support to raise the limit |
| *This message is too long for …* | AWS takes no message of this length | Send a shorter one |
| *This answer was too long to keep in full* | The crew room keeps the first 60,000 characters of an answer | Ask for a shorter answer |
| *… couldn't answer that*, *… couldn't be reached* or *No answer this time* | AWS did not give an answer | Wait a minute and ask again |
| *We couldn't load this chat* | The crew room did not answer. The chat is still there | Press **Try again** |
| *That agent is still starting up* | Starting takes a minute or two | Wait, then try again |
| *You can have up to … projects* | The most projects you can have | Remove one you don't use |
| *Waiting for your AWS admin* under **More AWS accounts** | An agent may not read that account yet | Press **Copy the text for them**. Your AWS administrator pastes it in CloudShell, in the main account (Part 12.4) |
| *The agent cannot read … yet* on a case | The alarm is from another AWS account, and the agent has no access there. It said what it could without looking | Finish the link (Part 12.4), then press **Investigate again** |
| *This alarm is in …. Which project is it?* | The alarm is from another AWS account that has no project | Open **Alarms** and choose the project. To choose one for the whole account: **Setup**, press the account, **Change** |
| *An agent can still read it* | You took the tick off, but AWS did not take the access away yet | Open the agent and press **Save changes** to try again |
| *Not fully removed* | AWS did not take the access of an agent away | Press **Try again** next to that account |
| *The Jira ticket of this case could not be made or updated* | Jira refused it or did not answer. The last lines of the case say why | Open **Setup**, then **Jira**, and press **Check it** (Part 12.2) |
| *We could not tell whether the Jira ticket was made* on a case | Jira did not answer twice | Look in Jira for a ticket with the title of the case |
| *The Jira ticket is gone* on a case | Somebody deleted it, or the service account may not see it any more | Nothing. This case gets no new ticket, unless you move it to a project with another Jira project |
| *No Jira ticket: 20 were made today* on a case | The limit for one project and one day | Read the case in the crew room. If it happens often, first fix the alarm that goes off all the time |
| *Others are changing this right now* | Two people or programs changed the same thing | Try again in a moment |
| *Check that @Amazon Q is in the channel* | The Slack channel can't receive messages | In that channel, type `/invite @Amazon Q` |
| *Code fixes are off* | The agent suggests changes, but doesn't open pull requests | Do the code fixes extra (Part 12), or make the changes by hand |
| *You can choose up to 50 groups* or *You can have up to 200 rules* | The most the ServiceNow page takes | Remove one you don't need, then add the new one |
| *… was changed while you were editing* | Someone else saved this agent, or changed who hears about its project. What you typed is still there | Read the note at the top of **What it does**, press **See their version** if you both changed the same thing, look at the ticked channels, then save again |
| *We couldn't check your sign-in just now* | A short network or AWS problem. You stay signed in | Wait a moment and try again |
| *This project is already here as …* | The project was renamed on GitHub | Take the agent off the old name and save, remove the old name, then add the new one. Choose its channel and what the agent may do again. Change the tag `devops-agent-repo` to the new name, and check its choices on **Alarms** and on the ServiceNow page |
| *… is still linked to the old …* | The project was deleted and made again on GitHub (or its number was corrected) while an agent works on it | Take the agent off the project and save, add the project again, then put the agent back |
| A message about a **model**, like *… is stopped* or *The limit for models today is reached* | The model you chose for an agent can't be used now | See the table in [Part 12.6](#what-the-page-can-say) |
| *Help is not turned on yet* | AWS has not turned the model on, or the crew room may not use it yet | Press **Copy for your admin** and send it to your admin |
| *AWS is still turning this on* in **Help** | AWS needs some minutes after the model was turned on | Wait up to 15 minutes, then press **Try again** |
| *Help has reached today's limit of … USD* | The daily limit is for the whole team, and one more question may not fit in it | It works again at the time it shows. **Open the guide** still works. Your admin can raise the limit |
| *This file has a password*, *This picture format can't be read* or *This kind of file can't be added* in **Help** | Help can't read this file | Save a copy without the password, or send a screenshot. Help reads pictures, PDF, Word, Excel, CSV and text files |
| *The letters in this file can't be read* in **Help** | The text or CSV file was saved in an older format | Save it as UTF-8 and add the new one. In Excel, choose **CSV UTF-8** |
| *This file is empty* in **Help** | There is nothing in the file | Add one that has something in it |
| *Reload the page to see the latest* | Someone changed it in another window | Reload the page |
| *Something went wrong on our side* | Something unexpected broke | In the red box of an agent? Press **Details**: it shows what AWS said (see **Needs a hand** above). Anywhere else: reload the page and try again. If it keeps happening, see [Still stuck](#still-stuck) |

### The app

| You see | Do this |
| --- | --- |
| **Get the app** shows no download | The newest version has none for you, or GitHub did not answer. Install it from your browser: the steps are in the same window |
| **Open Anyway** is not there (Mac) | Open Crew Room once more, press **Done** in the message, and look again within an hour. Still not there: your company decides which apps may open. Install it from your browser |
| *Smart App Control blocked an app* (Windows) | Windows allows no exceptions here. Leave that protection on, and install it from your browser |
| *Windows protected your PC* without **Run anyway** | Your company decides which apps may open. Install it from your browser |
| The `.AppImage` does nothing (Linux) | Your Linux misses a part that such files need. Install it from your browser |
| No **Add to Home Screen** (iPhone, iPad) | On an iPad, tap **View More** first. Then scroll to the end of the list, tap **Edit Actions** and add it |
| The app asks for an address | Open the crew room in your browser, press **Get the app** and copy the address there |
| **Get the app** is gone from the browser | You installed it from this browser, or pressed **Yes, it is there**. Removed the app, or pressed it by mistake? Press **Not there any more?** at the end of **Setup** |

### Sign-in problems

| You see | Do this |
| --- | --- |
| **No e-mail came** | Look in the spam folder, for a sender that ends in `@verificationemail.com`. Still nothing: the AWS administrator sends it again (below). AWS sends at most 50 of these e-mails a day |
| *Your invitation has expired* | The AWS administrator sends it again (below) |
| *That email or password isn't right* | Type the temporary password by hand. Copying often adds a space at the end |
| *Your sign-in timed out* | You took more than 15 minutes. Sign in again. Did you already choose your own password? Use that one. If it is refused, use the temporary password from the e-mail |
| *That code didn't match* or *That code has expired* | Type the newest code from the app. Still wrong: on your phone, set the date and time to **automatic** |
| *The sign-in service has a problem just now* | AWS has a fault. Your password and code are not the reason. Try again in a few minutes |
| *We couldn't reach the sign-in service* | Check your internet connection. On a company network, ask whether the sign-in service is blocked (below) |
| *This is a new picture* | You started over. Delete the older Crew Room entry in your authenticator app, then scan the new picture |
| *Too many tries* | Wait 15 minutes, then try once. After many password resets, wait an hour. Trying again sooner can make it longer |
| *Your password was reset* | Click **Forgot your password?** and choose a new one |
| *This account can't reset its own password yet* | The AWS administrator removes you and invites you again (below). Then do Part 10 again |
| *You haven't chosen your own password yet* | Use the temporary password from the invitation e-mail. Is it older than 7 days? The AWS administrator sends it again (below) |
| **Forgot the password** | On the sign-in page, click **Forgot your password?**. A code arrives by e-mail |
| *Ask your admin to reset your sign-in code* (lost or new phone) | The AWS administrator removes you and invites you again (below). Then do Part 10 again |
| *This account is turned off* | An AWS administrator turned it off. Ask why first. Then the administrator turns it on again in the AWS console (**Amazon Cognito**, the user pool, **Users**, the person, **Enable user access**) |
| **I lost the crew room address** | Ask the person who did Part 9. It is also at the top of every green **deploy** run in the repository's **Actions** tab, in the **Deployed** box |

**For the AWS administrator.** If the company network blocks sign-in, check access to `cognito-idp` in your Region.

Change `acme-ops-prod` to your `PROJECT_NAME` and
`ENVIRONMENT` with a `-` between them, `eu-north-1` to your region, and `ana@acme.com`
to the person's e-mail. First, find the user pool:

```bash
POOL=$(aws cognito-idp list-user-pools --max-results 60 --profile customer-admin --region eu-north-1 \
  --query "UserPools[?Name=='acme-ops-prod-crew'].Id" --output text)
```

**Send the invitation again** (a new temporary password, valid 7 days). Only for people who have not
chosen their own password yet:

```bash
aws cognito-idp admin-create-user --user-pool-id "$POOL" --username ana@acme.com \
  --message-action RESEND --desired-delivery-mediums EMAIL --profile customer-admin --region eu-north-1
```

**Remove and invite again** (lost phone). Was the phone stolen? Do this at once:

```bash
aws cognito-idp admin-delete-user --user-pool-id "$POOL" --username ana@acme.com \
  --profile customer-admin --region eu-north-1
aws cognito-idp admin-create-user --user-pool-id "$POOL" --username ana@acme.com \
  --user-attributes Name=email,Value=ana@acme.com Name=email_verified,Value=true \
  --desired-delivery-mediums EMAIL --profile customer-admin --region eu-north-1
```

### In GitHub or the Terminal

| You see | Do this |
| --- | --- |
| `make config` says a line is wrong | Fix that line in `project.env`. The message says what it expects |
| `project.env not found` | Run `git fetch && git switch settings` (before Part 9) or `git switch main && git pull` (after). In a repository made from v1.0.0, run `gh variable get PROJECT_ENV > project.env` |
| `SERVICENOW_MODE: read needs CREW_ENABLED=true` | Set `CREW_ENABLED=true`, or `SERVICENOW_MODE=off` |
| `ASSISTANT_ENABLED: needs CREW_ENABLED=true` | Set `CREW_ENABLED=true`, or `ASSISTANT_ENABLED=false` |
| `ASSISTANT_GLOBAL: in … the model … runs only through AWS's global routing` | In your region, Help works only when its questions and files may be processed in any AWS region of the world. Set `ASSISTANT_GLOBAL=true` if that is fine. If not, choose another `ASSISTANT_MODEL` when the message offers it, or leave Help off |
| `MODEL_CHOICE_ENABLED: needs CREW_ENABLED=true` | Set `CREW_ENABLED=true`, or `MODEL_CHOICE_ENABLED=false` |
| `MODEL_TOKENS_PER_DAY: between 1000000 and 1000000000` | Write a whole number between these two, without spaces or commas |
| `MODEL_REVIEW_PROJECT_ID: like proj_abc123, or empty` | Copy the ID of the Bedrock project, or leave it empty ([what it is for](ONBOARDING.md#models-that-aws-may-review)) |
| `Help cannot answer yet. The rest is done` after `make bootstrap` | The models of Help are not on yet. The lines above it say why; see *If not* in Part 12.5 |
| `CREW_RESERVED_CONCURRENCY` is set, and the deploy fails with `ReservedConcurrentExecutions` | Your AWS account's limit is too low. Set it to `0` (Part 5, **One number to look up**) |
| An e-mail about an alarm whose name ends in `-desk-errors` | A message about an alarm or ticket could not be sent, or ServiceNow could not be read for 15 minutes. Open **Cases** and look for *Nobody was reached*, *Note on the ticket not sent* or *could not be sent*, then open **Setup**. When only one of several places failed, the cases can look fine |
| An e-mail about an alarm whose name ends in `-alerts-not-sent` | An alert e-mail could not be sent. Open **Setup**, press **For every project** on the card **Channels**, and send a test under **E-mail** |
| An e-mail about an alarm whose name ends in `-investigation-hours`, `-agent-hours` or `-usage-limit` | The month used more hours than you set, or 80 % of AWS's limit. See **What it costs** in Part 13 |
| An e-mail about an alarm whose name ends in `-model-tokens` | The chosen models used 80 % of `MODEL_TOKENS_PER_DAY`. At the limit they stop until midnight UTC, and AWS's agent writes the fixes |
| An e-mail about an alarm whose name ends in `-model-failures` | A chosen model failed three times or more within an hour. Open the agent: its **Model** says what is wrong (Part 12.6) |
| An e-mail about another alarm of this setup, whose name ends in `-errors` or `-failures` | A part of the setup failed. Look at **Cases** and **Setup** for what is missing. The AWS administrator reads the text in the e-mail, and the log of the function it names in CloudWatch |
| An e-mail about an alarm whose name ends in `-desk-silent` | The part that starts investigations and sends messages has not run for 30 minutes. Until it runs again, look at your alarms in AWS CloudWatch yourself. The AWS administrator reads the text in the e-mail: it says what to check |
| `GITHUB_MODE=app: no GitHub registration for owner …` | Part 4 isn't done, or was done in another region. Do it in the region of `AWS_REGION` |
| `state bucket … not found. Run: make bootstrap` | Do Part 6. Was everything installed before? Then somebody changed `PROJECT_NAME`, `AWS_ACCOUNT_ID` or `TF_STATE_BUCKET`: put the old value back instead |
| `cannot check the state bucket …` | The rest of the line is AWS's own answer. With `(403)`: check `AWS_ACCOUNT_ID` and `TF_STATE_BUCKET`, then do Part 6 again |
| `no valid AWS credentials` | The line that starts with *AWS says* gives the reason. On a computer: sign in with `aws sso login --profile customer-admin`, and start the command with `AWS_PROFILE=customer-admin` |
| `the credentials are for another account than the AWS_ACCOUNT_ID in project.env` | Correct `AWS_ACCOUNT_ID`, or run `make github-setup` again (Part 7) |
| `several registrations for …` | GitHub is registered more than once in AWS. Write one of the numbers in the message after `GITHUB_SERVICE_ID=` in `project.env` |
| `sha256 … does not match` | The download is not the version your repository expects. Nothing is installed. Run it again. Still the same: don't change `VERSION` to get past it, ask whoever gave you this product |
| **Verify release** is red | It waits for the other jobs of the same run. Open the red one of those and read its last lines |
| **Verify release** says `There is no Terraform plan` | The update can't install itself, because nobody checked what it changes in AWS. Is `AWS_PLAN_ROLE_ARN` missing? Do Part 7 again, then **Re-run all jobs**. With `GITHUB_MODE=token` there is never a plan: read what changes, press **Disable auto-merge** if you see it, remove the `auto-merge` label, wait for the check again and press **Merge** |
| A deploy fails with `Nothing was deployed` | The line says which setting is missing or different. Do Part 7 again for a missing variable |
| A deploy fails with `live check: …` | See **If not** in Part 9 |
| `CREW_ENABLED is off, but the crew room still has … agent(s)` | Follow **Turn the crew room off** in Part 13 |
| A deploy fails with `AccessDenied` | Do Part 6 again, then **Re-run failed jobs** on the run |
| `Not authorized to perform sts:AssumeRoleWithWebIdentity` | AWS doesn't recognise your repository. Was it renamed or moved? First correct `DEPLOY_GITHUB_REPOSITORY`. Then run `gh auth login`, do Part 6 again, then **Re-run failed jobs** on the run |
| A deploy fails with `Error acquiring the state lock` | Another install is running, or one was cut off. Check that nobody runs `make deploy` or `make destroy` and that no other deploy runs, then **Re-run failed jobs**. Still the same with nothing running: a lock is left over (below) |
| The issue **Upgrade check failed** appeared | The token from Part 8 expired or lacks the **Workflows** permission. Make a new one and replace `UPGRADE_PR_TOKEN` |
| An upgrade pull request fails **Verify release** with *needs-bootstrap* | Follow **needs-bootstrap** in Part 13 |
| `command not found` or `… is required but not installed` | Install that tool (Part 2), then open a new Terminal |
| `Token has expired` | `aws sso login --profile customer-admin` |
| `Could not resolve to a Repository` or `HTTP 404` from `gh` | Run `gh auth login` again and press **Grant** for your organization (Part 2.1) |
| `Please tell me who you are` | Do the `git config` lines at the end of Part 2.1 |

**A lock that is left over.** Only for the AWS administrator, and only when no install runs anywhere:
deleting the lock of a running install can damage the records of your setup. Change the three
example names to your own. The first is your `TF_STATE_BUCKET`, or when that is empty your
`PROJECT_NAME`, then `-tfstate-` and your account number:

```bash
aws s3 rm s3://acme-ops-tfstate-123456789012/devops-agent/acme-ops-prod.tfstate.tflock \
  --profile customer-admin --region eu-north-1
```

Delete only the file that ends in `.tflock`, nothing else in that bucket.

### Still stuck

1. Read the last red lines of the failed run or command. They almost always name the
   setting or permission that is missing.
2. Look the setting up in `project.env`: the `#` lines above it explain it.
3. The details for every part are in [the setup reference](ONBOARDING.md).
4. Ask whoever gave you this product. Send the message and the name of the step, never a password,
   a key or your `project.env`.

---

## Words used in this guide

| Word | Means |
| --- | --- |
| **Agent** | An AI program from AWS that looks into problems. Each agent works on one project |
| **Agent Space** | AWS's name for one agent's workspace. The Deployed box links to the main one |
| **Alarm** | A warning from AWS CloudWatch when something is wrong, like a full disk |
| **Bootstrap** | Part 6: giving the setup its permissions |
| **Case** | Everything about one alarm or ticket: what happened, what was found and done, and who has it |
| **Channel** | Where your team hears about alarms: in Slack or in Microsoft Teams |
| **Crew room** | The web page where you manage and chat with your agents |
| **Deploy** | Installing or updating everything in your AWS account. Merging to `main` does it |
| **Model** | The AI that reads and writes for an agent. AWS chooses it, or you do (Part 12.6) |
| **GitHub apps** | There can be two. **AWS DevOps Agent** (Part 4) lets the agents read your code and comment on pull requests. Your own app for [code fixes](ONBOARDING.md#code-fixes) opens pull requests with fixes, and lets the crew room list private projects. A private project may have to be added to both |
| **Jira ticket** | A task in your company's Jira. The crew room makes one when a person has to act |
| **Playbook** | A job an agent knows how to do, like "find out why the disk is full" |
| **Project** | One of your GitHub repositories, with one agent on it |
| **Pull request** | A proposed change on GitHub that people can check before it is merged |
| **Region** | The place where AWS runs your things, like Stockholm (`eu-north-1`) |
| **Repository** | A folder of files on GitHub, with its history |
| **Role** | A set of AWS permissions that a program or person can use |
| **State bucket** | Where the setup keeps its records in AWS. Part 6 makes it |
| **Tag** | A small label on something in AWS. `devops-agent-repo` says which project it belongs to |
| **Terminal** | The app where you type commands |
| **Token** | A long password for a program, not a person. For a model: a piece of text, about a short word long, by which AWS bills |
| **Work note** | A note on a ServiceNow ticket for the people who work on it, not for the person who opened it |
