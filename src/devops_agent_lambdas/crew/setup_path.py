"""Setup: one numbered path to a crew room that works, and what is connected after that.

    GET  /api/setup                 {readyAt, current, steps, help: {state, help}}; ?fresh=1 asks AWS again.
                                    models: {state: ok | warn, help} too when agents can have a model
    PUT  /api/setup/skip            {step, skip}: an optional step, for later. Answers like GET
    POST /api/setup/try             {repo}: starts a test case, {caseId}

The server decides what is done, from what is really there, so the path is the same for everyone and
on every device. Titles, pictures and button words are the page's (web/path.js), by the step's id:

    {id, optional, state: done | todo | waiting | problem | skipped, who: [...], proof, help,
     details: [{id, ok, plain, state?}], adminText: [{who, text}], data}

Each step looks on its own: one that cannot look says so and leaves the others alone. The first time
all of 2 to 7 are done is stored (SETTING/setup readyAt) and never cleared: later trouble is shown on
a card, and nobody is sent back to the start.

  SETTING/setup  {skipped: {step: at}, tryCase, tryAt, triedAt, readyAt}

A message counts as heard only where a person confirmed that a test arrived: AWS takes a message for a
Slack channel also when nobody can read it there.
"""

from __future__ import annotations

import logging
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Callable

from botocore.exceptions import BotoCoreError, ClientError

from .. import cases, channels, notify, projects
from ..table import db
from . import account_routes, app, channel_routes, desk_routes, github, jira_routes, model_routes, tools

LOG = logging.getLogger(__name__)

Step = dict[str, Any]
PATH = ("aws", "github", "project", "agent", "messages", "alarms", "try")
OPTIONAL = ("servicenow", "jira", "tools", "accounts", "code-fixes")
TRY_AGAIN = 10 * 60          # a second press this soon opens the same test case
JUST_NOW = 60                # so long a started test may take to have its case
REAL_CASES = 30 * cases.DAY  # how far back a real case is looked for as proof
NO_LOOK = "We could not look just now. Try again."
# What the page reads of these steps, also when one could not look.
EMPTY: dict[str, dict[str, Any]] = {"tools": {"names": []}, "jira": {"site": "", "routes": []}, "accounts": {"accounts": []}}
REGIONS = {
    "us-east-1": "N. Virginia", "us-east-2": "Ohio", "us-west-1": "N. California", "us-west-2": "Oregon",
    "eu-north-1": "Stockholm", "eu-west-1": "Ireland", "eu-west-2": "London", "eu-west-3": "Paris",
    "eu-central-1": "Frankfurt", "eu-central-2": "Zurich", "eu-south-1": "Milan", "eu-south-2": "Spain",
    "ap-southeast-1": "Singapore", "ap-southeast-2": "Sydney", "ap-northeast-1": "Tokyo", "ap-northeast-2": "Seoul",
    "ap-south-1": "Mumbai", "ca-central-1": "Canada", "sa-east-1": "São Paulo",
}


def _region() -> str:
    code = os.environ.get("AWS_REGION", "")
    return f"{REGIONS[code]} ({code})" if code in REGIONS else code


def _step(state: str, who: list[str], proof: str = "", help: str = "", **more: Any) -> Step:
    return {"state": state, "who": who, "proof": proof, "help": help, "details": [], "adminText": [], "data": {}, **more}


def _detail(name: str, ok: bool | None, plain: str, **more: Any) -> dict[str, Any]:
    return {"id": name, "ok": ok, "plain": plain, **more}


def _setting_text(line: str, why: str) -> list[dict[str, str]]:
    return [{"who": "admin", "text": f"Hi. {why} Please set this line in project.env of our crew room's repository and merge the change:\n\n{line}"}]


# --- the path ------------------------------------------------------------------------------------

def _aws(req: Any, row: Step) -> Step:
    account = os.environ.get("ACCOUNT_ID", "")
    shown = " ".join(account[i:i + 4] for i in range(0, len(account), 4))
    return _step("done", ["you"], f"Account {shown}, {_region()}. You are signed in.",
                 data={"accountId": account, "region": os.environ.get("AWS_REGION", "")})


