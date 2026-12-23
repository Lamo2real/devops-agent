# Start here: set up AWS Ops Agent, step by step

This guide takes you from nothing to a working setup, one step at a time. Do the steps
in order and don't skip any. Most steps tell you three things:

- **Do this:** what to type or click.
- **You should see:** how you know it worked.
- **If not:** what to do instead.

Plan about **two hours**. Much of it is waiting for things to finish.

> **AWS Ops Agent** was called **AWS DevOps Agent** until December 2026. You still see the
> old name in some places, such as commands and the GitHub app. They are the same thing.

**How to type a command:** copy the grey box, paste it in the Terminal, and press
**Enter**. When a box has several lines, you can paste them all at once. When a command
asks for a password, nothing appears while you type it. That is normal: type it and
press Enter.

---

## What you are building

Your AWS servers and apps send alarms when something goes wrong, like a full disk or a
slow website. With this set up, each alarm goes to an **agent**: an AI helper from AWS
that looks into the problem, finds the cause and tells your team what to do. You manage
your agents in the **crew room**, a web page where you put an agent on a project and
chat with it.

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

If you are not both, book **one hour together** for Parts 4 to 9.1.

### 1.2 Check that you have everything

- [ ] An **AWS account** where your servers and apps run. You need its 12-digit
      number (Part 2.2 shows how to find it).
- [ ] A **region**: the place where AWS runs everything, such as Stockholm
      (`eu-north-1`), Frankfurt (`eu-central-1`) or Ireland (`eu-west-1`). Pick one now
      and use the same one everywhere in this guide. The examples use `eu-north-1`:
      wherever you see it, type your own region instead.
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
      Fill in `ALERT_EMAILS` in Part 5 to get an e-mail when a month passes the hours set
      in `project.env`.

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
| `gh --version` | `gh version 2.60.0` | 2.31 |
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
slow there):

```bash
cd ~
gh repo create your-org/devops-agent --private --clone
cd devops-agent
gh release download --repo Lamo2real/devops-agent --pattern 'devops-agent-starter-*.tar.gz'
tar -xzf devops-agent-starter-*.tar.gz --strip-components=1
rm devops-agent-starter-*.tar.gz
git add -A
git commit -m "Start from the starter"
git branch -M main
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
     (`github.com/your-org` is `your-org`). For a personal account, choose **User**.
   - Permissions: **Read and write**. The agent needs it to comment on pull requests. It
     never pushes code.
   - Leave the verification as it is (*Browser-based callback*) and press **Submit**.
6. GitHub opens. Sign in, press **Authorize**, choose your organization and install the
   app. Choose **All repositories** (simplest), or **Only select repositories** and pick
   the ones your team works on.

**You should see:** back in the AWS console, GitHub is listed as **registered**, with
your organization's name.

**If not:**
- You need to be an owner of the GitHub organization to install the app. Ask the GitHub
  owner to do step 6.
- It shows the wrong organization, or says it failed: remove GitHub under **Capability
  providers** and start again at step 4.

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
| `PROJECT_NAME` | A short name. Small letters, numbers and `-` only | `acme-ops` |
| `CUSTOMER_NAME` | Your company's name | `Acme AB` |
| `AWS_ACCOUNT_ID` | The 12-digit number from Part 2.2 | `123456789012` |
| `AWS_REGION` | Your region from Part 1.2 | `eu-north-1` |
| `ENVIRONMENT` | A word for this setup | `prod` |
| `DEPLOY_GITHUB_REPOSITORY` | Your repository from Part 3, as `org/name` | `acme-ab/devops-agent` |
| `GITHUB_MODE` | `app` | `app` |
| `GITHUB_OWNER` | Your GitHub organization's name | `acme-ab` |
| `GITHUB_REPOS` | **Delete the example names**, so the line reads exactly `GITHUB_REPOS=`. You pick projects in the crew room later | `GITHUB_REPOS=` |
| `ALERT_EMAILS` | Who gets an e-mail if something in the setup itself breaks, or a month passes its agent hours | `ops@acme.com` |
| `CREW_ENABLED` | `true` | `true` |
| `CREW_ADMIN_EMAILS` | The e-mail addresses of everyone who uses the crew room, with a comma between them | `ana@acme.com,li@acme.com` |

Save the file and close it.

**One more check.** Type:

```bash
aws iam list-open-id-connect-providers --profile customer-admin
```

If the answer contains `token.actions.githubusercontent.com`, open `project.env` again
and set `CREATE_GITHUB_OIDC_PROVIDER=false`. If it doesn't, leave it as `true`. If you
get `AccessDenied`, or you have no `customer-admin` profile, ask the AWS administrator
to run this one line and tell you the answer.

**Then check your settings:**

```bash
make config
```

The first time it takes a minute and prints a lot of text. That is normal.

**You should see**, at the end: `project.env is valid (acme-ops-prod, eu-north-1)`.

**If not:** it says `Configuration error in project.env:` and names each line that is
wrong, like `AWS_ACCOUNT_ID: '12345' has an invalid format (12 digits)`. Fix those
lines and run `make config` again until it says *valid*.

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
`make config` refuses anything that looks like one.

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

**Do this:**

```bash
git switch settings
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
  make github-setup      (uses the gh CLI; or follow README.md by hand)
