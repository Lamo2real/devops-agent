"""More AWS accounts: the calls behind the sign-in, and POST /hooks/alarms (accounts.py says how it works).

    GET    /api/accounts                {main, accounts, adminPaste, problem, removed: [{id, name, paste}]}
    POST   /api/accounts                {id, name, repo, agents: [id], revisions?: {id: n}} -> {account, paste, adminPaste}
    PUT    /api/accounts/<id>           {name?, repo?, agents?: [id], was?: [id], revisions?} -> {account}; was: what
                                        was ticked when the form was opened, so only the difference is stored
    POST   /api/accounts/<id>/paste     a new key -> {paste}; the old one works until the new one is first used
    DELETE /api/accounts/<id>           -> {ok, paste}
    DELETE /api/accounts/<id>/removed   its admin ran the last text: do not show it any more

    ACCOUNT-GONE <12 digits>  {name, removedAt, expires_at}: that text still has to be run there

A key is only in the answer that holds the text to paste. The table has its SHA-256.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
from typing import Any, Callable

from botocore.exceptions import BotoCoreError, ClientError

from .. import accounts, alarms, cases
from ..table import db
from . import account_texts, app, desk_routes

LOG = logging.getLogger(__name__)

HOOK_PATH = "/hooks/alarms"
MAX_ACCOUNTS, PER_AGENT, MAX_NAME = 20, 10, 40
MAX_WAITING_KEYS = 5
KEEP_GONE = 30 * cases.DAY           # the text that cleans up a removed account is shown this long
MAX_EVENT = 256_000
KEY = re.compile(account_texts.SHAPES["key"], re.ASCII)
CHECK = "crew-room.check"
ROW_TTL = 60                         # seconds an account's row is kept: anyone can call the address
LOOK_WAITING, LOOK_LINKED = 4_000, 60_000  # milliseconds between two looks at the links of one agent
BUSY_WAIT = 6                        # seconds a removal waits for agents somebody else is changing
NO_LOOK = "We could not look just now. Try again."
_ROWS: dict[str, tuple[int, dict[str, Any] | None]] = {}
_LOOKED: dict[str, int] = {}


def forget() -> None:
    _ROWS.clear()
    _LOOKED.clear()


# --- what people see -------------------------------------------------------------------------

def _main() -> dict[str, str]:
    return {"id": os.environ["ACCOUNT_ID"], "region": os.environ["AWS_REGION"]}


def _started(agent: dict[str, Any]) -> bool:
    return bool((agent.get("applied") or {}).get("agentSpaceId"))


def of_agent(agent: dict[str, Any]) -> list[dict[str, Any]]:
    """What an agent may read next to the main account. Also a link nobody wants that could not be taken away."""
    links = accounts.links(agent)
    return [{"id": a, "state": accounts.link_state(agent, a), "problem": (links.get(a) or {}).get("problem", ""), "chosen": a in accounts.wanted(agent)}
            for a in dict.fromkeys([*accounts.wanted(agent), *(a for a, link in links.items() if link.get("associationId"))])]


def _public(row: dict[str, Any], agents: list[dict[str, Any]]) -> dict[str, Any]:
    account = row["sk"]
    mine = [{"id": a["id"], "name": a["name"], "started": _started(a), **{k: x[k] for k in ("state", "problem", "chosen")}}
            for a in agents for x in of_agent(a) if x["id"] == account]
    return {"id": account, **{k: row.get(k, "") for k in ("name", "repo", "state")},
            **{k: row.get(k, 0) for k in ("seenAt", "lastAlarmAt", "addedAt")}, "keyWaits": bool(_next_keys(row)), "agents": mine}


def _agents(d: dict[str, Any]) -> list[dict[str, Any]]:
    return sorted((app._clean(a) for a in d["store"].list("AGENT")), key=lambda a: a.get("createdAt", 0))


def _look(d: dict[str, Any], agents: list[dict[str, Any]], connected: set[str]) -> tuple[list[dict[str, Any]], str]:
    """The agents with what AWS says about their links: often while one waits for an admin, else once a minute."""
    out, problem, now = [], "", d["now_ms"]()
    for agent in agents:
        waits = any(a in connected and accounts.link_state(agent, a) != accounts.LINKED for a in accounts.wanted(agent))
        due = now - _LOOKED.get(agent["id"], 0) >= (LOOK_WAITING if waits else LOOK_LINKED)
        if ("accounts" in agent or accounts.links(agent)) and _started(agent) and due:
            try:
                # Asked without the lock: whoever saves at that moment must not be refused because somebody looks.
                if d["crew"].accounts_in_line(agent):
                    _LOOKED[agent["id"]] = now
                elif d["store"].claim("AGENT", agent["id"], "applying", now, app.APPLY_STALE_MS):
                    try:
                        agent = d["crew"].accounts_state(app._clean(d["store"].get("AGENT", agent["id"])))
                        _LOOKED[agent["id"]] = now
                    finally:
                        d["store"].release("AGENT", agent["id"], "applying")
            except (ClientError, BotoCoreError):
                LOG.warning("no answer about the accounts of %s", agent.get("name"), exc_info=True)
                problem = NO_LOOK
        out.append(agent)
    return out, problem


def admin_text(rows: list[dict[str, Any]], agents: list[dict[str, Any]]) -> str:
    """One text for the admin of the main account with every link that waits. Only for accounts whose first
    signal arrived: before that the role may not be there yet. Never for the main agent."""
    ready = {r["sk"]: r["roleArn"] for r in rows if r["state"] == accounts.CONNECTED}
    pairs = [(agent["applied"]["agentSpaceId"], ready[account]) for agent in agents if _started(agent)
             and agent["applied"]["agentSpaceId"] != os.environ.get("MAIN_AGENT_SPACE_ID")
             for account in accounts.wanted(agent) if account in ready and accounts.link_state(agent, account) == accounts.WAITING]
    main = _main()
    return account_texts.link(region=main["region"], main=main["id"], pairs=pairs)


def _rows(d: dict[str, Any]) -> list[dict[str, Any]]:
    return sorted(d["store"].list("ACCOUNT"), key=lambda r: r.get("addedAt", 0))


def list_accounts(req: Any) -> dict[str, Any]:
    rows = _rows(req.deps)
    agents, problem = _look(req.deps, _agents(req.deps), {r["sk"] for r in rows if r["state"] == accounts.CONNECTED})
    return app.respond(200, {"main": _main(), "accounts": [_public(r, agents) for r in rows],
                             "adminPaste": admin_text(rows, agents), "problem": problem, "removed": _removed(req)})


def _removed(req: Any) -> list[dict[str, str]]:
    rows = sorted((r for r in req.deps["store"].list("ACCOUNT-GONE") if r["expires_at"] > req.now), key=lambda r: r["removedAt"])
    return [{"id": r["sk"], "name": r["name"], "paste": _clean_up_text(r["sk"])} for r in rows]


def _clean_up_text(account: str) -> str:
    return account_texts.remove(prefix=os.environ["NAME_PREFIX"], region=_main()["region"], account=account)


def cleaned_up(req: Any, account: str) -> dict[str, Any]:
    db().transact([{"delete": ("ACCOUNT-GONE", account)}])
    return app.respond(200, {"ok": True})


def setup_step(req: Any, row: dict[str, Any]) -> dict[str, Any]:
    """The step "accounts" of Setup, from what is stored: AWS is not asked."""
    rows = _rows(req.deps)
    agents = [a for a in _agents(req.deps) if "accounts" in a or accounts.links(a)]
    text = admin_text(rows, agents)
    shown = [_public(r, agents) for r in rows]
    links = [x for r in shown for x in r["agents"]]
    step: dict[str, Any] = {"who": ["account-admin", "aws-admin"], "proof": "", "help": "", "details": [], "data": {"main": _main(), "accounts": shown},
                            "adminText": [{"who": "aws-admin", "text": text}] if text else []}
    if any(r["state"] == accounts.REMOVING for r in shown):
        return {**step, "state": "problem", "help": "An account is not fully removed. Try again."}
    if any(x["state"] == accounts.FAILED and not x["chosen"] for x in links):
        return {**step, "state": "problem", "help": "An agent can still read an account you took it off. Open the list to see why."}
    if any(x["state"] == accounts.FAILED for x in links):
        return {**step, "state": "problem", "help": "An agent cannot read one of your accounts. Open the list to see why."}
    if any(r["state"] == accounts.CONNECTED and any(x["state"] == accounts.LINKED for x in r["agents"]) for r in shown):
        return {**step, "state": "done", "proof": shown[0]["name"] if len(shown) == 1 else f"{len(shown)} more accounts"}
    if not rows:
        return {**step, "state": "todo"}
    if text:
        return {**step, "state": "waiting", "help": "Waiting for your AWS admin to link an agent."}
    if all(r["state"] == accounts.NEW for r in shown):
        return {**step, "state": "todo", "help": "Run the text in the other account."}
    return {**step, "state": "todo", "help": "Alarms reach us. No agent looks at these accounts yet."}


# --- changes ---------------------------------------------------------------------------------

def _account_name(data: dict[str, Any]) -> str:
    name = desk_routes._text(data, "name", MAX_NAME)
    if not name:
        raise desk_routes.refuse(400, "Give the account a name, for example Production.")
    return name


def _project(req: Any, data: dict[str, Any]) -> str:
    repo = desk_routes._text(data, "repo", 100)
    if repo and not req.deps["store"].get("REPO", repo):
        raise desk_routes.refuse(400, f"{repo} is not a project in the crew room. Add it first.")
    return repo


def _row(account: str) -> dict[str, Any]:
    row = db().get("ACCOUNT", account)
    if not row:
        raise desk_routes.refuse(404, "That account is not connected any more. Reload the page.")
    return row


def _new_key() -> tuple[str, str]:
    key = secrets.token_urlsafe(32)
    return key, hashlib.sha256(key.encode()).hexdigest()


def _connect_text(req: Any, account: str, key: str) -> str:
    try:
        return account_texts.connect(prefix=os.environ["NAME_PREFIX"], region=_main()["region"], main=_main()["id"], account=account,
                                     address=app.hook_url(req.event, HOOK_PATH).lower(), key=key)
    except ValueError as exc:
        LOG.error("no text for an extra account: %s", exc)
        raise desk_routes.refuse(500, "The text could not be made. Ask your AWS admin to look at the log of the crew room.") from exc


def _partition() -> str:
    return os.environ["AGENTSPACE_ROLE_ARN"].split(":")[1]


def add(req: Any) -> dict[str, Any]:
    data = req.body()
    account = re.sub(r"[\s-]", "", desk_routes._text(data, "id", 20))
    if not accounts.ID.fullmatch(account):
        raise desk_routes.refuse(400, "An account number has 12 digits.")
    if account == _main()["id"]:
        raise desk_routes.refuse(400, "This is your main account. It is connected already.")
    name, repo, prefix = _account_name(data), _project(req, data), os.environ["NAME_PREFIX"]
    if len(account_texts.role_name(prefix)) > account_texts.MAX_ROLE_NAME:
        raise desk_routes.refuse(400, "The name of this installation is too long to connect more accounts: AWS allows names of 64 characters.")
    rows = _rows(req.deps)
    if any(r["sk"] == account for r in rows):
        raise desk_routes.refuse(409, "This account is in the list already.")
    if len(rows) >= MAX_ACCOUNTS:
        raise desk_routes.refuse(409, f"You can connect up to {MAX_ACCOUNTS} accounts.")
    ticked = _chosen_agents(req, data, account)
    key, digest = _new_key()
    paste = _connect_text(req, account, key)
    row = {"pk": "ACCOUNT", "sk": account, "name": name, "repo": repo, "roleArn": account_texts.role_arn(_partition(), account, prefix),
           "keyHash": digest, "nextKeys": [], "seenAt": 0, "lastAlarmAt": 0, "state": accounts.NEW, "addedAt": req.now, "by": req.user}
    line = cases.log_op(req.user, f"AWS account {name}", "", {"id": account, "repo": repo})
    if not db().transact([{"put": row, "if": [("pk", "missing")]}, {"delete": ("ACCOUNT-GONE", account)}, line]):
        raise desk_routes.refuse(409, "This account is in the list already.")
    _ROWS.pop(account, None)
    for agent_id in ticked:
        _tick(req.user, agent_id, account, True)
    agents = _agents(req.deps)
    return app.respond(201, {"account": _public(row, agents), "paste": paste, "adminPaste": admin_text(_rows(req.deps), agents)})


def _chosen_agents(req: Any, data: dict[str, Any], account: str) -> list[str]:
    """The agents that may read this account, checked before anything is written."""
    known = {a["id"]: a for a in _agents(req.deps)}
    ticked = data.get("agents", [])
    if not isinstance(ticked, list) or not all(isinstance(a, str) and a in known for a in ticked):
        raise desk_routes.refuse(400, "One of these agents is not there any more. Reload the page.")
    if "was" in data:
        was = data["was"]
        if not isinstance(was, list) or not all(isinstance(a, str) for a in was):
            raise desk_routes.refuse(400, "was must be a list of names")
        have = {a["id"] for a in known.values() if account in accounts.wanted(a)}
        ticked = sorted(have - (set(was) - set(ticked)) | (set(ticked) - set(was)))
    revisions = data.get("revisions") if isinstance(data.get("revisions"), dict) else {}
    for agent in known.values():
        have = accounts.wanted(agent)
        if (agent["id"] in ticked) == (account in have):
            continue
        if revisions.get(agent["id"], agent.get("revision", 0)) != agent.get("revision", 0):
            raise desk_routes.refuse(409, f"{agent['name']} was changed while you were editing. Look over what changed, then save again.")
        if agent["id"] in ticked and len(have) >= PER_AGENT:
            raise desk_routes.refuse(409, f"{agent['name']} can read up to {PER_AGENT} more accounts.")
    return list(dict.fromkeys(ticked))


def _tick(by: str, agent_id: str, account: str, on: bool) -> None:
    """Add or take away one account of an agent, whatever else is saved for it at the same time."""
    for turn in range(cases.TRIES):
        agent = db().get("AGENT", agent_id)
        if not agent or (account in accounts.wanted(agent)) == on:
            return
        have, revision = agent.get("accounts"), agent.get("revision")
        new = [*accounts.wanted(agent), account] if on else [a for a in accounts.wanted(agent) if a != account]
        if db().transact([{"update": ("AGENT", agent_id), "set": {"accounts": new, "revision": (revision or 0) + 1},
                           "if": [("pk", "exists"), ("accounts", "missing") if have is None else ("accounts", "=", have),
                                  ("revision", "missing") if revision is None else ("revision", "=", revision)]},
                          cases.log_op(by, f"AWS accounts of {agent.get('name', '')}", ", ".join(accounts.wanted(agent)), ", ".join(new))]):
            _LOOKED.pop(agent_id, None)
            return
        cases._pause_between(turn)
    raise cases.Busy("the accounts of the agent could not be stored")


def change(req: Any, account: str) -> dict[str, Any]:
    data, row = req.body(), _row(account)
    # A project that was here before is only looked at again when somebody chooses it.
    repo = row["repo"] if data.get("repo", row["repo"]) == row["repo"] else _project(req, data)
    fields = {"name": _account_name({"name": row["name"], **data}), "repo": repo}
    before = {a["id"] for a in _agents(req.deps) if account in accounts.wanted(a)}
    ticked = _chosen_agents(req, data, account) if "agents" in data else None
    if ticked is not None and row["state"] == accounts.REMOVING:
        raise desk_routes.refuse(409, "This account is being removed.")
    if fields != {k: row[k] for k in fields} and not cases.save("ACCOUNT", account, fields, req.user, f"AWS account {row['name']}", must_exist=True):
        _row(account)
    if ticked is not None:  # an agent that was never started stays so: only what it may read is stored
        for agent_id in sorted(before ^ set(ticked)):
            _tick(req.user, agent_id, account, agent_id in ticked)
        _unlink(req.deps, account, [a for a in _agents(req.deps) if a["id"] in before - set(ticked)])  # one that is busy: the next look does it
    return app.respond(200, {"account": _public(_row(account), _agents(req.deps))})


def project_removed(name: str, by: str) -> None:
    """The alarms of accounts that belonged to this project are asked about again."""
    for row in db().query("ACCOUNT"):
        if row.get("repo") == name:
            cases.save("ACCOUNT", row["sk"], {"repo": ""}, by, f"AWS account {row['name']}", must_exist=True)


def new_paste(req: Any, account: str) -> dict[str, Any]:
    key, digest = _new_key()
    paste = _connect_text(req, account, key)
    for turn in range(cases.TRIES):
        row = _row(account)
        if row["state"] == accounts.REMOVING:
            raise desk_routes.refuse(409, "This account is being removed.")
        if db().transact([_keys_op(row, {}, [*_next_keys(row), digest][-MAX_WAITING_KEYS:]),
                          cases.log_op(req.user, f"a new text for AWS account {row['name']}", "", "")]):
            _ROWS.pop(account, None)
            return app.respond(200, {"paste": paste})
        cases._pause_between(turn)
    raise cases.Busy("the new key could not be stored")


def _next_keys(row: dict[str, Any]) -> list[str]:
    """The hashes of new keys nobody used yet, oldest first. nextKeyHash: rows from before there was a list."""
    return [*filter(None, [row.get("nextKeyHash")]), *(row.get("nextKeys") or [])]


def _keys_op(row: dict[str, Any], fields: dict[str, Any], waiting: list[str]) -> dict[str, Any]:
    """Store which new keys wait, unless they changed since the row was read."""
    return {"update": ("ACCOUNT", row["sk"]), "set": {**fields, "nextKeys": waiting}, "remove": ["nextKeyHash", "nextKeyAt"],
            "if": [("pk", "exists"), *((k, "missing") if row.get(k) is None else (k, "=", row[k]) for k in ("nextKeyHash", "nextKeys"))]}


def remove(req: Any, account: str) -> dict[str, Any]:
    """The agents lose their link first, then the key. Cases that are open stay."""
    row, d = _row(account), req.deps
    if row["state"] != accounts.REMOVING:
        db().transact([{"update": ("ACCOUNT", account), "set": {"state": accounts.REMOVING}, "if": [("pk", "exists")]}])
    _ROWS.pop(account, None)
    for agent in _agents(d):
        _tick(req.user, agent["id"], account, False)
    left = _unlink(d, account, _agents(d))
    if left:
        raise desk_routes.refuse(502, f"{row['name']} is not fully removed: {' and '.join(left)} can still read it. Try again in a moment.")
    db().transact([{"delete": ("ACCOUNT", account)},
                   {"put": {"pk": "ACCOUNT-GONE", "sk": account, "name": row["name"], "removedAt": req.now, "expires_at": req.now + KEEP_GONE}},
                   cases.log_op(req.user, f"AWS account {row['name']}", {"id": account, "repo": row["repo"]}, "removed")])
    return app.respond(200, {"ok": True, "paste": _clean_up_text(account)})


def _unlink(d: dict[str, Any], account: str, agents: list[dict[str, Any]]) -> list[str]:
    """Take the link to this account away from these agents, which do not want it any more. The names of those that
    still have it."""
    left, until = [], time.monotonic() + BUSY_WAIT
    for agent in agents:
        # Also one that only waited, or was not chosen any more: the admin may have linked it since we looked.
        if not ("accounts" in agent or accounts.links(agent)) or not _started(agent):
            continue
        # A page that looks at the links holds the agent for a moment.
        while not (held := d["store"].claim("AGENT", agent["id"], "applying", d["now_ms"](), app.APPLY_STALE_MS)) and time.monotonic() < until:
            time.sleep(0.2)
        if not held:
            left.append(agent["name"])
            continue
        try:
            agent = d["crew"].accounts_state(app._clean(d["store"].get("AGENT", agent["id"])))
            if account in accounts.links(agent):
                left.append(agent["name"])
        except (ClientError, BotoCoreError):
            LOG.warning("could not unlink %s from another account", agent.get("name"), exc_info=True)
            left.append(agent["name"])
        finally:
            d["store"].release("AGENT", agent["id"], "applying")
    return left


def ticks(data: dict[str, Any], agent: dict[str, Any], d: dict[str, Any]) -> dict[str, list[str]]:
    """The accounts in a save of an agent (PUT /api/agents/<id>): {} when it does not name them."""
    if "accounts" not in data:
        return {}
    chosen = data["accounts"]
    if not isinstance(chosen, list) or not all(isinstance(a, str) for a in chosen):
        raise desk_routes.refuse(400, "accounts must be a list of names")
    chosen = list(dict.fromkeys(chosen))
    known = {r["sk"] for r in d["store"].list("ACCOUNT") if r["state"] != accounts.REMOVING}
    if set(chosen) - known:
        raise desk_routes.refuse(400, "One of these accounts is not connected any more. Reload the page.")
    if len(chosen) > PER_AGENT:
        raise desk_routes.refuse(400, f"An agent can read up to {PER_AGENT} more accounts.")
    _LOOKED.pop(agent["id"], None)
    return {"accounts": chosen}


# --- POST /hooks/alarms ----------------------------------------------------------------------

def _answer(status: int) -> dict[str, Any]:
    return {**app.respond(status, ""), "body": ""}


def _no(why: str, status: int = 401) -> dict[str, Any]:
    LOG.warning("a call to the address for alarms was refused: %s", why)  # never a value from the call
    return _answer(status)


def _read(event: dict[str, Any]) -> dict[str, Any] | None:
    """The event in the body when it has the shape we expect; no table is read for anything else."""
    raw = event.get("body") or ""
    if not isinstance(raw, str) or len(raw) > MAX_EVENT * 4 // 3 + 4:
        return None
    try:
        data = base64.b64decode(raw, validate=True) if event.get("isBase64Encoded") else raw.encode()
        found = json.loads(data) if len(data) < MAX_EVENT else None
    except (ValueError, binascii.Error, RecursionError):
        return None
    if not isinstance(found, dict) or found.get("region") != os.environ["AWS_REGION"] or found.get("source") not in ("aws.cloudwatch", CHECK):
        return None
    account = found.get("account")
    return found if isinstance(account, str) and accounts.ID.fullmatch(account) else None


def _known(account: str, now: int) -> dict[str, Any] | None:
    at, row = _ROWS.get(account, (0, None))
    if not at or now - at >= ROW_TTL:
        if len(_ROWS) > 1000:
            _ROWS.clear()
        row = db().get("ACCOUNT", account)
        _ROWS[account] = (now, row)
    return row


def _key_fits(row: dict[str, Any], key: str) -> bool:
    """The key in use, or a new one, which takes its place the first time it is used. Newer ones go on waiting:
    their text may have been sent already."""
    digest, account = hashlib.sha256(key.encode()).hexdigest(), row["sk"]
    for turn in range(cases.TRIES):
        if hmac.compare_digest(digest, row["keyHash"]):
            return True
        waiting = _next_keys(row)
        at = next((n for n, one in enumerate(waiting) if hmac.compare_digest(digest, one)), None)
        if at is None:
            return False
        _ROWS.pop(account, None)
        if db().transact([_keys_op(row, {"keyHash": digest}, waiting[at + 1:])]):
            return True
        cases._pause_between(turn)
        row = db().get("ACCOUNT", account)
        if not row or row["state"] == accounts.REMOVING:
            return False
    return True  # it is one of ours: a later call puts it in its place


def _seen(row: dict[str, Any], now: int, alarm: bool) -> None:
    fields = {**({"seenAt": now, "state": accounts.CONNECTED} if not alarm or row["state"] == accounts.NEW else {}),
              **({"lastAlarmAt": now} if alarm else {})}
    db().transact([{"update": ("ACCOUNT", row["sk"]), "set": fields, "if": [("state", "in", [accounts.NEW, accounts.CONNECTED])]}])
    if row["state"] == accounts.NEW:
        _ROWS.pop(row["sk"], None)


def _note_no_data(arn: str, found: dict[str, Any], detail: dict[str, Any]) -> bool:
    """An alarm that went off before has no data now: nothing to do but to know it (alarms.state). False: try again."""
    at = detail["state"].get("timestamp") or found.get("time")
    if not isinstance(at, str):
        return True
    try:
        if cases.route_of(arn):
            cases.note_state(arn, alarms.INSUFFICIENT_DATA, at)
    except (ClientError, BotoCoreError, cases.Busy):
        LOG.exception("the state of an alarm of another account could not be stored")
        return False
    return True


def alarm_hook(event: dict[str, Any], d: dict[str, Any]) -> dict[str, Any]:
    """An event of EventBridge in another account. Lambdas that handle the alarms of the main account do the work."""
    key = {k.lower(): v for k, v in (event.get("headers") or {}).items()}.get("x-crew-key") or ""
    if not isinstance(key, str) or not KEY.fullmatch(key):
        return _no("no key")
    found = _read(event)
    if not found:
        return _no("not an event we expect")
    now = d["now_ms"]() // 1000
    row = _known(found["account"], now)
    if not row or row["state"] == accounts.REMOVING or not _key_fits(row, key):
        return _no("the account or its key is not known")
    if found["source"] == CHECK:
        _seen(row, now, alarm=False)
        return _answer(200)
    arn = next(iter(found.get("resources") if isinstance(found.get("resources"), list) else []), None)
    if not isinstance(arn, str) or not alarms.here_in(arn, found["account"]) or len(arn) > 600:
        return _no("not an alarm of that account and Region", 400)
    detail = found.get("detail") if isinstance(found.get("detail"), dict) else {}
    state = detail["state"].get("value") if isinstance(detail.get("state"), dict) else ""
    kind = found.get("detail-type")
    to = {(alarms.STATE_CHANGE, "ALARM"): "TRIGGER_FUNCTION_NAME", (alarms.CONTRIBUTOR_CHANGE, "ALARM"): "TRIGGER_FUNCTION_NAME",
          (alarms.STATE_CHANGE, "OK"): "FIXER_FUNCTION_NAME"}.get((str(kind), str(state)))
    if to:
        try:
            d["hand_on"](to, {**{k: v for k, v in found.items() if k != "crewAccount"}, "crewAccount": found["account"]})
        except (ClientError, BotoCoreError):
            LOG.exception("an alarm of another account could not be handed on")
            return _answer(503)  # EventBridge sends it again
    elif (kind, state) == (alarms.STATE_CHANGE, alarms.INSUFFICIENT_DATA) and not _note_no_data(arn, found, detail):
        return _answer(503)
    _seen(row, now, alarm=True)
    return _answer(200)


ROUTES: list[tuple[str, dict[str, Callable[..., dict[str, Any]]]]] = [
    (r"/api/accounts", {"GET": list_accounts, "POST": add}),
    (r"/api/accounts/([0-9]{12})", {"PUT": change, "DELETE": remove}),
    (r"/api/accounts/([0-9]{12})/paste", {"POST": new_paste}),
    (r"/api/accounts/([0-9]{12})/removed", {"DELETE": cleaned_up}),
]
