"""Other tools that agents may read: servers that speak MCP and take a key.

    GET    /api/tools                             what is connected, which agents use it
    POST   /api/tools/look {url, auth}            the tools of a server that only read; stores nothing
    POST   /api/tools      {name, url, auth, tools: [name]}
    PUT    /api/tools/<id> {auth, tools: [name]}  another choice of tools; also finishes a server that
                                                  was added in the AWS console. The key is only used for
                                                  our own look: AWS cannot take another one for a server
    POST   /api/tools/<id>/look {auth}            the same look at one that AWS already has: its address
                                                  is never sent to the browser
    DELETE /api/tools/<id>                        off every agent, then out of AWS

auth is {kind: "bearer", token} or {kind: "header", header, value}. AWS keeps the key; here it is only
passed on. No answer, log line or history line holds a key or a whole address, only the host.

    TOOL/<service id>   {name, host, tools: [{name, title}], leftOut, addedAt, by, here, problem}

here: made by this crew room, so it may also take the server out of AWS (terraform/main/crew.tf).
Only tools that the server itself marks as reading only are offered, and stored names are checked
against the server again each time. crew/agents.py links the servers to an agent.
"""

from __future__ import annotations

import logging
import os
import re
import secrets
import time
from typing import TYPE_CHECKING, Any, Callable
from urllib.parse import urlsplit

from botocore.exceptions import BotoCoreError, ClientError

from .. import cases, mcp
from ..table import db
from .agents import CREW_TAG, tools_digest

if TYPE_CHECKING:
    from .desk_routes import Request

LOG = logging.getLogger(__name__)

MAX_PER_AGENT = 10
MAX_TOOLS_PER_AGENT = 500  # AWS: MCP tools per agent space, over all its servers
BUSY_WAIT = 6  # seconds a change waits for agents that somebody else is changing
KEYS = ("api-key", "bearer-token")  # how AWS calls the two ways we can finish
ADDRESS = re.compile(r"https://[a-zA-Z0-9.-]+(?::443)?(?:/[!-~]*)?")
TOKEN = re.compile(r"[!-~]+")
VALUE = re.compile(r"[!-~]([ \t]*[!-~])*")
HEADER = re.compile(r"[a-zA-Z0-9_-]{1,64}")
# Headers that the call itself needs, so a key cannot go there.
TAKEN = {"host", "content-length", "content-type", "accept", "connection", "transfer-encoding", "user-agent",
         "mcp-session-id", "mcp-protocol-version", "te", "upgrade", "expect", "trailer", "keep-alive"}

NOT_NOW = "We could not look just now. Try again."
GONE = "This tool server is not here any more. Reload the page to see the latest."
UNSUPPORTED = "Not supported here yet"
IN_CONSOLE = "This one was added in the AWS console. Remove it there."


def refuse(status: int, message: str) -> Exception:
    from . import app  # app imports this module
    return app.HttpError(status, message)


def answer(status: int, body: Any) -> dict[str, Any]:
    from . import app
    return app.respond(status, body)


# --- what is asked ---------------------------------------------------------------------------

def _address(data: dict[str, Any]) -> str:
    url = data.get("url")
    url = url.strip() if isinstance(url, str) else ""
    if len(url) > 2048 or not ADDRESS.fullmatch(url) or "#" in url:
        raise refuse(400, "Type the whole address of the tool server. It starts with https://")
    return url


def _auth(data: dict[str, Any]) -> tuple[dict[str, str], dict[str, Any]]:
    """The key, as a header for our own look and in the words of RegisterService."""
    auth = data.get("auth")
    auth = auth if isinstance(auth, dict) else {}
    if auth.get("kind") == "bearer":
        token = auth.get("token")
        token = token.strip() if isinstance(token, str) else ""
        if len(token) > 8192 or not TOKEN.fullmatch(token):
            raise refuse(400, "Paste the key. It is one piece of text without spaces.")
        return {"Authorization": f"Bearer {token}"}, {"bearerToken": {"tokenName": "crew-room", "tokenValue": token}}
    if auth.get("kind") == "header":
        header, value = auth.get("header"), auth.get("value")
        header = header.strip() if isinstance(header, str) else ""
        value = value.strip() if isinstance(value, str) else ""
        if not HEADER.fullmatch(header) or header.lower() in TAKEN:
            raise refuse(400, "Type the name of the header as the maker of the server gives it, like X-Api-Key.")
        if len(value) > 8192 or not VALUE.fullmatch(value):
            raise refuse(400, "Paste the key. It is one line of text.")
        return {header: value}, {"apiKey": {"apiKeyName": "crew-room", "apiKeyValue": value, "apiKeyHeader": header}}
    raise refuse(400, "Say how the server takes its key.")