```

Ignore the *README.md* note: Part 7 does this for you.

**If not:**
- `cannot get credentials for profile` or `Token has expired`: sign in again with
  `aws sso login --profile customer-admin`, then run the command again. Still the same
  after signing in: update the AWS CLI (Part 2).
- `cannot ask GitHub for the OIDC subject format`: `gh` isn't signed in on this computer,
  or can't see the repository. Run `gh auth login`, press **Grant** for your organization
  (Part 2.1), then run the command again. No GitHub account? Set
  `DEPLOY_GITHUB_OIDC_SUB_PREFIX` by hand ([how](ONBOARDING.md#bootstrap-without-github-access)).
- `github_oidc_sub_prefix must look like …`: `gh` can't see the repository. Do the same.
- `AccessDenied`: your AWS role isn't an administrator. Ask one to run this part.
- `credentials are for account … but project.env says AWS_ACCOUNT_ID=…`: you are
  signed in to another account. Sign in to the right one, or fix `AWS_ACCOUNT_ID`.
- `project.env not found. Run: cp project.env.example project.env`: run `git switch settings` first.

It is safe to run this again at any time. It only changes what is missing.

---

## Part 7. Connect GitHub Actions (5 minutes)

Who: the **GitHub owner**.

GitHub Actions is the robot in your repository that installs and updates everything.

**Not the person who did Part 5?** Do Part 2 first, then get a copy:
`cd ~ && gh repo clone your-org/devops-agent && cd devops-agent`.

**Do this:**

```bash
git switch settings
make github-setup
```

**You should see**, at the end: `GitHub Actions is connected.` On GitHub, your
repository's **Settings, Environments** now shows an environment with the name from
`ENVIRONMENT`.

**If not:**
- `project.env not found. Run: cp project.env.example project.env`: you aren't on the settings branch. Run `git switch settings`.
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

---

## Part 9. Install it (20 minutes, mostly waiting)

Who: anyone with access to the repository.

**Do this:**

1. Open the pull request from Part 5 on GitHub (the repository's **Pull requests** tab).
2. It was made before GitHub Actions was connected, so its checks must run again. Click
   **Close pull request**, then **Reopen pull request**.
3. Wait until the checks at the bottom of the pull request show a **green tick**
   (about 5 minutes).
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
- **No Deployed box:** the box only appears on a deploy that finished green, from a
  version of the product that has it. Look in the run's **Deploy** step instead, for the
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
right after the first install, AWS can need a moment.

### 9.2 Confirm the e-mails

Who: everyone in `ALERT_EMAILS`.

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
4. Choose your own password: at least 12 characters, with a capital letter, a small
   letter and a number. Press **Save password**.
5. The page shows a square picture (a QR code). Open your authenticator app, tap
   **+** or **Add**, and scan the picture. (On the phone itself? Press **Open in
   authenticator app**, or **Can't scan? Type a code instead**.)
6. Type the 6-digit code from the app and press **Finish setting up**.

**You should see:** the crew room, with **Your agents** and your projects.

**Install it like an app (optional):** in Chrome or Edge, click the install icon at the
right of the address bar. On an iPhone, tap **Share**, then **Add to Home Screen**.

**If not:** find the message in [Sign-in problems](#sign-in-problems).

---

## Part 11. Put your first agent to work (10 minutes)

Who: anyone who can sign in to the crew room.

**Do this:**

1. **Add a project.** A project is one of your GitHub repositories. Press **Add a
   project** at the top. Next to your project, press **Add**. Not in the list? Type its
   name under **Not in the list?** and press **Add**. Then press **Done**.
2. **Make an agent.** Under **Your agents**, press **Add an agent**, give it a name,
   and press **Add**.
3. **Put the agent on the project.** Drag the agent onto the project card. (On a phone
   or tablet, or without a mouse: tap or click the agent, then press **Send <agent>
   here** on the project.) A new agent says **Not started yet** until step 5.
4. **Choose what it can do.** The **Setup** tab lists playbooks, the jobs the agent
   knows. Press **Use recommended** to start with a good set. Each playbook says what it
   lets the agent do: **Looks only**, **Suggests changes** (for a person to approve), or
   **Fixes automatically** (an automatic fix runs on its own).
5. Press **Start agent**. It takes a minute or two.
6. **Talk to it.** Open the **Chat** tab and ask something, like
   *"What happened in the last 24 hours?"*.

**You should see:** the agent on the project card, with the words **Ready to help**,
and answers in the chat.

**If not:** the agent shows **Needs a hand**, or a message says *… couldn't get
started*: see [In the crew room](#in-the-crew-room).

**Changes you haven't saved** stay with the agent while you look at something else, and
its card says **Unsaved**. Press **Save changes** to keep them, or **Discard** to drop
them. Reloading the page or signing out drops them too.

**Your own playbooks:** on the **Setup** tab, press **Add your own playbook**. Write
when to use it, what to check, and who to tell. **What the agent reads** shows the
exact text the agent gets.

### 11.1 Make sure alarms reach the right agent

Who: whoever owns the project's alarms in AWS.

An alarm goes to the agent on a project when the alarm, or the server or app it watches,
has the **tag** `devops-agent-repo` with the repository's name as its value, without the
organization. For example `devops-agent-repo=orders-service`. The alarm's name doesn't
matter then.

An alarm without that tag is looked into only when its **name** starts with `symptom-`,
for example `symptom-orders-slow`. It then goes to the main agent, not to a project's.

**Do this:**

1. In the AWS console, open **CloudWatch**, then **Alarms**.
2. Open the alarm, then **Tags**, **Manage tags**, **Add new tag**. Key:
   `devops-agent-repo`. Value: the repository's name. Save.

If your projects use Terraform, add the tag there instead (for example in the AWS
provider's `default_tags`), so every new alarm gets it.

**You should see:** the next time the alarm goes off, its project's agent shows
**Working on it…** in the crew room.

**If not:** check the spelling of the tag and its value. Both must match exactly, and the
project must have a started agent.

---

## Part 12. Extras (only what you need)

Each extra is optional. Do them in any order, at any time later.

| Extra | What it does | How |
| --- | --- | --- |
| **Slack messages** | The project's Slack channel hears "We're on it", "Fixed" or "You need to act" | [Slack](ONBOARDING.md#slack) |
| **Failed GitHub Actions runs** | A failed build or deploy goes to the project's agent, which finds out why | [GitHub Actions failures](ONBOARDING.md#github-actions-failures) |
| **Code fixes** | The agent opens a pull request that fixes the cause, like a bigger disk, for a person to merge | [Code fixes](ONBOARDING.md#code-fixes) |
| **Full-disk fix** | A full disk is grown on its own, after a snapshot | Set `DISK_REMEDIATION_ENABLED=true` and `FIRST_CONTACT_EMAILS` (see the lines in `project.env`) |

**Before you merge an extra**, look it up in
[this table](ONBOARDING.md#when-the-admin-must-run-the-bootstrap-again). All four need
Part 6 run again first, on the branch with the change.

If a button or setting in this guide isn't in your crew room yet, your version is
older: it arrives with the next update (Part 13).

**To change any setting:** make a branch, edit `project.env`, run `make config`, open a
pull request, wait for the green tick, and merge. Merging installs the change.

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

Next time, use another branch name than `change-settings`, like `change-settings-2`.

---

## Part 13. Everyday life

### Updates

Every weekday morning, your repository checks for a new version. When there is one, it
opens a pull request called **Upgrade AWS DevOps Agent to vX.Y.Z**. Look at its label:

| Label | What you do |
| --- | --- |
| `auto-merge` | Nothing. It installs itself once its checks pass |
| `needs-review` | Read what changed at the top of the pull request, then press **Merge** |
| `needs-bootstrap` | See below |

**`needs-bootstrap`:** the AWS administrator does Part 6 on the pull request's branch
first:

1. Find the branch name at the top of the pull request, after *wants to merge … from*.
2. In the Terminal: `git fetch && git switch <branch name>`, then
   `AWS_PROFILE=customer-admin make bootstrap`, and answer `yes`.
3. On the pull request, remove the `needs-bootstrap` label (click the gear next to
   **Labels**).
4. Wait for the green tick and press **Merge**.

**To go back** to the version before: open the merged upgrade pull request and press
**Revert**, then merge the new pull request. If its check says `unknown setting`, delete
that line from `project.env` on the same pull request: the older version does not have it.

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

Remove every agent in the crew room first. Then set `CREW_ENABLED=false` and merge. While
agents are left, the deploy stops and says so: without the crew room, nobody could manage
them, and they would keep costing money. The board and the chats are deleted.

### Add or remove a crew room user

Add or remove their address in `CREW_ADMIN_EMAILS` and merge, as in Part 12. A new
person gets the e-mail from Part 10. A removed person can't sign in any more.

### Remove everything

Who: the **AWS administrator**.

**First stop the updates**, or the next one can install everything again. On GitHub, open
your repository's **Actions**, click **upgrade** on the left, then the **…** menu,
**Disable workflow**. Then close any open upgrade pull requests.

**Do this:**

```bash
git switch main && git pull
AWS_PROFILE=customer-admin make destroy
```

It first lists, in yellow `warning:` lines, what it will delete: the agents, their
webhook secrets and the Slack setup. Then it asks **Destroy all of this? (yes/no)**.
Type `yes`. Anything else stops it, and nothing is deleted.

**You should see:** it ends without an `error:` line. The agents, the crew room and the
alarms setup are gone. The permissions from Part 6 and the state bucket stay, so you
can install again later. To do that, enable the **upgrade** workflow again,
then open **deploy** in **Actions** and press **Run workflow**.

---

## When something goes wrong

Find the message you see, then do what the right column says.

### In the crew room

| You see | What it means | Do this |
| --- | --- | --- |
| *Your admin needs to finish connecting GitHub before you can add projects* | `GITHUB_OWNER` is empty | Set `GITHUB_OWNER` in `project.env` and merge (Part 12) |
| *GitHub isn't connected yet* or *Once your admin connects GitHub* | GitHub isn't registered in AWS for this setup | Check `GITHUB_MODE=app` in `project.env`. Do Part 4, in the region of `AWS_REGION`. Then merge any change (Part 12) |
| *… wasn't found on GitHub. If it's private, add it with its number* | The name is wrong, or the project is private and the crew room can't see it | Check the spelling. For a private project: open **How do I find the number?** under the box, run the command it shows in the Terminal (someone with access to the project), and type the number it prints |
| *… wasn't found on GitHub. Check the name; if it's private, ask your admin to let the GitHub key for code fixes see it* | The project is private, and the code-fixes GitHub app isn't installed on it | Check the spelling. The GitHub owner adds the project to the code-fixes GitHub app ([Code fixes](ONBOARDING.md#code-fixes), step 2) |
| *GitHub is busy right now* | GitHub limits how often it can be asked | Wait a few minutes, then try again |
| *That project already has an agent* | Each project has one agent | Use the agent that is already there, or take it off first |
| *Your team is full (12 agents)* | The most agents you can have | Remove an agent you don't use |
| *… couldn't get started*, or the agent shows **Needs a hand** | AWS refused to start the agent | Click **Details** in the message. It shows what AWS said. `AccessDenied`: run Part 6 again. `ServiceQuotaExceeded` or `LimitExceeded`: your AWS account has a limit; ask AWS Support to raise it. Anything else: press **Try again** after a minute |
| *This needs a quick change by your admin* | A setting in `project.env` is missing | Open **Details** if there is one, fix the setting, merge (Part 12) |
| *Slack can't be set up from here yet* or *Slack isn't connected yet* | Slack isn't connected | Do the Slack extra (Part 12) |
| *Check that @Amazon Q is in the channel* | The Slack channel can't receive messages | In that channel, type `/invite @Amazon Q` |
| *Code fixes are off* | The agent suggests changes, but doesn't open pull requests | Do the code fixes extra (Part 12), or make the changes by hand |
| *… was changed while you were editing* | Someone else saved this agent. What you typed is still there | Read the note at the top of **Setup**, press **See their version** if you both changed the same thing, then save again |
| *We couldn't check your sign-in just now* | A short network or AWS problem. You stay signed in | Wait a moment and try again |
| *This project is already here as …* | The project was renamed on GitHub | Take the agent off the old name and save, remove the old name, then add the new one and choose its Slack channel again |
| *… is still linked to the old …* | The project was deleted and made again on GitHub (or its number was corrected) while an agent works on it | Take the agent off the project and save, add the project again, then put the agent back |
| *Reload the page to see the latest* | Someone changed it in another window | Reload the page |
| *Something went wrong on our side* | Something unexpected broke | Reload the page and try again. If it keeps happening, see [Still stuck](#still-stuck) |

### Sign-in problems

| You see | Do this |
| --- | --- |
| **No e-mail came** | Look in the spam folder. Still nothing: the AWS administrator sends it again (below) |
| *Your invitation has expired* | The AWS administrator sends it again (below) |
| **Wrong e-mail or password** | Type the temporary password by hand. Copying often adds a space at the end |
| *Your sign-in timed out* | You took more than 15 minutes. Sign in again with the same password |
| *That code didn't match* or *That code has expired* | Type the newest code from the app. Still wrong: on your phone, set the date and time to **automatic** |
| *Too many tries* | Wait a minute, then try again |
| **Forgot the password** | On the sign-in page, click **Forgot your password?**. A code arrives by e-mail |
| *Ask your admin to reset your sign-in code* (lost or new phone) | The AWS administrator removes you and invites you again (below). Then do Part 10 again |
| *This account is turned off* | The AWS administrator invites you again (below) |
| **I lost the crew room address** | Ask the person who did Part 9. It is also at the top of every green **deploy** run in the repository's **Actions** tab, in the **Deployed** box |

**For the AWS administrator.** Change `acme-ops-prod` to your `PROJECT_NAME` and
`ENVIRONMENT` with a `-` between them, `eu-north-1` to your region, and `ana@acme.com`
to the person's e-mail. First, find the user pool:

```bash
POOL=$(aws cognito-idp list-user-pools --max-results 60 --profile customer-admin --region eu-north-1 \
  --query "UserPools[?Name=='acme-ops-prod-crew'].Id" --output text)
