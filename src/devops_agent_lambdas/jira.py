"""Jira Cloud: one ticket for a case that needs a person, and comments on it.

The desk writes (write), about ten minutes after a person was asked, so that what ends by itself
leaves no ticket. Nothing but tickets and comments is ever written: a person assigns, moves and
closes them. One Jira site, signed in as a service account of the customer (OAuth 2.0, client
credentials). The token is kept in memory only, and no sign-in ever appears in an error or a log line.

Jira cannot make a ticket "only once". So before we ask for one the case says that we are about to
(jiraUnsure), and when no clear answer came we look for the ticket by its label, the id of the case.

Stored: the case's jira {key, url}, jiraDelivery ok|failed, jiraUnsure {at, tries, ref}, jiraFrom and
jiraAgain (see _store), jiraBefore [{key, url}] (earlier tickets, see _leave and cases._new_project) and jiraGone; an alarm's ROUTE row jira {key, url, repo, projectKey, at};
SETTING/jira {site, connectedAt, by, problem, problemAt}; a project's REPO row jira {projectKey,
projectName, typeId, typeName}, empty for no tickets.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any, Callable, Iterator
from urllib.parse import quote, urlencode

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from . import cases, notify, outbound

LOG = logging.getLogger(__name__)

SITE = re.compile(r"[a-z0-9-]+\.atlassian\.net")     # fullmatch, like the next four
PROJECT = re.compile(r"[A-Z][A-Z0-9_]{0,99}")
KEY = re.compile(r"[A-Z][A-Z0-9_]{0,99}-[0-9]{1,12}")
TYPE_ID = re.compile(r"[0-9]{1,20}")
CLOUD_ID = re.compile(r"[A-Za-z0-9-]{1,64}")
AUTH, API = "https://auth.atlassian.com", "https://api.atlassian.com"
KINDS = ("software", "business")  # not service_desk: customers can see comments there
SENT = {"project", "issuetype", "summary", "description", "labels"}
OURS = SENT | {"reporter"}        # Jira fills in the reporter: the service account

TIMEOUT = 10             # seconds for one call
LEASE, BUSY = 120, 30
SURE_AFTER = 60          # a new ticket can be searched for after this many seconds
MOST_CREATES = 2
PER_DAY = 20             # new tickets of one project
AGAIN_FOR = 7 * cases.DAY  # an alarm that comes back uses its open ticket for this long
TEST_EVERY = 60
MAX_TYPES, MAX_PAGES = 20, 5
LABEL = "crew-room"
REFUSED = "Jira refused the sign-in."
READ_ONLY = "The sign-in may only read. Ask your Atlassian admin to tick write:jira-work too."
UNSURE = "We could not tell whether the Jira ticket was made. Please look in Jira."
REMINDERS = ("reminder", "fix-reminder")  # they repeat what a ticket says, so they never lead to a new one
FOOTER = "A person moves and closes this ticket. The agent only adds comments."


class JiraError(Exception):
    """plain: a sentence for people. status: the HTTP status, 0 when there was none. retry_after: seconds
    it asked us to wait. maybe_saved: a write may have been stored all the same."""

    def __init__(self, plain: str, status: int = 0, retry_after: int = 0, maybe_saved: bool = False):
        super().__init__(plain)
        self.plain, self.status, self.retry_after, self.maybe_saved = plain, status, retry_after, maybe_saved


class NeedsCloudId(JiraError):
    """The sign-in works, but Atlassian does not say which sites it may use. A person can tell us the id."""


class NotConnected(JiraError):
    """Nobody has stored a sign-in yet, or it was removed."""


def secret_name(prefix: str) -> str:
    return f"{prefix}-crew-jira"


# --- the client -------------------------------------------------------------------------------

def _retry_after(headers: dict[str, str]) -> int:
    raw = headers.get("retry-after", "").strip()
    return min(3600, max(1, int(raw))) if re.fullmatch(r"[0-9]{1,9}", raw) else 60


class Client:
    """One site. secret: {site, clientId, clientSecret, cloudId}; without cloudId only site_id() works.
    Every method raises JiraError."""

    def __init__(self, secret: dict[str, Any], request: Callable[..., outbound.Reply] = outbound.request):
        self.site = str(secret.get("site") or "")
        if not SITE.fullmatch(self.site):
            raise JiraError("The Jira address must look like yourcompany.atlassian.net.")
        if not secret.get("clientId") or not secret.get("clientSecret"):
            raise NotConnected("The Jira client ID or client secret is missing.")
        self._id, self._secret, self._cloud = str(secret["clientId"]), str(secret["clientSecret"]), str(secret.get("cloudId") or "")
        self._request = request
        self._token, self._until = "", 0.0
        self._scopes: set[str] = set()  # what the sign-in may do; empty when Atlassian does not say it

    def url(self, key: str) -> str:
        return f"https://{self.site}/browse/{key}"

    def site_id(self, told: str = "") -> str:
        """The id by which Atlassian's API knows the site, found among the sites this sign-in may use. For a
        service account Atlassian may list none. Then a person tells us the id, and the site has to confirm it."""
        self._sign_in()  # a wrong sign-in is its own error
        if self.only_reads():
            raise JiraError(READ_ONLY, 403)
        try:
            found = self._ask("GET", f"{API}/oauth/token/accessible-resources")
        except JiraError as exc:
            if exc.status not in (401, 403, 404):
                raise
            found = []
        if not found:
            return self._confirmed(told)
        for one in found if isinstance(found, list) else []:
            if isinstance(one, dict) and str(one.get("url") or "").lower().rstrip("/") == f"https://{self.site}" \
                    and CLOUD_ID.fullmatch(str(one.get("id") or "")):
                self._cloud = str(one["id"])
                return self._cloud
        raise JiraError(f"This sign-in has no access to {self.site}. Check the address, and ask your Atlassian admin to give the "
                        "service account access to it.", 403)

    def only_reads(self) -> bool:
        """Did the admin tick no permission to write? Known after a sign-in."""
        return bool(self._scopes) and "write:jira-work" not in self._scopes and not {"write:issue:jira", "write:comment:jira"} <= self._scopes

    def _confirmed(self, told: str) -> str:
        if not told:
            raise NeedsCloudId(f"The sign-in works, but Atlassian does not tell us the Cloud ID of {self.site}. Fill it in below.", 404)
        wrong = f"This is not the Cloud ID of {self.site}, or the service account has no access to that site. Copy it again, or ask your Atlassian admin."
        if not CLOUD_ID.fullmatch(told):
            raise NeedsCloudId(wrong, 404)
        self._cloud = told
        try:
            address = str(self._api("GET", "/serverInfo").get("baseUrl") or "").lower().rstrip("/")
        except JiraError as exc:
            if exc.status not in (401, 403, 404):
                raise
            address = ""
        if address != f"https://{self.site}":
            self._cloud = ""
            raise NeedsCloudId(wrong, 404)
        return told

    def projects(self, text: str = "", key: str = "") -> tuple[list[dict[str, str]], bool]:
        """Projects by a part of their name or key, or the one with this key; and whether there are more."""
        data = self._api("GET", "/project/search", {
            "maxResults": 50, "orderBy": "name", "typeKey": ",".join(KINDS), **({"query": text} if text else {}), **({"keys": key} if key else {})})
        rows = [r for r in _rows(data, "values") if r.get("projectTypeKey") in KINDS and PROJECT.fullmatch(str(r.get("key") or ""))]
        return [{"key": r["key"], "name": _line(r.get("name") or r["key"], 200)} for r in rows], data.get("isLast") is False

    def project(self, key: str) -> dict[str, str] | None:
        return next((p for p in self.projects(key=key)[0] if p["key"] == key), None) if PROJECT.fullmatch(key) else None

    def types(self, project: str) -> list[dict[str, Any]]:
        """The kinds of ticket of a project, without sub-tasks: {id, name, usable, why}."""
        rows = [r for r in self._pages(f"/issue/createmeta/{quote(project, safe='')}/issuetypes", "issueTypes")
                if not r.get("subtask") and TYPE_ID.fullmatch(str(r.get("id") or ""))][:MAX_TYPES]
        with ThreadPoolExecutor(5) as pool:
            fields = list(pool.map(lambda r: self.fields(project, str(r["id"])), rows))
        return [{"id": str(r["id"]), "name": _line(r.get("name"), 100), "usable": not why, "why": why}
                for r, why in zip(rows, map(_unusable, fields))]

    def fields(self, project: str, type_id: str) -> list[dict[str, Any]]:
        return self._pages(f"/issue/createmeta/{quote(project, safe='')}/issuetypes/{quote(type_id, safe='')}", "fields")

    def may(self, project: str) -> dict[str, bool]:
        """What our user may do in this project."""
        wanted = ("BROWSE_PROJECTS", "CREATE_ISSUES", "ADD_COMMENTS")
        found = self._api("GET", "/mypermissions", {"projectKey": project, "permissions": ",".join(wanted)}).get("permissions")
        found = found if isinstance(found, dict) else {}
        return {name: (found.get(name) or {}).get("havePermission") is True for name in wanted}

    def create(self, project: str, type_id: str, title: str, blocks: list[Any], labels: list[str]) -> str:
        """The key of the new ticket."""
        try:
            data = self._api("POST", "/issue", body={"fields": {
                "project": {"key": project}, "issuetype": {"id": type_id}, "summary": _line(title, 250) or "A case in the crew room",
                "description": document(blocks), "labels": labels}})
        except _Fields as exc:
            raise JiraError(self._which(project, type_id, exc.names), 400) from None
        key = str(data.get("key") or "")
        if not KEY.fullmatch(key):
            raise JiraError("Jira answered with something we do not understand.", 200, maybe_saved=True)
        return key

    def open(self, key: str) -> bool | None:
        """Is this ticket still open? None: it is gone, or our user may not see it."""
        try:
            data = self._api("GET", f"/issue/{quote(key, safe='')}", {"fields": "status"})
        except JiraError as exc:
            if exc.status == 404:
                return None
            raise
        try:
            return data["fields"]["status"]["statusCategory"]["key"] != "done"
        except (KeyError, TypeError):
            raise JiraError("Jira answered with something we do not understand.", 200) from None

    def labelled(self, label: str, but: tuple[str, ...] = ()) -> str:
        """The oldest ticket with this label that is not one of these, or ''."""
        rows = _rows(self._api("GET", "/search/jql", {"jql": f'labels = "{label}" ORDER BY created ASC', "fields": "created", "maxResults": 50}), "issues")
        return next((str(r["key"]) for r in rows if KEY.fullmatch(str(r.get("key") or "")) and r["key"] not in but), "")

    def says(self, key: str, mark: str) -> bool:
        """Is there a comment with this text among the newest?"""
        data = self._api("GET", f"/issue/{quote(key, safe='')}/comment", {"orderBy": "-created", "maxResults": 100})
        return any(mark in json.dumps(r.get("body"), ensure_ascii=False) for r in _rows(data, "comments"))

    def comment(self, key: str, blocks: list[Any]) -> None:
        try:
            self._api("POST", f"/issue/{quote(key, safe='')}/comment", body={"body": document(blocks)})
        except _Fields:
            raise JiraError("Jira did not accept the comment.", 400) from None

    # inside

    def _which(self, project: str, type_id: str, names: list[str]) -> str:
        """The refused fields by the names people see in Jira."""
        try:
            known = {str(f.get("fieldId") or f.get("key")): str(f.get("name") or "") for f in self.fields(project, type_id)}
        except JiraError:
            known = {}
        shown = ", ".join(_line(known.get(n) or n, 60) for n in names[:5])
        return f"Jira did not accept the ticket because of this field: {shown}. Choose another type of ticket." if shown else \
            "Jira did not accept the ticket. Choose the Jira project and the type again."

    def _pages(self, path: str, name: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for _ in range(MAX_PAGES):
            data = self._api("GET", path, {"startAt": len(out), "maxResults": 100})
            rows = _rows(data, name if name in data else "values")
            out += rows
            total = data.get("total")
            if not rows or data.get("isLast") is True or not isinstance(total, int) or len(out) >= total:
                break
        return out

    def _api(self, method: str, path: str, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self._cloud:
            raise NotConnected("Jira is not connected.")
        data = self._ask(method, f"{API}/ex/jira/{self._cloud}/rest/api/3{path}" + (f"?{urlencode(params)}" if params else ""), body)
        if not isinstance(data, dict):
            raise JiraError("Jira answered with something we do not understand.", 200, maybe_saved=method == "POST")
        return data

    def _ask(self, method: str, url: str, body: dict[str, Any] | None = None) -> Any:
        raw = json.dumps(body).encode() if body is not None else b""
        for turn in range(2):
            reply = self._send(method, url, {"Authorization": f"Bearer {self._sign_in()}", **({"Content-Type": "application/json"} if raw else {})},
                               raw, method == "POST")
            if reply.status != 401 or turn:
                break
            self._token = ""  # ended early on their side: one new one, and once more
        return _read(reply, method == "POST")

    def _send(self, method: str, url: str, headers: dict[str, str], body: bytes, write: bool) -> outbound.Reply:
        try:
            return self._request(method, url, {"Accept": "application/json", **headers}, body, TIMEOUT)
        except outbound.Unreachable as exc:
            raise JiraError("Jira did not answer.", maybe_saved=exc.maybe_sent and write) from None

    def _sign_in(self) -> str:
        if self._token and time.time() < self._until:
            return self._token
        self._token = ""
        reply = self._send("POST", f"{AUTH}/oauth/token", {"Content-Type": "application/x-www-form-urlencoded"}, urlencode({
            "grant_type": "client_credentials", "client_id": self._id, "client_secret": self._secret}).encode(), False)
        if reply.status in (400, 401, 403):
            raise JiraError(f"{REFUSED} Check the client ID and the client secret.", 401)
        data = _read(reply, False)
        token = data.get("access_token") if isinstance(data, dict) else None
        if not isinstance(token, str) or not token:
            raise JiraError(REFUSED, 401)
        self._scopes = set(str(data.get("scope") or "").split())
        seconds = data.get("expires_in")
        self._token, self._until = token, time.time() + max(0, (seconds if isinstance(seconds, (int, float)) else 0) - 60)
        return self._token


class _Fields(Exception):
    """A 400 on a write, with the ids of the fields Jira names. What it says about them can be the customer's text."""

    def __init__(self, names: list[str]):
        super().__init__("400")
        self.names = names


