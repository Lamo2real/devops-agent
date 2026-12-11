"""Crew room Lambda: serves the web app and its JSON API through a function URL,
and runs chat turns in the background (asynchronous self-invocation).

API (every /api route except /api/config needs a Cognito access token):

    GET    /api/config                      sign-in settings for the browser
    GET    /api/board                       repos, agents, skills, usage
    GET    /api/github/repos                repositories that can be imported
    POST   /api/repos          {name, id?}  import a repository
    DELETE /api/repos/<name>                remove it (no agent may work on it)
    PUT    /api/repos/<name>/owner {slackChannel, slackMention}
                                            who hears about it in Slack ("" = nobody)
    POST   /api/repos/<name>/owner/test     send a test message to that channel

One agent per repository and one repository per agent: an agent works on at
most one repository, and a repository takes at most one agent. The repository
item records its agent ("agent" = agent id), taken with a conditional write so
two deploys can never land on the same repository.
    POST   /api/agents         {name, ...}  recruit an agent (not deployed yet)
    PUT    /api/agents/<id>    {loadout}    save the loadout and apply it to AWS
    DELETE /api/agents/<id>                 dismiss: delete its Agent Space
    GET    /api/agents/<id>/messages?after= chat lines
    POST   /api/agents/<id>/messages {text} talk to the agent
"""

from __future__ import annotations

import base64
import json
import logging
import mimetypes
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any, Callable

import boto3
from botocore.config import Config

from .. import slack
from . import auth, github
from .agents import ApplyError, Crew, available_skills
from .store import CHAT_TTL_SECONDS, Store

LOG = logging.getLogger(__name__)
LOG.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

WEB = Path(__file__).resolve().parent / "web"
MAX_AGENTS = 12
MAX_REPOS = 60
APPLY_STALE_MS = 16 * 60 * 1000  # longer than the 15 min Lambda timeout
CHAT_STALE_MS = 15 * 60 * 1000
AGENT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _-]{0,23}$")
USAGE_TTL = 300

def security_headers() -> dict[str, str]:
    region = os.environ.get("AWS_REGION", "eu-north-1")
    return {
        "Content-Security-Policy": (
            "default-src 'self'; script-src 'self'; style-src 'self' https://fonts.googleapis.com; "
            "font-src https://fonts.gstatic.com; img-src 'self' data:; "
            f"connect-src 'self' https://cognito-idp.{region}.amazonaws.com; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
        ),
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
        "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    }


_DEPS: dict[str, Any] = {}


# --- wiring (tests replace these) ---------------------------------------------------

def deps() -> dict[str, Any]:
    if not _DEPS:
        cfg = Config(retries={"mode": "standard", "max_attempts": 4}, connect_timeout=5, read_timeout=60)
        devops = boto3.client("devops-agent", config=cfg)
        # A chat message must never be sent twice, so the chat client does not retry.
        chat = boto3.client("devops-agent", config=Config(retries={"max_attempts": 1}, connect_timeout=5, read_timeout=300))
        store = Store()
        cognito = boto3.client("cognito-idp", config=cfg)
        _DEPS.update({
            "store": store,
            "crew": Crew(devops, store, chat_client=chat),
            "devops": devops,
            "get_user": lambda token: cognito.get_user(AccessToken=token),
            "check_signature": auth.jwks_signature_check(),
            "invoke": lambda payload: boto3.client("lambda", config=cfg).invoke(
                FunctionName=os.environ["AWS_LAMBDA_FUNCTION_NAME"], InvocationType="Event",
                Payload=json.dumps(payload).encode()),
            "github_get": github.http_get,
            "slack_setup": slack.ensure_channel,
            "slack_publish": lambda channel, body: slack.client("sns").publish(
                TopicArn=slack.topic_arn(channel), Message=json.dumps(body)),
            "skills": available_skills,
            "now_ms": lambda: int(time.time() * 1000),
        })
    return _DEPS


class HttpError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def respond(status: int, body: Any, headers: dict[str, str] | None = None) -> dict[str, Any]:
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json", "Cache-Control": "no-store", **security_headers(), **(headers or {})},
        "body": json.dumps(body, default=str),
    }


