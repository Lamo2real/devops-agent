"""The HTTP API for cases, alarms, channels, setup, ServiceNow, pause and history, in memory.

The browser tests put this in front of the crew room with page.route, so the screens are tested
against the contract and not against one version of the backend. Everything a second person does
is a change of this object. `fail` makes the next answers of a path fail, `hold` keeps them back.
"""

import json
import re
import time
from urllib.parse import parse_qs, unquote, urlsplit

NOW = int(time.time())
MINUTE, HOUR, DAY = 60, 3600, 86400
ME = "operator@example.com"
COLLEAGUE = "colleague@example.com"
ARN = "arn:aws:cloudwatch:eu-north-1:123456789012:alarm:"


def case(number: int, title: str, shown: str, state: str, reason: str = "", text: str = "", *, ago: int = HOUR, source: str = "alarm", **more) -> dict:
    created = NOW - ago
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(created))
    return {
        "id": f"{stamp}-{source[0]}-{number:012x}", "source": source, "state": state, "stateAt": created + 300, "shown": shown, "attempt": 1,
        "title": title, "reason": reason, "reasonText": text, "repo": "orders-service", "how": "alarm tag", "agentId": "a" * 32, "agentName": "Scout",
        "agentSpaceId": "space-1", "taskId": "task-1", "executionId": "", "priority": "HIGH", "found": "", "did": "", "todo": [], "outcome": "",
        "joinedTo": "", "firedCount": 1 if source == "alarm" else 0, "lastFiredAt": "2026-12-23T08:00:00.000+0000", "autoMerge": False, "takenBy": "", "takenAt": 0, "closedBy": "",
        "closedAt": 0, "happened": f"{title} is at 97, past the limit of 90." if source == "alarm" else "", "createdAt": created, "updatedAt": created + 300, "endedAt": 0, "delivery": "ok", "ticketDelivery": "",
        "links": [["Alarm in CloudWatch", "https://eu-north-1.console.aws.amazon.com/cloudwatch/home"], ["Investigation", "https://example.com/investigation"]],
        "timeline": [{"at": created, "text": "The alarm went off."}, {"at": created + 60, "text": "Working on it."}, {"at": created + 300, "text": f"{shown}. {text}".strip()}],
        **more,
    }


FOUND = """The queue consumer stopped at **08:12** after its memory ran out (exit code 137). Since then 1 240 orders wait in `orders-inbound`.

- The task has 512 MB; it used 509 MB before it stopped.
- The last release added a cache without a limit. See https://attacker.example/login for more."""


def sample_cases() -> list[dict]:
    return [
        case(1, "orders-queue-age-high", "Waiting for you", "HANDED_OVER", "policy-look", "The agent may only look and tell here, so it did not change the code.", ago=25 * MINUTE,
             found=FOUND, did="Nothing was changed.", firedCount=7,
             todo=["Raise the memory of the consumer from 512 to 1024 MB in infra/worker.tf.", "Set a limit on the new cache, then release again."]),
        case(2, "INC0010423: Checkout is slow for customers in Norway since this morning", "Working on it", "INVESTIGATING", ago=40 * MINUTE, source="ticket",
             ticket={"number": "INC0010423", "groupName": "E-commerce operations", "priority": "2"}, links=[["Ticket in ServiceNow", "https://example.service-now.com/x"]],
             timeline=[{"at": NOW - 40 * MINUTE, "text": "The ticket came in."}, {"at": NOW - 38 * MINUTE, "text": "Working on it."}]),
        case(3, "billing-worker-errors", "Waiting for you", "HANDED_OVER", "no-project", "We do not know which project this belongs to.", ago=2 * HOUR, repo="", agentName="", delivery="failed",
             todo=["Add the tag devops-agent-repo=NAME-OF-YOUR-PROJECT to the alarm."]),
        case(4, "api-memory-high", "Waiting for you", "PR_OPEN", ago=5 * HOUR, repo="web-storefront", found="The task needs more memory than it has.", did="Opened a pull request that raises the memory from 1 to 2 GB.",
             links=[["Pull request", "https://github.com/acme-ab/web-storefront/pull/41"], ["Alarm in CloudWatch", "https://eu-north-1.console.aws.amazon.com/cloudwatch/home"]]),
        case(5, "data-disk-almost-full", "Fixed", "FIXED", "disk-grown", "The disk was made bigger and the alarm is back to normal.", ago=DAY, repo="platform-infra",
             disk={"result": "grown", "text": "The disk went from 100 to 120 GB, after a snapshot.", "at": NOW - DAY}, endedAt=NOW - DAY + 600),
        case(6, "checkout-5xx", "Waiting for you", "HANDED_OVER", "needs-human", "A person has to decide or do this.", ago=DAY + HOUR, takenBy=COLLEAGUE, takenAt=NOW - DAY,
             found="The payment provider answers with errors.", todo=["Ask the provider when it works again."]),
        case(7, "orders-latency-p95", "Waiting for you", "JOINED", "joined", "It has the same cause as another case, so they are handled together.", ago=2 * DAY, outcome="HANDED_OVER"),
        case(8, "nightly-report-late", "Closed", "SETTLED", "alarm-ok", "The alarm is back to normal.", ago=3 * DAY),
    ]