def _github(req: Any, row: Step) -> Step:
    look = req.deps["crew"].github_service(desk_routes.wants_fresh(req.event))
    owner, region, state = os.environ.get("GITHUB_OWNER", ""), os.environ.get("AWS_REGION", ""), look["state"]
    kind = "Organization" if os.environ.get("GITHUB_OWNER_TYPE") == "organization" else "User"
    data = {"owner": owner, "kind": kind, "mode": os.environ.get("GITHUB_MODE", ""), "consoleUrl": f"https://{region}.console.aws.amazon.com/aidevops/home?region={region}"}
    who = ["github-owner", "aws-admin"]
    if state == "connected":
        return _step("done", who, f"Connected to {owner}", data=data)
    if state == "unknown":
        return _step("problem", who, help=NO_LOOK, data=data)
    if state == "token":
        return _step("problem", ["admin"], help=req.deps["crew"].github_refusal(look), data=data,
                     adminText=_setting_text("GITHUB_MODE=app", "The agents of our crew room need the GitHub app, and GitHub is connected with a token now."))
    if state == "no-owner":
        return _step("todo", ["admin"], help="Your admin has to say first which GitHub account this crew room is for.", data=data,
                     adminText=_setting_text("GITHUB_OWNER=your-github-organization", "Our crew room does not know our GitHub account yet."))
    text = (f"Hi. Our crew room needs to read our code on GitHub, so that its agents can find the cause of a problem. "
            f"Please connect the GitHub account {owner} to AWS Ops Agent. It takes about 5 minutes.\n\n"
            f"1. Sign in to the AWS console and open AWS Ops Agent in the Region {_region()}.\n"
            "2. Open Capability providers, then GitHub, and press Register.\n"
            f"3. Choose App registration and {kind}, and type the name {owner}. Choose Read and write, then press Submit.\n"
            f"4. GitHub opens. Pick {owner} and press Install. An owner of the GitHub account has to do this.")
    problem = req.deps["crew"].github_refusal(look) if state == "other-owner" else "Not connected yet."
    return _step("problem" if state == "other-owner" else "todo", who, help=problem, data=data,
                 adminText=[{"who": "github-owner", "text": text}])


def _project(req: Any, row: Step) -> Step:
    names = [r["name"] for r in sorted(req.deps["store"].list("REPO"), key=lambda r: r.get("importedAt", 0))]
    if names:  # GitHub is not asked: the dialog looks for itself
        return _step("done", ["you"], names[0] if len(names) == 1 else f"{len(names)} projects", data={"name": names[0], "privateVisible": None})
    try:
        private: bool | None = bool(app.github_reader().private_visible)
    except Exception:  # noqa: BLE001 - only decides what the dialog shows first
        LOG.warning("could not see whether private projects are listed", exc_info=True)
        private = None
    return _step("todo", ["you"], data={"name": "", "privateVisible": private})


def _agent(req: Any, row: Step) -> Step:
    store, known = req.deps["store"], app.skills()
    repos = [r["name"] for r in sorted(store.list("REPO"), key=lambda r: r.get("importedAt", 0))]
    agents = [app.public_agent(a, known) for a in sorted(store.list("AGENT"), key=lambda a: a.get("createdAt", 0))]
    applied = {a["id"]: (a.get("applied") or {}) for a in store.list("AGENT")}
    placed = [a for a in agents if a["repos"]]

    def data(agent: dict[str, Any] | None) -> dict[str, str]:
        return {"id": agent["id"] if agent else "", "name": agent["name"] if agent else "",
                "repo": agent["repos"][0] if agent and agent["repos"] else repos[0] if repos else ""}

    running = [a for a in placed if a["status"] == "ready" and applied[a["id"]].get("agentSpaceId")]
    broken = [a for a in placed if a["status"] == "error"]
    if broken and (not running or row.get("readyAt")):
        agent = broken[0]
        who, text = ["you"], []
        if agent["error"].startswith("AWS cannot see "):
            who = ["github-owner"]
            text = [{"who": "github-owner", "text":
                     f"Hi. Please let AWS read the repository {agent['repos'][0]} on GitHub. In the settings of {os.environ.get('GITHUB_OWNER', 'our GitHub account')}, "
                     f"open GitHub Apps (Installed GitHub Apps), press Configure at AWS DevOps Agent, and add {agent['repos'][0]} under Repository access."}]
        return _step("problem", who, help=agent["error"], adminText=text, data=data(agent))
    if running:
        agent = running[0]
        proof = f"{agent['name']} works on {agent['repos'][0]}" if len(running) == 1 else f"{len(running)} agents at work"
        return _step("done", ["you"], proof, data=data(agent))
    starting = next((a for a in placed if a["status"] == "deploying"), None)
    if starting:
        return _step("waiting", ["you"], help=f"{starting['name']} is getting ready. This takes a minute or two.", data=data(starting))
    return _step("todo", ["you"], data=data((placed or agents or [None])[0]))


