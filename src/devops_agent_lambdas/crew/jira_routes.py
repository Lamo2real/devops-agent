"""The crew room's API for Jira. desk_routes.py answers its ROUTES.

    GET    /api/jira                      {connected, site, problem, adminText, routes}
    PUT    /api/jira {site, clientId, clientSecret, cloudId?}     signs in first; nothing is stored when that fails.
                                          409 "need-cloud-id": Atlassian did not say it, so a person has to
    DELETE /api/jira                      the sign-in and the choices go; tickets stay as they are
    GET    /api/jira/projects?q=          /types?project=
    PUT    /api/repos/<name>/jira {projectKey, typeId}  or {projectKey: ""} for no tickets
    POST   /api/jira/check {repo}         makes nothing in Jira; when all is well a stored problem goes
    POST   /api/jira/test {repo}          one real test ticket

No answer ever holds the client ID or the client secret.
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from .. import cases
from .. import jira as jira_module
from . import app, vault
from . import desk_routes as desk

LOG = logging.getLogger(__name__)

ADMIN_TEXT = """Our operations app, the crew room, should make a Jira ticket when a person has to act. It needs a sign-in of its own. Could you set that up?

1. Open admin.atlassian.com, then Directory, then Service accounts. Make a service account, for example "Crew room".
2. Give it access to our Jira site.
3. In the Jira project that gets the tickets, let it see tickets, make tickets and add comments.
4. On the service account, choose Create credentials, then OAuth 2.0. Tick these two permissions and no others: read:jira-work and write:jira-work
5. Send me the address of our Jira site, its Cloud ID and the client ID. The Cloud ID is on admin.atlassian.com: open Apps, then Sites, then our site. It is the part after /s/ in the address of that page. Share the client secret through our password manager, not in a chat or an e-mail.