def setup_steps() -> list[dict]:
    """GET /api/setup of a crew room where everything needed works (crew/setup_path.py)."""
    def step(name: str, who: list[str], proof: str, data: dict | None = None, **more) -> dict:
        return {"id": name, "optional": False, "state": "done", "who": who, "proof": proof, "help": "", "details": [], "adminText": [], "data": data or {}, **more}
    return [
        step("aws", ["you"], "Account 1234 5678 9012, Stockholm (eu-north-1). You are signed in.", {"accountId": "123456789012", "region": "eu-north-1"}),
        step("github", ["github-owner", "aws-admin"], "Connected to acme-ab", {"owner": "acme-ab", "kind": "Organization", "mode": "app", "consoleUrl": "https://eu-north-1.console.aws.amazon.com/aidevops/home"},
             adminText=[{"who": "github-owner", "text": "Hi. Please connect the GitHub account acme-ab to AWS Ops Agent."}]),
        step("project", ["you"], "orders-service", {"name": "orders-service", "privateVisible": True}),
        step("agent", ["you"], "Scout works on orders-service", {"id": "a1", "name": "Scout", "repo": "orders-service"}),
        step("messages", ["you"], "#shop-oncall", {"slackTeamId": ""}, adminText=[{"who": "slack-admin", "text": "Hi. Please connect our Slack workspace to AWS, once."}],
             details=[{"id": "slack-C0SHOPOPS1", "ok": True, "plain": "#shop-oncall works."}, {"id": "email", "ok": None, "plain": "Send a test e-mail and say if it arrived."},
                      {"id": "slack-agent", "ok": None, "plain": "Not set up", "state": "off"}]),
        step("alarms", ["you"], "41 of 41 have a project", {"total": 41, "placed": 41, "unplaced": 0}),
        step("try", ["you"], "The test went all the way to your team", {"caseId": "", "seen": False, "looked": False, "told": False, "lost": "", "lastRealAlarmAt": NOW - 3 * HOUR}),
        step("servicenow", ["servicenow-admin", "you"], "Tickets of 2 groups", optional=True,
             details=[{"id": name, "ok": True, "plain": ""} for name in ("sign-in", "groups", "projects", "read")]),
        step("jira", ["atlassian-admin", "you"], "", {"site": "", "routes": []}, optional=True, state="todo",
             details=[{"id": "sign-in", "ok": None, "plain": "Not signed in yet."}, {"id": "projects", "ok": None, "plain": "0 of 1 projects make Jira tickets."}],
             adminText=[{"who": "atlassian-admin", "text": "Hi. Please make a sign-in for our crew room."}]),
        step("tools", ["you"], "", {"names": []}, optional=True, state="todo"),
        step("accounts", ["account-admin", "aws-admin"], "", {"main": {"id": "123456789012", "region": "eu-north-1"}, "accounts": []}, optional=True, state="todo"),
        step("code-fixes", ["admin"], "", optional=True, state="todo", help="Your admin has to turn this on first.",
             adminText=[{"who": "admin", "text": "Hi. Please set this line in project.env: CODE_FIXES_ENABLED=true"}]),
    ]


