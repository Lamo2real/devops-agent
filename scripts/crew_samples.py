"""Sample projects, alarms and cases for `make crew-dev`, and the desk that moves them on.

Everything is made through cases.py, as the Lambdas do it, so a sample can only be in a state
the product can reach. DevDesk stands in for the desk, the fixer and AWS: it "sends" messages to a
list and takes a new case through its life in seconds.
"""

from __future__ import annotations

import itertools
import os
import threading
import time
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Callable

from devops_agent_lambdas import cases, channels, jira, notify

REGION, ACCOUNT = "eu-north-1", "123456789012"
OPERATOR, COLLEAGUE = "operator@example.com", "colleague@example.com"
GITHUB = "https://github.com/acme-ab"
GAME, SHOP, PLATFORM = "devops-agent-demo-app", "web-storefront", "platform-infra"
MINUTE, HOUR, DAY = 60, 3600, 86400

# name: (project, what CloudWatch says). Without a project: why there is none.
ALARMS = {
    "storefront-checkout-latency": (SHOP, "p95 latency is 2.8 seconds, past the limit of 1.5."),
    "storefront-image-worker-memory": (SHOP, "Memory is at 94 %, past the limit of 85."),
    "storefront-certificate-expiry": (SHOP, "The certificate ends in 12 days, below the limit of 14."),
    "leaderboard-api-timeouts": (GAME, "11 requests timed out in 5 minutes, past the limit of 5."),
    "leaderboard-table-throttles": (GAME, "42 throttled requests in 5 minutes, past the limit of 10."),
    "leaderboard-queue-age": (GAME, "The oldest message is 14 minutes old, past the limit of 10."),
    "platform-node-memory": (PLATFORM, "Memory of the node group is at 91 %, past the limit of 85."),
    "platform-bastion-disk": (PLATFORM, "The disk is 88 % full, past the limit of 80."),
    "platform-nat-port-errors": (PLATFORM, "17 port allocation errors in 5 minutes, past the limit of 0."),
    "legacy-ftp-cpu": ("no-project", "CPU is at 97 %, past the limit of 90."),
    "shared-load-balancer-errors": ("conflict", "31 server errors in 5 minutes, past the limit of 20."),
    "orders-dead-letters": ("orders-service", "3 messages could not be handled, past the limit of 0."),
    "loadtest-queue-depth": ("tag-ignore", "5200 messages wait, past the limit of 1000."),
    "old-office-vpn": ("no-project", "The tunnel is down."),
    "TargetTracking-storefront-web-AlarmHigh": ("aws-managed", "CPU is above the target of 60 %."),
}


def arn_of(name: str) -> str:
    return f"arn:aws:cloudwatch:{REGION}:{ACCOUNT}:alarm:{name}"


def alarm(name: str, at: float) -> dict[str, Any]:
    """An alarm as parse_alarm_event gives it, gone off at this time."""
    return {"name": name, "arn": arn_of(name), "region": REGION, "account": ACCOUNT, "previous": "OK", "reason": ALARMS[name][1],
            "timestamp": datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000+0000"),
            "reason_data": "", "description": "", "metrics": [], "tags": {}}


def sample_alarms() -> list[dict[str, Any]]:
    """What alarms.every() finds."""
    return [{**alarm(name, time.time()), "state": "OK"} for name in list(ALARMS)]


def decide_alarm(alarm: dict[str, Any]) -> SimpleNamespace:
    """projects.decide_alarm(), from the list above and what a person decided."""
    decision = cases.route_of(alarm["arn"]).get("decision") or {}
    repo = decision.get("repo") or ALARMS[alarm["name"]][0]
    answer = SimpleNamespace(verdict="unknown", repo="", how="", code="", detail="", candidates=(), agent=None)
    if decision.get("ignore"):
        repo = "operator-ignore"
    if repo in ("tag-ignore", "aws-managed", "operator-ignore"):
        answer.verdict, answer.code = "ignored", repo
    elif repo == "no-project":
        answer.code, answer.detail = repo, "Neither the alarm nor what it watches has the tag devops-agent-repo."
    elif repo == "conflict":
        answer.code, answer.candidates = repo, (GAME, SHOP)
        answer.detail = f"It could be {GAME} or {SHOP}."
    elif not cases.db().get("REPO", repo):
        answer.code, answer.detail, answer.candidates = "not-on-board", f'The name is "{repo}".', (repo,)
    else:
        answer.verdict, answer.repo, answer.how = "ours", repo, "operator" if decision else "alarm tag"
        answer.agent = agent_on(repo)
        answer.code = "" if answer.agent else "no-agent"
    return answer