def static(path: str) -> dict[str, Any]:
    name = "index.html" if path in ("", "/", "/index.html") else path.lstrip("/")
    target = (WEB / name).resolve()
    if WEB not in target.parents or not target.is_file():
        target = WEB / "index.html"  # single page app
        name = "index.html"
    kind = mimetypes.guess_type(name)[0] or "application/octet-stream"
    if name.endswith(".js"):
        kind = "text/javascript"
    data = target.read_bytes()
    return {
        "statusCode": 200,
        "headers": {"Content-Type": f"{kind}; charset=utf-8" if kind.startswith("text") else kind,
                    "Cache-Control": "no-cache", **security_headers()},
        "body": base64.b64encode(data).decode(),
        "isBase64Encoded": True,
    }


def _body(event: dict[str, Any]) -> dict[str, Any]:
    raw = event.get("body") or ""
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode("utf-8", "replace")
    if len(raw) > 64_000:
        raise HttpError(413, "request too large")
    try:
        data = json.loads(raw or "{}")
    except ValueError as exc:
        raise HttpError(400, "body must be JSON") from exc
    if not isinstance(data, dict):
        raise HttpError(400, "body must be a JSON object")
    return data


# --- views ----------------------------------------------------------------------------

def public_agent(agent: dict[str, Any]) -> dict[str, Any]:
    applied = agent.get("applied") or {}
    space = applied.get("agentSpaceId")
    region = os.environ.get("AWS_REGION", "")
    return {
        "id": agent["id"],
        "name": agent["name"],
        "skills": agent.get("skills", []),
        "orders": agent.get("orders", ""),
        "codeReview": bool(agent.get("codeReview", True)),
        "repos": agent.get("repos", []),
        "status": agent.get("status", "draft"),
        "error": agent.get("error", ""),
        "deployedRepos": sorted((applied.get("repos") or {}).keys()),
        "deployedSkills": sorted((applied.get("skills") or {}).keys()),
        "agentSpaceId": space or "",
        "consoleUrl": f"https://{region}.console.aws.amazon.com/aidevops/home?region={region}#/agentspaces/{space}" if space else "",
        "busy": bool(agent.get("chatting")) and agent.get("chatting", 0) > deps()["now_ms"]() - CHAT_STALE_MS,
        "createdAt": agent.get("createdAt", 0),
    }


_USAGE: dict[str, Any] = {}


def usage() -> dict[str, Any] | None:
    if _USAGE.get("at", 0) > time.time() - USAGE_TTL:
        return _USAGE["value"]
    try:
        raw = deps()["devops"].get_account_usage()
        value = {
            key: {"used": round(float(raw[key]["usage"]), 1), "limit": raw[key]["limit"]}
            for key in ("monthlyAccountInvestigationHours", "monthlyAccountOnDemandHours", "monthlyAccountEvaluationHours")
            if key in raw
        }
    except Exception:  # usage is a nice-to-have on the HUD
        LOG.warning("account usage unavailable", exc_info=True)
        value = None
    _USAGE.update(at=time.time(), value=value)
    return value