SLACK_TEXT = ("Hi. Our crew room posts in Slack when something is wrong. Please connect our Slack workspace to AWS, once. An AWS admin and a "
              "Slack admin do it together, in about 5 minutes. No password or key is stored.\n\n"
              "1. In the AWS console, open Amazon Q Developer in chat applications.\n"
              "2. Under Configure a chat client, choose Slack, then Configure. Slack opens: check the workspace and press Allow.\n"
              "3. AWS then shows a workspace ID that starts with T. Please send me that ID.")
AGENT_IN_SLACK = {
    "off": (None, "Not set up"),
    "pending-confirmation": (None, "Press Authorize on the message from AWS in your channel."),
    "invalid": (False, "AWS says this link does not work. Open the channel here and send a test."),
    "ok": (True, "The agent posts its findings here"),
}


def _just_removed(notices: dict[str, Any]) -> bool:
    """Was the very last channel removed after somebody last said that e-mail arrives?"""
    gone = [r["expires_at"] - channels.KEEP_GONE for r in db().query("CHANNEL-GONE")]
    return bool(gone) and not channels.known() and max(gone) >= notices["emailConfirmedAt"]


def _messages(req: Any, row: Step) -> Step:
    notices, fresh = channel_routes.notify_view(reads_only=req.reads_only), desk_routes.wants_fresh(req.event)
    details = []
    for c in notices["channels"]:
        plain = c["problem"] or ("" if c["confirmedAt"] else "Send a test message and say if it arrived.")
        details.append(_detail(c["id"], False if c["problem"] else bool(c["confirmedAt"]) or None, plain))
    names = [c["name"] for c in notices["channels"] if c["confirmedAt"] and not c["problem"]]
    mail = notices["emailsSet"] and bool(notices["emailConfirmedAt"]) and not notices["emailProblem"]
    known, own = channels.known(), []
    for repo in req.deps["store"].list("REPO"):
        for c in channels.of(repo, repo["name"], known):
            problem = channels.problem_of(c)
            if problem and all(d["id"] != c["id"] for d in details):  # it may be used in several places
                details.append(_detail(c["id"], False, problem))
            if c["confirmedAt"] and not problem:
                own.append(f"{c['name']} for {repo['name']}")
    # Messages go to the default channels that are saved, and by e-mail only without one (notify.targets).
    if names or not notices["channels"]:
        names += own + (["E-mail"] if mail else [])
    if not notices["emailsSet"]:
        details.append(_detail("email", None, "Your admin has not set an address for alerts."))
    elif notices["emailProblem"]:
        details.append(_detail("email", False, notices["emailProblem"]))
    else:
        details.append(_detail("email", bool(notices["emailConfirmedAt"]) or None, "" if notices["emailConfirmedAt"] else "Send a test e-mail and say if it arrived."))

    with ThreadPoolExecutor(10) as pool:
        agents = req.deps["store"].list("AGENT")
        if not req.reads_only:
            agents = list(pool.map(lambda a: app.refresh_slack(a, again=fresh), agents))
    states = [link.get("status", "") for a in agents for link in channels.slack_links(a.get("applied") or {}).values()]
    mine = "off" if not states else next((s for s in ("pending-confirmation", "invalid") if s in states), "ok")
    details.append(_detail("slack-agent", *AGENT_IN_SLACK[mine], state=mine))

    more: dict[str, Any] = {"details": details, "data": {"slackTeamId": channel_routes.slack_team()}, "adminText": [{"who": "slack-admin", "text": SLACK_TEXT}]}
    if not notices["emailsSet"]:
        more["adminText"] += _setting_text("ALERT_EMAILS=team@your-company.example", "The crew room has no address for alert e-mails yet.")
    problem = next((d["plain"] for d in details if d["ok"] is False), "")
    if problem and (row.get("readyAt") or not names):  # on the way one that works is enough
        return _step("problem", ["you"], help=problem, **more)
    # Once Setup was finished, a way that is gone or was never proven is something to repair. A confirmed e-mail is enough.
    if row.get("readyAt") and not any(c["confirmedAt"] for c in notices["channels"]):
        text = ("Nobody has said that messages arrive in the channel for every project. Send a test message there." if notices["channels"] else
                "The last channel is gone, so messages go by e-mail. Connect a channel, or send a test e-mail and say if it arrived." if mail and _just_removed(notices) else
                "" if mail else
                "Alarms without a project go by e-mail only, and nobody has said that it arrives. Choose a channel for every project." if notices["emailsSet"] else
                "Alarms without a project reach nobody. Choose a channel for every project.")
        if text:
            return _step("problem", ["you"], help=text, **more)
    if names:
        return _step("done", ["you"], names[0] if len(names) == 1 else f"{names[0]} and {len(names) - 1} more", **more)
    waiting = next((d["plain"] for d in details if channels.ID.fullmatch(d["id"]) and d["ok"] is None), "")
    if waiting and mail:
        label = next(c["name"] for c in notices["channels"] if not c["confirmedAt"])
        waiting = f"Messages go to {label} and not by e-mail. Send a test message there and say if it arrived, or stop using it."
    return _step("todo", ["you", "slack-admin"], help=waiting, **more)