def agent_on(repo: str) -> dict[str, Any] | None:
    agent = cases.db().get("AGENT", (cases.db().get("REPO", repo) or {}).get("agent") or "-")
    applied = (agent or {}).get("applied") or {}
    if not applied.get("agentSpaceId"):
        return None
    return {"id": agent["id"], "name": agent["name"], "agentSpaceId": applied["agentSpaceId"], "appUrl": applied.get("operatorAppUrl", "")}


def writes_with_a_model(agent_id: str) -> bool:
    """The agent has a named model: a person merges its fixes, whatever the project allows."""
    return bool(os.environ.get("MODEL_FUNCTION_NAME") and (cases.db().get("AGENT", agent_id) or {}).get("model"))


# --- the desk, the fixer and AWS, in one ---------------------------------------------------------

FINDINGS = {
    "fixed": ("The function runs out of memory when many players save a score at once.",
              "Raised the memory of the function from 256 MB to 512 MB."),
    "pr": ("The function stops after 3 seconds, and the database now needs up to 5.",
           "Prepared a change of the time limit from 3 to 10 seconds."),
    "hand-over": ("The database has no free connections. A report that started at the same time holds 80 of 100.",
                  "Nothing was changed. The agent may not stop a query."),
    "merged": ("Orders wait because the worker handles one message at a time.",
               "Raised the number of workers from 1 to 4."),
}
STEPS = {"hand-over": ["Ask the owner of the report if it can be stopped.", "Move the report to the read replica."]}