def board() -> dict[str, Any]:
    store = deps()["store"]
    agents = sorted(store.list("AGENT"), key=lambda a: a.get("createdAt", 0))
    return {
        "repos": sorted(store.list("REPO"), key=lambda r: r.get("importedAt", 0)),
        "agents": [public_agent(a) for a in agents],
        "skills": [{"name": s["name"], "description": s["description"]} for s in deps()["skills"]().values()],
        "github": {"owner": os.environ.get("GITHUB_OWNER", ""), "connected": bool(os.environ.get("GITHUB_SERVICE_ID"))},
        "slack": {"connected": bool(slack.TEAM_ID.match(os.environ.get("SLACK_TEAM_ID", "")))},
        "usage": usage(),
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
    return out


# --- one agent per repository -------------------------------------------------------------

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
        # Held by an agent that is gone, or that neither wants it nor is associated with
        # it and is not deploying (a lock left by a crash): free it once.
        holder = (store.get("REPO", name) or {}).get("agent", "")
        held_by = store.get("AGENT", holder) if holder else None
        now = deps()["now_ms"]()
        stale = not held_by or (not _on(held_by, name) and not (held_by.get("applying", 0) > now - APPLY_STALE_MS))
        if holder and stale:
            store.give_back("REPO", name, "agent", holder)
            if store.take("REPO", name, "agent", agent["id"]):
                continue
        raise HttpError(409, f"another agent just took {name}; one agent per repository")


def free(agent_id: str) -> None:
    """Give back the repositories this agent neither wants nor is associated with."""
    store = deps()["store"]
    agent = store.get("AGENT", agent_id) or {}
    for repo in store.list("REPO"):
        if repo.get("agent") == agent_id and not _on(agent, repo["name"]):
            store.give_back("REPO", repo["name"], "agent", agent_id)


def relink_agent(repo: str, user: str) -> bool:
    """Apply the agent on this repository again, so its own Slack posts follow the
    new owner channel. Best effort: while it is being deployed this returns False
    and the operator is told the agent follows after its next deploy."""
    d = deps()
    store = d["store"]
    agent_id = (store.get("REPO", repo) or {}).get("agent")
    agent = store.get("AGENT", agent_id) if agent_id else None
    if not agent or not (agent.get("applied") or {}).get("agentSpaceId"):
        return False
    if not store.claim("AGENT", agent_id, "applying", d["now_ms"](), APPLY_STALE_MS):
        return False
    try:
        d["crew"].apply(_clean(store.get("AGENT", agent_id)), {r["name"]: r for r in store.list("REPO")}, d["skills"]())
        return True
    except Exception:  # noqa: BLE001 - the agent shows the error; the owner is saved anyway
        LOG.warning("could not relink %s to its new Slack channel", agent.get("name"), exc_info=True)
        return False
    finally:
        store.release("AGENT", agent_id, "applying")


# --- routes ------------------------------------------------------------------------------

def route(method: str, path: str, event: dict[str, Any], user: str) -> dict[str, Any]:
    d = deps()
    store = d["store"]

    if path == "/api/board" and method == "GET":
        return respond(200, board())

    if path == "/api/github/repos" and method == "GET":
        owner = os.environ.get("GITHUB_OWNER", "")
        if not owner:
            raise HttpError(409, "GITHUB_OWNER is not set in project.env")
        try:
            found = github.list_repos(owner, os.environ.get("GITHUB_OWNER_TYPE", "user"), d["github_get"])
        except github.GitHubError as exc:
            raise HttpError(502, str(exc)) from exc
        imported = {r["name"] for r in store.list("REPO")}
        return respond(200, {"owner": owner, "repos": [{**r, "imported": r["name"] in imported} for r in found]})

    if path == "/api/repos" and method == "POST":
        data = _body(event)
        name = str(data.get("name", "")).strip()
        owner = os.environ.get("GITHUB_OWNER", "")
        if len(store.list("REPO")) >= MAX_REPOS:
            raise HttpError(409, f"at most {MAX_REPOS} repositories")
        if data.get("id"):
            if not re.fullmatch(r"\d{1,20}", str(data["id"])) or not github.NAME.match(name):
                raise HttpError(400, "give the repository name and its numeric id")
            repo = {"name": name, "id": str(data["id"]), "description": "", "private": True, "language": "",
                    "url": f"https://github.com/{owner}/{name}", "defaultBranch": "main"}
        else:
            try:
                repo = github.get_repo(owner, name, d["github_get"])
            except github.GitHubError as exc:
                raise HttpError(400, f"{name}: {exc}") from exc
        repo.update(owner=owner, importedAt=d["now_ms"](), importedBy=user)
        # Importing again refreshes the facts and never touches the "agent" lock.
        if not store.create("REPO", repo["name"], {**repo, "agent": ""}):
            store.set_fields("REPO", repo["name"], {k: v for k, v in repo.items() if k != "agent"})
        return respond(201, repo)

    match = re.fullmatch(r"/api/repos/([A-Za-z0-9_.-]{1,100})/owner(/test)?", path)
    if match:
        name, test = match.group(1), bool(match.group(2))
        repo = store.get("REPO", name)
        if not repo:
            raise HttpError(404, "no such repository on the map")
        if test and method == "POST":
            owner = {"channel": repo.get("slackChannel", ""), "mention": repo.get("slackMention", "")}
            if not owner["channel"]:
                raise HttpError(409, f"{name} has no Slack owner yet")
            try:
                d["slack_publish"](owner["channel"], slack.test_message(name, owner))
            except Exception as exc:
                LOG.warning("test message for %s failed: %s", name, exc)
                raise HttpError(502, "the test message could not be sent; check the Slack setup") from exc
            return respond(200, {"sent": True})
        if not test and method == "PUT":
            data = _body(event)
            channel = str(data.get("slackChannel", "")).strip().upper()
            mention = str(data.get("slackMention", "")).strip().upper()
            if channel and not slack.CHANNEL_ID.match(channel):
                raise HttpError(400, "the Slack channel ID looks like C0123ABCD (in Slack: channel name > About, at the bottom)")
            if mention and not slack.USER_ID.match(mention):
                raise HttpError(400, "the person's Slack member ID looks like U0123ABCD (in Slack: their profile > ⋮ > Copy member ID)")
            if mention and not channel:
                raise HttpError(400, "pick the channel first, then the person to mention in it")
            if channel:
                try:
                    d["slack_setup"](channel)
                except slack.SlackSetupError as exc:
                    raise HttpError(409, str(exc)) from exc
            store.set_fields("REPO", name, {"slackChannel": channel, "slackMention": mention, "ownerSetBy": user})
            relinked = relink_agent(name, user)
            return respond(200, {**_clean(store.get("REPO", name) or {}), "agentRelinked": relinked})
        raise HttpError(405, "method not allowed")

    match = re.fullmatch(r"/api/repos/([A-Za-z0-9_.-]{1,100})", path)
    if match and method == "DELETE":
        name = match.group(1)
        busy = [a["name"] for a in store.list("AGENT")
                if name in a.get("repos", []) or name in ((a.get("applied") or {}).get("repos") or {})]
        if busy:
            raise HttpError(409, f"{', '.join(busy)} still works on {name}; unassign first")
        store.delete("REPO", name)
        return respond(200, {"removed": name})

    if path == "/api/agents" and method == "POST":
        if len(store.list("AGENT")) >= MAX_AGENTS:
            raise HttpError(409, f"the crew is full ({MAX_AGENTS} agents)")
        repos = {r["name"] for r in store.list("REPO")}
        skills = set(d["skills"]())
        loadout = validate_loadout(_body(event), repos, skills, partial=False)
        agent = {
            "id": uuid.uuid4().hex,
            "skills": sorted(skills & {"incident-investigation", "pull-request-review"}),
            "orders": "",
            "codeReview": True,
            "repos": [],
            **loadout,
            "status": "draft",
            "error": "",
            "createdAt": d["now_ms"](),
            "createdBy": user,
            "applying": 0,
            "chatting": 0,
        }
        store.put("AGENT", agent["id"], agent)
        try:
            occupy(agent, agent["repos"])
        except HttpError:
            store.delete("AGENT", agent["id"])
            free(agent["id"])
            raise
        return respond(201, public_agent(agent))

    match = re.fullmatch(r"/api/agents/([^/]+)", path)
    if match and method == "PUT":
        agent = get_agent(match.group(1))
        repo_items = {r["name"]: r for r in store.list("REPO")}
        skills = d["skills"]()
        loadout = validate_loadout(_body(event), set(repo_items), set(skills), partial=True)
        if not store.claim("AGENT", agent["id"], "applying", d["now_ms"](), APPLY_STALE_MS):
            raise HttpError(409, f"{agent['name']} is already being deployed")
        try:
            # Read again under the lock: another deploy may have just finished.
            agent = {**get_agent(agent["id"]), **loadout}
            occupy(agent, agent.get("repos", []))
            store.set_fields("AGENT", agent["id"], {**loadout, "status": "deploying", "error": "", "updatedBy": user})
            try:
                agent = d["crew"].apply(agent, repo_items, skills)
            except ApplyError as exc:
                raise HttpError(502, f"{agent['name']} could not be deployed: {exc}") from exc
            except Exception:
                store.set_fields("AGENT", agent["id"], {"status": "error", "error": "deploy failed; see the logs"})
                raise
        finally:
            free(agent["id"])
            store.release("AGENT", agent["id"], "applying")
        return respond(200, public_agent(get_agent(agent["id"])))

    if match and method == "DELETE":
        agent = get_agent(match.group(1))
        if not store.claim("AGENT", agent["id"], "applying", d["now_ms"](), APPLY_STALE_MS):
            raise HttpError(409, f"{agent['name']} is being deployed; try again in a moment")
        try:
            d["crew"].dismiss(agent)
        except ApplyError as exc:
            store.release("AGENT", agent["id"], "applying")
            raise HttpError(502, f"{agent['name']} could not be dismissed: {exc}") from exc
        except Exception:
            store.release("AGENT", agent["id"], "applying")
            raise
        store.delete("AGENT", agent["id"])
        free(agent["id"])
        store.delete_all(f"CHAT#{agent['id']}")
        return respond(200, {"dismissed": agent["id"]})

    match = re.fullmatch(r"/api/agents/([^/]+)/messages", path)
    if match and method == "GET":
        agent = get_agent(match.group(1))
        after = (event.get("queryStringParameters") or {}).get("after") or None
        if after and not re.fullmatch(r"\d{13}-\d{1,6}", after):
            after = None
        pk = f"CHAT#{agent['id']}"
        if after:
            # The line at `after` may still be growing while the agent streams, so it is
            # sent again; the browser merges by key.
            lines = store.list(pk, since=after, limit=200)
        else:
            lines = list(reversed(store.list(pk, limit=200, newest_first=True)))
        lines = [_clean(m) | {"key": m["sk"]} for m in lines]
        return respond(200, {"messages": lines, "busy": public_agent(agent)["busy"]})

    if match and method == "POST":
        agent = get_agent(match.group(1))
        text = str(_body(event).get("text", "")).strip()
        if not text or len(text) > 8000:
            raise HttpError(400, "say something (at most 8000 characters)")
        if not (agent.get("applied") or {}).get("agentSpaceId"):
            raise HttpError(409, f"deploy {agent['name']} to a repository before talking to it")
        now = d["now_ms"]()
        if not store.claim("AGENT", agent["id"], "chatting", now, CHAT_STALE_MS):
            raise HttpError(409, f"{agent['name']} is still answering")
        try:
            key = f"{now:013d}-0"
            store.put(f"CHAT#{agent['id']}", key, {"role": "operator", "text": text, "by": user, "at": now,
                                                   "expires_at": now // 1000 + CHAT_TTL_SECONDS})
            d["invoke"]({"crew_task": "chat", "agent_id": agent["id"], "text": text, "at": now})
        except Exception:
            store.release("AGENT", agent["id"], "chatting")
            raise
        return respond(202, {"key": key})

    raise HttpError(404, "not found")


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

    def write(text: str, done: bool) -> None:
        store.put(pk, key, {"role": "agent", "text": text[:60000], "done": done, "at": d["now_ms"](),
                            "expires_at": started // 1000 + CHAT_TTL_SECONDS})

    try:
        write("", False)
        d["crew"].chat_turn(agent, event["text"], write)
    except Exception as exc:  # report every failure in the chat, never retry a turn
        LOG.exception("chat turn failed for %s", agent_id)
        message = str(exc) if isinstance(exc, ApplyError) else "the agent could not be reached; try again"
        store.put(pk, key, {"role": "system", "text": message, "done": True, "at": d["now_ms"](),
                            "expires_at": started // 1000 + CHAT_TTL_SECONDS})
    finally:
        store.release("AGENT", agent_id, "chatting")


# --- entry point ------------------------------------------------------------------------------

def handler(event: dict[str, Any], context: Any = None) -> dict[str, Any] | None:
    if "crew_task" in event:
        if event["crew_task"] == "chat":
            chat_task(event)
        return None

    http = event.get("requestContext", {}).get("http", {})
    method = http.get("method", "GET")
    path = event.get("rawPath", "/")

    if not path.startswith("/api/"):
        if method not in ("GET", "HEAD"):
            return respond(405, {"error": "method not allowed"})
        return static(path)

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
        LOG.exception("sign-in check failed on %s %s", method, path)
        return respond(503, {"error": "could not check your sign-in; try again in a minute"})

    try:
        return route(method, path, event, user)
    except HttpError as exc:
        return respond(exc.status, {"error": exc.message})
    except Exception:
        LOG.exception("unhandled error on %s %s", method, path)
        return respond(500, {"error": "something broke on our side; it has been logged"})
