"""Crew room Lambda: serves the web app and its JSON API through a function URL,
and runs chat turns and the check of all alarms in the background (asynchronous self-invocation).

API (every /api route except /api/config needs a Cognito access token):

    GET    /api/config                      sign-in settings for the browser
    GET    /api/board                       repos, agents, skills, usage
    GET    /api/app                         the desktop app's version and installers (none: files is empty)
    GET    /api/skills                      every playbook: built in and the team's own
    POST   /api/skills  {title, when, steps, tell, acts}
                                            write a team playbook (acts: looks or suggests)
    PUT    /api/skills/<name> {same}        change it; agents using it redeploy on Save
    DELETE /api/skills/<name>               delete it (no agent may use it)
    GET    /api/github/repos                repositories that can be imported; privateVisible
                                            says if private ones are among them, keyRefused
                                            if GitHub turned the key for code fixes down
    GET    /api/github/webhook              where GitHub sends Actions runs, if its secret
                                            exists, and the last delivery (never the secret)
    POST   /api/github/webhook              make (or replace) that secret; shown only here
    POST   /api/repos          {name, id?}  import a repository (the id only when GitHub
                                            cannot show private ones)
    DELETE /api/repos/<name>                remove it (no agent may work on it)
    POST   /api/agents         {name, ...}  recruit an agent (not deployed yet)
    PUT    /api/agents/<id>    {loadout}    save the loadout and apply it to AWS; model: "" (AWS
                                            chooses) or an id of model_routes.py's list, stored
                                            without a deploy when nothing else changes
                                            channels and mentions are stored on the project
    DELETE /api/agents/<id>                 dismiss: delete its Agent Space
    GET    /api/agents/<id>/messages?after= chat lines
    POST   /api/agents/<id>/messages {text} talk to the agent; aws: true asks AWS's agent for
                                            this one message, whatever model the agent has
    DELETE /api/agents/<id>/messages        start a new conversation

Cases, alarms, who hears about them, pause, history, ServiceNow and setup: desk_routes.py.
The models an agent can use: model_routes.py.
Other tools that agents may read: tools.py.
More AWS accounts, and POST /hooks/alarms where they send their alarms: account_routes.py.

GitHub itself calls POST /hooks/github (no sign-in; each delivery is signed with
the secret above). A failed workflow run goes to the agent on its repository.

One agent per repository and one repository per agent: an agent works on at
most one repository, and a repository takes at most one agent. The repository
item records its agent ("agent" = agent id), taken with a conditional write so
two deploys can never land on the same repository, and removed with one so it
is never deleted from under an agent.
"""

from __future__ import annotations

import base64
import contextvars
import importlib
import json
import logging
import mimetypes
import os
import re
import secrets
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, TypeVar

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from .. import alarms, cases, channels, mcp, projects, slack
from . import account_routes, assistant, auth, channel_routes, desk_routes, github, guides, installers, model_routes, relay, tools, vault
from ..chat import ChatFailed
from .agents import CREW_TAG, ApplyError, Crew, orders_digest, skill_digest
from .skills import AUTOMATIONS, TEAM_ACTS, available_skills, catalog, team_name
from .store import CHAT_TTL_SECONDS, Store

LOG = logging.getLogger(__name__)
LOG.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

WEB = Path(__file__).resolve().parent / "web"
WEB_FILES = {path.relative_to(WEB).as_posix(): path for path in WEB.rglob("*") if path.is_file()}
MAX_AGENTS = 12
MAX_REPOS = 60
MAX_PLAYBOOKS = 40
APPLY_STALE_MS = 16 * 60 * 1000  # longer than the 15 min Lambda timeout
CHAT_STALE_MS = 15 * 60 * 1000
AGENT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _-]{0,23}$")
USAGE_TTL = 300
USAGE_RETRY = 30
MAX_BODY = 64_000
MAX_HOOK_BODY = 1_000_000  # GitHub's workflow_run payloads run to tens of KB
HOOK_PATH = "/hooks/github"
USAGE_KEYS = ("monthlyAccountInvestigationHours", "monthlyAccountOnDemandHours",
              "monthlyAccountEvaluationHours", "monthlyAccountSystemLearningHours")
GITHUB_TTL = 300
GITHUB_RETRY = 30

DEPLOY_INTERRUPTED = "Starting up was interrupted. Press Try again."
DEPLOY_BROKE = "Something went wrong while starting up. Please try again."
REPLY_CUT_OFF = "This reply was cut off. Please ask again."
CHAT_LINES = 200           # the newest lines the chat opens with
ANSWER_LIMIT = 60_000      # characters of one answer that are kept
ANSWER_CUT = "This answer was too long to keep in full."
# What AWS says when sending the message again cannot help.
CHAT_REFUSED = {
    "AccessDeniedException": "{name} is not allowed to answer. Ask your admin to check the app's permissions.",
    "ServiceQuotaExceededException": "The limit of your AWS account for agents is reached. Ask your admin.",
    "ContentSizeExceededException": "This message is too long for {name}. Send a shorter one.",
}


def security_headers() -> dict[str, str]:
    region = os.environ.get("AWS_REGION", "eu-north-1")
    ears = assistant.ears()  # where the browser may send sound: '' unless Help has a voice
    return {
        "Content-Security-Policy": (
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "font-src 'self'; img-src 'self' data:; "
            f"connect-src 'self' https://cognito-idp.{region}.amazonaws.com{f' {ears}' if ears else ''}; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
        ),
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
        "Permissions-Policy": f"camera=(), microphone=({'self' if ears else ''}), geolocation=()",
    }


_DEPS: dict[str, Any] = {}
_REFERENCE: contextvars.ContextVar[str] = contextvars.ContextVar("reference", default="")


def reference() -> str:
    """The number of this request in AWS, with which an admin finds it in the log."""
    return _REFERENCE.get()


# --- wiring (tests replace these) ---------------------------------------------------

def deps() -> dict[str, Any]:
    if not _DEPS:
        cfg = Config(retries={"mode": "standard", "max_attempts": 4}, connect_timeout=5, read_timeout=60)
        devops = boto3.client("devops-agent", config=cfg)
        # A chat message must never be sent twice, so the chat client does not retry.
        chat = boto3.client("devops-agent", config=Config(retries={"total_max_attempts": 1}, connect_timeout=5, read_timeout=300))
        store = Store()
        cognito = boto3.client("cognito-idp", config=cfg)
        secrets_client = boto3.client("secretsmanager", config=cfg)
        _DEPS.update({
            "store": store,
            "crew": Crew(devops, store, chat_client=chat, secrets=secrets_client),
            "devops": devops,
            "secrets": secrets_client,
            "webhook_post": relay.http_post,
            "get_user": lambda token: cognito.get_user(AccessToken=token),
            "check_signature": auth.jwks_signature_check(),
            "invoke": lambda payload: boto3.client("lambda", config=cfg).invoke(
                FunctionName=os.environ["AWS_LAMBDA_FUNCTION_NAME"], InvocationType="Event",
                Payload=json.dumps(payload).encode()),
            "invoke_model": lambda payload: boto3.client("lambda", config=cfg).invoke(
                FunctionName=os.environ["MODEL_FUNCTION_NAME"], InvocationType="Event",
                Payload=json.dumps(payload).encode()),
            "hand_on": lambda function, payload: boto3.client("lambda", config=cfg).invoke(
                FunctionName=os.environ[function], InvocationType="Event", Payload=json.dumps(payload).encode()),
            "github_call": github.http,
            "latest_release": installers.read_latest,
            "slack_setup": slack.ensure_channel,
            "slack_publish": lambda channel, body: slack.client("sns").publish(
                TopicArn=slack.topic_arn(channel), Message=json.dumps(body)),
            "skills": available_skills,
            "alarms": alarms.every,
            "read_alarms": alarms.read,
            "look_at_tools": mcp.look,
            "decide_alarm": lambda alarm: projects.decide_alarm(alarm),
            # Loaded when first used: most requests need neither.
            "teams": lambda: importlib.import_module("devops_agent_lambdas.teams"),
            "servicenow": lambda: importlib.import_module("devops_agent_lambdas.servicenow"),
            "jira": lambda: importlib.import_module("devops_agent_lambdas.jira"),
            "now_ms": lambda: int(time.time() * 1000),
            **assistant.aws(),
        })
    return _DEPS