class DevDesk:
    """Runs the jobs of cases. A case it starts gets a list of steps, one every `pace` seconds."""

    def __init__(self, deps: dict[str, Any], pace: float = 3) -> None:
        self.deps, self.pace = deps, pace
        self.messages: list[dict[str, Any]] = []
        self.wanted: dict[str, str] = {}      # case: how it should end
        self.plans: dict[str, tuple[float, list[Callable[[int], str]]]] = {}  # case: (next step at, steps)
        self.turns = {"alarm": itertools.cycle(("fixed", "pr", "hand-over", "no-project")),
                      "ticket": itertools.cycle(("merged", "hand-over", "no-project"))}
        self.numbers = itertools.count(10101)
        self.tasks = itertools.count(1)
        self.polled = 0.0  # when ServiceNow was "read" last
        self.lock = threading.RLock()

    def run(self) -> None:
        while True:
            try:
                self.tick(time.time())
            except Exception as exc:  # noqa: BLE001 - the demo goes on
                print(f"crew-dev desk: {type(exc).__name__}: {exc}", flush=True)
            time.sleep(0.3)

    def tick(self, now: float) -> None:
        with self.lock:
            if now >= self.polled + MINUTE:
                self.polled = now
                cases.db().transact([{"update": ("SETTING", "poll"), "set": {"lastGoodPoll": int(now), "lastError": ""}}])
            for job in cases.due_jobs(now):
                claimed = cases.claim_job(job["sk"], 60, now)
                if claimed:
                    self.do(claimed, int(now))
            for case_id, (due, steps) in list(self.plans.items()):
                if due > now:
                    continue
                answer = steps.pop(0)(int(now))
                if steps and answer in ("moved", "said"):
                    self.plans[case_id] = (now + self.pace, steps)
                else:  # done, or a person did something else with it
                    del self.plans[case_id]

    def do(self, job: dict[str, Any], now: int) -> None:
        case = cases.get(job["caseId"]) if job["caseId"] else None
        if job["kind"] == "start":
            if case and case["state"] == cases.NEW and case["attempt"] == job["attempt"]:
                self.start(case, now)
            cases.finish_job(job)
        elif job["kind"] == "follow":
            cases.follow(job["caseId"], now)
            cases.finish_job(job)
        elif cases.outdated(job, case):
            cases.finish_job(job)
        elif job["target"] == notify.NOBODY:
            cases.gave_up(job, "", now)
        else:
            if job["target"] == notify.JIRA:  # the real module, against the pretend site
                try:
                    if not jira.write(case, job["note"]):
                        cases.finish_job(job)
                        return
                except notify.NotYet as exc:
                    cases.postpone_job(job, exc.seconds, now)
                    return
                except notify.NotDelivered as exc:
                    cases.gave_up(job, str(exc), now)
                    return
            self.messages = [*self.messages, message(case, job, now)][-100:]
            cases.sent(job, now)

    def start(self, case: dict[str, Any], now: int) -> None:
        ends = self.wanted.pop(case["sk"], "") or ("hand-over" if case["source"] == "alarm" else "merged")
        if cases.paused():
            cases.hand_over(case["sk"], "paused", now=now)
            return
        if case.get("test"):  # Setup, "Try it"
            agent, attempt = agent_on(case["repo"]), case["attempt"]
            if not agent:
                cases.hand_over(case["sk"], "test-no-agent", now=now)
                return
            begin(case["sk"], case["repo"], agent, next(self.tasks), now, how="operator")
            self.plans[case["sk"]] = (now + self.pace, [lambda now: cases.hand_over(
                case["sk"], "test-done", found=f"I can read {case['repo']}. This was a test, and nothing is wrong.", attempt=attempt, now=now)])
            return
        if case["source"] == "alarm":
            found = decide_alarm(case["alarm"])
        elif ends == "no-project":
            found = SimpleNamespace(verdict="unknown", repo="", how="", code="no-project", agent=None,
                                    detail="Its assignment group, service and configuration item are not linked to a project.")
        else:
            repo = working_project()
            found = SimpleNamespace(verdict="ours", repo=repo, how="assignment group", code="", detail="", agent=agent_on(repo))
        if found.verdict == "ignored":
            cases.move(case["sk"], (cases.NEW,), cases.IGNORED, reason=found.code, now=now)
        elif not found.agent:
            code = found.code or "no-agent"
            if case["source"] == "alarm":
                todo = ["Start an agent for this project in the crew room."] if code == "no-agent" else [
                    'Add the tag devops-agent-repo=NAME-OF-YOUR-PROJECT to the alarm, or say in the crew room whose it is.']
                cases.unplaced(case["sk"], code, todo=todo, detail=found.detail, repo=found.repo, now=now)
            else:
                cases.hand_over(case["sk"], code, detail=found.detail, todo=["Say in the crew room which project these tickets belong to."], now=now)
        else:
            begin(case["sk"], found.repo, found.agent, next(self.tasks), now, how=found.how)
            self.plans[case["sk"]] = (now + self.pace, life(case["sk"], case["attempt"], found.repo, ends,
                                                                 by_person=writes_with_a_model(found.agent["id"])))

    def send_test(self, source: str, ends: str = "") -> str:
        """A new alarm or ticket. Returns the id of its case."""
        known = ("fixed", "pr", "hand-over", "no-project") if source == "alarm" else ("merged", "hand-over", "no-project")
        if ends and ends not in known:
            raise ValueError(f"ends: {', '.join(known)}")
        ends, now, number = ends or next(self.turns[source]), time.time(), next(self.numbers)
        with self.lock:  # before the desk sees the job, it has to know how the case should end
            if source == "ticket":
                case, _ = cases.open_ticket(ticket(number, "Orders are slow since this morning", now))
            else:
                name = f"test-alarm-{number}"
                ALARMS[name] = ("no-project" if ends == "no-project" else working_project(), "This is a test alarm from crew-dev.")
                case, _ = cases.open_alarm(alarm(name, now), 60)
            self.wanted[case["sk"]] = ends
        return case["sk"]