def _read(reply: outbound.Reply, write: bool) -> Any:
    status = reply.status
    if status == 429:
        raise JiraError("Jira asked us to slow down.", status, _retry_after(reply.headers))
    if status == 401:
        raise JiraError(REFUSED, status)
    if status == 403:
        raise JiraError("Jira does not let us do this. Ask your Atlassian admin to check what the service account may do.", status)
    if status == 404:
        raise JiraError("Jira does not have this, or our service account may not see it.", status)
    if status >= 500:
        raise JiraError("Jira has a problem of its own right now.", status, maybe_saved=write)
    try:
        data = json.loads(reply.body)
    except ValueError:
        data = None
    if status == 400 and write:
        errors = data.get("errors") if isinstance(data, dict) else None
        raise _Fields(sorted(errors) if isinstance(errors, dict) else [])
    if not 200 <= status < 300:
        raise JiraError(f"Jira did not accept our request (status {status}).", status)
    if data is None:
        raise JiraError("Jira answered with something we do not understand.", status, maybe_saved=write)
    return data


def _rows(data: dict[str, Any], name: str) -> list[dict[str, Any]]:
    rows = data.get(name)
    if not isinstance(rows, list):
        raise JiraError("Jira answered with something we do not understand.", 200)
    return [r for r in rows if isinstance(r, dict)]