def _names(data: dict[str, Any]) -> set[str]:
    names = data.get("tools")
    if not isinstance(names, list) or not names or len(names) > mcp.MAX_TOOLS or not all(isinstance(n, str) for n in names):
        raise refuse(400, "Choose at least one tool.")
    return set(names)


def _look(req: Request, url: str, headers: dict[str, str]) -> mcp.Found:
    try:
        return req.deps["look_at_tools"](url, headers)
    except mcp.McpError as exc:
        LOG.info("a tool server at %s could not be used: %s", _host(url), exc)
        raise refuse(400, str(exc)) from None


def _chosen(found: mcp.Found, names: set[str]) -> list[dict[str, str]]:
    """What was ticked, as the server describes it now. A tool that is not marked as reading is never taken."""
    if names - {t["name"] for t in found.tools}:
        raise refuse(409, "This server no longer says that all of these tools only read. Look at its tools again.")
    return [t for t in found.tools if t["name"] in names]


# --- what is there ---------------------------------------------------------------------------

def _host(url: str) -> str:
    return urlsplit(url).hostname or ""


def _same_place(url: str) -> tuple[str, str]:
    parts = urlsplit(url)
    return (parts.hostname or "").lower().rstrip("."), parts.path.rstrip("/") + (f"?{parts.query}" if parts.query else "")


def _in_aws(req: Request) -> dict[str, dict[str, Any]]:
    """Every tool server that AWS knows, by service id: {name, endpoint, how}."""
    out: dict[str, dict[str, Any]] = {}
    more: dict[str, Any] = {}
    while True:
        page = req.deps["devops"].list_services(filterServiceType="mcpserver", **more)
        for service in page.get("services", []):
            about = (service.get("additionalServiceDetails") or {}).get("mcpserver")
            if service.get("serviceType") == "mcpserver" and about:
                out[service["serviceId"]] = {"name": about.get("name") or service.get("name") or "", "endpoint": about.get("endpoint", ""),
                                             "how": about.get("authorizationMethod", "")}
        if not page.get("nextToken"):
            return out
        more = {"nextToken": page["nextToken"]}


def _aws(req: Request) -> dict[str, dict[str, Any]]:
    try:
        return _in_aws(req)
    except (ClientError, BotoCoreError) as exc:
        _note("the list of tool servers", exc)
        raise refuse(502, NOT_NOW) from None


def _note(what: str, exc: Exception) -> None:
    """What AWS says can repeat what it was sent, so only its code is written down."""
    code = exc.response["Error"]["Code"] if isinstance(exc, ClientError) else type(exc).__name__
    LOG.warning("%s: AWS answered %s", what, code)


def _users(agents: list[dict[str, Any]], service: str) -> list[dict[str, Any]]:
    return [a for a in agents if service in a.get("tools", []) or service in ((a.get("applied") or {}).get("tools") or {})]


def _behind(service: str, row: dict[str, Any], agents: list[dict[str, Any]]) -> str:
    """What to say when an agent still has an earlier list of this server: it was busy when the list changed.
    Read from what is stored, so it goes away by itself when the agent has the new list."""
    digest = tools_digest([t["name"] for t in row.get("tools", [])])
    for agent in agents:
        link = ((agent.get("applied") or {}).get("tools") or {}).get(service) or {}
        if service in agent.get("tools", []) and link.get("state") == "valid" and link.get("hash") != digest:
            return f"{agent['name']} still has the old list. Press Change and save it again."
    return ""


def public_tool(service: str, row: dict[str, Any] | None, aws: dict[str, Any] | None, agents: list[dict[str, Any]],
                sure: bool = True) -> dict[str, Any]:
    """sure: AWS did answer, so a server it does not name is gone."""
    row = row or {}
    state, problem = "ok", row.get("problem", "")
    gone = bool(row and sure and not aws)
    if row.get("tools"):
        if gone:
            problem = "This server was removed in the AWS console. Remove it here too."
        problem = problem or _behind(service, row, agents)
        state = "problem" if problem else "ok"
    elif aws and aws["how"] not in KEYS:
        state, problem = "unsupported", UNSUPPORTED
    else:
        state = "unfinished"
    return {"id": service, "name": row.get("name") or (aws or {}).get("name", ""), "host": row.get("host") or _host((aws or {}).get("endpoint", "")),
            "tools": row.get("tools", []), "leftOut": row.get("leftOut", 0), "agents": [a["id"] for a in _users(agents, service)],
            "state": state, "problem": problem, "gone": gone, "here": bool(row.get("here"))}