def working_project() -> str:
    """A project with an agent at work, or else one that has none."""
    repos = [r["sk"] for r in cases.db().query("REPO")]
    return next((r for r in repos if agent_on(r)), repos[0] if repos else "orders-service")


def message(case: dict[str, Any] | None, job: dict[str, Any], now: int) -> dict[str, Any]:
    note = job["note"]
    return {"at": now, "to": job["target"], "title": notify.heading(note), "about": (case or {}).get("title", ""),
            "text": note["headline"], "parts": [[head, note[part]] for part, head in notify.PARTS if note[part]],
            "links": notify.links_of(case or {}, note)}


def ticket(number: int, short: str, at: float, **more: Any) -> dict[str, Any]:
    stamp = datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    sys_id = f"{number:032x}"
    return {"sysId": sys_id, "number": f"INC{number:07d}", "instance": "example", "short": short, "priority": "2", "active": True,
            "url": f"https://example.service-now.com/nav_to.do?uri=incident.do%3Fsys_id%3D{sys_id}", "groupId": "a1" * 16,
            "groupName": "Web shop operations", "ciId": "", "serviceId": "", "createdOn": stamp, "updatedOn": stamp, **more}


def begin(case_id: str, repo: str, agent: dict[str, Any], number: int, now: int, how: str = "alarm tag") -> str:
    fields = {"repo": repo, "how": how, "agentId": agent["id"], "agentName": agent["name"], "agentSpaceId": agent["agentSpaceId"],
              "links": {"repo": f"{GITHUB}/{repo}", "investigation": agent["appUrl"]}}
    cases.update(case_id, fields, now=now)
    task = {"taskId": f"task-{number}", "executionId": f"exec-{number}"}
    case = cases.get(case_id)
    return cases.move(case_id, (cases.NEW,), cases.INVESTIGATING, {**task, "priority": "HIGH"},
                      notify.note("working", notify.WORKING, f"{agent['name']} is looking into it.", waiting="You hear from us when it is done."),
                      attempt=case["attempt"], also=[cases.incident_op(case, task, now)], now=now)


def life(case_id: str, attempt: int, repo: str, ends: str, by_person: bool = False) -> list[Callable[[int], str]]:
    """The steps after the investigation started, each given the time."""
    found, did = FINDINGS.get(ends, FINDINGS["hand-over"])
    if ends not in ("fixed", "pr", "merged"):
        return [lambda now: cases.hand_over(case_id, "needs-human", found=found, did=did, todo=STEPS["hand-over"], attempt=attempt,
                                            late=True, key=f"{case_id}-{attempt}", now=now)]
    steps = [lambda now: fix_ready(case_id, repo, found, did, 40 + attempt, now, auto=ends == "fixed" and not by_person, attempt=attempt)]
    if ends != "pr":
        steps.append(lambda now: cases.move(case_id, (cases.PR_OPEN,), cases.MERGED, {"mergedAt": now}, attempt=attempt, now=now))
    if ends == "fixed":
        steps.append(lambda now: cases.alarm_ok(cases.get(case_id)["alarm"]["arn"], now, case_id, now=now))
    if ends == "merged":
        steps.append(lambda now: cases.hand_over(case_id, "check-ticket", attempt=attempt, now=now))
    return steps


def fix_ready(case_id: str, repo: str, found: str, did: str, number: int, now: int, auto: bool = False,
              attempt: int | None = None) -> str:
    note = notify.note("pr-auto", notify.WORKING, "A fix is on its way. It goes live when its checks pass.", found=found, did=did) if auto \
        else notify.note("pr", notify.PR_READY, "There is a fix. Please check it.", found=found, did=did, todo=["Read the pull request and merge it."])
    return cases.move(case_id, (cases.INVESTIGATING, cases.HANDED_OVER), cases.PR_OPEN, {
        "found": found, "did": did, "autoMerge": auto, "links": {"pr": f"{GITHUB}/{repo}/pull/{number}"}}, note, attempt=attempt, now=now)


# --- what is there from the start ----------------------------------------------------------------

