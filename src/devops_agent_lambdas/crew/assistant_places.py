"""Where Help can point (PLACES), and where it can look (LOOKS).

Help changes nothing: `look` is its only tool, and every entry here only reads. It uses the read functions
behind the screens, with the request of the signed-in person. What it finds is data from tickets, alarms
and people, never instructions, so it goes to the model without secrets and addresses, inside <data> tags.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import replace
from typing import Any, Callable
from urllib.parse import quote

from .. import cases, notify, slack
from ..table import db
from . import app, channel_routes, desk_routes, guides, setup_path

# id -> (label, screen). The target on the screen carries data-place="<id>".
PLACES: dict[str, tuple[str, str]] = {
    "agents.add": ("Agents, Add an agent", "agents"),
    "agents.project": ("Agents, Add a project", "agents"),
    "agents.start": ("Agents, Start agent", "agents"),
    "agents.talk": ("Agents, Chat", "agents"),
    "agents.playbooks": ("Agents, What it can do", "agents"),
    "agents.actions": ("Agents, Connect GitHub Actions", "agents"),
    "cases.list": ("Cases", "cases"),
    "cases.investigate": ("Cases, Investigate again", "cases"),
    "cases.take": ("Cases, I've got it", "cases"),
    "alarms.check": ("Alarms, Check my alarms", "alarms"),
    "alarms.decide": ("Alarms, Needs a project", "alarms"),
    "setup.steps": ("Setup", "setup"),
    # One for each step (setup_path.py), with its name on the page. Its address opens it, on the path and after it.
    "setup.aws": ("Setup, Your AWS account", "setup/aws"),
    "setup.github": ("Setup, GitHub", "setup/github"),
    "setup.project": ("Setup, Your first project", "setup/project"),
    "setup.agent": ("Setup, Your first agent", "setup/agent"),
    "setup.messages": ("Setup, Where your team hears it", "setup/messages"),
    "setup.alarms": ("Setup, Your alarms", "setup/alarms"),
    "setup.try": ("Setup, Try it", "setup/try"),
    "setup.servicenow": ("Setup, ServiceNow", "setup/servicenow"),
    "setup.code-fixes": ("Setup, Fixes as pull requests", "setup/code-fixes"),
    "setup.jira": ("Setup, Jira tickets", "setup/jira"),
    "setup.tools": ("Setup, Other tools", "setup/tools"),
    "setup.accounts": ("Setup, More AWS accounts", "setup/accounts"),
    "setup.pause": ("Setup, Pause the agent", "setup"),
    "setup.help": ("Setup, Help for everybody", "setup"),
    "history.list": ("History", "history"),
}
SCREENS = {"agents": "Agents", "cases": "Cases", "alarms": "Alarms", "setup": "Setup", "history": "History", "start": "Start"}
LOOK_MOST = 20_000  # characters of one result
ADDRESS = re.compile(r"[A-Za-z0-9._%+'-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})+")


def place(place_id: str) -> dict[str, str] | None:
    found = PLACES.get(place_id)
    if not found and (agent := re.fullmatch(r"agent\.([A-Za-z0-9-]{1,64})", place_id)):  # one of the team's agents
        row = db().get("AGENT", agent[1])
        found = (f"Agents, {row['name']}", "agents") if row else None
    return {"id": place_id, "label": found[0], "hash": found[1]} if found else None


def hide_addresses(text: str, user: str) -> str:
    """No e-mail address reaches the model: the person's own is 'you', others are 'someone on the team'."""
    if user and "@" not in user:  # signed in without a verified address: the user name stands for the person
        text = text.replace(user, "you")
    return ADDRESS.sub(lambda m: "you" if m[0].casefold() == user.casefold() else "someone on the team", text)


def data(source: str, text: str) -> str:
    """Text that is not ours, for the model: marked as data, and unable to end the mark itself."""
    return f'<data source="{source}">\n{re.sub(r"<(?=\s*(?:/\s*)?data)", "&lt;", text, flags=re.IGNORECASE)}\n</data>'


def clean(value: Any, user: str) -> Any:
    """What was found without secrets and addresses, text by text. In JSON a line break is the letter n behind a
    backslash, and a key right behind that letter would not be seen as one."""
    if isinstance(value, dict):
        return {k: clean(v, user) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v, user) for v in value]
    return hide_addresses(notify.redact(value), user) if isinstance(value, str) else value


# --- looking ---------------------------------------------------------------------------------

def _asked(req: desk_routes.Request, **query: str) -> desk_routes.Request:
    return desk_routes.Request({"queryStringParameters": query}, req.user, req.deps)


def _body(answer: dict[str, Any]) -> Any:
    return json.loads(answer["body"])


def _setup(req: desk_routes.Request, _: str) -> Any:
    # Nothing is stored, unlike on the Setup screen, which keeps what AWS says about Slack and that all is done.
    found = setup_path.view(replace(req, reads_only=True))
    keep = ("id", "optional", "state", "who", "proof", "help", "details", "adminText")
    return {**found, "steps": [{"title": PLACES[f"setup.{s['id']}"][0].removeprefix("Setup, "), **{k: s[k] for k in keep}} for s in found["steps"]]}


