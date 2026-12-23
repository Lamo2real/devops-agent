"""A pretend ServiceNow instance, for the tests and `make crew-dev`.

    snow = FakeServiceNow()
    servicenow.Client(snow.secret, snow.request)     # request() stands in for outbound.request
    group = snow.add_group("Web shop")
    ticket = snow.add_ticket(group, "Orders are slow", description="...", priority="2")
    snow.edit(ticket, state="6")                     # as a person in ServiceNow would
    snow.fail("429", "timeout-after-saving")         # what the next API calls get

It behaves as the ServiceNow documentation, or many reports from its users, say an instance does,
also where that is awkward:

  - a sign-in token ends, and a new one is needed (401)
  - stored dates are UTC; shown dates, and a date in a query, are in the user's time zone
  - a query condition with an unknown field is ignored, so it returns more, not less
  - the limit counts before access rules: a page can be short, or empty, with more behind it
  - a user without the role to read tickets gets 200 and an empty list, with the real number in X-Total-Count
  - a field the user may not read is left out or empty; one the user may not write is ignored, with a 200,
    and then sys_mod_count, which counts the saved changes of a record, stays as it was
  - 403 on a write has three causes: an access rule, a data policy (an empty mandatory field), a business rule
  - work notes are a journal: written one at a time, shown all together, with who and when
  - too many calls: 429 with Retry-After; a sleeping instance: a web page with status 200

What only a real instance can prove is in the notes of tests/test_servicenow.py.
"""

from __future__ import annotations

import itertools
import json
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit

from devops_agent_lambdas.outbound import Reply, Unreachable

FORMAT = "%Y-%m-%d %H:%M:%S"
REFERENCES = {"assignment_group": "sys_user_group", "business_service": "cmdb_ci_service", "cmdb_ci": "cmdb_ci", "assigned_to": "sys_user"}
CHOICES = {
    "state": {"1": "New", "2": "In Progress", "3": "On Hold", "6": "Resolved", "7": "Closed", "8": "Canceled"},
    "priority": {"1": "1 - Critical", "2": "2 - High", "3": "3 - Moderate", "4": "4 - Low", "5": "5 - Planning"},
}
DATES = {"sys_created_on", "sys_updated_on"}
JOURNALS = {"work_notes", "comments"}
REFUSALS = {  # the detail of a 403 on a write; the message is "Operation Failed"
    "403-access-rule": "ACL Exception Update Failed due to security constraints",
    "403-data-policy": "Data Policy Exception: The following fields are mandatory: Assigned to",
    "403-business-rule": "Operation against file 'incident' was aborted by Business Rule 'Keep it tidy'. Business Rule Stack: Keep it tidy",
}
SLEEPING = b"<!DOCTYPE html><html><head><title>Hibernating Instance</title></head><body>Your instance is hibernating</body></html>"