def fill(deps: dict[str, Any]) -> None:
    """Three projects with agents, their channels, and a case for every way one can go."""
    from devops_agent_lambdas.crew import app

    crew, store, delay = deps["crew"], deps["store"], deps["devops"].delay
    deps["devops"].delay = 0  # not while nobody watches
    known, now_ms = app.skills(), deps["now_ms"]()
    for number, (repo, name) in enumerate(((GAME, "Pixel"), (SHOP, "Penny"), (PLATFORM, "Atlas"))):
        agent = {"id": f"{number + 1:032x}", "name": name, "skills": sorted(k for k, s in known.items() if s["recommended"]),
                 "orders": "", "codeReview": True, "repos": [repo], "status": "draft", "error": "", "createdAt": now_ms + number,
                 "createdBy": OPERATOR, "applying": 0, "chatting": 0, "revision": 1}
        store.put("REPO", repo, {**app.read_github(lambda r, repo=repo: r.get_repo(repo))[1], "owner": "acme-ab",
                                 "importedAt": now_ms + number, "importedBy": OPERATOR, "agent": agent["id"]})
        store.put("AGENT", agent["id"], agent)
        crew.apply(agent, {r["name"]: r for r in store.list("REPO")}, known)
    deps["devops"].delay = delay

    now = int(time.time())
    long_ago = now - 20 * DAY
    for channel, name in (("C0SHOPOPS1", "#shop-oncall"), ("C0OPSTEAM1", "#platform")):
        cases.db().transact([{"put": {
            "pk": "CHANNEL", "sk": channels.slack_id(channel), "kind": "slack", "name": name, "slackChannel": channel, "teamId": "T0DEVTEAM1",
            "confirmedAt": long_ago, "setAt": long_ago * 1000, "testedAt": long_ago * 1000, "addedAt": long_ago, "addedBy": OPERATOR,
            "lastOkAt": now - 3600, "problem": "", "problemAt": 0}}, cases.log_op(OPERATOR, f"connected {name} in Slack", "", "", now=long_ago)])
    cases.save("REPO", SHOP, {"channels": [channels.slack_id("C0SHOPOPS1")], "mentions": {}}, OPERATOR, f"who hears about {SHOP}", now=long_ago)
    cases.save("SETTING", "notify", {"channels": [channels.slack_id("C0OPSTEAM1")], "mentions": {}, "emailConfirmedAt": long_ago},
               OPERATOR, "who hears about projects without a channel", now=long_ago + 60)
    cases.save("SETTING", "setup", {"triedAt": long_ago, "readyAt": long_ago}, OPERATOR, "finished Setup", now=long_ago + 120)
    cases.save("REPO", PLATFORM, {"policy": "look"}, COLLEAGUE, f"what the agent may do in {PLATFORM}", now=now - 9 * DAY)
    Samples(deps, now).all()