The crew room only makes tickets and adds comments. It never edits, moves, assigns or closes a ticket."""


def _name() -> str:
    return jira_module.secret_name(os.environ["NAME_PREFIX"])


def _secret(req: Any) -> dict[str, str] | None:
    try:
        raw = vault.read(req.deps["secrets"], _name())
    except (ClientError, BotoCoreError) as exc:
        LOG.warning("the Jira sign-in could not be read", exc_info=True)
        raise desk.refuse(502, "The Jira sign-in could not be read. Ask your admin to check the app's permissions.") from exc
    return json.loads(raw) if raw else None


def _choice(repo: dict[str, Any]) -> dict[str, str]:
    choice = repo.get("jira") or {}
    return choice if choice.get("projectKey") else {}


def view(req: Any) -> dict[str, Any]:
    row = cases.setting("jira")
    connected = bool(row.get("site"))
    return {"connected": connected, "site": row.get("site", ""), "problem": row.get("problem", "") if connected else "", "adminText": ADMIN_TEXT,
            "routes": [{"repo": r["name"], **{k: _choice(r).get(k, "") for k in ("projectKey", "projectName", "typeId", "typeName")}}
                       for r in sorted(req.deps["store"].list("REPO"), key=lambda r: r.get("importedAt", 0))]}


def get_jira(req: Any) -> dict[str, Any]:
    return app.respond(200, view(req))


def set_jira(req: Any) -> dict[str, Any]:
    data = req.body()
    site = re.sub(r"^https?://", "", desk._text(data, "site", 300).lower())
    site = re.split(r"[/?#]", site)[0]
    jira = req.deps["jira"]()
    if not jira.SITE.fullmatch(site):
        raise desk.refuse(400, "The site address looks like yourcompany.atlassian.net.")
    client_id, client_secret = desk._text(data, "clientId", 200), desk._text(data, "clientSecret", 500)
    if not client_id or not client_secret:
        raise desk.refuse(400, "Fill in the client ID and the client secret.")
    secret = {"site": site, "clientId": client_id, "clientSecret": client_secret}
    try:
        client = jira.Client(secret)
        secret["cloudId"] = client.site_id(desk._text(data, "cloudId", 100))
        client.projects()  # the token alone does not say that Jira lets us in
    except jira.NeedsCloudId as exc:
        raise desk.refuse(409, exc.plain, "need-cloud-id") from exc
    except jira.JiraError as exc:
        raise desk.refuse(502, exc.plain) from exc
    if cases.setting("jira").get("site") not in (None, "", site):
        _forget_choices(req)  # projects of another site
    desk.save_secret(req, _name(), json.dumps(secret))
    cases.save("SETTING", "jira", {"site": site, "connectedAt": req.now, "by": req.user, "problem": "", "problemAt": 0}, req.user, "the Jira sign-in")
    return app.respond(200, view(req))


def _forget_choices(req: Any) -> None:
    for repo in req.deps["store"].list("REPO"):
        if _choice(repo):
            cases.save("REPO", repo["name"], {"jira": {}}, req.user, f"Jira tickets of {repo['name']}", must_exist=True)


def remove_jira(req: Any) -> dict[str, Any]:
    """The setting goes first: from then on the desk writes nothing, and drops what waits."""
    if cases.setting("jira").get("site"):
        cases.save("SETTING", "jira", {"site": "", "connectedAt": 0, "by": req.user, "problem": "", "problemAt": 0}, req.user, "removed the Jira sign-in")
    _forget_choices(req)
    try:
        vault.forget(req.deps["secrets"], _name())
    except (ClientError, BotoCoreError) as exc:
        LOG.warning("the Jira sign-in was not deleted", exc_info=True)
        raise desk.refuse(502, "Jira is not used any more, but the sign-in could not be deleted. Ask your admin to check the app's permissions.") from exc
    return app.respond(200, {"ok": True})


def _client(req: Any) -> tuple[Any, Any]:
    jira = req.deps["jira"]()
    secret = _secret(req) if cases.setting("jira").get("site") else None
    if not secret:
        raise desk.refuse(409, "Sign in to Jira first.")
    return jira, jira.Client(secret)


def projects(req: Any) -> dict[str, Any]:
    jira, client = _client(req)
    try:
        found, more = client.projects(req.query("q").strip()[:100])
    except jira.JiraError as exc:
        raise desk.refuse(502, exc.plain) from exc
    return app.respond(200, {"projects": found, "more": more})


def types(req: Any) -> dict[str, Any]:
    jira, client = _client(req)
    if not jira.PROJECT.fullmatch(req.query("project")):
        raise desk.refuse(400, "Choose a Jira project from the list.")
    try:
        return app.respond(200, {"types": client.types(req.query("project"))})
    except jira.JiraError as exc:
        raise desk.refuse(502, exc.plain) from exc


def set_choice(req: Any, name: str) -> dict[str, Any]:
    desk._repo(req, name)
    data = req.body()
    if "projectKey" not in data:
        raise desk.refuse(400, "Choose a Jira project, or No tickets.")
    key, type_id = desk._text(data, "projectKey", 100), desk._text(data, "typeId", 20)
    choice: dict[str, str] = {}
    if key:
        jira, client = _client(req)
        try:
            project = client.project(key)
            kind = next((t for t in client.types(key) if t["id"] == type_id), None) if project else None
        except jira.JiraError as exc:
            raise desk.refuse(502, exc.plain) from exc
        if not project:
            raise desk.refuse(400, "We cannot use this Jira project. Projects for customer service are left out, because customers can read comments there.")
        if not kind:
            raise desk.refuse(400, "Choose a type of ticket from the list.")
        if not kind["usable"]:
            raise desk.refuse(400, f"We cannot make a {kind['name']}. {kind['why']}")
        choice = {"projectKey": project["key"], "projectName": project["name"], "typeId": kind["id"], "typeName": kind["name"]}
    if not cases.save("REPO", name, {"jira": choice}, req.user, f"Jira tickets of {name}", must_exist=True):
        raise desk.refuse(404, "This project is not here any more.")
    return app.respond(200, {"jira": choice})


def _chosen(req: Any) -> tuple[Any, Any, str, dict[str, str]]:
    name = desk._text(req.body(), "repo", 100)
    if not name:
        raise desk.refuse(400, "Choose a project first.")
    choice = _choice(desk._repo(req, name))
    if not choice:
        raise desk.refuse(409, "Choose a Jira project for this project first.")
    return (*_client(req), name, choice)


def check(req: Any) -> dict[str, Any]:
    jira, client, _, choice = _chosen(req)
    setting = cases.setting("jira")
    steps = jira.check(client, choice)
    if all(s["ok"] for s in steps):
        jira_module._problem(setting, "")  # it works again, so Setup stops asking for a new sign-in
    return app.respond(200, {"steps": steps})


def test(req: Any) -> dict[str, Any]:
    jira, client, name, choice = _chosen(req)
    if cases.paused():
        raise desk.refuse(409, "The agent is paused. Resume it first.")
    once = f"jira-test-{name}"
    token = cases.lease(once, jira.TEST_EVERY, req.now)
    if not token:
        raise desk.refuse(409, "A test ticket was made less than a minute ago. Wait a moment.")
    try:
        ticket = jira.test_ticket(client, choice)
    except jira.JiraError as exc:
        if exc.maybe_saved:
            raise desk.refuse(502, f"{exc.plain} The test ticket may be there all the same. Look in Jira before you try again.") from exc
        cases.release(once, token)
        raise desk.refuse(502, exc.plain) from exc
    desk._log(req, f"made the Jira test ticket {ticket['key']}")
    return app.respond(200, ticket)


def setup_step(req: Any, row: dict[str, Any]) -> dict[str, Any]:
    """The step "jira" of Setup, with what its card shows."""
    now = view(req)
    chosen = [r for r in now["routes"] if r["projectKey"]]
    if now["problem"]:
        state, help_ = "problem", f"{now['problem']} Sign in again."
    elif not now["connected"]:
        state, help_ = "todo", ""
    elif not chosen:
        state, help_ = "todo", "Choose which Jira project gets the tickets."
    else:
        state, help_ = "done", ""
    return {
        "state": state, "who": ["atlassian-admin", "you"], "help": help_,
        "proof": f"Tickets go to {', '.join(sorted({r['projectName'] for r in chosen}))}" if state == "done" else "",
        "details": [{"id": "sign-in", "ok": False if now["problem"] else now["connected"] or None, "plain": f"Signed in to {now['site']}." if now["connected"] else "Not signed in yet."},
                    {"id": "projects", "ok": bool(chosen) or None, "plain": f"{len(chosen)} of {len(now['routes'])} projects make Jira tickets."}],
        "adminText": [] if now["connected"] and not now["problem"] else [{"who": "atlassian-admin", "text": ADMIN_TEXT}],
        "data": {"site": now["site"], "routes": now["routes"]}}


ROUTES = [
    (r"/api/jira", {"GET": get_jira, "PUT": set_jira, "DELETE": remove_jira}),
    (r"/api/jira/projects", {"GET": projects}),
    (r"/api/jira/types", {"GET": types}),
    (r"/api/jira/check", {"POST": check}),
    (r"/api/jira/test", {"POST": test}),
    (r"/api/repos/([A-Za-z0-9_.-]{1,100})/jira", {"PUT": set_choice}),
]