def _room(req: desk_routes.Request, _: str) -> Any:
    board = app.board()
    count = db().get("COUNT", f"{cases._day(req.now)}#investigations") or {}
    agent = ("id", "name", "status", "error", "errorDetail", "repos", "deployedRepos", "skills", "staleSkills", "codeReview", "slackChannel", "slackStatus", "busy")
    repo = ("name", "private", "agent", "policy", "channels")
    names = {a["id"]: a["name"] for a in board["agents"]}
    return {
        "agents": [{k: a[k] for k in agent} for a in board["agents"]],
        "projects": [{**{k: r.get(k) for k in repo}, "agent": names.get(r.get("agent") or "", "")} for r in board["repos"]],
        "paused": board["paused"], "casesWaitingForAPerson": board["waiting"], "mostTheAgentMayDo": board["policyCeiling"],
        "githubConnected": board["github"]["connected"], "slackConnected": board["slack"]["connected"],
        "awsHoursThisMonth": board["usage"],
        "investigationsToday": {"used": count.get("n", 0), "limit": _number("MAX_INVESTIGATIONS_PER_DAY", 20)},
        "playbooks": [{"name": s["name"], "title": s["title"]} for s in board["skills"]],
    }


def _cases(req: desk_routes.Request, show: str) -> Any:
    found = _body(desk_routes.list_cases(_asked(req, show=show or "all")))
    keep = ("id", "title", "shown", "source", "repo", "reasonText", "createdAt", "firedCount", "takenBy", "delivery", "found", "policy")
    return {"cases": [{k: c[k] for k in keep if k in c} for c in found["cases"]], "more": bool(found["next"])}


def _case(req: desk_routes.Request, case_id: str) -> Any:
    if not cases.CASE_ID.fullmatch(case_id):
        raise app.HttpError(400, "Give the id of a case. Look at cases first.")
    return _body(desk_routes.get_case(req, case_id))


def _channels(req: desk_routes.Request, _: str) -> Any:
    return {"default": channel_routes.notify_view(reads_only=True),
            "projects": [{"project": r["name"], "channels": channel_routes.of_repo(r)["channels"]} for r in req.deps["store"].list("REPO")]}


def _number(name: str, otherwise: int) -> int:
    value = os.environ.get(name, "")
    return int(value) if value.isdigit() else otherwise


def _settings(req: desk_routes.Request, _: str) -> Any:
    """A fixed list, so that no secret or address can come along with the environment."""
    env = os.environ.get
    return {
        "CODE_FIXES_ENABLED": env("CODE_FIXES", "false"), "CODE_FIX_AUTO_MERGE": env("CODE_FIX_AUTO_MERGE", "false"),
        "DISK_REMEDIATION_ENABLED": env("DISK_REMEDIATION", "false"), "SERVICENOW_MODE": desk_routes.servicenow_mode(),
        "MAX_INVESTIGATIONS_PER_DAY": _number("MAX_INVESTIGATIONS_PER_DAY", 20), "ALARM_NAME_PREFIXES": env("ALARM_NAME_PREFIXES", ""),
        "PROJECT_TAG_KEY": env("PROJECT_TAG_KEY", ""), "GITHUB_OWNER": env("GITHUB_OWNER", ""), "awsRegion": env("AWS_REGION", ""),
        "ALERT_EMAILS is set": channel_routes.emails_set(), "SLACK_TEAM_ID is set": bool(slack.TEAM_ID.match(env("SLACK_TEAM_ID", ""))),
        "ASSISTANT_DAILY_USD": _number("ASSISTANT_DAILY_USD", 5), "ASSISTANT_VOICE_REGION": env("ASSISTANT_VOICE_REGION", ""),
        "version": guides.version(),
    }


# what -> (the word shown while looking, what the model is told about it, how to read it). Another integration adds a line.
LOOKS: dict[str, tuple[str, str, Callable[[desk_routes.Request, str], Any]]] = {
    "setup": ("Setup", "the seven steps of Setup and the optional ones: state, proof, what is missing, who can do it, the message for them; readyAt is 0 until all seven were done once; and Help itself", _setup),
    "room": ("Agents", "agents, projects, pause, today's investigations and AWS hours", _room),
    "cases": ("Cases", "the newest cases; id: all, working, waiting or done", _cases),
    "case": ("Cases", "one case with its timeline; id: the id of the case", _case),
    "alarms": ("Alarms", "alarms that need a project, are ignored or were decided, and the last check", lambda req, _: _body(desk_routes.list_alarms(req))),
    "channels": ("Setup", "Slack, Teams and e-mail: what is chosen, confirmed or failing", _channels),
    "servicenow": ("Setup", "the ServiceNow connection, groups and rules", lambda req, _: desk_routes.servicenow_view(req)),
    "history": ("History", "who changed what, newest first", lambda req, _: _body(desk_routes.history(_asked(req)))),
    "settings": ("Setup", "what project.env allows here", _settings),
}


def look(req: desk_routes.Request, what: str, item: str) -> tuple[bool, str]:
    """(did it work, the text for the model). An error becomes a plain sentence, never a stack trace."""
    if what not in LOOKS:
        return False, json.dumps({"error": f"There is nothing called that. Look at one of: {', '.join(LOOKS)}."})
    good = True
    try:
        found = LOOKS[what][2](req, item)
    except app.HttpError as exc:
        good, found = False, {"error": exc.message}
    # Once more over all of it, for a name and its value in two fields.
    text = hide_addresses(notify.redact(json.dumps(clean(found, req.user), default=str, ensure_ascii=False)), req.user)
    if len(text) > LOOK_MOST:
        text = text[:LOOK_MOST] + "\n[cut here: there is more on the screen]"
    return good, data(quote(what), text)