def _alarms(req: Any, row: Step) -> Step:
    check = desk_routes.last_check(req.now, {r["sk"]: r for r in cases.routes()}, desk_routes.known_projects(req))
    if not check:
        return _step("todo", ["you"], data={"total": 0, "placed": 0, "unplaced": 0})
    total, placed = check["total"], check["placed"]
    data = {"total": total, "placed": placed, "unplaced": max(0, total - placed)}
    proof = (f"{placed} of {total} have a project" if total else
             f"No alarm here needs a project. {check['ignored']} {'is' if check['ignored'] == 1 else 'are'} left alone." if check["ignored"] else
             "No alarms here yet. New ones are found on their own.")
    if check["noAgent"]:
        proof += f", but {', '.join(x['name'] for x in check['noAgent'])} has no agent at work" if len(check["noAgent"]) == 1 else f", but {len(check['noAgent'])} projects have no agent at work"
    if check["state"] != "done" and cases.setting("alarm-check").get("doneAt"):  # one check has finished: that stays
        return _step("done", ["you"], proof, data=data, help="We are looking at your alarms again. This can take a few minutes." if check["state"] == "running"
                     else "The last check did not finish. These numbers are from the one before.")
    if check["state"] == "running":
        return _step("waiting", ["you"], help="We are looking at your alarms. This can take a few minutes.", data=data)
    if check["state"] == "failed":
        return _step("problem", ["you"], help="The last check did not finish. Press Check my alarms again.", data=data)
    return _step("done", ["you"], proof, data=data)


def _proven(repo: str, at: int) -> set[str]:
    """Where a message about this project is heard: the targets (see notify.targets) of which a person said
    that a test arrived, and that have not become another channel since `at`."""
    own, default = (db().get("REPO", repo) or {}) if repo else {}, cases.setting("notify")

    found, rows = set(), channels.known()
    for there, end in ((channels.of(own, repo, rows) if own else [], ""), (channels.of(default, "", rows), "-default")):
        for c in reversed(there):  # the first of each kind is meant by a target without an id
            heard = c["confirmedAt"] and c["setAt"] // 1000 <= at
            found.discard(c["kind"] + end)
            found |= {c["kind"] + end, f"{c['kind']}{end}:{c['id']}"} if heard else set()
    return found | ({notify.EMAIL} if channel_routes.emails_set() and default.get("emailConfirmedAt") else set())


def _progress(case: dict[str, Any] | None) -> dict[str, Any]:
    """How far a test case is: over (it ended well), told, went (all the way), and lost ("messages"):
    it went where nobody hears it."""
    if not case:
        return {"going": False, "over": False, "told": False, "went": False, "lost": ""}
    sent = case.get("sentTo") or {}
    proven = _proven(case["repo"], case["stateAt"]) if sent else set()
    last = set(sent.get(cases.TEST_END) or ())
    over = case["reason"] == "test-done"
    went = over and bool(last & proven)
    lost = "messages" if case.get("delivery") == "failed" or over and last and not went else ""
    return {"going": case["state"] in (cases.NEW, cases.INVESTIGATING), "over": over, "went": went, "lost": lost,
            "told": went or bool(set(sent.get(cases.TEST_START) or ()) & proven)}