def _line(text: Any, limit: int) -> str:
    return notify.clip(" ".join(str(text or "").split()), limit)


def _unusable(fields: list[dict[str, Any]]) -> str:
    """Why we cannot make this type of ticket, or ''."""
    ids = {str(f.get("fieldId") or f.get("key") or "") for f in fields}
    asked = [_line(f.get("name") or f.get("fieldId"), 60) for f in fields
             if f.get("required") and not f.get("hasDefaultValue") and str(f.get("fieldId") or f.get("key") or "") not in OURS]
    if asked:
        return f"It needs a field we do not fill in: {', '.join(asked[:3])}."
    missing = [word for word, field in (("Description", "description"), ("Labels", "labels")) if field not in ids]
    return f"It has no field called {' or '.join(missing)}, and we need it." if missing else ""


# --- the text, in Atlassian's document format ---------------------------------------------------
# A block is a string (a paragraph), ("h", text), ("ul", [text, ...]) or ("a", label, address).

def _words(text: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for n, line in enumerate(re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", text).split("\n")):
        out += ([{"type": "hardBreak"}] if n else []) + ([{"type": "text", "text": line}] if line else [])  # an empty text is refused
    return out


def document(blocks: list[Any]) -> dict[str, Any]:
    """Built from plain text only: nothing in a text can become a link, a mention or a picture."""
    paragraph = lambda text: {"type": "paragraph", "content": _words(text)}  # noqa: E731
    content: list[dict[str, Any]] = []
    for block in blocks:
        if isinstance(block, str):
            content.append(paragraph(block))
        elif block[0] == "h":
            content.append({"type": "heading", "attrs": {"level": 3}, "content": _words(block[1])})
        elif block[0] == "ul":
            content.append({"type": "bulletList", "content": [{"type": "listItem", "content": [paragraph(t)]} for t in block[1]]})
        else:
            content.append({"type": "paragraph", "content": [
                {"type": "text", "text": block[1], "marks": [{"type": "link", "attrs": {"href": block[2]}}]}]})
    return {"type": "doc", "version": 1, "content": content}


def _parts(source: dict[str, Any]) -> list[Any]:
    out: list[Any] = []
    for part, title in notify.PARTS:
        value = source.get(part)
        if isinstance(value, (list, tuple)):
            value = [notify.clip(notify.redact(v), 1000) for v in value if str(v).strip()]
            out += [("h", title), ("ul", value)] if value else []
        elif str(value or "").strip():
            out += [("h", title), notify.clip(notify.redact(value), 4000)]
    return out


def _links(case: dict[str, Any], note: dict[str, Any] | None = None) -> list[Any]:
    return [("a", label, url) for label, url in notify.links_of({**case, "jira": {}}, note)]


def _ticket_text(case: dict[str, Any]) -> list[Any]:
    """The case as it is now."""
    parts = _parts({k: case.get(k) for k in ("found", "did", "todo")})
    before = [("a", f"The earlier Jira ticket {t['key']}", t["url"]) for t in case.get("jiraBefore") or ()]
    return [notify.clip(notify.redact(case["reasonText"]), 4000) or "A person has to look at this.", *parts, *_links(case), *before, FOOTER, notify.LAST_LINE]


def _comment_text(case: dict[str, Any], note: dict[str, Any], ref: str, again: bool) -> list[Any]:
    first = notify.clip(notify.redact(f"{notify.heading(note)}. {note['headline']}"), 1000)
    return [*(["The alarm went off again."] if again else []), first, *_parts(note), *_links(case, note), notify.LAST_LINE, f"Ref: {ref}"]


# --- the stored sign-in -------------------------------------------------------------------------

_SECRETS: list[Any] = []
_CLIENT: dict[str, Client] = {}  # the last sign-in and its client, which keeps its token


def connect() -> Client:
    """The client for the stored sign-in, as it is now."""
    if not _SECRETS:
        _SECRETS.append(boto3.client("secretsmanager", config=Config(retries={"max_attempts": 3}, connect_timeout=5, read_timeout=10)))
    try:
        raw = _SECRETS[0].get_secret_value(SecretId=secret_name(os.environ.get("NAME_PREFIX", ""))).get("SecretString") or ""
    except ClientError as exc:
        code = exc.response["Error"]["Code"]
        if code in ("ResourceNotFoundException", "InvalidRequestException"):  # the second: it is being deleted
            raise NotConnected("Jira is not connected.") from None
        LOG.error("could not read the Jira sign-in: %s", code)
        raise JiraError("We could not read the Jira sign-in from AWS.") from None
    except BotoCoreError:
        LOG.error("could not read the Jira sign-in", exc_info=True)
        raise JiraError("We could not read the Jira sign-in from AWS.") from None
    if raw not in _CLIENT:
        try:
            value = json.loads(raw)
        except ValueError:
            value = None
        client = Client(value if isinstance(value, dict) else {})
        _CLIENT.clear()
        _CLIENT[raw] = client
    return _CLIENT[raw]


def _problem(setting: dict[str, Any], text: str) -> None:
    """What Setup shows about the sign-in, until Jira accepts us again."""
    if setting.get("problem", "") != text:
        cases.db().transact([{"update": ("SETTING", "jira"), "set": {"problem": text, "problemAt": int(time.time()) if text else 0},
                              "if": [("site", "=", setting["site"]), ("connectedAt", "=", setting.get("connectedAt"))]}])


# --- writing: only the desk does this -----------------------------------------------------------

def write(case: dict[str, Any] | None, note: dict[str, Any]) -> bool:
    """Put this note in the case's Jira ticket, which is made when there is none. True: it is there.
    False: no ticket is wanted (any more). Raises notify.NotYet when it has to wait, and
    notify.NotDelivered. Safe to call again after a crash or a time-out."""
    setting = cases.setting("jira")
    if not case or not setting.get("site"):
        return False
    ref = f"{case['sk']}/{case['attempt']}/{note['key']}/{hashlib.sha256(json.dumps(note, sort_keys=True).encode()).hexdigest()[:8]}"
    holder = case if (case.get("jira") or {}).get("key") else cases.root(case)  # a joined case uses the ticket of the one it follows
    arn = (holder.get("alarm") or {}).get("arn") or ""
    with _alone(f"jira-{holder['sk']}", *([f"jira-{hashlib.sha256(arn.encode()).hexdigest()[:32]}"] if arn else [])):
        now = cases.get(holder["sk"])
        if not now:
            return False
        try:
            done = _write(connect(), now, note, ref, joined=now["sk"] != case["sk"])
        except NotConnected:
            return False
        except JiraError as exc:
            if exc.status == 401:  # 403 is about a right in one Jira project, and the case says so
                _problem(setting, REFUSED)
            raise notify.NotDelivered(exc.plain, exc.retry_after, final=exc.status in (400, 404)) from None
        if done:
            _problem(setting, "")
        return done


@contextmanager
def _alone(*names: str) -> Iterator[None]:
    held: list[tuple[str, str]] = []
    try:
        for name in names:
            token = cases.lease(name, LEASE)
            if not token:
                raise notify.NotYet(BUSY)
            held.append((name, token))
        yield
    finally:
        for name, token in held:  # deleted, not only released: there is one for every case
            cases.db().transact([{"delete": ("SETTING", name), "if": [("lease", "=", token)]}])


def _write(client: Client, case: dict[str, Any], note: dict[str, Any], ref: str, joined: bool) -> bool:
    choice = (cases.db().get("REPO", case["repo"]) or {}).get("jira") or {} if case.get("repo") else {}
    if not choice.get("projectKey") or case.get("jiraGone"):
        return False
    waiting = case["state"] in (cases.HANDED_OVER, cases.PR_OPEN) and not joined
    if (case.get("jira") or {}).get("key"):
        if not (waiting and _closed(client, case, note, ref)):
            return _comment(client, case, note, ref)
        _hold(case)
        case = _leave(client, case)
    before = case.get("jiraUnsure") or {}
    if before:
        left = before["at"] + SURE_AFTER - int(time.time())
        if left > 0:
            raise notify.NotYet(left)
        found = client.labelled(case["sk"], tuple(t["key"] for t in case.get("jiraBefore") or () if t["url"] == client.url(t["key"])))
        if found:
            return _comment(client, _store(client, case, found, before, made=before["ref"]), note, ref)
    if not waiting:
        return False
    if before:
        if before["tries"] >= MOST_CREATES:
            raise notify.NotDelivered(UNSURE, final=True)
    else:
        _hold(case)
        known = _ticket_of_the_alarm(client, case, choice)
        if known:
            return _comment(client, _store(client, case, known, before, again=ref), note, ref)
        if not _count(case):
            return False
    _create(client, case, choice, ref, before)
    return True


def _hold(case: dict[str, Any]) -> None:
    """No new ticket before a person had ten minutes. The alarm may have been OK in between, so this message can
    be older than the wait (cases._jira_due)."""
    left = (case.get("jiraAt") or 0) + cases.JIRA_DELAY - int(time.time())
    if left > 0:
        raise notify.NotYet(left)


def _closed(client: Client, case: dict[str, Any], note: dict[str, Any], ref: str) -> bool:
    """Is a person asked to act, while the case's ticket was closed or is on the site we used before? Nobody reads
    a comment there. A ticket that is gone is for _comment()."""
    return (notify.asks(note) and note["key"] not in REMINDERS and case.get("jiraFrom") != ref
            and (_elsewhere(client, case) or client.open(case["jira"]["key"]) is False))


def _elsewhere(client: Client, case: dict[str, Any]) -> bool:
    return case["jira"]["url"] != client.url(case["jira"]["key"])


def _leave(client: Client, case: dict[str, Any]) -> dict[str, Any]:
    """The old ticket stays as it is; the case gets a new one, with a link to it."""
    old, why = case["jira"], "is on the site we used before" if _elsewhere(client, case) else "is closed"
    if not cases.edit(case["sk"], {"jira": {}, "jiraFrom": "", "jiraAgain": "", "jiraBefore": [*(case.get("jiraBefore") or ()), old][-5:]},
                      was={"jira": old}, line=f"The Jira ticket {old['key']} {why}, so a new one is needed."):
        raise notify.NotYet(BUSY)
    return cases.get(case["sk"]) or {**case, "jira": {}}


def _ticket_of_the_alarm(client: Client, case: dict[str, Any], choice: dict[str, Any]) -> str:
    """The open ticket an earlier case of this alarm made in the last days, or ''."""
    old = (cases.route_of(case["alarm"]["arn"]).get("jira") or {}) if case.get("alarm") else {}
    if not old or old["repo"] != case["repo"] or old["projectKey"] != choice["projectKey"] or old["at"] < time.time() - AGAIN_FOR \
            or old["url"] != client.url(old["key"]):
        return ""
    return old["key"] if client.open(old["key"]) else ""


def _count(case: dict[str, Any]) -> bool:
    """One more new ticket of this project today? Above the limit its channels hear it, once a day."""
    row = _count_row(case["repo"], time.time())
    if cases.db().transact([{"update": row, "add": {"n": 1}, "set": {"expires_at": int(time.time()) + 7 * cases.DAY}, "if": [("n", "<?", PER_DAY)]}]):
        return True
    cases.update(case["sk"], {}, line=f"No Jira ticket: {PER_DAY} were made today.")
    if cases.db().transact([{"update": row, "set": {"told": True}, "if": [("told", "missing")]}]):
        news = notify.note("jira-limit", notify.UPDATE, f"{PER_DAY} Jira tickets were made for {case['repo']} today, so no more are made until tomorrow.",
                           waiting="You still get every message here, and every case is in the crew room.")
        cases.say(case["sk"], news, to=[t for t in notify.targets(case, news) if t not in (*notify.TICKETS, notify.NOBODY)])
    return False


def _count_row(repo: str, at: float) -> tuple[str, str]:
    return "COUNT", f"{time.strftime('%Y-%m-%d', time.gmtime(at))}#jira#{repo}"


def _create(client: Client, case: dict[str, Any], choice: dict[str, Any], ref: str, before: dict[str, Any]) -> None:
    at = int(time.time())
    trying = {"at": at, "tries": before.get("tries", 0) + 1, "ref": ref}
    if not cases.edit(case["sk"], {"jiraUnsure": trying}, was={"jiraUnsure": before, "jira": {}, "state": case["state"]}):
        raise notify.NotYet(BUSY)  # somebody else is at it, or it may not need a person any more
    try:
        key = client.create(choice["projectKey"], choice["typeId"], case["title"], _ticket_text(case), [LABEL, case["sk"]])
    except JiraError as exc:
        if not exc.maybe_saved:  # nothing was made
            cases.edit(case["sk"], {"jiraUnsure": before}, was={"jiraUnsure": trying})
            if not before:
                cases.db().transact([{"update": _count_row(case["repo"], at), "add": {"n": -1}, "if": [("n", ">", 0)]}])
        if exc.status == 404:
            raise JiraError("Jira does not have the chosen project any more, or our service account may not see it.", 404) from None
        raise
    _store(client, case, key, trying, made=ref, project=choice["projectKey"])


def _store(client: Client, case: dict[str, Any], key: str, unsure: dict[str, Any], *, made: str = "", again: str = "", project: str = "") -> dict[str, Any]:
    """The case has this ticket from now on. made: the note that is in the ticket's own text, so it needs no
    comment. again: the note whose comment starts with 'went off again'. Returns the case as it is now."""
    ticket = {"key": key, "url": client.url(key)}
    line = f"The alarm went off again. Its Jira ticket {key} is still open." if again else f"The Jira ticket {key} was made."
    row = None if again else {**ticket, "repo": case["repo"], "projectKey": project or key.rsplit("-", 1)[0], "at": int(time.time())}
    if not cases.edit(case["sk"], {"jira": ticket, "jiraUnsure": {}, "jiraFrom": made, "jiraAgain": again}, was={"jiraUnsure": unsure, "jira": {}},
                      line=line, route={"jira": row} if row else None):
        raise notify.NotYet(BUSY)
    return cases.get(case["sk"]) or {**case, "jira": ticket}


def _comment(client: Client, case: dict[str, Any], note: dict[str, Any], ref: str) -> bool:
    key = case["jira"]["key"]
    if _elsewhere(client, case):
        return False
    if case.get("jiraFrom") == ref:
        return True
    try:
        if not client.says(key, ref):
            client.comment(key, _comment_text(case, note, ref, case.get("jiraAgain") == ref))
    except JiraError as exc:
        if exc.status != 404:
            raise
        cases.edit(case["sk"], {"jira": {}, "jiraGone": True}, was={"jira": case["jira"]})
        raise notify.TicketGone from None
    return True


# --- the checks of the Setup page ----------------------------------------------------------------

def check(client: Client, choice: dict[str, Any]) -> list[dict[str, Any]]:
    """What works, step by step: [{step, ok, plain}]. Makes nothing. Stops at the first step that fails."""
    steps: list[dict[str, Any]] = []

    def step(name: str, ok: bool, plain: str) -> bool:
        steps.append({"step": name, "ok": ok, "plain": plain})
        return ok
    at = "sign-in"
    try:
        client.projects()
        step(at, True, "Jira accepts our sign-in.")
        at = "project"
        project = client.project(choice["projectKey"])
        if not step(at, bool(project), f"We can see the Jira project {project['name']}." if project else
                    "We cannot see this Jira project. Give the service account access to it, or choose another."):
            return steps
        at = "type"
        kind = next((t for t in client.types(choice["projectKey"]) if t["id"] == choice["typeId"]), None)
        if not step(at, bool(kind and kind["usable"]), kind["why"] or f"We can fill in a {kind['name']}." if kind else
                    "This type of ticket is not there any more. Choose another."):
            return steps
        at = "may-create"
        may = client.may(choice["projectKey"])
        lacks = [text for name, text in (("BROWSE_PROJECTS", "see tickets"), ("CREATE_ISSUES", "make tickets"), ("ADD_COMMENTS", "add comments")) if not may[name]]
        step(at, not lacks and not client.only_reads(), READ_ONLY if client.only_reads() else f"The service account may not {' or '.join(lacks)} in this Jira project. Ask your Atlassian admin." if lacks else
             "The service account may make tickets and add comments.")
    except JiraError as exc:
        step(at, False, exc.plain)
    return steps


def test_ticket(client: Client, choice: dict[str, Any]) -> dict[str, str]:
    """One real ticket that says it is a test."""
    key = client.create(choice["projectKey"], choice["typeId"], "Test from the crew room", [
        "This is a test. The crew room can make tickets here. You can close this one.", FOOTER], [LABEL])
    return {"key": key, "url": client.url(key)}
