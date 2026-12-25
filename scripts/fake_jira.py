"""A pretend Jira Cloud site, for the tests and `make crew-dev`.

    site = FakeJira()
    jira.Client(site.secret, site.request)      # request() stands in for outbound.request
    site.issues["SHOP-1"]                       # what was made: fields, comments, status
    site.fail("429", "timeout-after-saving")    # what the next API calls get

It behaves as Atlassian's documentation says, also where that is awkward:

  - signing in takes a form, the site is found among accessible-resources, the API is on api.atlassian.com
  - a new ticket cannot be found by a search at once (search_lag seconds)
  - a text in the document format may not be empty; a title is one line of at most 255 characters
  - a ticket our user may not see is a 404; a refused field is named in "errors" of a 400

What only a real site can prove is in the notes of tests/test_jira.py.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any, Callable
from urllib.parse import parse_qs, parse_qsl, unquote, urlsplit

from devops_agent_lambdas.outbound import Reply, Unreachable

CLOUD = "11111111-2222-3333-4444-555555555555"
BASIC = {"project": "Project", "issuetype": "Issue Type", "summary": "Summary", "description": "Description", "labels": "Labels", "reporter": "Reporter"}


def text_of(node: Any) -> str:
    """The plain text of a document, one line per paragraph."""
    if node.get("type") == "text":
        return node["text"]
    if node.get("type") == "hardBreak":
        return "\n"
    return ("" if node.get("type") in ("paragraph", "heading") else "\n").join(map(text_of, node.get("content", [])))


def check_document(node: Any, inside: str = "") -> None:
    kind = node.get("type")
    allowed = {"": {"doc"}, "doc": {"paragraph", "heading", "bulletList"}, "bulletList": {"listItem"}, "listItem": {"paragraph"},
               "paragraph": {"text", "hardBreak"}, "heading": {"text", "hardBreak"}}
    assert kind in allowed[inside], f"{kind} in {inside}"
    if kind == "doc":
        assert node["version"] == 1 and node["content"]
    if kind == "text":
        assert node["text"]
    if kind == "bulletList":
        assert node["content"]
    for child in node.get("content", []):
        check_document(child, kind)


class FakeJira:
    def __init__(self, site: str = "example.atlassian.net", clock: Callable[[], float] | None = None):
        self.site, self.clock = site, clock or (lambda: time.time())
        self.secret = {"site": site, "cloudId": CLOUD, "clientId": "test-client", "clientSecret": "test-value"}
        self.projects = {
            "SHOP": {"name": "Web shop", "kind": "software"}, "OPS": {"name": "Operations", "kind": "business"},
            "HELP": {"name": "Customer help", "kind": "service_desk"}}
        self.types = {"10001": {"name": "Task", "more": {}}, "10002": {"name": "Bug", "more": {"customfield_10010": ("Team", True)}},
                      "10003": {"name": "Sub-task", "more": {}, "subtask": True}}
        self.may = {"BROWSE_PROJECTS": True, "CREATE_ISSUES": True, "ADD_COMMENTS": True}
        self.issues: dict[str, dict[str, Any]] = {}
        self.listed = True  # False: accessible-resources is empty, as it may be for a service account
        self.scope: str | None = "read:jira-work write:jira-work"  # what the sign-in may do; None: the answer does not say it
        self.search_lag = 0
        self.token_seconds = 3600
        self.tokens: dict[str, float] = {}
        self.faults: list[str] = []
        self.calls: list[tuple[str, str]] = []

    def fail(self, *kinds: str) -> None:
        """For the next API calls, one each: 401, 403, 404, 429, 500, 400-field, timeout (after sending, not saved),
        timeout-after-saving, never-sent, 500-after-saving, or 'ok'."""
        self.faults += kinds

    def made(self) -> int:
        return len(self.issues)

    def comments(self, key: str) -> list[str]:
        return [text_of(c["body"]) for c in self.issues[key]["comments"]]

    # the network

    @staticmethod
    def _json(status: int, data: Any, **headers: str) -> Reply:
        return Reply(status, {"content-type": "application/json", **{k.replace("_", "-"): v for k, v in headers.items()}}, json.dumps(data).encode())

    def request(self, method: str, url: str, headers: dict[str, str] | None = None, body: bytes = b"", timeout: float = 10) -> Reply:
        parts, headers = urlsplit(url), {k.lower(): v for k, v in (headers or {}).items()}
        where, params = f"{parts.netloc}{parts.path}", dict(parse_qsl(parts.query))
        assert parts.scheme == "https"
        if where == "auth.atlassian.com/oauth/token":
            form = {k: v[0] for k, v in parse_qs(body.decode()).items()}
            assert method == "POST" and headers["content-type"] == "application/x-www-form-urlencoded"
            if form != {"grant_type": "client_credentials", "client_id": self.secret["clientId"], "client_secret": self.secret["clientSecret"]}:
                return self._json(401, {"error": "access_denied", "error_description": "Unauthorized"})
            token = f"token-{len(self.tokens) + 1}"
            self.tokens[token] = self.clock() + self.token_seconds
            return self._json(200, {"access_token": token, "expires_in": self.token_seconds, "token_type": "Bearer",
                                    **({} if self.scope is None else {"scope": self.scope})})
        assert parts.netloc == "api.atlassian.com", where
        if self.tokens.get(headers.get("authorization", "").removeprefix("Bearer "), 0) <= self.clock():
            return self._json(401, {"code": 401, "message": "Unauthorized"})
        if parts.path == "/oauth/token/accessible-resources":
            return self._json(200, [] if not self.listed else [{"id": CLOUD, "url": f"https://{self.site}", "name": "example", "scopes": ["read:jira-work", "write:jira-work"]}])
        if parts.path.startswith("/ex/jira/") and not parts.path.startswith(f"/ex/jira/{CLOUD}/"):
            return self._json(404, {"message": "No such site"})
        path = unquote(parts.path.removeprefix(f"/ex/jira/{CLOUD}/rest/api/3"))
        assert path != parts.path, path
        self.calls.append((method, path))
        return self._api(method, path, params, json.loads(body) if body else None, self.faults.pop(0) if self.faults else "ok")

    def _api(self, method: str, path: str, params: dict[str, str], body: Any, fault: str) -> Reply:
        if fault == "timeout":
            raise Unreachable("no answer (TimeoutError)", True)
        if fault == "never-sent":
            raise Unreachable("no answer (gaierror)", False)
        if fault == "429":
            return self._json(429, {"errorMessages": ["Rate limit exceeded."]}, retry_after="120")
        if fault == "400-field":
            return self._json(400, {"errorMessages": [], "errors": {"customfield_10010": "Team is required."}})
        if fault.isdigit():
            return self._json(int(fault), {"errorMessages": ["Something about the customer"], "errors": {}})
        answer = self._answer(method, path, params, body)
        if fault == "timeout-after-saving":
            raise Unreachable("no answer (TimeoutError)", True)
        return self._json(500, {}) if fault == "500-after-saving" else answer

    def _answer(self, method: str, path: str, params: dict[str, str], body: Any) -> Reply:
        missing = self._json(404, {"errorMessages": ["Issue does not exist or you do not have permission to see it."], "errors": {}})
        if (method, path) == ("GET", "/serverInfo"):
            return self._json(200, {"baseUrl": f"https://{self.site}", "deploymentType": "Cloud"})
        if (method, path) == ("GET", "/project/search"):
            kinds, text = params.get("typeKey", "software,business,service_desk").split(","), params.get("query", "").lower()
            found = [{"id": str(n), "key": k, "name": p["name"], "projectTypeKey": p["kind"]} for n, (k, p) in enumerate(self.projects.items())
                     if p["kind"] in kinds and (text in p["name"].lower() or text in k.lower()) and params.get("keys", k) == k]
            most = int(params["maxResults"])
            return self._json(200, {"startAt": 0, "maxResults": most, "total": len(found), "isLast": len(found) <= most, "values": found[:most]})
        if match := re.fullmatch(r"/issue/createmeta/(\w+)/issuetypes(?:/(\d+))?", path):
            if match[1] not in self.projects or (match[2] and match[2] not in self.types):
                return missing
            if not match[2]:
                rows = [{"id": i, "name": t["name"], "subtask": t.get("subtask", False)} for i, t in self.types.items()]
                return self._page("issueTypes", rows, params)
            return self._page("fields", self._fields(match[2]), params)
        if (method, path) == ("GET", "/mypermissions"):
            return self._json(200, {"permissions": {k: {"key": k, "havePermission": self.may[k]} for k in params["permissions"].split(",")}})
        if (method, path) == ("GET", "/search/jql"):
            label = re.fullmatch(r'labels = "([\w-]+)" ORDER BY created ASC', params["jql"])[1]
            found = [{"id": i["id"], "key": k} for k, i in self.issues.items()
                     if label in i["fields"]["labels"] and i["at"] + self.search_lag <= self.clock()]
            return self._json(200, {"issues": found, "isLast": True})
        if (method, path) == ("POST", "/issue"):
            return self._create(body["fields"])
        match = re.fullmatch(r"/issue/([A-Z]\w*-\d+)(/comment)?", path)
        assert match, f"{method} {path}"  # nothing else is ever asked: no edit, no move, no delete
        issue = self.issues.get(match[1])
        if not issue:
            return missing
        if match[2] and method == "POST":
            check_document(body["body"])
            issue["comments"].append({"body": body["body"]})
            return self._json(201, {"id": str(len(issue["comments"]))})
        assert method == "GET"
        if match[2]:
            assert params["orderBy"] == "-created"
            return self._json(200, {"startAt": 0, "total": len(issue["comments"]), "comments": issue["comments"][::-1][:int(params["maxResults"])]})
        return self._json(200, {"key": match[1], "fields": {"status": {"name": issue["status"], "statusCategory": {
            "key": "done" if issue["status"] == "Done" else "new"}}}})

    def _page(self, name: str, rows: list[Any], params: dict[str, str]) -> Reply:
        start, most = int(params["startAt"]), min(int(params["maxResults"]), 50)  # it may give fewer than we asked for
        return self._json(200, {"startAt": start, "maxResults": most, "total": len(rows), name: rows[start:start + most]})

    def _fields(self, type_id: str) -> list[dict[str, Any]]:
        kind = self.types[type_id]
        return [{"fieldId": f, "key": f, "name": n, "required": f in ("project", "issuetype", "summary", "reporter"), "hasDefaultValue": False}
                for f, n in BASIC.items() if f not in kind.get("without", ())] + [
            {"fieldId": f, "key": f, "name": n, "required": must, "hasDefaultValue": False} for f, (n, must) in kind["more"].items()]

    def _create(self, fields: dict[str, Any]) -> Reply:
        project, kind = fields["project"]["key"], self.types.get(fields["issuetype"]["id"])
        errors = {} if project in self.projects else {"project": "valid project is required"}
        if not kind:
            errors["issuetype"] = "The issue type selected is invalid."
        elif not errors:
            errors = {f: f"{n} is required." for f, (n, must) in kind["more"].items() if must and f not in fields}
        if errors:
            return self._json(400, {"errorMessages": [], "errors": errors})
        assert 0 < len(fields["summary"]) <= 255 and "\n" not in fields["summary"]
        assert set(fields) == {"project", "issuetype", "summary", "description", "labels"} and not any(" " in x for x in fields["labels"])
        check_document(fields["description"])
        key = f"{project}-{sum(k.startswith(f'{project}-') for k in self.issues) + 1}"
        self.issues[key] = {"id": str(10000 + len(self.issues)), "fields": fields, "comments": [], "status": "To Do", "at": self.clock()}
        return self._json(201, {"id": self.issues[key]["id"], "key": key, "self": f"https://api.atlassian.com/ex/jira/{CLOUD}/rest/api/3/issue/{key}"})