def _try(req: Any, row: Step) -> Step:
    case = cases.get(row["tryCase"]) if row.get("tryCase") else None
    far = _progress(case)
    last = max((r.get("seenAt") or 0 for r in cases.routes()), default=0)
    data = {"caseId": case["sk"] if case else "", "seen": bool(case), "looked": bool(case and case.get("taskId")),
            "told": far["told"], "lost": far["lost"], "lastRealAlarmAt": last}
    if not row.get("triedAt") and (far["went"] or _real_case(req.now)):
        if not req.reads_only:
            db().transact([{"update": ("SETTING", "setup"), "set": {"triedAt": req.now}, "if": [("triedAt", "missing")]}])
        row = {**row, "triedAt": req.now}
    if row.get("triedAt"):
        return _step("done", ["you"], "The test went all the way to your team" if far["went"] else "A case went all the way to your team", data=data)
    if not case:
        return _step("todo", ["you"], data=data)
    if case.get("delivery") == "failed":
        return _step("problem", ["you"], help="We could not reach your team. Send a test message under Where your team hears it. Then try again.", data=data)
    if far["lost"]:
        return _step("problem", ["you"], help="The test is over, but nobody has said that messages arrive where it went. Send a test message under Where your team hears it, and say if it arrived.", data=data)
    if not far["going"] and not far["over"]:
        return _step("problem", ["you"], help=f"The test stopped. {case.get('reasonText') or ''}".strip(), data=data)
    return _step("waiting", ["you"], data=data, help="The agent is done. The last message is on its way." if far["over"] else
                 "The agent is looking. The test is over when its answer has reached your team." if data["looked"] else
                 "The test is running. The first message comes within a few minutes.")