def overview(req: Request) -> dict[str, Any]:
    store = req.deps["store"]
    rows, agents = {r["sk"]: r for r in store.list("TOOL")}, store.list("AGENT")
    try:
        aws, problem = _in_aws(req), ""
    except (ClientError, BotoCoreError) as exc:
        _note("the list of tool servers", exc)
        aws, problem = {}, NOT_NOW
    order = sorted(rows, key=lambda s: rows[s].get("addedAt", 0)) + sorted(set(aws) - set(rows))
    return {"tools": [public_tool(s, rows.get(s), aws.get(s), agents, sure=not problem) for s in order], "problem": problem}


def on_board(store: Any) -> list[dict[str, Any]]:
    """What an agent can be given, for its sheet."""
    return [{"id": r["sk"], "name": r["name"], "host": r["host"], "count": len(r["tools"])}
            for r in sorted(store.list("TOOL"), key=lambda r: r.get("addedAt", 0)) if r.get("tools")]


def of_agent(agent: dict[str, Any]) -> list[dict[str, str]]:
    """The other tools of one agent: ok, waiting (chosen, linked at the next start), problem, or leaving
    (taken off here, but AWS still has the link)."""
    linked, out = (agent.get("applied") or {}).get("tools") or {}, []
    for service in agent.get("tools", []):
        state = (linked.get(service) or {}).get("state", "")
        shown = {"": "waiting", "valid": "ok"}.get(state, "problem")
        out.append({"id": service, "state": shown, "problem": "AWS could not link this one. Try again." if shown == "problem" else ""})
    return out + [{"id": s, "state": "leaving", "problem": "This one could not be taken off. Try again."}
                  for s in linked if s not in agent.get("tools", [])]


def wanted(ids: Any, store: Any) -> list[str]:
    """The choice for one agent, checked."""
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        raise refuse(400, "Choose the tools from the list.")
    if len(set(ids)) > MAX_PER_AGENT:
        raise refuse(400, f"An agent can use up to {MAX_PER_AGENT} tool servers.")
    if set(ids) - {t["id"] for t in on_board(store)}:
        raise refuse(409, "One of these tools was removed, maybe in another window. Reload the page to see the latest.")
    total = sum(t["count"] for t in on_board(store) if t["id"] in ids)
    if total > MAX_TOOLS_PER_AGENT:
        raise refuse(400, f"An agent can use up to {MAX_TOOLS_PER_AGENT} tools. These servers have {total} together. Untick one, or untick some tools of a server in Setup.")
    return sorted(set(ids))


def log_choice(user: str, agent: dict[str, Any], before: list[str], after: list[str], store: Any) -> None:
    """The line in the history when somebody changes what an agent uses."""
    if set(before) == set(after):
        return
    names = {r["sk"]: r["name"] for r in store.list("TOOL")}
    say = lambda ids: ", ".join(names.get(i, "a removed one") for i in ids)  # noqa: E731
    db().transact([cases.log_op(user, f"the other tools of {agent['name']}", say(before), say(after))])


# --- changing it -----------------------------------------------------------------------------

def get_tools(req: Request) -> dict[str, Any]:
    return answer(200, overview(req))


def look(req: Request) -> dict[str, Any]:
    data = req.body()
    found = _look(req, _address(data), _auth(data)[0])
    return answer(200, {"tools": found.tools, "leftOut": found.left_out, "badNames": found.bad_names, "serverName": found.server})


def _known(req: Request, service: str) -> dict[str, Any]:
    """This server as AWS has it, when it is one that takes a key."""
    there = _aws(req).get(service)
    if not there:
        raise refuse(404, GONE)
    if there["how"] not in KEYS:
        raise refuse(409, UNSUPPORTED)
    return there


def look_again(req: Request, service: str) -> dict[str, Any]:
    headers = _auth(req.body())[0]
    found = _look(req, _known(req, service)["endpoint"], headers)
    return answer(200, {"tools": found.tools, "leftOut": found.left_out, "badNames": found.bad_names, "serverName": found.server})


