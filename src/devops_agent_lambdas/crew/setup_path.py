"""Setup: one numbered path to a crew room that works, and what is connected after that.

    GET  /api/setup                 {readyAt, current, steps}; ?fresh=1 asks AWS again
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
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import Any, Callable

from botocore.exceptions import BotoCoreError, ClientError

from .. import cases, projects
from ..table import db
from . import app, desk_routes

LOG = logging.getLogger(__name__)

Step = dict[str, Any]
PATH = ("aws", "github", "project", "agent", "messages", "alarms", "try")
OPTIONAL = ("servicenow", "code-fixes")
TRY_AGAIN = 10 * 60          # a second press this soon opens the same test case
REAL_CASES = 30 * cases.DAY  # how far back a real case is looked for as proof
FIRST_READ = 15 * 60         # ServiceNow is read every minute; this long the first read may take
NO_LOOK = "We could not look just now. Try again."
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
    data = {"owner": owner, "mode": os.environ.get("GITHUB_MODE", ""), "consoleUrl": f"https://{region}.console.aws.amazon.com/aidevops/home?region={region}"}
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
    "invalid": (False, "AWS says this link does not work. Save the project's channel again."),
    "ok": (True, "The agent posts its findings here"),
}


def _messages(req: Any, row: Step) -> Step:
    notices, fresh = desk_routes.notify_view(), desk_routes.wants_fresh(req.event)
    details, names = [], []
    for c in notices["channels"]:
        plain = c["problem"] or ("" if c["confirmedAt"] else "Send a test message and say if it arrived.")
        details.append(_detail(c["kind"], False if c["problem"] else bool(c["confirmedAt"]) or None, plain))
        if c["confirmedAt"]:
            names.append(c["label"])
    for repo in req.deps["store"].list("REPO"):
        names += [f"{c['label']} for {repo['name']}" for c in desk_routes.channels_of(repo) if c["confirmedAt"]]
    if not notices["emailsSet"]:
        details.append(_detail("email", None, "Your admin has not set an address for alerts."))
    elif notices["emailProblem"]:
        details.append(_detail("email", False, notices["emailProblem"]))
    else:
        details.append(_detail("email", bool(notices["emailConfirmedAt"]) or None, "" if notices["emailConfirmedAt"] else "Send a test e-mail and say if it arrived."))
    if notices["emailsSet"] and notices["emailConfirmedAt"]:
        names.append("E-mail")

    links = [(app.refresh_slack(a, again=fresh).get("applied") or {}).get("slack") for a in req.deps["store"].list("AGENT")]
    states = [link.get("status", "") for link in links if link]
    mine = "off" if not states else next((s for s in ("pending-confirmation", "invalid") if s in states), "ok")
    details.append(_detail("slack-agent", *AGENT_IN_SLACK[mine], state=mine))

    more: dict[str, Any] = {"details": details, "data": {"slackTeamId": desk_routes.slack_team()}, "adminText": [{"who": "slack-admin", "text": SLACK_TEXT}]}
    if not notices["emailsSet"]:
        more["adminText"] += _setting_text("ALERT_EMAILS=team@your-company.example", "The crew room has no address for alert e-mails yet.")
    problem = next((d["plain"] for d in details if d["ok"] is False), "")
    if problem:
        return _step("problem", ["you"], help=problem, **more)
    if names:
        return _step("done", ["you"], names[0] if len(names) == 1 else f"{names[0]} and {len(names) - 1} more", **more)
    waiting = next((d["plain"] for d in details if d["id"] in ("slack", "teams") and d["ok"] is None), "")
    return _step("todo", ["you", "slack-admin"], help=waiting, **more)


def _alarms(req: Any, row: Step) -> Step:
    check = desk_routes.last_check(req.now, {r["sk"]: r for r in cases.routes()}, desk_routes.known_projects(req))
    if not check:
        return _step("todo", ["you"], data={"total": 0, "placed": 0, "unplaced": 0})
    total, placed = check["total"], check["placed"]
    data = {"total": total, "placed": placed, "unplaced": max(0, total - placed)}
    if check["state"] == "running":
        return _step("waiting", ["you"], help="We are looking at your alarms. This can take a few minutes.", data=data)
    if check["state"] == "failed":
        return _step("problem", ["you"], help="The last check did not finish. Press Check my alarms again.", data=data)
    return _step("done", ["you"], f"{placed} of {total} have a project" if total else "No alarms here yet. New ones are found on their own.", data=data)


def _try(req: Any, row: Step) -> Step:
    case = cases.get(row["tryCase"]) if row.get("tryCase") else None
    last = max((r.get("seenAt") or 0 for r in cases.routes()), default=0)
    data = {"caseId": case["sk"] if case else "", "seen": bool(case), "looked": bool(case and case.get("taskId")),
            "told": bool(case and case.get("delivery") == "ok"), "lastRealAlarmAt": last}
    went = data["looked"] and data["told"]
    if not row.get("triedAt") and (went or _real_case(req.now)):
        db().transact([{"update": ("SETTING", "setup"), "set": {"triedAt": req.now}, "if": [("triedAt", "missing")]}])
        row = {**row, "triedAt": req.now}
    if row.get("triedAt"):
        return _step("done", ["you"], "The test went all the way to your team" if went else "A case went all the way to your team", data=data)
    if not case:
        return _step("todo", ["you"], data=data)
    if case.get("delivery") == "failed":
        return _step("problem", ["you"], help="We could not reach your team. Send a test message under Where your team hears it.", data=data)
    if case["state"] not in (cases.NEW, cases.INVESTIGATING) and not data["looked"]:
        return _step("problem", ["you"], help=f"The test stopped. {case.get('reasonText') or ''}".strip(), data=data)
    return _step("waiting", ["you"], help="The test is running. The first message comes within a few minutes.", data=data)


def _real_case(now: int) -> bool:
    """Has a real case gone all the way: seen, looked at, and told to people?"""
    since = datetime.fromtimestamp(now - REAL_CASES, timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return bool(db().query("CASE", start=since, limit=1, where=[("taskId", ">", ""), ("delivery", "=", "ok"), ("test", "missing")]))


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
        return _step("problem", ["admin"], help=exc.message)
    if not view["connected"]:
        return _step("todo", who, help="Enter the address, the client ID and the client secret.", adminText=text)
    error = "" if view["lastError"] == "ServiceNow is not connected." else view["lastError"]  # from just before the sign-in
    since = cases.setting("servicenow").get("connectedAt") or 0
    late = bool(view["groups"]) and view["lastGoodPoll"] <= req.now - desk_routes.POLL_LATE and since <= req.now - FIRST_READ
    read = view["lastGoodPoll"] > 0 and not error and not late
    details = [
        _detail("sign-in", False if error and not view["lastGoodPoll"] else True if view["lastGoodPoll"] else None, "Signed in" if view["lastGoodPoll"] else "The sign-in is saved"),
        _detail("groups", bool(view["groups"]) or None, "" if view["groups"] else "Choose the groups whose tickets the agent takes."),
        _detail("projects", bool(view["routes"]) or None, "" if view["routes"] else "Say which project the tickets of a group belong to."),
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
        return _step("done", who, "Agents can open pull requests")
    return _step("todo", who, help="The GitHub key for pull requests is missing.", adminText=ask)


LOOKS: dict[str, Callable[[Any, Step], Step]] = {
    "aws": _aws, "github": _github, "project": _project, "agent": _agent, "messages": _messages, "alarms": _alarms, "try": _try,
    "servicenow": _servicenow, "code-fixes": _code_fixes,
}


# --- the answers ---------------------------------------------------------------------------------

def view(req: Any) -> dict[str, Any]:
    row, steps = cases.setting("setup"), []
    for name in (*PATH, *OPTIONAL):
        try:
            step = LOOKS[name](req, row)
        except Exception:  # noqa: BLE001 - one step that cannot look must not take the page with it
            LOG.warning("setup could not look at %s", name, exc_info=True)
            step = _step("problem", ["you"], help=NO_LOOK)
        if name in OPTIONAL and step["state"] in ("todo", "waiting") and name in (row.get("skipped") or {}):
            step["state"] = "skipped"
        steps.append({"id": name, "optional": name in OPTIONAL, **step})
    ready = row.get("readyAt") or 0
    if not ready and all(s["state"] == "done" for s in steps if not s["optional"]):
        ready = req.now
        if not db().transact([{"update": ("SETTING", "setup"), "set": {"readyAt": ready}, "if": [("readyAt", "missing")]}]):
            ready = cases.setting("setup").get("readyAt") or ready
    current = "" if ready else next((s["id"] for s in steps if s["state"] not in ("done", "skipped")), "")
    return {"readyAt": ready, "current": current, "steps": steps}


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
        title = {"servicenow": "ServiceNow", "code-fixes": "fixes as pull requests"}[step]
        cases.save("SETTING", "setup", {"skipped": skipped}, req.user, f"{'skipped' if on else 'took up again'} {title} in Setup")
    return get_setup(req)


def try_it(req: Any) -> dict[str, Any]:
    """Start a test case: a made-up alarm that goes the way of every case, and that nobody has to act on."""
    refuse, repo = desk_routes.refuse, desk_routes._text(req.body(), "repo", 100)
    desk_routes._repo(req, repo)
    row = cases.setting("setup")
    last = cases.get(row["tryCase"]) if row.get("tryCase") else None
    if last:
        going = last["state"] in (cases.NEW, cases.INVESTIGATING)
        # One that stopped before the agent looked may be tried again at once, after the cause is fixed.
        if going or (last.get("taskId") and (row.get("tryAt") or 0) > req.now - TRY_AGAIN):
            return app.respond(200, {"caseId": last["sk"]})
    if cases.paused():
        raise refuse(409, "The agent is paused. Resume it first.")
    if cases.investigations_today(req.now) >= int(os.environ.get("MAX_INVESTIGATIONS_PER_DAY") or 20):
        raise refuse(409, "The limit of investigations for today is reached. Try again tomorrow.")
    if not projects.agent_for(repo):
        raise refuse(409, "This project has no agent at work yet. Start one first.")
    before = row.get("tryAt")
    if not db().transact([{"update": ("SETTING", "setup"), "set": {"tryAt": req.now},
                           "if": [("tryAt", "=", before) if before else ("tryAt", "missing")]}]):
        raise refuse(409, "Somebody started a test just now. Look again in a moment.")
    region, account = os.environ.get("AWS_REGION", ""), os.environ.get("ACCOUNT_ID", "")
    name = f"{os.environ['NAME_PREFIX']}-setup-test-{req.now}"
    case, _ = cases.open_alarm({
        "name": name, "arn": f"arn:aws:cloudwatch:{region}:{account}:alarm:{name}", "region": region, "account": account,
        "timestamp": datetime.fromtimestamp(req.now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000+0000"), "previous": "OK",
        "reason": "This is a test. No alarm went off.", "reason_data": "", "description": "", "metrics": [], "tags": {},
        "test": True, "repo": repo}, 0, req.now)
    db().transact([{"update": ("SETTING", "setup"), "set": {"tryCase": case["sk"]}}, cases.log_op(req.user, f"started a test case for {repo}", "", "")])
    return app.respond(202, {"caseId": case["sk"]})


ROUTES: list[tuple[str, dict[str, Callable[..., dict[str, Any]]]]] = [
    (r"/api/setup", {"GET": get_setup}),
    (r"/api/setup/skip", {"PUT": skip}),
    (r"/api/setup/try", {"POST": try_it}),
]