```

**Send the invitation again** (a new temporary password, valid 7 days):

```bash
aws cognito-idp admin-create-user --user-pool-id "$POOL" --username ana@acme.com \
  --message-action RESEND --desired-delivery-mediums EMAIL --profile customer-admin --region eu-north-1
```

**Remove and invite again** (lost phone, or a turned-off account):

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
| `project.env not found. Run: cp project.env.example project.env` | Run `git switch settings` (before Part 9) or `git switch main && git pull` (after) |
| `GITHUB_MODE=app: no GitHub registration for owner …` | Part 4 isn't done, or was done in another region. Do it in the region of `AWS_REGION` |
| `state bucket … not found. Run: make bootstrap` | Do Part 6 |
| A deploy fails with `AccessDenied` | Do Part 6 again, then **Re-run failed jobs** on the run |
| `Not authorized to perform sts:AssumeRoleWithWebIdentity` | AWS doesn't recognise your repository. Run `gh auth login`, do Part 6 again, then **Re-run failed jobs** on the run |
| A deploy fails with `Error acquiring the state lock` | Two installs ran at once. Wait 5 minutes, then **Re-run failed jobs** |
| The issue **Upgrade check failed** appeared | The token from Part 8 expired or lacks the **Workflows** permission. Make a new one and replace `UPGRADE_PR_TOKEN` |
| An upgrade pull request fails **Verify release** with *needs-bootstrap* | Follow **needs-bootstrap** in Part 13 |
| `command not found` or `… is required but not installed` | Install that tool (Part 2), then open a new Terminal |
| `Token has expired` | `aws sso login --profile customer-admin` |
| `Could not resolve to a Repository` or `HTTP 404` from `gh` | Run `gh auth login` again and press **Grant** for your organization (Part 2.1) |
| `Please tell me who you are` | Do the `git config` lines at the end of Part 2.1 |

### Still stuck

1. Read the last red lines of the failed run or command. They almost always name the
   setting or permission that is missing.
2. Look the setting up in `project.env`: the `#` lines above it explain it.
3. The details for every part are in [the setup reference](ONBOARDING.md).

---

## Words used in this guide

| Word | Means |
| --- | --- |
| **Agent** | An AI helper from AWS that looks into problems. Each agent works on one project |
| **Agent Space** | AWS's name for one agent's workspace. The Deployed box links to the main one |
| **Alarm** | A warning from AWS CloudWatch when something is wrong, like a full disk |
| **Bootstrap** | Part 6: giving the setup its permissions |
| **Crew room** | The web page where you manage and chat with your agents |
| **Deploy** | Installing or updating everything in your AWS account. Merging to `main` does it |
| **Playbook** | A job an agent knows how to do, like "find out why the disk is full" |
| **Project** | One of your GitHub repositories, with one agent on it |
| **Pull request** | A proposed change on GitHub that people can check before it is merged |
| **Region** | The place where AWS runs your things, like Stockholm (`eu-north-1`) |
| **Repository** | A folder of files on GitHub, with its history |
| **Role** | A set of AWS permissions that a program or person can use |
| **State bucket** | Where the setup keeps its records in AWS. Part 6 makes it |
| **Terminal** | The app where you type commands |
| **Token** | A long password for a program, not a person |