def add(req: Request) -> dict[str, Any]:
    data = req.body()
    url, (headers, config), names = _address(data), _auth(data), _names(data)
    name = " ".join(data["name"].split()) if isinstance(data.get("name"), str) else ""
    if not 1 <= len(name) <= 40 or not name.isprintable():
        raise refuse(400, "Give it a name of up to 40 characters.")
    there = _aws(req)
    if any(_same_place(s["endpoint"]) == _same_place(url) for s in there.values()):
        raise refuse(409, "This one is already connected.")
    found = _look(req, url, headers)
    chosen = _chosen(found, names)
    service = _register(req, _free_name(name, {s["name"] for s in there.values()}), url, config)
    row = {"name": name, "host": _host(url), "tools": chosen, "leftOut": found.left_out, "addedAt": req.now, "by": req.user,
           "here": True, "problem": ""}
    try:
        cases.save("TOOL", service, row, req.user, f"the tool server {name}")
    except Exception as why:
        try:
            _deregister(req, service)  # if this fails too, it shows as not finished
        except (ClientError, BotoCoreError) as exc:
            _note("a tool server that could not be stored is still in AWS", exc)
        if isinstance(why, cases.Busy):
            raise
        LOG.exception("the tool server %s could not be stored", service)
        raise refuse(502, "It could not be stored. Try again.") from None
    return answer(201, {"tool": public_tool(service, row, {"name": name, "endpoint": url, "how": KEYS[0]}, [])})


def _free_name(name: str, used: set[str]) -> str:
    """The name in AWS: letters, digits, - and _ only, and not one that is there already."""
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", name).strip("-") or "tools"
    return f"{slug}-{secrets.token_hex(2)}" if slug.lower() in {u.lower() for u in used} else slug


def _register(req: Request, name: str, url: str, config: dict[str, Any]) -> str:
    try:
        made = req.deps["devops"].register_service(
            service="mcpserver", serviceDetails={"mcpserver": {"name": name, "endpoint": url, "authorizationConfig": config}},
            tags={CREW_TAG: os.environ["NAME_PREFIX"]})
    except (ClientError, BotoCoreError) as exc:
        _note("a tool server was not added", exc)
        code = exc.response["Error"]["Code"] if isinstance(exc, ClientError) else ""
        if code == "ConflictException":
            raise refuse(409, "This one is already connected.") from None
        if code == "ServiceQuotaExceededException":
            raise refuse(409, "AWS takes no more tool servers in this account. Remove one first.") from None
        if code == "AccessDeniedException":
            raise refuse(502, "The crew room may not add tool servers yet. Ask your admin to install the latest version.") from None
        if not code or code in ("ThrottlingException", "InternalServerException"):
            raise refuse(502, "AWS did not answer. Look if the server is in the list before you try again.") from None
        raise refuse(502, "AWS did not accept this server. Check the address and the key.") from None
    service = made.get("serviceId") or ""
    if made.get("additionalStep") or not service:
        if service:
            try:
                _deregister(req, service)
            except (ClientError, BotoCoreError) as exc:
                _note("a tool server with a sign-in window is still in AWS", exc)
        raise refuse(400, mcp.SIGN_IN)
    return service


def _deregister(req: Request, service: str) -> None:
    try:
        req.deps["devops"].deregister_service(serviceId=service)
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ResourceNotFoundException":
            raise


def change(req: Request, service: str) -> dict[str, Any]:
    data = req.body()
    (headers, _), names = _auth(data), _names(data)
    store = req.deps["store"]
    there = _known(req, service)
    row = store.get("TOOL", service) or {}
    found = _look(req, there["endpoint"], headers)
    fields = {"tools": _chosen(found, names), "leftOut": found.left_out, "problem": ""}
    counts = {t["id"]: t["count"] for t in on_board(store)} | {service: len(fields["tools"])}
    for agent in store.list("AGENT"):
        total = sum(counts.get(t, 0) for t in agent.get("tools", []))
        if service in agent.get("tools", []) and total > MAX_TOOLS_PER_AGENT:
            raise refuse(409, f"{agent['name']} would have {total} tools, and AWS allows {MAX_TOOLS_PER_AGENT}. Untick some, or take a server off {agent['name']}.")
    if not row:
        fields.update(name=there["name"], host=_host(there["endpoint"]), addedAt=req.now, by=req.user, here=False)
    name = row.get("name") or there["name"]
    if not cases.save("TOOL", service, fields, req.user, f"the tool server {name}", must_exist=bool(row)):
        raise refuse(404, GONE)
    later, failed, until = [], [], time.monotonic() + BUSY_WAIT
    for agent in _users(store.list("AGENT"), service):
        # A page that looks at an agent's links holds it for a moment.
        while (done := _relink(req, agent, {})) is None and time.monotonic() < until:
            time.sleep(0.2)
        if not done:
            if service in ((agent.get("applied") or {}).get("tools") or {}):  # else it has no old list: it starts with the new one
                later.append(agent["name"])
        elif (done.get(service) or {}).get("state") == "failed":
            failed.append(agent["name"])
    if failed:
        store.set_fields("TOOL", service, {"problem": f"{failed[0]} could not get the new list. Save this again."})
    agents = store.list("AGENT")
    return answer(200, {"tool": public_tool(service, store.get("TOOL", service), there, agents), "later": later})