class HttpError(Exception):
    def __init__(self, status: int, message: str, code: str = ""):
        """code: a word for the page, when it has to do something else than show the message."""
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code  # for the page, when it has to do something else than show the message


def respond(status: int, body: Any, headers: dict[str, str] | None = None) -> dict[str, Any]:
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json", "Cache-Control": "no-store", **security_headers(), **(headers or {})},
        "body": json.dumps(body, default=str),
    }


def static(path: str) -> dict[str, Any]:
    # Looked up, never opened by the visitor's path: a strange one can't fail or escape.
    name = path.lstrip("/")
    if name not in WEB_FILES and name != guides.SIGN_IN_HELP:
        name = "index.html"  # single page app
    kind = mimetypes.guess_type(name)[0] or "application/octet-stream"
    if name.endswith(".js"):
        kind = "text/javascript"
    elif name.endswith(".webmanifest"):
        kind = "application/manifest+json"
    # The build makes the sign-in help a file; from the source tree it is cut from the guide here.
    data = WEB_FILES[name].read_bytes() if name in WEB_FILES else guides.sign_in_help().encode()
    return {
        "statusCode": 200,
        "headers": {"Content-Type": f"{kind}; charset=utf-8" if kind.startswith("text") else kind,
                    "Cache-Control": "no-cache", **security_headers()},
        "body": base64.b64encode(data).decode(),
        "isBase64Encoded": True,
    }


def _raw_body(event: dict[str, Any], limit: int) -> bytes:
    raw = event.get("body") or ""
    data = base64.b64decode(raw) if event.get("isBase64Encoded") else raw.encode()
    if len(data) > limit:
        raise HttpError(413, "request too large")
    return data


def _body(event: dict[str, Any]) -> dict[str, Any]:
    raw = _raw_body(event, MAX_BODY).decode("utf-8", "replace")
    try:
        data = json.loads(raw or "{}")
    except ValueError as exc:
        raise HttpError(400, "body must be JSON") from exc
    if not isinstance(data, dict):
        raise HttpError(400, "body must be a JSON object")
    return data


# --- views ----------------------------------------------------------------------------

def _held(agent: dict[str, Any], flag: str, stale_ms: int) -> bool:
    return agent.get(flag, 0) > deps()["now_ms"]() - stale_ms


def skills() -> dict[str, dict[str, Any]]:
    """Every playbook an agent can be given: the built-in ones and the team's own."""
    return catalog(deps()["skills"](), deps()["store"].list("SKILL"))


def public_skill(skill: dict[str, Any]) -> dict[str, Any]:
    acts = skill["acts"]
    if acts == "fixes" and os.environ.get(AUTOMATIONS[skill["name"]]) != "true":
        acts = "suggests"  # its automation is not deployed here: the playbook recommends the fix
    shown = {k: skill[k] for k in ("name", "title", "summary", "description", "group", "recommended", "custom")}
    if skill["custom"]:
        shown.update({k: skill[k] for k in ("when", "steps", "tell", "updatedBy", "updatedAt")})
    return {**shown, "acts": acts, "fix": skill["fix"] if acts == "fixes" else ""}


def stale_skills(deployed: dict[str, Any], known: dict[str, dict[str, Any]]) -> list[str]:
    """Playbooks the agent runs an older text of (older records kept a bare asset id)."""
    def digest(have: Any) -> str:
        return have.get("hash", "") if isinstance(have, dict) else ""
    return sorted(name for name, have in deployed.items() if name in known and digest(have) != skill_digest(known[name]))