def _real_case(now: int) -> bool:
    """Has a real case gone all the way: seen, looked at, and told where people hear it?"""
    since = datetime.fromtimestamp(now - REAL_CASES, timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    done = [cases.HANDED_OVER, cases.PR_OPEN, cases.MERGED, cases.FIXED, cases.SETTLED]
    found = db().query("CASE", start=since, limit=20, where=[("taskId", ">", ""), ("delivery", "=", "ok"), ("test", "missing"), ("state", "in", done)])
    news = notify.note("news", notify.UPDATE, "")
    return any(set(notify.targets(case, news)) & _proven(case["repo"], case["stateAt"]) for case in found)


# --- whenever they like --------------------------------------------------------------------------

def _servicenow(req: Any, row: Step) -> Step:
    who = ["servicenow-admin", "you"]
    if desk_routes.servicenow_mode() == "off":
        return _step("todo", ["admin"], help="Your admin has to turn this on first.",
                     adminText=_setting_text("SERVICENOW_MODE=read", "I would like our agents to take ServiceNow tickets."))
    text = [{"who": "servicenow-admin", "text":
             "Hi. Our crew room would like to read our ServiceNow tickets, so that an agent can look for the cause. Please make a user for it that may read incidents, "
             "and an OAuth client for that user (client credentials). Then give me three things, with a password manager: the address of our instance, "
             "the client ID and the client secret. The setup guide of the crew room, Part 12.1, has every step."}]
    try:
        view = desk_routes.servicenow_view(req)
    except app.HttpError as exc:
        return _step("problem", ["admin"], help=exc.message, adminText=[{"who": "admin", "text":
                     "Hi. Our crew room cannot read its ServiceNow sign-in in AWS Secrets Manager. Please check that the app may read that secret."}])
    if not view["connected"]:
        return _step("todo", who, help="Enter the address, the client ID and the client secret.", adminText=text)
    error = "" if view["lastError"] == "ServiceNow is not connected." else view["lastError"]  # from just before the sign-in
    late = view["late"]
    read = view["lastGoodPoll"] > 0 and not error and not late
    # Without a rule for a service or an item, tickets of a group without a project never reach an agent.
    routed = {r["sysId"] for r in view["routes"] if r["kind"] == "group"}
    left_open = "" if any(r["kind"] != "group" for r in view["routes"]) else next((g["name"] for g in view["groups"] if g["sysId"] not in routed), "")
    placed = bool(view["routes"]) and not left_open
    details = [
        _detail("sign-in", False if error and not view["lastGoodPoll"] else True if view["lastGoodPoll"] else None, "Signed in" if view["lastGoodPoll"] else "The sign-in is saved"),
        _detail("groups", bool(view["groups"]) or None, "" if view["groups"] else "Choose the groups whose tickets the agent takes."),
        _detail("projects", placed or None, "" if placed else f"Say which project the tickets of {left_open if view['routes'] else 'a group'} belong to."),
        _detail("read", False if error or late else read or None, error or ("No tickets were read in the last 15 minutes. Press Check connection." if late else
                "" if read else "The first look at your tickets is on its way.")),
    ]
    more = {"details": details, "adminText": text if error else []}
    problem = next((d["plain"] for d in details if d["ok"] is False and d["id"] == "read"), "")
    if problem:
        return _step("problem", who, help=problem, **more)
    left = next((d for d in details if d["ok"] is None and d["id"] != "sign-in"), None)
    if left:
        return _step("waiting" if left["id"] == "read" else "todo", ["you"], help=left["plain"], **more)
    return _step("done", who, f"Tickets of {len(view['groups'])} {'group' if len(view['groups']) == 1 else 'groups'}", **more)


def _code_fixes(req: Any, row: Step) -> Step:
    who, guide = ["admin"], "The setup guide has the steps under Code fixes."
    if os.environ.get("CODE_FIXES") != "true":
        return _step("todo", who, help="Your admin has to turn this on first.",
                     adminText=_setting_text("CODE_FIXES_ENABLED=true", "I would like our agents to suggest fixes as pull requests."))
    ask = [{"who": "admin", "text": f"Hi. The crew room may suggest fixes as pull requests, but it has no GitHub key for that yet. Please put the key in AWS Secrets Manager. {guide}"}]
    try:
        secret = app.github_secret(strict=True)
    except app.WrongKey:
        return _step("problem", who, help="The GitHub key is there, but not in the form we know. Your admin can put it there again.", adminText=ask)
    except (ClientError, BotoCoreError):
        LOG.warning("the GitHub key for code fixes could not be read", exc_info=True)
        return _step("problem", who, help="The GitHub key could not be read. Ask your admin to check the app's permissions.", adminText=ask)
    if secret:
        try:
            app.read_github(lambda reader: reader.check_key())
        except github.GitHubError:  # out of reach or busy: that says nothing about the key
            LOG.warning("could not ask GitHub about the key for code fixes", exc_info=True)
        if app.key_refused():
            return _step("problem", who, help="GitHub refuses the key for code fixes. It may be wrong or have expired, or the GitHub App is not installed. Your admin can put it right.",
                         adminText=[{"who": "admin", "text": f"Hi. GitHub does not accept the key for code fixes of our crew room. Please check the key in AWS Secrets Manager, and that the GitHub App is installed on our account. {guide}"}])
        return _step("done", who, "Agents can open pull requests")
    return _step("todo", who, help="The GitHub key for pull requests is missing.", adminText=ask)


LOOKS: dict[str, Callable[[Any, Step], Step]] = {
    "aws": _aws, "github": _github, "project": _project, "agent": _agent, "messages": _messages, "alarms": _alarms, "try": _try,
    "servicenow": _servicenow, "jira": lambda req, row: jira_routes.setup_step(req, row), "tools": tools.setup_step,
    "accounts": lambda req, row: account_routes.setup_step(req, row), "code-fixes": _code_fixes,
}


# --- the answers ---------------------------------------------------------------------------------

def view(req: Any) -> dict[str, Any]:
    row, steps = cases.setting("setup"), []
    for name in (*PATH, *OPTIONAL):
        try:
            step = LOOKS[name](req, row)
        except Exception:  # noqa: BLE001 - one step that cannot look must not take the page with it
            LOG.warning("setup could not look at %s", name, exc_info=True)
            step = _step("problem", ["you"], help=NO_LOOK, data=EMPTY.get(name, {}))
        if name in OPTIONAL and step["state"] == "todo" and name in (row.get("skipped") or {}):
            step["state"] = "skipped"
        steps.append({"id": name, "optional": name in OPTIONAL, **step})
    ready = row.get("readyAt") or 0
    if not ready and not req.reads_only and all(s["state"] == "done" for s in steps if not s["optional"]):
        ready = req.now
        if not db().transact([{"update": ("SETTING", "setup"), "set": {"readyAt": ready}, "if": [("readyAt", "missing")]}]):
            ready = cases.setting("setup").get("readyAt") or ready
    current = "" if ready else next((s["id"] for s in steps if s["state"] not in ("done", "skipped")), "")
    state, plain = app.assistant.setup_step()
    models = model_routes.setup_step(req.deps)
    return {"readyAt": ready, "current": current, "steps": steps, "help": {"state": state, "help": plain},
            **({"models": {"state": models["state"], "help": models["help"]}} if models else {})}


def get_setup(req: Any) -> dict[str, Any]:
    return app.respond(200, view(req))


def skip(req: Any) -> dict[str, Any]:
    data = req.body()
    step, on = data.get("step"), desk_routes._flag(data, "skip")
    if step not in OPTIONAL:
        raise desk_routes.refuse(400, "This step cannot be skipped.")
    skipped = dict(cases.setting("setup").get("skipped") or {})
    if on != (step in skipped):
        if on:
            skipped[step] = req.now
        else:
            skipped.pop(step)
        title = {"servicenow": "ServiceNow", "jira": "Jira", "tools": "other tools", "accounts": "more AWS accounts", "code-fixes": "fixes as pull requests"}[step]
        cases.save("SETTING", "setup", {"skipped": skipped}, req.user, f"{'skipped' if on else 'took up again'} {title} in Setup")
    return get_setup(req)


def try_it(req: Any) -> dict[str, Any]:
    """Start a test case: a made-up alarm that goes the way of every case, and that nobody has to act on."""
    refuse, repo = desk_routes.refuse, desk_routes._text(req.body(), "repo", 100)
    desk_routes._repo(req, repo)
    row = cases.setting("setup")
    last, started = cases.get(row["tryCase"]) if row.get("tryCase") else None, row.get("tryAt") or 0
    far = _progress(last)
    # One that failed, or that nobody heard, may be tried again at once, after the cause is fixed.
    if last and not far["lost"] and (far["going"] or (far["over"] and started > req.now - TRY_AGAIN)):
        left = 0 if far["going"] else max(1, (started + TRY_AGAIN - req.now + 59) // 60)
        return app.respond(200, {"caseId": last["sk"], "againIn": left})  # minutes until the next one; 0: this one still runs
    just_now = refuse(409, "Somebody started a test just now. Look again in a moment.")
    if row.get("tryCase") and not last and started > req.now - JUST_NOW:
        raise just_now
    if cases.paused():
        raise refuse(409, "The agent is paused. Resume it first.")
    if cases.investigations_today(req.now) >= app.daily_limit():
        raise refuse(409, "The limit of investigations for today is reached. Try again tomorrow.")
    if not projects.agent_for(repo):
        raise refuse(409, "This project has no agent at work yet. Start one first.")
    region, account = os.environ.get("AWS_REGION", ""), os.environ.get("ACCOUNT_ID", "")
    name = f"{os.environ['NAME_PREFIX']}-setup-test-{req.now}"
    arn = f"arn:aws:cloudwatch:{region}:{account}:alarm:{name}"
    timestamp = datetime.fromtimestamp(req.now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000+0000")
    # The case is named before it is made, so of two presses at once only one starts a test.
    if not db().transact([{"update": ("SETTING", "setup"), "set": {"tryAt": req.now, "tryCase": cases.case_id("alarm", arn, timestamp)},
                           "if": [("tryAt", "=", started) if started else ("tryAt", "missing")]}]):
        raise just_now
    case, _ = cases.open_alarm({
        "name": name, "arn": arn, "region": region, "account": account, "timestamp": timestamp, "previous": "OK",
        "reason": "This is a test. No alarm went off.", "reason_data": "", "description": "", "metrics": [], "tags": {},
        "test": True, "repo": repo}, 0, req.now)
    db().transact([cases.log_op(req.user, f"started a test case for {repo}", "", "")])
    return app.respond(202, {"caseId": case["sk"]})


ROUTES: list[tuple[str, dict[str, Callable[..., dict[str, Any]]]]] = [
    (r"/api/setup", {"GET": get_setup}),
    (r"/api/setup/skip", {"PUT": skip}),
    (r"/api/setup/try", {"POST": try_it}),
]