def _relink(req: Request, agent: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any] | None:
    """Store these fields on the agent and bring its links in line: what is linked now, or None when
    somebody else is changing the agent right now. Its start may pick up the change; _behind says when not."""
    from . import app
    store = req.deps["store"]
    if not store.claim("AGENT", agent["id"], "applying", req.deps["now_ms"](), app.APPLY_STALE_MS):
        return None
    try:
        agent = store.get("AGENT", agent["id"])
        fields = {k: v(agent) if callable(v) else v for k, v in fields.items()}
        if fields:
            store.set_fields("AGENT", agent["id"], {**fields, "revision": agent.get("revision", 0) + 1})
        agent = app._clean({**agent, **fields})
        if not (agent.get("applied") or {}).get("agentSpaceId"):
            return {"": {}}  # not started yet: nothing is linked
        try:
            return {"": {}, **req.deps["crew"].relink_tools(agent)}
        except (ClientError, BotoCoreError) as exc:
            _note(f"the tools of {agent['name']}", exc)
            linked = (agent.get("applied") or {}).get("tools") or {}
            return {"": {}, **{s: {**link, "state": "failed"} for s, link in linked.items()}}
    finally:
        store.release("AGENT", agent["id"], "applying")


def remove(req: Request, service: str) -> dict[str, Any]:
    store = req.deps["store"]
    row = store.get("TOOL", service)
    if not row and service not in _aws(req):  # only what is a tool server is ever taken out of AWS
        raise refuse(404, GONE)
    name = (row or {}).get("name", "")

    def stays(status: int, message: str) -> Exception:
        if row:
            store.set_fields("TOOL", service, {"problem": message})
        return refuse(status, message)

    without: dict[str, Callable[[dict[str, Any]], list[str]]] = {"tools": lambda a: [t for t in a.get("tools", []) if t != service]}
    for agent in _users(store.list("AGENT"), service):
        linked = _relink(req, agent, without)
        if linked is None:
            raise stays(409, f"{agent['name']} is starting up right now. Try again in a moment.")
        if service in linked:
            raise stays(502, f"We could not take it off {agent['name']}. Try again.")
    in_console = False
    try:
        _deregister(req, service)
    except (ClientError, BotoCoreError) as exc:
        _note("a tool server was not taken out of AWS", exc)
        denied = isinstance(exc, ClientError) and exc.response["Error"]["Code"] == "AccessDeniedException"
        if not denied or (row or {}).get("here"):
            raise stays(502, "AWS did not remove it. Try again.") from None
        if not row:
            raise refuse(409, IN_CONSOLE) from None
        in_console = True  # no agent uses it any more; AWS keeps it until it is removed there
    if row:
        db().transact([{"delete": ("TOOL", service)}, cases.log_op(req.user, f"the tool server {name}", "connected", "removed")])
    return answer(200, {"ok": True, "inConsole": in_console})


# --- its step in Setup -----------------------------------------------------------------------

def setup_step(req: Request, row: dict[str, Any]) -> dict[str, Any]:
    """The step "tools" of Setup. It does not ask AWS: Setup is read often, and the list itself
    (GET /api/tools) says when a server is gone or was only half added."""
    store = req.deps["store"]
    rows = sorted(store.list("TOOL"), key=lambda r: r.get("addedAt", 0))
    agents = store.list("AGENT") if rows else []
    names = [r["name"] for r in rows]
    step: dict[str, Any] = {"state": "todo", "who": ["you"], "proof": "", "help": "", "details": [], "adminText": [], "data": {"names": names}}
    for row in rows:
        if problem := row.get("problem") or _behind(row["sk"], row, agents):
            return {**step, "state": "problem", "help": f"{row['name']}: {problem}"}
    return {**step, "state": "done", "proof": f"Agents can read {', '.join(names[:3])}{' and more' if len(names) > 3 else ''}"} if rows else step


ROUTES: list[tuple[str, dict[str, Callable[..., dict[str, Any]]]]] = [
    (r"/api/tools", {"GET": get_tools, "POST": add}),
    (r"/api/tools/look", {"POST": look}),
    (r"/api/tools/([A-Za-z0-9_-]{1,255})", {"PUT": change, "DELETE": remove}),
    (r"/api/tools/([A-Za-z0-9_-]{1,255})/look", {"POST": look_again}),
]