class FakeServiceNow:
    def __init__(self, instance: str = "example", clock: Callable[[], float] = time.time):
        self.instance, self.clock = instance, clock
        self.secret = {"instanceUrl": f"https://{instance}.service-now.com", "clientId": "test-client", "clientSecret": "test-value"}
        self.tables: dict[str, dict[str, dict[str, str]]] = {
            t: {} for t in ("incident", "sys_user_group", "cmdb_ci_service", "cmdb_ci", "sys_user")}
        self.journal: dict[str, list[tuple[float, str, str, str]]] = {}  # ticket: (when, who, field, text)
        self.zone_hours = 0          # the time zone of the user we sign in as
        self.token_seconds = 1799
        self.tokens: dict[str, float] = {}
        self.hidden: set[str] = set()       # sys_ids an access rule hides
        self.may_read = True                # False: the user lost the role that reads tickets
        self.unreadable: set[str] = set()   # fields the user may not read
        self.veiled: dict[str, set[str]] = {}  # ticket: fields an access rule hides on this one only
        self.unwritable: set[str] = set()   # fields the user may not write
        self.may_write = True
        self.faults: list[str] = []
        self.calls: list[tuple[str, str]] = []            # (method, path) of every API call
        self.patches: list[dict[str, Any]] = []           # what was sent to be written
        self.after_call: list[Callable[[], Any]] = []     # each runs once, after an API call: people keep working
        self._ids = itertools.count(1)

    # what people do in ServiceNow

    def _new(self, table: str, **fields: str) -> str:
        sys_id = f"{next(self._ids):032x}"
        stamp = self._stamp(self.clock())
        self.tables[table][sys_id] = {"sys_id": sys_id, "sys_created_on": stamp, "sys_updated_on": stamp, "sys_mod_count": "0", **fields}
        return sys_id

    def add_group(self, name: str) -> str:
        return self._new("sys_user_group", name=name, active="true")

    def add_service(self, name: str) -> str:
        return self._new("cmdb_ci_service", name=name)

    def add_ci(self, name: str) -> str:
        return self._new("cmdb_ci", name=name)

    def add_ticket(self, group: str, short: str, at: float | None = None, **fields: str) -> str:
        number = f"INC{10000 + len(self.tables['incident']) + 1:07d}"
        stamp = {"sys_created_on": self._stamp(at), "sys_updated_on": self._stamp(at)} if at is not None else {}
        return self._new("incident", **{
            "number": number, "short_description": short, "description": "", "priority": "3", "state": "1", "active": "true",
            "assignment_group": group, "cmdb_ci": "", "business_service": "", "assigned_to": "", **stamp, **fields})

    def edit(self, sys_id: str, at: float | None = None, **fields: str) -> None:
        """Closed (7) and canceled (8) tickets become inactive by themselves; resolved ones (6) stay active."""
        row = self.tables["incident"][sys_id]
        row.update(fields, sys_updated_on=self._stamp(self.clock() if at is None else at), sys_mod_count=str(int(row["sys_mod_count"]) + 1))
        if "state" in fields:
            row["active"] = "false" if fields["state"] in ("7", "8") else "true"

    def notes(self, sys_id: str) -> list[str]:
        return [text for _, _, field, text in self.journal.get(sys_id, []) if field == "work_notes"]

    def fail(self, *kinds: str) -> None:
        """For the next API calls, one each: 401, 403, 404, 429, 500, 502, 503, html, redirect, cut-off, timeout (never
        arrived), timeout-after-saving, html-after-saving, one of REFUSALS (for a write), or 'ok'."""
        self.faults += kinds

    # the network

    def request(self, method: str, url: str, headers: dict[str, str] | None = None, body: bytes = b"", timeout: float = 10) -> Reply:
        parts, headers = urlsplit(url), {k.lower(): v for k, v in (headers or {}).items()}
        if parts.scheme != "https" or parts.netloc != f"{self.instance}.service-now.com":
            raise Unreachable("no answer (gaierror)")
        if parts.path == "/oauth_token.do":
            return self._sign_in(method, headers, body)
        self.calls.append((method, parts.path))
        try:
            return self._api(method, parts.path, dict(parse_qsl(parts.query)), headers, body, self.faults.pop(0) if self.faults else "ok")
        finally:
            if self.after_call:
                self.after_call.pop(0)()

    def _sign_in(self, method: str, headers: dict[str, str], body: bytes) -> Reply:
        form = {k: v[0] for k, v in parse_qs(body.decode()).items()}
        if method != "POST" or headers.get("content-type") != "application/x-www-form-urlencoded":
            return self._json(400, {"error": "invalid_request", "error_description": "Missing or invalid parameter"})
        if (form.get("grant_type"), form.get("client_id"), form.get("client_secret")) != (
                "client_credentials", self.secret["clientId"], self.secret["clientSecret"]):
            return self._json(401, {"error": "access_denied", "error_description": "access_denied"})
        token = f"token-{len(self.tokens) + 1}"
        self.tokens[token] = self.clock() + self.token_seconds
        return self._json(200, {"access_token": token, "scope": "useraccount", "token_type": "Bearer", "expires_in": self.token_seconds})

    def _api(self, method: str, path: str, params: dict[str, str], headers: dict[str, str], body: bytes, fault: str) -> Reply:
        if fault == "timeout":
            raise Unreachable("no answer (TimeoutError)", True)
        if fault == "html":
            return Reply(200, {"content-type": "text/html"}, SLEEPING)
        if fault == "redirect":
            return Reply(302, {"location": "/login.do"}, b"")
        if fault == "429":
            return self._json(429, {"error": {"message": "Rate limit exceeded", "detail": "Rate limit of 100 requests per hour for Table API exceeded."},
                                    "status": "failure"}, {"retry-after": "300", "x-ratelimit-limit": "100"})
        token = headers.get("authorization", "").removeprefix("Bearer ")
        if fault == "401" or self.tokens.get(token, 0) <= self.clock():
            self.tokens.pop(token, None)
            return self._error(401, "User Not Authenticated", "Required to provide Auth information")
        if fault == "403":
            return self._error(403, "Insufficient rights to query records", "Fields present in the query do not have permission to be read")
        if fault in ("500", "502", "503"):
            return Reply(int(fault), {"content-type": "text/html"}, b"<html>error</html>")
        match = re.fullmatch(r"/api/now/table/(\w+)(?:/(\w+))?", path)
        if not match or match[1] not in self.tables or fault == "404":
            return self._error(404, "No Record found", "Record doesn't exist or ACL restricts the record retrieval")
        table, sys_id = match[1], match[2]
        if method == "GET" and not sys_id:
            reply = self._list(table, params, path)
            if fault == "cut-off":
                rows = json.loads(reply.body)["result"]
                return self._json(200, {"result": rows[:len(rows) // 2], "status": "failure", "error": {
                    "message": "Transaction cancelled: maximum execution time exceeded", "detail": "Check logs for error trace"}}, reply.headers)
            return reply
        row = self.tables[table].get(sys_id or "")
        if not row or self._hides(table, sys_id):
            return self._error(404, "No Record found", "Record doesn't exist or ACL restricts the record retrieval")
        if method == "GET":
            return self._json(200, {"result": self._show(row, params)})
        if method != "PATCH" or table != "incident":
            return self._error(405, "Method not allowed", "")
        if headers.get("content-type") != "application/json":
            return self._error(415, "Unsupported media type", "")
        sent = json.loads(body)
        self.patches.append(sent)
        if not self.may_write or fault in REFUSALS:
            return self._error(403, "Operation Failed", REFUSALS.get(fault, REFUSALS["403-access-rule"]))
        self._save(row, {k: v for k, v in sent.items() if k not in self.unwritable})
        if fault == "timeout-after-saving":
            raise Unreachable("no answer (TimeoutError)", True)
        if fault == "html-after-saving":
            return Reply(200, {"content-type": "text/html"}, SLEEPING)
        return self._json(200, {"result": self._show(row, params)})

    # the table API

    def _hides(self, table: str, sys_id: str | None) -> bool:
        return sys_id in self.hidden or (table == "incident" and not self.may_read)

    def _save(self, row: dict[str, str], fields: dict[str, str]) -> None:
        for name in JOURNALS & set(fields):
            self.journal.setdefault(row["sys_id"], []).append((self.clock(), "Integration user", name, fields[name]))
        if fields:
            self.edit(row["sys_id"], **{k: v for k, v in fields.items() if k not in JOURNALS})

    def _list(self, table: str, params: dict[str, str], path: str) -> Reply:
        rows = self._query(table, params.get("sysparm_query", ""))
        limit, offset = int(params.get("sysparm_limit", 10000)), int(params.get("sysparm_offset", 0))
        links = []
        for rel, start in (("first", 0), ("prev", offset - limit), ("next", offset + limit)):
            if 0 <= start and (rel != "next" or start < len(rows)) and (rel != "prev" or offset):
                links.append(f'<https://{self.instance}.service-now.com{path}?{urlencode({**params, "sysparm_offset": start})}>;rel="{rel}"')
        page = [r for r in rows[offset:offset + limit] if not self._hides(table, r["sys_id"])]  # the limit counts before access rules
        return self._json(200, {"result": [self._show(r, params) for r in page]}, {"link": ",".join(links), "x-total-count": str(len(rows))})

    def _query(self, table: str, query: str) -> list[dict[str, str]]:
        rows, orders = list(self.tables[table].values()), []
        for part in filter(None, query.split("^")):
            order = re.fullmatch(r"ORDERBY(DESC)?(\w+)", part)
            if order:
                orders.append((order[2], bool(order[1])))
                continue
            match = re.fullmatch(r"(\w+?)(RELATIVEGT|LIKE|IN|>=|=)(.*)", part)
            if not match or not any(match[1] in r for r in rows):
                continue  # what it does not understand it ignores
            rows = [r for r in rows if self._holds(r.get(match[1], ""), match[2], match[3])]
        for name, down in reversed(orders):
            rows.sort(key=lambda r: r.get(name, ""), reverse=down)
        return rows

    def _holds(self, have: str, test: str, want: str) -> bool:
        if test == "RELATIVEGT":
            _, unit, ago, count = want.split("@")
            if (unit, ago) != ("minute", "ago"):
                raise ValueError(f"not in this fake: {want}")
            return have > self._stamp(self.clock() - 60 * int(count))
        if test == "IN":
            return have in want.split(",")
        if test == "LIKE":
            return want.lower() in have.lower()
        if test == ">=":  # a date in a query is in the user's time zone
            moment = datetime.strptime(want, FORMAT) - timedelta(hours=self.zone_hours)
            return have >= moment.strftime(FORMAT)
        return have == want

    def _show(self, row: dict[str, str], params: dict[str, str]) -> dict[str, Any]:
        fields = params.get("sysparm_fields", "").split(",") if params.get("sysparm_fields") else [*row, *JOURNALS]
        out: dict[str, Any] = {}
        unreadable = self.unreadable | self.veiled.get(row["sys_id"], set())
        for name in fields:
            if name in JOURNALS:
                shown = "" if name in unreadable else self._journal(row["sys_id"], name)
                pair = {"display_value": shown, "value": ""}
            elif name not in row or name in unreadable:
                continue
            else:
                pair = {"display_value": self._display(name, row[name]), "value": row[name]}
                if name in REFERENCES and row[name] and params.get("sysparm_exclude_reference_link") != "true":
                    pair["link"] = f"https://{self.instance}.service-now.com/api/now/table/{REFERENCES[name]}/{row[name]}"
            kind = params.get("sysparm_display_value", "false")
            out[name] = pair if kind == "all" else pair["display_value"] if kind == "true" else pair["value"]
        return out

    def _display(self, name: str, value: str) -> str:
        if name in DATES:
            return (datetime.strptime(value, FORMAT) + timedelta(hours=self.zone_hours)).strftime(FORMAT)
        if name in REFERENCES:
            return self.tables[REFERENCES[name]].get(value, {}).get("name", "")
        return CHOICES.get(name, {}).get(value, value)

    def _journal(self, sys_id: str, name: str) -> str:
        label = {"work_notes": "Work notes", "comments": "Additional comments"}[name]
        return "".join(f"{self._display('sys_created_on', self._stamp(at))} - {who} ({label})\n{text}\n\n"
                       for at, who, field, text in reversed(self.journal.get(sys_id, [])) if field == name)

    @staticmethod
    def _stamp(at: float) -> str:
        return datetime.fromtimestamp(at, timezone.utc).strftime(FORMAT)

    @staticmethod
    def _json(status: int, data: dict[str, Any], headers: dict[str, str] | None = None) -> Reply:
        return Reply(status, {"content-type": "application/json;charset=UTF-8", **(headers or {})}, json.dumps(data).encode())

    def _error(self, status: int, message: str, detail: str) -> Reply:
        return self._json(status, {"error": {"message": message, "detail": detail}, "status": "failure"})