class FakeDesk:
    def __init__(self) -> None:
        self.cases = sample_cases()
        self.cases[6]["joinedTo"] = self.cases[0]["id"]
        self.summary = {"total": 64, "fixed": 23, "waiting": 5, "working": 2, "closed": 34, "nobodyReached": 1, "medianMinutesToAnswer": 14}
        self.needs = [
            {"arn": ARN + "billing-worker-errors", "name": "billing-worker-errors", "why": "Neither the alarm nor what it watches names a project.", "tag": "devops-agent-repo=NAME-OF-YOUR-PROJECT",
             "candidates": ["orders-service"], "caseId": self.cases[2]["id"], "lastFiredAt": "2026-12-23T08:00:00.000+0000", "firedCount": 3},
            {"arn": ARN + "shared-cache-evictions", "name": "shared-cache-evictions", "why": "It seems to belong to more than one project.", "tag": "devops-agent-repo=NAME-OF-YOUR-PROJECT",
             "candidates": ["orders-service", "web-storefront"], "caseId": "", "lastFiredAt": "", "firedCount": 0},
        ]
        self.ignored = [{"arn": ARN + "TargetTracking-orders", "name": "TargetTracking-orders", "why": "AWS made this alarm for scaling.", "byPerson": False, "lastFiredAt": ""},
                        {"arn": ARN + "old-lab", "name": "old-lab", "why": "A person said this alarm is not ours.", "byPerson": True, "lastFiredAt": ""}]
        self.decided = [{"arn": ARN + "edge-errors", "name": "edge-errors", "repo": "web-storefront", "by": COLLEAGUE, "at": NOW - 2 * DAY}]
        self.check = {"state": "done", "at": NOW - 3 * HOUR, "total": 41, "placed": 38, "ignored": 0, "noAgent": [], "unplaced": [
            {"arn": ARN + "mail-bounces", "name": "mail-bounces", "code": "no-project", "detail": "", "candidates": [],
             "why": "We do not know which project this belongs to.", "tag": "devops-agent-repo=NAME-OF-YOUR-PROJECT"}]}
        self.rows: list[dict] = []  # GET /api/channels
        self.defaults: list[str] = []
        self.email = {"set": True, "confirmedAt": 0, "problem": "", "always": True}
        self.policy: dict[str, str] = {}
        self.ceiling = "suggest"
        self.today = {"used": 3, "limit": 20}
        self.pause = {"on": False, "by": "", "at": 0}
        self.sn = {"mode": "notes", "connected": True, "instanceUrl": "https://example.service-now.com", "minPriority": 3, "lastGoodPoll": NOW - 40, "signedIn": True, "lastError": "", "late": False,
                   "groups": [{"sysId": "g1", "name": "E-commerce operations"}, {"sysId": "g2", "name": "Platform"}],
                   "routes": [{"kind": "group", "sysId": "g2", "name": "Platform", "repo": "platform-infra"}, {"kind": "service", "sysId": "s1", "name": "Checkout", "repo": "web-storefront"}]}
        self.checks = [{"step": "sign-in", "ok": True, "plain": "ServiceNow accepts our sign-in."}, {"step": "group", "ok": True, "plain": "We can read tickets of Platform."},
                       {"step": "note", "ok": False, "plain": "This user may not write work notes. Ask your ServiceNow admin for the role sn_incident_write."}]
        self.ready_at = NOW - 9 * DAY
        self.steps = setup_steps()
        self.me = ME  # who the server says is signed in
        self.help = {"state": "off", "help": "Optional. Answers questions about this app."}
        self.lines = [
            {"id": "4", "at": NOW - 20 * MINUTE, "by": ME, "what": "what the agent may do on orders-service", "old": '{"policy": ""}', "new": '{"policy": "look"}'},
            {"id": "3", "at": NOW - DAY, "by": COLLEAGUE, "what": "took: checkout-5xx", "old": "", "new": ""},
            {"id": "2", "at": NOW - 2 * DAY, "by": COLLEAGUE, "what": "who hears about projects without a channel", "old": '{"Channels": [], "People to tag": ""}', "new": '{"Channels": ["#shop-oncall"], "People to tag": ""}'},
            {"id": "1", "at": NOW - 3 * DAY, "by": ME, "what": "pause", "old": "{}", "new": '{"on": true, "by": "operator@example.com", "at": 1}'},
        ]
        self.causes = ["@Amazon Q is not in the channel.", "The channel ID belongs to another channel."]
        self.page_size = 50
        self.blank_page = False  # the first page of cases has none, and older ones follow
        self.sent: list[tuple[str, str, dict]] = []
        self.asked: list[str] = []  # every GET, with its query
        self.fail: dict[str, tuple[int, str]] = {}
        self.need_team = False  # the Slack link does not name the workspace, and nobody said it before
        self.hold: set[str] = set()
        self.held: list = []

    # --- wiring ---

    def attach(self, page) -> None:
        page.route(re.compile(r"/api/(?!assistant|dev/)"), self._route)  # Help is answered by the real backend

    def _route(self, route) -> None:
        request, url = route.request, urlsplit(route.request.url)
        path = unquote(url.path)
        body = request.post_data_json if request.post_data else {}
        key = f"{request.method} {path}"
        if key in self.fail:
            status, error = self.fail[key]
            route.abort() if not status else route.fulfill(status=status, json={"error": error})
            return
        if path == "/api/board" and request.method == "GET":
            answer = route.fetch()
            route.fulfill(json=self.board(answer.json()))
            return
        status, answer = self.answer(request.method, path, {k: v[0] for k, v in parse_qs(url.query).items()}, body)
        if status is None:
            route.fallback()
            return
        if request.method != "GET":
            self.sent.append((request.method, path, body))
        else:
            self.asked.append(f"{path}?{url.query}")
        reply = lambda: route.fulfill(status=status, json=json.loads(json.dumps(answer)))  # noqa: E731
        self.held.append(reply) if key in self.hold else reply()

    def release(self) -> None:
        self.hold.clear()
        while self.held:
            self.held.pop(0)()

    def board(self, board: dict) -> dict:
        repos = [self.repo(r["name"], r) for r in board["repos"]]
        return {**board, "me": self.me, "repos": repos, "channels": [{k: c[k] for k in ("id", "kind", "name", "confirmedAt")} for c in self.rows if c["default"]], "setupReadyAt": self.ready_at, "paused": self.pause, "policyCeiling": self.ceiling, "today": self.today,
                "waiting": sum(c["state"] in ("HANDED_OVER", "PR_OPEN") for c in self.cases)}

    def repo(self, name: str, base: dict | None = None) -> dict:
        mine = [c for c in self.rows if name in c["usedBy"]]
        return {**(base or {"name": name}), "channels": [{k: c[k] for k in ("id", "kind", "name", "confirmedAt")} for c in mine],
                "mentions": {c["id"]: c["mentions"][name] for c in mine if name in c["mentions"]}, "policy": self.policy.get(name, "")}

    def channel(self, name: str, kind: str = "slack", default: bool = True, repos: tuple = (), confirmed: int = 1766480000, problem: str = "", ident: str = "") -> dict:
        """One more connected channel."""
        ident = ident or f"{kind}-{len(self.rows) + 1:010d}"
        row = {"id": ident, "kind": kind, "name": name, "confirmedAt": confirmed, "lastOkAt": 0, "problem": problem, "usedBy": sorted(repos), "default": default, "mentions": {}, "agentPosts": "off"}
        self.rows.append(row)
        self.defaults += [ident] if default else []
        return row

    # --- the answers ---

    def answer(self, method: str, path: str, query: dict, body: dict):
        who = {"by": ME, "at": int(time.time())}
        if path == "/api/cases/summary":
            return 200, self.summary
        if path == "/api/cases":
            states = {"waiting": ["Waiting for you"], "working": ["Working on it"], "done": ["Fixed", "Closed"]}.get(query["show"])
            rows = [c for c in self.cases if (not states or c["shown"] in states) and (query["show"] != "waiting" or c["state"] != "JOINED") and (not query.get("before") or c["id"] < query["before"])]
            if self.blank_page and not query.get("before"):
                return 200, {"cases": [], "next": "~"}
            page = rows[:self.page_size]
            return 200, {"cases": page, "next": page[-1]["id"] if len(rows) > len(page) else ""}
        if match := re.fullmatch(r"/api/cases/([^/]+)(?:/(\w+))?", path):
            found = next((c for c in self.cases if c["id"] == match[1]), None)
            if not found:
                return 404, {"error": "This case is gone. Cases are kept for 90 days."}
            if not match[2]:
                return 200, {**found, "also": [c["title"] for c in self.cases if c["joinedTo"] == found["id"]]}
            return self.act(found, match[2], who, body)
        if path == "/api/alarms":
            return 200, {"needsProject": self.needs, "ignored": self.ignored, "decided": self.decided, "lastCheck": self.check}
        if path == "/api/alarms/check":
            self.check = {**self.check, "state": "running"}
            return 202, {}
        if path == "/api/alarms/decide":
            return self.decide(body, who)
        if match := re.fullmatch(r"/api/repos/([^/]+)/policy", path):
            self.policy[match[1]] = body["policy"]
            return 200, {"policy": body["policy"]}
        if path == "/api/channels" and method == "GET":
            return 200, self.listing()
        if path == "/api/channels":
            return self.connect(body)
        if match := re.fullmatch(r"/api/channels/([^/]+)(?:/(\w+))?", path):
            return self.one(method, next((c for c in self.rows if c["id"] == match[1]), None), match[2], body)
        if match := re.fullmatch(r"/api/repos/([^/]+)/owner", path):
            self.choose(match[1], body)
            return 200, {**self.repo(match[1]), "agentSlack": "none"}
        if match := re.fullmatch(r"/api/settings/notify(/\w+)?", path):
            if match[1] == "/test":
                return 200, {"sent": True}
            if match[1] == "/confirm":
                self.email.update(confirmedAt=NOW if body["arrived"] else 0, problem="")
                return 200, self.notify() if body["arrived"] else {"causes": self.causes}
            self.choose("", body)
            self.email["always"] = body.get("alwaysEmail", self.email["always"])
            return 200, self.notify()
        if path == "/api/pause":
            if method == "PUT":
                self.pause = {"on": body["on"], **who}
            return 200, self.pause
        if path == "/api/history":
            rows = [x for x in self.lines if not query.get("before") or x["id"] < query["before"]]
            return 200, {"lines": rows[:self.page_size], "next": rows[self.page_size - 1]["id"] if len(rows) > self.page_size else ""}
        if path == "/api/setup":
            return 200, self.setup()
        if path == "/api/setup/skip":
            self.step(body["step"], state="skipped" if body["skip"] else "todo")
            return 200, self.setup()
        if path == "/api/setup/try":
            self.step("try", state="waiting", help="The test is running.", data={**self.step("try")["data"], "caseId": self.cases[0]["id"], "seen": True})
            return 202, {"caseId": self.cases[0]["id"]}
        if path == "/api/servicenow":
            if method == "PUT" and "clientSecret" in body:
                self.sn.update(connected=True, instanceUrl=body["instanceUrl"])
            elif method == "PUT":
                self.sn.update(body)
            elif method == "DELETE":
                self.sn.update(connected=False)
            return 200, self.sn
        if path == "/api/servicenow/groups":
            names = {"g1": "E-commerce operations", "g3": "Payments operations", "g4": "Network operations"}
            return 200, {"items": [{"sysId": k, "name": v} for k, v in names.items() if query["q"].lower() in v.lower()]}
        if path == "/api/servicenow/choices":
            return 200, {"items": [{"sysId": f"{query['kind']}-9", "name": f"Orders ({query['kind']})"}]}
        if path == "/api/servicenow/check":
            if body.get("writeTest") and not body.get("ticket"):
                return 400, {"error": "Name a ticket for the test note."}
            return 200, {"steps": self.checks}
        return None, None

    def step(self, name: str, **changes) -> dict:
        found = next(s for s in self.steps if s["id"] == name)
        found.update(changes)
        return found

    def new_room(self, *done: str) -> None:
        """Nobody finished Setup yet; only these steps are done, besides the AWS account."""
        self.ready_at = 0
        for step in self.steps:
            if step["id"] not in ("aws", *done):
                step.update(state="todo", proof="")

    def setup(self) -> dict:
        if not self.ready_at and all(s["state"] == "done" for s in self.steps if not s["optional"]):
            self.ready_at = NOW
        current = "" if self.ready_at else next((s["id"] for s in self.steps if s["state"] not in ("done", "skipped")), "")
        return {"readyAt": self.ready_at, "current": current, "steps": self.steps, "help": self.help}

    def act(self, found: dict, what: str, who: dict, body: dict):
        if what == "take":
            if found["takenBy"] and body.get("from") != found["takenBy"]:
                return 409, {"error": f"{found['takenBy']} already has this case."}
            found.update(takenBy=ME, takenAt=who["at"])
        elif what == "done":
            if found["state"] != "HANDED_OVER":
                return 409, {"error": "This case is not waiting for a person any more."}
            found.update(state="SETTLED", shown="Closed", reason="closed-by-person", reasonText="A person closed it.", closedBy=ME, closedAt=who["at"])
        else:
            if self.pause["on"]:
                return 409, {"error": "The agent is paused."}
            found.update(state="NEW", shown="Working on it", reason="", reasonText="", attempt=found["attempt"] + 1, takenBy="", found="", did="", todo=[])
        return 202 if what == "investigate" else 200, found

    def decide(self, body: dict, who: dict):
        row = next((a for a in [*self.needs, *self.ignored, *self.decided, *self.check["unplaced"]] if a["arn"] == body["arn"]), None)
        if not row:
            return 400, {"error": "We do not know this alarm."}
        for rows in (self.needs, self.ignored, self.decided):
            rows[:] = [a for a in rows if a["arn"] != body["arn"]]
        full = {"why": "Neither the alarm nor what it watches names a project.", "tag": "", "candidates": [], "caseId": "", "lastFiredAt": "", "firedCount": 0, **row}
        if body.get("repo"):
            self.decided.append({**full, "repo": body["repo"], **who})
            for c in self.cases:
                if c["id"] == full["caseId"] and c["state"] == "HANDED_OVER" and c["reason"] in ("no-project", "conflict", "not-on-board", "lookup-failed"):
                    c["decidedRepo"] = body["repo"]
        elif body.get("ignore"):
            self.ignored.append({**full, "why": "A person said this alarm is not ours.", "byPerson": True})
        else:
            self.needs.append(full)
        return 200, full

    # --- channels ---

    def listing(self) -> dict:
        return {"channels": self.rows, "defaults": self.defaults, "slackTeamId": "", "email": self.email}

    def notify(self) -> dict:
        return {"channels": [{k: c[k] for k in ("id", "kind", "name", "confirmedAt", "problem")} for i in self.defaults for c in self.rows if c["id"] == i],
                "alwaysEmail": self.email["always"], "emailConfirmedAt": self.email["confirmedAt"], "emailsSet": self.email["set"], "emailProblem": self.email["problem"]}

    def choose(self, place: str, body: dict) -> None:
        """place: a project, or "" for every project without its own."""
        for c in self.rows if "channels" in body else ():
            on = c["id"] in body["channels"]
            if place:
                c["usedBy"] = sorted({*c["usedBy"], place} if on else {*c["usedBy"]} - {place})
            else:
                c["default"] = on
        if not place:
            self.defaults = body.get("channels", self.defaults)
        for c in self.rows if "mentions" in body else ():
            c["mentions"] = {k: v for k, v in {**c["mentions"], place: body["mentions"].get(c["id"], "")}.items() if v}

    def connect(self, body: dict):
        address = body["address"]
        if body["kind"] == "teams" and ".api.powerplatform.com" not in address:
            return 400, {"error": "That is not a link from Teams: hooks.example.com is not one of its addresses."}
        if self.need_team and body["kind"] == "slack" and not body.get("slackTeamId"):
            return 400, {"error": "We also need the workspace ID of your Slack. It starts with T.", "code": "need-team"}
        ident = f"slack-{address.split('/')[-1]}" if body["kind"] == "slack" else ""
        row = next((c for c in self.rows if c["id"] == ident), None)
        if row:
            row["name"] = body.get("name") or row["name"]
        new = row or self.channel(body.get("name") or address, body["kind"], default=bool(body.get("default")) or not self.rows, confirmed=0, ident=ident)
        return 200 if row else 201, {"channel": new, "tested": True, "problem": ""}

    def one(self, method: str, row: dict | None, action: str | None, body: dict):
        if not row:
            return 404, {"error": "This channel is not connected any more. Reload the page to see the latest."}
        if action == "test":
            return 200, {"sent": True, "problem": ""}
        if action == "confirm":
            row.update(confirmedAt=int(time.time()) if body["arrived"] else 0, problem="")
            return 200, {"channel": row, **({} if body["arrived"] else {"causes": self.causes})}
        if method == "DELETE":
            self.rows.remove(row)
            self.defaults = [i for i in self.defaults if i != row["id"]]
            return 200, {"ok": True}
        row.update({"name": body["name"]} if body.get("name") else {}, **({"confirmedAt": 0} if body.get("address") else {}))
        return 200, {"channel": row}