def public_agent(agent: dict[str, Any], known: dict[str, dict[str, Any]], repos: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """repos: the REPO rows by name, when the caller has them."""
    applied = agent.get("applied") or {}
    orders_hash = applied.get("ordersHash")
    links = slack_links(agent, repos)
    deployed_skills = applied.get("skills") or {}
    space = applied.get("agentSpaceId")
    region = os.environ.get("AWS_REGION", "")
    status, error = agent.get("status", "draft"), agent.get("error", "")
    if status == "deploying" and not _held(agent, "applying", APPLY_STALE_MS):
        status, error = "error", DEPLOY_INTERRUPTED  # the deploy's Lambda stopped mid-way
    return {
        "id": agent["id"],
        "name": agent["name"],
        "skills": agent.get("skills", []),
        "orders": agent.get("orders", ""),
        "codeReview": bool(agent.get("codeReview", True)),
        "repos": agent.get("repos", []),
        "tools": tools.of_agent(agent),
        "status": status,
        "error": error,
        # What went wrong in AWS's or Python's words, for the operator's Details and the admin.
        "errorDetail": agent.get("errorDetail", "") if error and error != DEPLOY_INTERRUPTED else "",
        "deployedRepos": sorted((applied.get("repos") or {}).keys()),
        "deployedSkills": sorted(deployed_skills),
        # Running an older text of a playbook it still has: Save changes uploads the new one.
        "staleSkills": stale_skills(deployed_skills, known),
        # The same for the standing instructions that every agent has (knowledge/AGENTS.md).
        "staleOrders": bool(orders_hash) and orders_hash != orders_digest(agent.get("orders", "")),
        # GitHub was registered again in AWS, or its owner renamed: Save changes links these again.
        "staleRepos": deps()["crew"].stale_repos(applied),
        "agentSpaceId": space or "",
        "slackChannel": next((link["channel"] for link in links if link["status"] in ("", "valid")), ""),
        "slackStatus": links[0]["status"] if links else "",
        "slackLinked": links[0]["channel"] if links else "",  # also while it does not post there yet
        "slackLinks": links,
        "slackOne": bool(applied.get("slackOne")),  # AWS keeps one Slack link per agent
        "slackOff": bool(applied.get("slackOff")),  # Slack was not registered for agents at the last try
        "appUrl": applied.get("operatorAppUrl", ""),
        "webhook": bool(applied.get("webhook")),
        "consoleUrl": f"https://{region}.console.aws.amazon.com/aidevops/home?region={region}#/agentspaces/{space}" if space else "",
        "busy": _held(agent, "chatting", CHAT_STALE_MS),
        "accounts": account_routes.of_agent(agent),
        "createdAt": agent.get("createdAt", 0),
        # Goes up when what the agent is set up to do changes; a save sends the one it started from.
        "revision": agent.get("revision", 0),
        **model_routes.agent_fields(agent, deps()),
    }


def slack_links(agent: dict[str, Any], repos: dict[str, dict[str, Any]] | None = None) -> list[dict[str, str]]:
    """The Slack channels the agent itself is linked to, the first one of its project first. It posts where the
    status is 'valid' (older records do not hold what AWS said)."""
    links = channels.slack_links(agent.get("applied") or {})
    order: list[str] = []
    if len(links) > 1:
        name = next(iter(agent.get("repos") or []), "")
        order = channels.slack_channels((repos or {}).get(name) or deps()["store"].get("REPO", name))
    return [{"channel": c, "status": links[c].get("status", "")}
            for c in sorted(links, key=lambda c: (order.index(c) if c in order else len(order), c))]


def settle(line: dict[str, Any], live: str | None) -> dict[str, Any]:
    """An unfinished answer that is not the turn running now was cut off (its
    Lambda timed out or stopped): show what there is of it with a note, or a failed
    line, and not as typing."""
    if line["role"] == "agent" and not line.get("done") and line["key"] != live:
        if line["text"]:
            return {**line, "done": True, "note": REPLY_CUT_OFF}
        cut = {**line, "role": "system", "text": REPLY_CUT_OFF, "done": True}
        return {**cut, "doing": "", "code": "no-answer", "step": ""} if line.get("model") else cut
    return line


_USAGE: dict[str, Any] = {}


def usage() -> dict[str, Any] | None:
    """Hours used this month, or None when AWS did not say (the HUD says so).
    A failed lookup is retried sooner than a good one is kept."""
    now = deps()["now_ms"]() / 1000
    if _USAGE.get("until", 0) > now:
        return _USAGE["value"]
    try:
        raw = deps()["devops"].get_account_usage()
        value = {key: {"used": round(float(raw[key]["usage"]), 1), "limit": raw[key]["limit"]}  # limit -1: none
                 for key in USAGE_KEYS if key in raw}
        if raw.get("usagePeriodEndTime"):
            value["periodEnd"] = raw["usagePeriodEndTime"].isoformat()
    except Exception:  # usage is a nice-to-have on the HUD
        LOG.warning("account usage unavailable", exc_info=True)
        value = None
    _USAGE.update(until=now + (USAGE_TTL if value is not None else USAGE_RETRY), value=value)
    return value


_GITHUB: dict[str, Any] = {}
T = TypeVar("T")


def github_owner() -> str:
    owner = os.environ.get("GITHUB_OWNER", "")
    if not owner:
        raise HttpError(409, "GITHUB_OWNER is not set in project.env")
    return owner


def github_reader() -> github.Reader:
    """GitHub with the code-fix credential when the admin has put one in (private
    repositories show too), else the public API. When the secret cannot be read or the
    App can't sign in, the public API, and the credential is tried again soon."""
    # _GITHUB["refused"]: GitHub answered that the credential is no good (see key_refused).
    d = deps()
    now = d["now_ms"]() / 1000
    if _GITHUB.get("until", 0) > now:
        return _GITHUB["value"]
    owner, owner_type = github_owner(), os.environ.get("GITHUB_OWNER_TYPE", "user")
    reader, ttl, refused = github.Reader(owner, owner_type, d["github_call"]), GITHUB_TTL, False
    try:
        secret = github_secret()
        if secret:
            reader = github.sign_in(secret, owner, owner_type, d["github_call"])
    except (ClientError, BotoCoreError, github.GitHubError) as exc:
        LOG.warning("the GitHub credential for code fixes is not usable; reading public repositories only", exc_info=True)
        ttl = GITHUB_RETRY
        refused = isinstance(exc, github.GitHubError) and exc.status in (401, 403, 404) and not exc.busy
    _GITHUB.update(until=now + ttl, value=reader, refused=refused)
    return reader


def read_github(read: Callable[[github.Reader], T]) -> tuple[github.Reader, T]:
    """`read` with the reader in use, and that reader. A credential GitHub turns down
    (401: an expired or revoked token, the App uninstalled) gives way to the public API
    until it is tried again."""
    reader = github_reader()
    try:
        return reader, read(reader)
    except github.GitHubError as exc:
        if exc.status != 401 or not reader.private_visible:
            raise
    LOG.warning("GitHub turned down the credential for code fixes; reading public repositories only")
    public = github.Reader(reader.owner, reader.owner_type, reader.call)
    _GITHUB.update(until=deps()["now_ms"]() / 1000 + GITHUB_RETRY, value=public, refused=True)
    return public, read(public)


def daily_limit() -> int:
    return int(os.environ.get("MAX_INVESTIGATIONS_PER_DAY") or 20)


def key_refused() -> bool:
    """Did GitHub turn down the key for code fixes when it was last used? Not when GitHub was busy or out of reach."""
    return bool(_GITHUB.get("refused"))


class WrongKey(ValueError):
    """The code-fix secret holds something, but no GitHub key as we know it."""


def github_secret(strict: bool = False) -> dict[str, str] | None:
    """The code-fix credential, or None: code fixes off, or no credential in the secret yet. strict: raise
    WrongKey for a secret with something else in it."""
    arn = os.environ.get("GITHUB_SECRET_ARN", "")
    if not arn:
        return None
    try:
        raw = deps()["secrets"].get_secret_value(SecretId=arn).get("SecretString") or ""
    except ClientError as exc:
        error = exc.response["Error"]
        if error["Code"] != "ResourceNotFoundException":
            raise
        # Usually made by Terraform with no value yet; the message says if the secret itself is gone.
        LOG.info("no GitHub credential for code fixes: %s", error.get("Message", ""))
        return None
    secret = github.credential(raw)
    if raw and secret is None:
        LOG.warning("the GitHub secret for code fixes holds neither a token nor app_id and private_key")
        if strict:
            raise WrongKey
    return secret


def not_found(name: str, private_visible: bool) -> str:
    if private_visible:
        return f"{name} wasn't found on GitHub. Check the name; if it's private, ask your admin to let the GitHub key for code fixes see it."
    return f"{name} wasn't found on GitHub. If it's private, add it with its number."


def github_look(fresh: bool = False) -> dict[str, Any]:
    """Is GitHub connected in AWS, for this crew room's owner? See Crew.github_service()."""
    look = deps()["crew"].github_service(fresh)
    return {"connected": look["state"] == "connected", "state": look["state"],
            "problem": "" if look["state"] == "connected" else deps()["crew"].github_refusal(look)}


def board(fresh: bool = False) -> dict[str, Any]:
    store = deps()["store"]
    agents = sorted(store.list("AGENT"), key=lambda a: a.get("createdAt", 0))
    known, repos = skills(), store.list("REPO")
    connected, look = channels.known(), github_look(fresh)  # first: the agents are compared with it
    return {
        **desk_routes.board_fields(deps()),
        "tools": tools.on_board(store),
        "repos": [desk_routes.public_repo(r, connected, agents) for r in sorted(repos, key=lambda r: r.get("importedAt", 0))],
        "agents": [public_agent(a, known, {r["name"]: r for r in repos}) for a in agents],
        "skills": [public_skill(s) for s in known.values()],
        "codeFixes": os.environ.get("CODE_FIXES") == "true",
        "github": {"owner": os.environ.get("GITHUB_OWNER", ""), **look,
                   "actionsHook": bool((store.get("HOOK", "github") or {}).get("secretSetAt"))},
        "slack": {"connected": bool(channel_routes.slack_team())},
        "channels": channel_routes.for_every(connected),
        "setupReadyAt": cases.setting("setup").get("readyAt") or 0,
        "usage": usage(),
        "help": assistant.available(),
        "models": model_routes.enabled(),
    }


def _clean(item: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in item.items() if k not in ("pk", "sk")}


def get_agent(agent_id: str) -> dict[str, Any]:
    if not re.fullmatch(r"[a-f0-9]{32}", agent_id):
        raise HttpError(404, "no such agent")
    agent = deps()["store"].get("AGENT", agent_id)
    if not agent:
        raise HttpError(404, "no such agent")
    return _clean(agent)


def validate_loadout(data: dict[str, Any], repos: set[str], skills: set[str], partial: bool) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if "name" in data or not partial:
        name = str(data.get("name", "")).strip()
        if not AGENT_NAME.match(name):
            raise HttpError(400, "name: 1 to 24 letters, digits, spaces, - or _")
        out["name"] = name
    if "skills" in data:
        wanted = data["skills"]
        if not isinstance(wanted, list) or not all(isinstance(s, str) for s in wanted):
            raise HttpError(400, "skills must be a list of names")
        unknown = sorted(set(wanted) - skills)
        if unknown:
            raise HttpError(400, f"unknown skills: {', '.join(unknown)}")
        out["skills"] = sorted(set(wanted))
    if "repos" in data:
        wanted = data["repos"]
        if not isinstance(wanted, list) or not all(isinstance(r, str) for r in wanted):
            raise HttpError(400, "repos must be a list of names")
        unknown = sorted(set(wanted) - repos)
        if unknown:
            raise HttpError(400, f"import these repositories first: {', '.join(unknown)}")
        if len(set(wanted)) > 1:
            raise HttpError(400, "an agent works on one repository; pick one")
        out["repos"] = sorted(set(wanted))
    if "orders" in data:
        orders = str(data["orders"])
        if len(orders) > 4000:
            raise HttpError(400, "orders: at most 4000 characters")
        out["orders"] = orders
    if "codeReview" in data:
        out["codeReview"] = bool(data["codeReview"])
    if "tools" in data:
        out["tools"] = tools.wanted(data["tools"], deps()["store"])
    return out


PLAYBOOK_LINES = {"title": (1, 60), "when": (1, 300), "tell": (0, 300)}
PLAYBOOK_STEPS = 4000


def validate_playbook(data: dict[str, Any]) -> dict[str, Any]:
    """The fields of a team playbook. Title, when and tell are one line each."""
    out: dict[str, Any] = {}
    for field, (least, most) in PLAYBOOK_LINES.items():
        value = " ".join(str(data.get(field, "")).split())
        if not least <= len(value) <= most:
            raise HttpError(400, f"{field}: {least} to {most} characters")
        out[field] = value
    steps = str(data.get("steps", "")).replace("\r\n", "\n").strip()
    if not 1 <= len(steps) <= PLAYBOOK_STEPS:
        raise HttpError(400, f"steps: 1 to {PLAYBOOK_STEPS} characters")
    out["steps"] = steps
    if data.get("acts") not in TEAM_ACTS:
        raise HttpError(400, "acts: looks or suggests; a team playbook has no automatic fix behind it")
    out["acts"] = data["acts"]
    return out


def same_title(title: str, known: dict[str, dict[str, Any]], other_than: str = "") -> dict[str, Any] | None:
    """Another playbook people would mistake for this one."""
    key = team_name(title)  # "" for a title without a letter a-z or a digit
    return next((s for s in known.values() if s["name"] != other_than
                 and (key in (team_name(s["title"]), s["name"]) if key else s["title"].casefold() == title.casefold())), None)


def clash_message(title: str, clash: dict[str, Any]) -> str:
    if team_name(clash["title"]) == team_name(title):
        return f"a playbook called {clash['title']} already exists"
    return f"{clash['title']} was first saved under this name and keeps it. Pick another title."


def _has_skill(agent: dict[str, Any], name: str) -> bool:
    """The agent wants this playbook or still runs it in AWS."""
    return name in agent.get("skills", []) or name in ((agent.get("applied") or {}).get("skills") or {})


# --- one agent per repository -------------------------------------------------------------

def noted(user: str, what: str, old: Any = "", new: Any = "") -> None:
    """A line of history for a change that is stored already, so it never fails that change."""
    try:
        cases.db().transact([cases.log_op(user, what, old, new)])
    except Exception:  # noqa: BLE001 - see above
        LOG.warning("no line in the history: %s", what, exc_info=True)


def loadout_change(old: dict[str, Any], new: dict[str, Any], known: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    """What a save changed about an agent, before and after, for the history. Never the special instructions themselves."""
    before, after = {}, {}
    for key, value in new.items():
        if old.get(key) == value or key in ("model", "modelSetBy", "modelName", "modelSetAt", "tools"):
            continue
        if key == "orders":
            after[key] = "changed"
        elif key == "skills":
            before[key], after[key] = ([known[s]["title"] if s in known else s for s in names] for names in (old.get(key) or [], value))
        else:
            before[key], after[key] = old.get(key), value
    return before, after


def refuse_taken_name(name: str, agent_id: str = "") -> None:
    """Messages name an agent only by its name, so two agents never share one."""
    if any(a["id"] != agent_id and a["name"].casefold() == name.casefold() for a in deps()["store"].list("AGENT")):
        raise HttpError(409, "Another agent has this name. Pick another one.")


def _on(agent: dict[str, Any], repo: str) -> bool:
    """The agent wants this repository or is still associated with it in AWS."""
    return repo in agent.get("repos", []) or repo in ((agent.get("applied") or {}).get("repos") or {})


def occupy(agent: dict[str, Any], repos: list[str]) -> None:
    """Take these repositories for the agent, or raise 409 if another agent has one."""
    store = deps()["store"]
    for name in repos:
        others = [a for a in store.list("AGENT") if a["id"] != agent["id"] and _on(a, name)]
        if others:
            raise HttpError(409, f"{others[0]['name']} already works on {name}; one agent per repository")
        if store.take("REPO", name, "agent", agent["id"]):
            continue
        if release_left_behind(name) and store.take("REPO", name, "agent", agent["id"]):
            continue
        raise HttpError(409, f"another agent just took {name}; one agent per repository")


def release_left_behind(repo: str) -> bool:
    """Free the repository's lock if its holder is gone, or neither wants it, is
    associated with it nor is deploying (a lock left by a crash). True if freed."""
    store = deps()["store"]
    holder = (store.get("REPO", repo) or {}).get("agent", "")
    if not holder:
        return False
    held_by = store.get("AGENT", holder)
    if held_by and (_on(held_by, repo) or _held(held_by, "applying", APPLY_STALE_MS)):
        return False
    store.give_back("REPO", repo, "agent", holder)
    return True


def free(agent_id: str) -> None:
    """Give back the repositories this agent neither wants nor is associated with."""
    store = deps()["store"]
    agent = store.get("AGENT", agent_id) or {}
    for repo in store.list("REPO"):
        if repo.get("agent") == agent_id and not _on(agent, repo["name"]):
            store.give_back("REPO", repo["name"], "agent", agent_id)


def relink_agent(repo: str) -> str:
    """Move the Slack link of the agent on this repository to the owner channel.
    Returns what the agent itself now does:

        "none"         no started agent works on the repository
        "linked"       it posts in the owner channel (or, with no channel, nowhere)
        "waiting"      it is linked, and posts once somebody presses Authorize on the
                       message from AWS in the channel
        "later"        it is being deployed: it follows on its next deploy
        "failed"       AWS refused the move or could not be reached; saving again retries
        "unavailable"  it cannot post: Slack is not registered in AWS DevOps Agent.
                       Plain messages still arrive.
        "one-only"     AWS keeps one Slack link per agent: it posts in the first channel only
    """
    agent_id = (deps()["store"].get("REPO", repo) or {}).get("agent")
    how, applied, repos = move_slack(agent_id) if agent_id else ("none", {}, {})
    if how != "moved":
        return how
    links, wanted = channels.slack_links(applied), channels.slack_channels(repos.get(repo))
    states = [links[c].get("status", "") if c in links else "missing" for c in wanted]
    if "pending-confirmation" in states:
        return "waiting"
    if applied.get("slackOne") and "missing" in states and "invalid" not in states and set(states) != {"missing"}:
        return "one-only"
    return "unavailable" if {"missing", "invalid"} & set(states) else "linked"


def move_slack(agent_id: str) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """Make the Slack links of one agent follow the channels of its project: ("moved", what is applied now, the
    projects), or "none", "later" and "failed" as relink_agent() says."""
    d = deps()
    store = d["store"]
    agent = store.get("AGENT", agent_id)
    if not agent or not (agent.get("applied") or {}).get("agentSpaceId"):
        return "none", {}, {}
    if not store.claim("AGENT", agent_id, "applying", d["now_ms"](), APPLY_STALE_MS):
        return "later", {}, {}
    repos = {r["name"]: r for r in store.list("REPO")}
    try:
        return "moved", d["crew"].relink_slack(_clean(store.get("AGENT", agent_id)), repos), repos
    except (ClientError, BotoCoreError):
        LOG.warning("could not move %s to its new Slack channels", agent.get("name"), exc_info=True)
        return "failed", {}, {}
    finally:
        store.release("AGENT", agent_id, "applying")


def refresh_slack(agent: dict[str, Any], again: bool = False) -> dict[str, Any]:
    """The agent, with what AWS now says about its Slack links: somebody may have pressed Authorize
    since. An agent that is being deployed is left as it is, and so is a valid link, unless again."""
    d, links = deps(), channels.slack_links(agent.get("applied") or {})
    if all(link.get("status") == "valid" and not again for link in links.values()):
        return agent
    try:
        said = d["crew"].slack_statuses(agent["applied"], again)
    except (ClientError, BotoCoreError):
        LOG.warning("no answer about the Slack links of %s", agent.get("name"), exc_info=True)
        return agent

    def changed(rows: dict[str, Any]) -> bool:
        return any(link["associationId"] in said and said[link["associationId"]] != link.get("status", "") for link in rows.values())
    # Asked without the lock: whoever presses Save at that moment must not be refused because somebody looks.
    if not changed(links) or not d["store"].claim("AGENT", agent["id"], "applying", d["now_ms"](), APPLY_STALE_MS):
        return agent
    try:
        now = d["store"].get("AGENT", agent["id"]) or agent
        links = channels.slack_links(now.get("applied") or {})
        if not changed(links):
            return now  # they were linked anew meanwhile
        links = {c: {**link, "status": said.get(link["associationId"], link.get("status", ""))} for c, link in links.items()}
        applied = {**{k: v for k, v in now["applied"].items() if k != "slack"}, "slackLinks": links}
        d["store"].set_fields("AGENT", agent["id"], {"applied": applied})
        return {**now, "applied": applied}
    finally:
        d["store"].release("AGENT", agent["id"], "applying")


# --- routes ------------------------------------------------------------------------------

def route(method: str, path: str, event: dict[str, Any], user: str) -> dict[str, Any]:
    d = deps()
    store = d["store"]

    answer = (assistant.route(method, path, event, user, d) or desk_routes.route(method, path, event, user, d)
              or model_routes.route(method, path, event, user, d))
    if answer:
        return answer

    if path == "/api/board" and method == "GET":
        return respond(200, {**board(desk_routes.wants_fresh(event)), "me": user})

    if path == "/api/app" and method == "GET":
        return respond(200, installers.latest(os.environ.get("APP_REPOSITORY", ""), d["latest_release"], d["now_ms"]() / 1000))

    if path == "/api/github/repos" and method == "GET":
        owner = github_owner()
        try:
            reader, found = read_github(lambda r: r.list_repos())
        except github.GitHubError as exc:
            raise HttpError(502, str(exc)) from exc
        imported = {r["name"] for r in store.list("REPO")}
        return respond(200, {"owner": owner, "privateVisible": reader.private_visible, "keyRefused": key_refused(),
                             "repos": [{**r, "imported": r["name"] in imported} for r in found]})

    if path == "/api/github/webhook" and method == "GET":
        hook = store.get("HOOK", "github") or {}
        last = {"at": hook["seenAt"], "alert": hook.get("alert")} if hook.get("seenAt") else None
        return respond(200, {"url": hook_url(event), "configured": bool(hook.get("secretSetAt")), "lastDelivery": last})

    if path == "/api/github/webhook" and method == "POST":
        token = secrets.token_urlsafe(32)
        prefix = os.environ["NAME_PREFIX"]
        try:
            vault.save(d["secrets"], vault.github_webhook_name(prefix), token, {CREW_TAG: prefix})
        except (ClientError, BotoCoreError) as exc:
            LOG.warning("GitHub webhook secret not saved", exc_info=True)
            raise HttpError(502, "the secret could not be saved; ask your admin to check the app's permissions") from exc
        _HOOK_SECRET.clear()
        store.upsert("HOOK", "github", {"secretSetAt": d["now_ms"](), "secretSetBy": user})
        return respond(201, {"url": hook_url(event), "secret": token})

    if path == "/api/repos" and method == "POST":
        data = _body(event)
        name = str(data.get("name", "")).strip()
        owner = github_owner()
        reader = github_reader()
        # Without a credential GitHub shows no private repository, so its id is taken as given.
        if data.get("id") and not reader.private_visible:
            if not re.fullmatch(r"\d{1,20}", str(data["id"])) or not github.NAME.match(name):
                raise HttpError(400, "give the repository name and its numeric id")
            repo = {"name": name, "id": str(data["id"]), "description": "", "private": True, "language": "",
                    "url": f"https://github.com/{owner}/{name}", "defaultBranch": "main"}
        else:
            try:
                repo = read_github(lambda r: r.get_repo(name))[1]
            except github.GitHubError as exc:
                # Asked again: a credential GitHub turned down has given way to the public API.
                raise HttpError(400, not_found(name, github_reader().private_visible) if exc.status == 404 else f"{name}: {exc}") from exc
        # Two names for one repository would let two agents share it.
        twin = next((r["name"] for r in store.list("REPO") if r["id"] == repo["id"] and r["name"] != repo["name"]), None)
        if twin:
            raise HttpError(409, f"This project is already here as {twin}. If its name changed on GitHub, "
                                 f"remove {twin} here first, then add {repo['name']}.")
        # A new number would leave the agent linked to the old repository on GitHub.
        old = store.get("REPO", repo["name"])
        if not old and len(store.list("REPO")) >= MAX_REPOS:
            raise HttpError(409, f"at most {MAX_REPOS} repositories")
        if old and old["id"] != repo["id"]:
            agent = next((a["name"] for a in store.list("AGENT") if _deployed_on(a, repo["name"])), None)
            if agent:
                raise HttpError(409, f"{agent} is still linked to the old {repo['name']}. "
                                     f"Move {agent} off this project first, then add it again.")
        repo.update(owner=owner, importedAt=d["now_ms"](), importedBy=user)
        # Importing again refreshes the facts and never touches the "agent" lock.
        if store.create("REPO", repo["name"], {**repo, "agent": ""}):
            noted(user, f"added the project {repo['name']}")
        else:
            store.set_fields("REPO", repo["name"], {k: v for k, v in repo.items() if k != "agent"})
        return respond(201, repo)

    match = re.fullmatch(r"/api/repos/([A-Za-z0-9_.-]{1,100})", path)
    if match and method == "DELETE":
        name = match.group(1)
        busy = [a["name"] for a in store.list("AGENT") if _on(a, name)]
        if busy:
            raise HttpError(409, f"{busy[0]} still works on {name}. Move {busy[0]} off this project first.")
        release_left_behind(name)
        row = store.get("REPO", name) or {}
        if not store.delete_unless_held("REPO", name, "agent"):
            raise HttpError(409, f"An agent was just sent to {name}. Move it off this project first.")
        channel_routes.project_removed(d, name, row, user)
        account_routes.project_removed(name, user)
        noted(user, f"removed the project {name}")
        return respond(200, {"removed": name})

    if path == "/api/skills" and method == "GET":
        return respond(200, {"skills": [public_skill(s) for s in skills().values()]})

    if path == "/api/skills" and method == "POST":
        playbook = validate_playbook(_body(event))
        known = skills()
        name = team_name(playbook["title"])
        if not name:
            raise HttpError(400, "title: use at least one letter a-z or a digit")
        if len(store.list("SKILL")) >= MAX_PLAYBOOKS:
            raise HttpError(409, f"at most {MAX_PLAYBOOKS} playbooks of your own")
        clash = same_title(playbook["title"], known)
        now = d["now_ms"]()
        item = {**playbook, "name": name, "createdBy": user, "createdAt": now, "updatedBy": user, "updatedAt": now}
        if clash:
            raise HttpError(409, clash_message(playbook["title"], clash))
        if not store.create("SKILL", name, item):
            raise HttpError(409, f"a playbook called {item['title']} already exists")
        noted(user, f"added the playbook {item['title']}")
        return respond(201, public_skill(skills()[name]))

    match = re.fullmatch(r"/api/skills/([a-z0-9-]{1,64})", path)
    if match and method in ("PUT", "DELETE"):
        name = match.group(1)
        if name in d["skills"]():
            raise HttpError(409, "this playbook comes with the app and can't be changed here")
        stored = store.get("SKILL", name)
        if not stored:
            raise HttpError(404, "no such playbook")
        if method == "PUT":
            playbook = validate_playbook(_body(event))
            clash = same_title(playbook["title"], skills(), other_than=name)
            if clash:
                raise HttpError(409, clash_message(playbook["title"], clash))
            try:
                store.set_fields("SKILL", name, {**playbook, "updatedBy": user, "updatedAt": d["now_ms"]()})
            except ClientError as exc:
                if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                    raise
                raise HttpError(404, "no such playbook") from exc
            if any(stored.get(key) != value for key, value in playbook.items()):
                noted(user, f"changed the playbook {playbook['title']}")
            return respond(200, public_skill(skills()[name]))
        users = [a["name"] for a in store.list("AGENT") if _has_skill(a, name)]
        if users:
            raise HttpError(409, f"{users[0]} uses this playbook. Turn it off for {users[0]} and press Save changes first.")
        store.delete("SKILL", name)
        noted(user, f"deleted the playbook {stored['title']}")
        return respond(200, {"removed": name})

    if path == "/api/agents" and method == "POST":
        if len(store.list("AGENT")) >= MAX_AGENTS:
            raise HttpError(409, f"the crew is full ({MAX_AGENTS} agents)")
        repos = {r["name"] for r in store.list("REPO")}
        known = skills()
        loadout = validate_loadout(_body(event), repos, set(known), partial=False)
        refuse_taken_name(loadout["name"])
        agent = {
            "id": uuid.uuid4().hex,
            "skills": sorted(name for name, s in known.items() if s["recommended"]),
            "orders": "",
            "codeReview": os.environ.get("CODE_REVIEW") != "false",  # GITHUB_CODE_REVIEW, for new agents
            "repos": [],
            **loadout,
            "status": "draft",
            "error": "",
            "createdAt": d["now_ms"](),
            "createdBy": user,
            "applying": 0,
            "chatting": 0,
            "revision": 1,
        }
        store.put("AGENT", agent["id"], agent)
        try:
            occupy(agent, agent["repos"])
        except HttpError:
            store.delete("AGENT", agent["id"])
            free(agent["id"])
            raise
        noted(user, f"added the agent {agent['name']}")
        return respond(201, public_agent(agent, known))

    match = re.fullmatch(r"/api/agents/([^/]+)", path)
    if match and method == "PUT":
        agent = get_agent(match.group(1))
        repo_items = {r["name"]: r for r in store.list("REPO")}
        data = _body(event)
        # A playbook the agent already has may be deleted since; Save drops it below.
        loadout = validate_loadout(data, set(repo_items), set(skills()) | set(agent.get("skills", [])), partial=True)
        hears = channel_routes.of_agent(data)  # refused here when it is wrong, before anything is written
        loadout.update(account_routes.ticks(data, agent, d))
        model_only = not hears and model_routes.only_model({**data, **loadout}, agent)
        if loadout.get("repos", agent.get("repos")) and not model_only:
            look = d["crew"].github_service()
            if not look["serviceId"]:
                raise HttpError(409, d["crew"].github_refusal(look))
        if not store.claim("AGENT", agent["id"], "applying", d["now_ms"](), APPLY_STALE_MS):
            raise HttpError(409, f"{agent['name']} is already being deployed")
        try:
            # Read again under the lock: another deploy may have just finished.
            stored = get_agent(agent["id"])
            revision = stored.get("revision", 0)
            if data.get("revision", revision) != revision:
                raise HttpError(409, f"{stored['name']} was changed while you were editing. Look over what changed, then save again.")
            model = model_routes.chosen(data, stored, user, d)
            if model_only and model_routes.only_model({**data, **loadout}, stored):
                store.set_fields("AGENT", agent["id"], {**model, "revision": revision + 1, "updatedBy": user})
                model_routes.note_choice(stored, model, user)
                return respond(200, public_agent(get_agent(agent["id"]), skills()))
            if loadout.get("name", stored["name"]) != stored["name"]:  # two that share a name from before can still be saved
                refuse_taken_name(loadout["name"], agent["id"])
            agent = {**stored, **loadout}
            if hears and not agent.get("repos"):
                raise HttpError(400, "Choose a project first, then who hears about it.")
            known = skills()
            agent["skills"] = [s for s in agent.get("skills", []) if s in known]
            occupy(agent, agent.get("repos", []))
            loadout.update(model, skills=agent["skills"])
            changed = any(stored.get(key) != value for key, value in loadout.items())
            if changed:
                revision += 1
            if hears:
                name = agent["repos"][0]
                channel_routes.choose(name, hears, user, heard=data.get("heard"))
                repo_items[name] = store.get("REPO", name) or repo_items[name]
            store.set_fields("AGENT", agent["id"], {**loadout, "revision": revision, "status": "deploying", "error": "", "errorDetail": "", "updatedBy": user})
            model_routes.note_choice(stored, model, user)
            if changed:  # stored, also when AWS refuses it below
                noted(user, f"changed the agent {stored['name']}", *loadout_change(stored, loadout, known))
            tools.log_choice(user, stored, stored.get("tools", []), agent.get("tools", []), store)
            try:
                agent = d["crew"].apply(agent, repo_items, known)
            except ApplyError as exc:
                raise HttpError(502, f"{agent['name']} could not be deployed: {exc}") from exc
            except Exception as exc:
                store.set_fields("AGENT", agent["id"], {"status": "error", "error": DEPLOY_BROKE,
                                                        "errorDetail": f"{type(exc).__name__}: {exc}"[:500]})
                raise
        finally:
            free(agent["id"])
            store.release("AGENT", agent["id"], "applying")
        return respond(200, public_agent(get_agent(agent["id"]), known))

    if match and method == "DELETE":
        agent = get_agent(match.group(1))
        if not store.claim("AGENT", agent["id"], "applying", d["now_ms"](), APPLY_STALE_MS):
            raise HttpError(409, f"{agent['name']} is being deployed; try again in a moment")
        try:
            agent = get_agent(agent["id"])  # again under the lock: a deploy may have just finished
            d["crew"].dismiss(agent)
            store.delete("AGENT", agent["id"])
        except ApplyError as exc:
            LOG.warning("agent %s could not be removed: %s", agent["id"], exc)
            raise HttpError(502, f"{agent['name']} could not be dismissed: {exc}") from exc
        finally:
            store.release("AGENT", agent["id"], "applying")  # nothing to release once deleted
        free(agent["id"])
        store.delete_all(f"CHAT#{agent['id']}")
        noted(user, f"removed the agent {agent['name']}")
        return respond(200, {"dismissed": agent["id"]})

    match = re.fullmatch(r"/api/agents/([^/]+)/messages", path)
    if match and method == "GET":
        agent = get_agent(match.group(1))
        after = (event.get("queryStringParameters") or {}).get("after") or None
        if after and not re.fullmatch(r"\d{13}-\d{1,6}", after):
            after = None
        pk, older = f"CHAT#{agent['id']}", False
        if after:
            # The line at `after` may still be growing while the agent streams, so it is
            # sent again; the browser merges by key.
            lines = store.list(pk, since=after, limit=200)
        else:
            newest = store.list(pk, limit=CHAT_LINES + 1, newest_first=True)
            older = len(newest) > CHAT_LINES
            lines = list(reversed(newest[:CHAT_LINES]))
        busy = _held(agent, "chatting", CHAT_STALE_MS)
        lost = not busy and bool(lines) and lines[-1]["role"] == "operator"
        if lost:  # look again: it may have been sent just after the agent was read
            agent = get_agent(agent["id"])
            busy = _held(agent, "chatting", CHAT_STALE_MS)
        live = f"{agent['chatting']:013d}-1" if busy else None
        lines = [settle(_clean(m) | {"key": m["sk"]}, live) for m in lines]
        if lost and not busy:  # its background run never started
            asked = lines[-1]
            lines.append({"key": f"{asked['key'][:13]}-1", "role": "system", "done": True, "at": asked["at"],
                          "text": f"{agent['name']} did not get this message. Please send it again."})
        return respond(200, {"messages": lines, "busy": busy, "older": older})

    if match and method == "DELETE":
        agent = get_agent(match.group(1))
        if not store.claim("AGENT", agent["id"], "chatting", d["now_ms"](), CHAT_STALE_MS):
            raise HttpError(409, f"{agent['name']} is still answering")
        try:
            store.set_fields("AGENT", agent["id"], {"chatExecutionId": ""})
            store.delete_all(f"CHAT#{agent['id']}")
        finally:
            store.release("AGENT", agent["id"], "chatting")
        return respond(200, {"cleared": agent["id"]})

    if match and method == "POST":
        agent = get_agent(match.group(1))
        data = _body(event)
        text = str(data.get("text", "")).strip()
        if not text or len(text) > 8000:
            raise HttpError(400, "say something (at most 8000 characters)")
        if not (agent.get("applied") or {}).get("agentSpaceId"):
            raise HttpError(409, f"Start {agent['name']} first, then you can chat.")
        now = d["now_ms"]()
        if not store.claim("AGENT", agent["id"], "chatting", now, CHAT_STALE_MS):
            raise HttpError(409, f"{agent['name']} is still answering")
        pk, key = f"CHAT#{agent['id']}", f"{now:013d}-0"
        try:
            if agent.get("chatExecutionId") and not store.list(pk, limit=1):
                store.set_fields("AGENT", agent["id"], {"chatExecutionId": ""})  # an empty chat is a new conversation
            store.put(pk, key, {"role": "operator", "text": text, "by": user, "at": now,
                                                   "expires_at": now // 1000 + CHAT_TTL_SECONDS})
            if model_routes.takes_chat(agent) and data.get("aws") is not True:
                d["invoke_model"]({"chat": {"agent_id": agent["id"], "text": text, "at": now}})
            else:
                d["invoke"]({"crew_task": "chat", "agent_id": agent["id"], "text": text, "at": now})
        except Exception:
            try:
                store.delete(pk, key)  # nobody answers it, and the page still has the text
            finally:
                store.release("AGENT", agent["id"], "chatting")
            raise
        return respond(202, {"key": key})

    raise HttpError(404, "not found")


# --- GitHub Actions runs -------------------------------------------------------------------

def hook_url(event: dict[str, Any], path: str = HOOK_PATH) -> str:
    """Where GitHub should send deliveries: the host this request came to. Behind
    CloudFront that is the Lambda function URL, not the CloudFront address; it
    works because the function URL is public and the route checks each signature."""
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    host = (headers.get("x-forwarded-host") or headers.get("host") or "").split(",")[0].strip()
    return f"https://{host}{path}"


def github_hook(event: dict[str, Any]) -> dict[str, Any]:
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    delivery = headers.get("x-github-delivery", "")
    delivery = delivery if re.fullmatch(r"[0-9A-Za-z-]{1,64}", delivery) else "-"  # anyone can call this address
    try:
        payload = verified_delivery(event, headers)
    except HttpError as exc:
        LOG.warning("github delivery %s refused: %s %s", delivery, exc.status, exc.message)
        raise
    now = deps()["now_ms"]()
    status, answer, alert = forward(headers.get("x-github-event", ""), payload, now)
    LOG.info("github delivery %s repo %s: %s %s", delivery, str((payload.get("repository") or {}).get("name", "-"))[:100],
             status, json.dumps(answer)[:500])
    note_delivery(now, alert)
    return respond(status, answer)


# Anyone can send a delivery with a wrong signature, and each read of the secret costs money and time.
HOOK_SECRET_TTL, HOOK_SECRET_AGAIN = 300, 60  # seconds
_HOOK_SECRET: dict[str, Any] = {}


def _signed(raw: bytes, signature: str) -> bool:
    secret = _HOOK_SECRET.get("value")
    return bool(secret) and relay.github_signature_ok(secret, raw, signature)


def verified_delivery(event: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
    raw = _raw_body(event, MAX_HOOK_BODY)
    signature = headers.get("x-hub-signature-256")
    if not relay.github_signature_shaped(signature):
        raise HttpError(401, "the delivery carries no GitHub signature")
    now = deps()["now_ms"]() // 1000
    age = now - _HOOK_SECRET.get("at", 0)
    if age >= HOOK_SECRET_TTL or (age >= HOOK_SECRET_AGAIN and not _signed(raw, signature)):  # it may have been replaced
        _HOOK_SECRET.update(value=vault.read(deps()["secrets"], vault.github_webhook_name(os.environ["NAME_PREFIX"])), at=now)
    if _HOOK_SECRET["value"] is None:
        raise HttpError(503, "no webhook secret yet; make one in the Crew Room first")
    if not _signed(raw, signature):
        raise HttpError(401, "the signature does not match the webhook secret")
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise HttpError(400, "body must be JSON") from exc
    if not isinstance(payload, dict):
        raise HttpError(400, "body must be a JSON object")
    return payload


def forward(kind: str, payload: dict[str, Any], now: int) -> tuple[int, dict[str, Any], dict[str, Any] | None]:
    """Pass a failed run to the agent on its repository. Returns the answer for
    GitHub and the alert to note for the Crew Room (None when there was none)."""
    d = deps()
    store = d["store"]
    if kind == "ping":
        return 200, {"ok": True}, None
    if not relay.failed_run(kind, payload):
        return 200, {"ignored": "not a failed workflow run"}, None
    if relay.from_fork(payload):
        return 200, {"ignored": "run from a fork"}, None
    repository = payload.get("repository") or {}
    name = repository.get("name", "")
    if (repository.get("owner") or {}).get("login", "").lower() != os.environ.get("GITHUB_OWNER", "").lower():
        return 200, {"ignored": f"{name} belongs to another owner"}, None
    # By number first: a typed name can differ in upper and lower case, and names change on GitHub.
    repo = next((r for r in store.list("REPO") if r["id"] == str(repository.get("id"))), None) or store.get("REPO", name)
    if not repo:
        return 200, {"ignored": f"{name} is not a project in the Crew Room"}, None
    name = repo["name"]
    agent = next((a for a in store.list("AGENT") if _deployed_on(a, name)), None)
    if not agent:
        return 200, {"ignored": f"no agent works on {name}"}, None
    webhook = agent["applied"].get("webhook")
    if not webhook:
        return 200, {"ignored": f"{agent['name']} has no webhook yet"}, None
    alert = {"at": now, "repo": name, "agent": agent["name"]}

    def not_told(exc: Exception) -> tuple[int, dict[str, Any], dict[str, Any]]:
        LOG.warning("run of %s not passed to %s: %s", name, agent["name"], exc)
        return 502, {"error": f"{agent['name']} could not be told: {exc}"}, {**alert, "forwarded": False}
    # An error, not a 200: GitHub shows the delivery as failed, and it can be sent again from there.
    if cases.paused():
        return 503, {"error": "the agent is paused"}, {**alert, "forwarded": False, "why": "paused"}
    try:  # before the run is counted: without it nothing can start
        secret = vault.read(d["secrets"], vault.agent_webhook_name(os.environ["NAME_PREFIX"], agent["id"]))
        if secret is None:
            raise relay.RelayError(f"the webhook secret of {agent['name']} is missing")
    except (relay.RelayError, ClientError, BotoCoreError) as exc:
        return not_told(exc)
    limit = daily_limit()
    if not cases.count_run(limit, now / 1000):
        return 503, {"error": f"the limit of {limit} investigations for today is reached"}, {**alert, "forwarded": False, "why": "daily-limit"}
    try:
        relay.send(webhook["url"], secret, relay.incident(payload), d["webhook_post"],
                   datetime.fromtimestamp(now / 1000, timezone.utc))
    except relay.RelayError as exc:
        if exc.refused:  # after a time-out AWS may have taken it, so its place stays taken
            try:
                cases.uncount_run(now / 1000)
            except Exception:  # noqa: BLE001 - one investigation less today; the answer to GitHub matters more
                LOG.warning("a run that did not start keeps its place in the daily limit", exc_info=True)
        return not_told(exc)
    return 202, {"forwarded": agent["name"]}, {**alert, "forwarded": True}


def _deployed_on(agent: dict[str, Any], repo: str) -> bool:
    return repo in ((agent.get("applied") or {}).get("repos") or {})


def note_delivery(now: int, alert: dict[str, Any] | None) -> None:
    fields: dict[str, Any] = {"seenAt": now}
    if alert:
        fields["alert"] = alert
    try:
        deps()["store"].upsert("HOOK", "github", fields)
    except (ClientError, BotoCoreError):  # the delivery is handled; only the Crew Room's note of it is lost
        LOG.warning("last GitHub delivery not noted", exc_info=True)


# --- background chat turn -------------------------------------------------------------------

def chat_task(event: dict[str, Any]) -> None:
    d = deps()
    store = d["store"]
    agent_id = event["agent_id"]
    agent = store.get("AGENT", agent_id)
    if not agent:
        return
    agent = _clean(agent)
    started = int(event.get("at") or d["now_ms"]())
    key = f"{started:013d}-1"
    pk = f"CHAT#{agent_id}"
    shown = ""  # what the reader has seen of the answer

    def put(role: str, text: str, done: bool, at: str = key, **more: Any) -> None:
        store.put(pk, at, {"role": role, "text": text, "done": done, "at": d["now_ms"](),
                           "expires_at": started // 1000 + CHAT_TTL_SECONDS, **more})

    def write(text: str, done: bool) -> None:
        nonlocal shown
        shown = text if len(text) <= ANSWER_LIMIT else f"{text[:ANSWER_LIMIT]}\n\n{ANSWER_CUT}"
        put("agent", shown, done)

    def forgot() -> None:  # the key sorts it between the question and the answer
        put("system", f"The conversation had ended at AWS. {agent['name']} starts fresh, without your earlier messages.", True, f"{started:013d}-01")

    try:
        write("", False)
        d["crew"].chat_turn(agent, event["text"], write, forgot)
    except Exception as exc:  # report every failure in the chat, never retry a turn
        LOG.exception("chat turn failed for %s", agent_id)
        if isinstance(exc, ApplyError):
            message = str(exc)
        elif isinstance(exc, ChatFailed):
            message = f"{agent['name']} couldn't answer that. Please try again."
        else:
            code = exc.response["Error"]["Code"] if isinstance(exc, ClientError) else ""
            message = CHAT_REFUSED.get(code, "{name} couldn't be reached. Please try again in a moment.").format(name=agent["name"])
        if shown:  # half an answer can still help
            put("agent", shown, True, note=message)
        else:
            put("system", message, True)
    finally:
        store.release("AGENT", agent_id, "chatting")


# --- entry point ------------------------------------------------------------------------------

def handler(event: dict[str, Any], context: Any = None) -> dict[str, Any] | None:
    _REFERENCE.set(str(getattr(context, "aws_request_id", "") or ""))
    if "crew_task" in event:
        if event["crew_task"] == "chat":
            chat_task(event)
        elif event["crew_task"] == "alarm-check":
            desk_routes.alarm_check_task(deps())
        elif event["crew_task"] == "assistant":
            assistant.task(deps(), event)
        elif event["crew_task"] == "assistant-check":
            return assistant.check(deps(), event.get("case", "text"))
        return None

    http = event.get("requestContext", {}).get("http", {})
    method = http.get("method", "GET")
    path = event.get("rawPath", "/")

    if path == HOOK_PATH:
        if method != "POST":
            return respond(405, {"error": "method not allowed"})
        return answered(method, path, lambda: github_hook(event))

    if path == account_routes.HOOK_PATH:
        if method != "POST":
            return respond(405, {"error": "method not allowed"})
        return answered(method, path, lambda: account_routes.alarm_hook(event, deps()))

    if not path.startswith("/api/"):
        if method not in ("GET", "HEAD"):
            return respond(405, {"error": "method not allowed"})
        return answered(method, path, lambda: static(path))

    if path == "/api/config" and method == "GET":
        region = os.environ.get("AWS_REGION", "")
        return respond(200, {"region": region, "clientId": os.environ["USER_POOL_CLIENT_ID"],
                             "project": os.environ.get("NAME_PREFIX", "")})

    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    try:
        user = auth.verify(headers.get("authorization"), deps()["get_user"], deps()["check_signature"])
    except auth.Unauthorized as exc:
        return respond(401, {"error": "sign in again", "reason": str(exc)})
    except Exception:  # e.g. Cognito's signing keys could not be fetched
        LOG.exception("sign-in check failed on %s %s", method, path[:200])
        return respond(503, {"error": "could not check your sign-in; try again in a minute"})

    return answered(method, path, lambda: route(method, path, event, user))


def answered(method: str, path: str, run: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    try:
        return run()
    except HttpError as exc:
        return respond(exc.status, {"error": exc.message, **({"code": exc.code} if exc.code else {})})
    except Exception:
        LOG.exception("unhandled error on %s %s", method, path[:200])
        return respond(500, {"error": "something broke on our side; it has been logged", "ref": reference()})