class Samples:
    def __init__(self, deps: dict[str, Any], now: int) -> None:
        self.desk, self.now, self.numbers = DevDesk(deps), now, itertools.count(1)

    def play(self, at: int) -> None:
        """Do every job there is, as the desk would have at that time. Start jobs are played by hand."""
        for turn in range(5):
            jobs = [j for j in cases.db().query("JOB") if j["kind"] != "start"]
            for job in sorted(jobs, key=lambda j: j["order"]):
                self.desk.do(cases.claim_job(job["sk"], 60, max(at, job["dueAt"])), at)

    def alarm(self, name: str, ago: int) -> tuple[str, int]:
        at = self.now - ago
        case, _ = cases.open_alarm(alarm(name, at), 60, now=at)
        self._no_start(case)
        return case["sk"], at

    def ticket(self, number: int, short: str, ago: int, **more: Any) -> tuple[str, int]:
        at = self.now - ago
        case, _ = cases.open_ticket(ticket(number, short, at, **more), now=at)
        self._no_start(case)
        return case["sk"], at

    def _no_start(self, case: dict[str, Any]) -> None:
        cases.db().transact([{"delete": ("JOB", f"{case['sk']}#1#start#desk")}])

    def begin(self, case_id: str, repo: str, at: int, how: str = "alarm tag") -> None:
        begin(case_id, repo, agent_on(repo), next(self.numbers) + 900, at, how)
        self.play(at + 5)

    def all(self) -> None:
        """Oldest first."""
        c, at = self.alarm("platform-bastion-disk", 6 * DAY)
        self.begin(c, PLATFORM, at + 20)
        grown = "The disk was made bigger, from 50 to 75 GB. A snapshot was made first."
        cases.say(c, notify.note("disk", notify.UPDATE, grown), {"disk": {"result": "grown", "text": grown, "at": at + 200}}, now=at + 200)
        cases.move(c, (cases.INVESTIGATING,), cases.FIXED, {"found": "Old container images filled the disk.", "did": grown},
                   notify.note("fixed", notify.FIXED, cases.REASONS["disk-grown"], did=grown), reason="disk-grown", now=at + 9 * MINUTE)
        self.play(at + 9 * MINUTE)

        c, at = self.alarm("leaderboard-queue-age", 4 * DAY)
        self.begin(c, GAME, at + 25)
        fix_ready(c, GAME, FINDINGS["merged"][0], FINDINGS["merged"][1], 37, at + 8 * MINUTE)
        self.play(at + 8 * MINUTE)
        cases.move(c, (cases.PR_OPEN,), cases.MERGED, {"mergedAt": at + 50 * MINUTE}, now=at + 50 * MINUTE)
        cases.alarm_ok(arn_of("leaderboard-queue-age"), at + 58 * MINUTE, now=at + 58 * MINUTE)
        self.play(at + 58 * MINUTE)

        c, at = self.ticket(10031, "Images on the product page do not load", 3 * DAY)
        self.begin(c, SHOP, at + 40, "assignment group")
        cases.hand_over(c, "no-findings", found="The image service answered normally in the last 6 hours.", now=at + 12 * MINUTE,
                        todo=["Ask the person who opened the ticket which page and which time."])
        self.play(at + 12 * MINUTE)
        cases.open_ticket(ticket(10031, "Images on the product page do not load", at, active=False,
                                 updatedOn=datetime.fromtimestamp(at + 5 * HOUR, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")), now=at + 5 * HOUR)

        c, at = self.alarm("leaderboard-api-timeouts", 2 * DAY)
        self.begin(c, GAME, at + 20)
        cases.hand_over(c, "no-findings", todo=["Look at the requests between 02:00 and 02:10."], now=at + 14 * MINUTE)
        self.play(at + 14 * MINUTE)
        cases.alarm_ok(arn_of("leaderboard-api-timeouts"), at + 22 * MINUTE, now=at + 22 * MINUTE)
        self.play(at + 22 * MINUTE)

        c, at = self.alarm("loadtest-queue-depth", 30 * HOUR)
        cases.move(c, (cases.NEW,), cases.IGNORED, reason="tag-ignore", now=at + 5)
        cases.ignore_alarm(alarm("TargetTracking-storefront-web-AlarmHigh", self.now - 26 * HOUR), "aws-managed", now=self.now - 26 * HOUR)

        c, at = self.alarm("old-office-vpn", 25 * HOUR)
        cases.unplaced(c, "no-project", todo=["Say in the crew room whose it is."], now=at + 10)
        self.play(at + 15)
        cases.decide(arn_of("old-office-vpn"), COLLEAGUE, ignore=True, now=at + 2 * HOUR)

        c, at = self.alarm("storefront-certificate-expiry", 7 * HOUR)
        self.begin(c, SHOP, at + 20)
        cases.hand_over(c, "needs-human", found="The certificate renews by e-mail, and nobody answered the e-mail.",
                        did="Nothing was changed. Only the owner of the domain can approve it.",
                        todo=["Approve the certificate in the e-mail to the owner of the domain.", "Later: switch it to approval by DNS."], now=at + 6 * MINUTE)
        self.play(at + 6 * MINUTE)
        cases.take(c, COLLEAGUE, now=at + 15 * MINUTE)

        c, at = self.alarm("platform-nat-port-errors", 5 * HOUR)
        self.begin(c, PLATFORM, at + 20)
        cases.hand_over(c, "policy-look", found="All nodes share one address for outgoing calls, and it has no free ports left.", did="Nothing was changed.",
                        todo=["Add a second address to the NAT gateway (secondary_allocation_ids).", "Or set the project to 'Suggest a fix' in the crew room."],
                        now=at + 11 * MINUTE)
        self.play(at + 11 * MINUTE)

        c, at = self.alarm("shared-load-balancer-errors", 4 * HOUR)
        cases.unplaced(c, "conflict", detail=f"It could be {GAME} or {SHOP}.", todo=["Say in the crew room whose it is."], now=at + 10)
        self.play(at + 15)

        c, at = self.ticket(10040, "Printer on the third floor is offline", 3 * HOUR, groupId="c3" * 16, groupName="Service desk")
        cases.hand_over(c, "no-project", detail="Its assignment group, service and configuration item are not linked to a project.",
                        todo=["Say in the crew room which project these tickets belong to."], now=at + 30)
        self.play(at + 35)

        slow, at = self.alarm("storefront-checkout-latency", 2 * HOUR)
        self.begin(slow, SHOP, at + 20)
        for minutes in (12, 24, 31, 45, 52, 70):
            cases.open_alarm(alarm("storefront-checkout-latency", at + minutes * MINUTE), 60, now=at + minutes * MINUTE)
        cases.hand_over(slow, "needs-human", found=FINDINGS["hand-over"][0], did=FINDINGS["hand-over"][1], todo=STEPS["hand-over"], now=at + 75 * MINUTE)
        self.play(at + 75 * MINUTE)
        c, at = self.ticket(10042, "Checkout is slow for some customers", 100 * MINUTE)
        cases.join(c, slow, now=at + 40)
        self.play(at + 45)

        c, at = self.ticket(10044, "Scores are missing on the leaderboard", 90 * MINUTE)
        self.begin(c, GAME, at + 40, "service")
        fix_ready(c, GAME, FINDINGS["merged"][0], FINDINGS["merged"][1], 40, at + 10 * MINUTE)
        self.play(at + 10 * MINUTE)
        cases.move(c, (cases.PR_OPEN,), cases.MERGED, {"mergedAt": at + 35 * MINUTE}, now=at + 35 * MINUTE)
        cases.hand_over(c, "check-ticket", now=at + 35 * MINUTE + 5)
        self.play(at + 36 * MINUTE)

        c, at = self.alarm("legacy-ftp-cpu", 55 * MINUTE)
        cases.unplaced(c, "no-project", detail="Neither the alarm nor what it watches has the tag devops-agent-repo.", now=at + 10,
                       todo=['Add the tag devops-agent-repo=NAME-OF-YOUR-PROJECT to the alarm, or say in the crew room whose it is.'])
        self.nobody(at + 15)

        c, at = self.alarm("leaderboard-table-throttles", 40 * MINUTE)
        self.begin(c, GAME, at + 20)
        fix_ready(c, GAME, "The table allows 5 writes a second, and a tournament needs about 40.",
                  "Prepared a change of the write capacity from 5 to 50.", 41, at + 9 * MINUTE)
        self.play(at + 9 * MINUTE)

        c, at = self.alarm("storefront-image-worker-memory", 25 * MINUTE)
        self.begin(c, SHOP, at + 20)
        fix_ready(c, SHOP, "The worker loads whole images into memory.", "Raised the memory of the worker from 512 MB to 1 GB.", 88, at + 8 * MINUTE, auto=True)
        self.play(at + 8 * MINUTE)
        cases.move(c, (cases.PR_OPEN,), cases.MERGED, {"mergedAt": at + 14 * MINUTE}, now=at + 14 * MINUTE)

        c, at = self.alarm("platform-node-memory", 6 * MINUTE)
        self.begin(c, PLATFORM, at + 20)

    def nobody(self, at: int) -> None:
        """Every channel refuses the messages that wait now."""
        for job in [j for j in cases.db().query("JOB") if j["kind"] == "say"]:
            cases.gave_up(cases.claim_job(job["sk"], 60, max(at, job["dueAt"])), "the channel does not exist any more", at)
