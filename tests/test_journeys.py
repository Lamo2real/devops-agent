"""Whole journeys through the real handlers: the alarm router, the desk, the fixer, the disk fix and the
crew room, on one table in memory. Only AWS, GitHub, ServiceNow and the clock are pretended.

What people hear is what SNS was asked to send, so a message counts once for every channel it reached."""

import json
import time
from datetime import datetime, timezone

import pytest
from botocore.exceptions import ClientError

import test_disk_remediation as disk
from devops_agent_lambdas import alarm_trigger, alarms, cases, desk, fixer, projects, servicenow, slack
from devops_agent_lambdas import disk_remediation as dr
from fake_servicenow import FakeServiceNow
from memory_db import Crash, db  # noqa: F401
from test_disk_remediation import aws  # noqa: F401
from test_fixer import DISK_TF, SUMMARY, proposal
from test_github_app import FakeGitHub
from test_incidents import before_cases

NOW = 1_796_904_000  # 2026-12-10T12:00:00Z
MINUTE, HOUR = 60, 3600
REPO = "orders-service"
PREFIX = "arn:aws:cloudwatch:eu-north-1:123456789012:alarm:"
DEFAULT, OWN = "C0DEFAULT1", "C0ORDERS01"
PERSON = "operator@example.com"
ACT = ":warning: Not fixed yet: you need to act"
BY_HAND = proposal(verdict="NEEDS_HUMAN", reason="A report holds all connections.", files=[], todo=["Stop the report."])


def refused(code, call):
    return ClientError({"Error": {"Code": code, "Message": "no"}}, call)


class GitHub(FakeGitHub):
    """One repository whose pull request a person can merge, close and open again."""

    merged_at, closed = None, False

    def __call__(self, method, url, token, body=None):
        if method == "GET" and url.endswith("/pulls/7"):
            self.calls.append((method, url, body))
            return {**self.pulls[0], "state": "closed" if self.merged_at or self.closed else "open", "merged": bool(self.merged_at),
                    "merged_at": self.merged_at, "auto_merge": None}
        return super().__call__(method, url, token, body)


class World:
    """AWS as our Lambdas see it, the people, and the clock."""

    def __init__(self, memory):
        self.db, self.now, self.states, self.tags = memory, NOW, {}, {}
        self.tasks, self.answers, self.published, self.broken = [], [], [], set()
        self.busy = False  # AWS starts no investigation
        self.github, self.snow = GitHub({"terraform/disk.tf": DISK_TF}), FakeServiceNow(clock=lambda: self.now)

    # CloudWatch
    def describe_alarms(self, AlarmNames=None, **_):
        return {"MetricAlarms": [{"AlarmName": n, "AlarmArn": PREFIX + n, "StateValue": self.states[n]}
                                 for n in (AlarmNames or self.states) if n in self.states]}

    def list_tags_for_resource(self, ResourceARN):
        return {"Tags": [{"Key": k, "Value": v} for k, v in self.tags.get(ResourceARN[len(PREFIX):], {}).items()]}

    # AWS Ops Agent
    def create_backlog_task(self, **request):
        if self.busy:
            raise refused("ThrottlingException", "CreateBacklogTask")
        for task in self.tasks:
            if task["clientToken"] == request["clientToken"]:
                return {"task": task}
        number = len(self.tasks) + 1
        self.tasks.append({**request, "taskId": f"task-{number}", "executionId": f"exec-{number}", "status": "IN_PROGRESS",
                           "createdAt": datetime.fromtimestamp(self.now, timezone.utc)})
        return {"task": self.tasks[-1]}

    def get_backlog_task(self, agentSpaceId, taskId):
        return {"task": next(t for t in self.tasks if t["taskId"] == taskId and t["agentSpaceId"] == agentSpaceId)}

    def get_paginator(self, _):
        return self

    def paginate(self, agentSpaceId, filter, **_):  # noqa: A002 - the name in the API
        return [{"tasks": [t for t in self.tasks if t["agentSpaceId"] == agentSpaceId and t["createdAt"] >= filter["createdAfter"]]}]

    def list_journal_records(self, **_):
        return {"records": [{"recordId": "r-1", "content": {"markdown": SUMMARY}}]}

    def create_chat(self, **_):
        return {"executionId": "chat-1"}

    def send_message(self, **_):
        text = self.answers[0] if self.answers else proposal()
        return {"events": [{"contentBlockStart": {"index": 0, "type": "text"}},
                           {"contentBlockDelta": {"index": 0, "delta": {"textDelta": {"text": text}}}},
                           {"contentBlockStop": {"index": 0}}]}

    # tags of resources, secrets, SNS
    def get_resources(self, **_):
        return {"ResourceTagMappingList": []}

    def get_secret_value(self, SecretId):
        return {"SecretString": json.dumps(self.snow.secret if "servicenow" in SecretId else {"token": "github_pat_x"})}

    def publish(self, TopicArn, Message, Subject=""):
        place = TopicArn.rsplit("slack-", 1)[-1] if "slack-" in TopicArn else "email"
        if place in self.broken:
            raise refused("NotFound", "Publish")
        said = Subject if place == "email" else json.loads(Message)["content"]["title"]
        self.published.append((place, said, Message))

    # what happens in the world
    def fire(self, name="symptom-orders-disk", repo=REPO, times=1, **detail):
        """The alarm goes off, and AWS sends the event so many times."""
        self.states[name] = "ALARM"
        if repo:
            self.tags[name] = {"devops-agent-repo": repo}
        event = {"source": "aws.cloudwatch", "detail-type": "CloudWatch Alarm State Change", "region": "eu-north-1", "account": "123456789012",
                 "resources": [PREFIX + name], "detail": {"alarmName": name, "previousState": {"value": "OK"}, "state": {
                     "value": "ALARM", "reason": "Threshold Crossed", "timestamp": self.stamp()}, "configuration": {"metrics": []}, **detail}}
        for _ in range(times):
            alarm_trigger.handler(event)
        return cases.route_of(PREFIX + name).get("caseId")

    def stamp(self):
        return datetime.fromtimestamp(self.now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000+0000")

    def ok(self, name="symptom-orders-disk"):
        self.states[name] = "OK"
        return fixer.handler({"source": "aws.cloudwatch", "detail-type": "CloudWatch Alarm State Change", "resources": [PREFIX + name],
                              "detail": {"alarmName": name, "state": {"value": "OK", "timestamp": self.stamp()}}})

    def minutes(self, count=1):
        """The desk's run of every minute. How many of them raised the errors alarm."""
        failed = 0
        for _ in range(count):
            try:
                desk.handler({"detail-type": "Scheduled Event"})
            except desk.DeskFailed:
                failed += 1
            self.now += MINUTE
        return failed

    def ends(self, number=1, status="Completed"):
        """The investigation ends, and AWS sends the event."""
        task = self.tasks[number - 1]
        task.update(status={"Completed": "COMPLETED", "Failed": "FAILED", "Cancelled": "CANCELED"}[status], updatedAt=datetime.fromtimestamp(self.now, timezone.utc))
        return self.event_of(number, status)

    def event_of(self, number=1, status="Completed"):
        task = self.tasks[number - 1]
        return fixer.handler({"source": "aws.aidevops", "detail-type": f"Investigation {status}", "detail": {"metadata": {
            "agent_space_id": task["agentSpaceId"], "task_id": task["taskId"], "execution_id": task["executionId"]},
            "data": {"summary_record_id": "r-1"}}})

    def sweep(self):
        return fixer.handler({"source": "aws.events", "detail-type": "Scheduled Event"})

    def merge(self):
        self.github.merged_at = datetime.fromtimestamp(self.now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def heard(self, place=DEFAULT):
        """The first words of every message this channel got, without the project."""
        return [said.split(" - ")[0] for where, said, _ in self.published if where == place]

    def read(self, words, place=DEFAULT):
        """The messages with these words that this channel got."""
        return [message for where, _, message in self.published if where == place and words in message]

    def case(self, name="symptom-orders-disk"):
        return cases.get(cases.route_of(PREFIX + name)["caseId"])


@pytest.fixture
def world(db, monkeypatch):  # noqa: F811
    w = World(db)
    for key, value in {
        "AGENT_SPACE_ID": "space-main", "ASSOCIATION_ID": "assoc-main", "ALARM_NAME_PREFIXES": "symptom-", "GITHUB_OWNER": "acme-ab",
        "AWS_REGION": "eu-north-1", "ACCOUNT_ID": "123456789012", "NAME_PREFIX": "acme-pilot", "CREW_TABLE_NAME": "t",
        "OWN_ALARM_PREFIX": "symptom-acme-pilot-", "GITHUB_SECRET_ARN": "arn:github", "CODE_FIXES_ENABLED": "true", "AUTO_MERGE": "false",
        "ALERT_EMAILS_SET": "true", "ALERTS_TOPIC_ARN": "arn:aws:sns:eu-north-1:123456789012:acme-pilot-alerts",
        "CREW_URL": "https://crew.example.com/", "SERVICENOW_MODE": "off", "DEDUP_WINDOW_MINUTES": "60",
    }.items():
        monkeypatch.setenv(key, value)
    for key in ("MAX_INVESTIGATIONS_PER_DAY", "INVESTIGATION_PRIORITY", "PROJECT_TAG_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(time, "time", lambda: w.now)
    monkeypatch.setattr(cases, "_pause_between", lambda turn: None)
    monkeypatch.setattr(alarm_trigger, "_CLIENT", w)
    monkeypatch.setattr(alarms, "_CLIENT", [w])
    monkeypatch.setattr(projects, "_CLIENTS", {"resourcegroupstaggingapi": w})
    monkeypatch.setattr(slack, "_CLIENTS", {"sns": w, "secretsmanager": w})
    monkeypatch.setattr(fixer, "_CLIENTS", {"devops": w, "chat": w, "secretsmanager": w})
    monkeypatch.setattr(fixer.github_app, "http", w.github)
    monkeypatch.setattr(servicenow, "_SECRETS", [w])
    monkeypatch.setattr(servicenow, "_CLIENT", {})
    real = servicenow.Client
    monkeypatch.setattr(servicenow, "Client", lambda secret, request=w.snow.request: real(secret, request))
    db.items[("REPO", REPO)] = {"pk": "REPO", "sk": REPO, "name": REPO, "agent": "a1"}
    db.items[("AGENT", "a1")] = {"pk": "AGENT", "sk": "a1", "id": "a1", "name": "Pixel", "repos": [REPO], "applied": {
        "agentSpaceId": "space-pixel", "monitorAssociationId": "assoc-pixel", "repos": {REPO: "x"}, "operatorAppUrl": "https://pixel.example.com/"}}
    db.items[("SETTING", "notify")] = {"pk": "SETTING", "sk": "notify", "slackChannel": DEFAULT}
    return w


@pytest.fixture
def tickets(world, monkeypatch):
    """ServiceNow is connected, with one group that belongs to the project."""
    monkeypatch.setenv("SERVICENOW_MODE", "notes")
    world.group = world.snow.add_group("Web shop")
    world.db.items[("SETTING", "servicenow")] = {
        "pk": "SETTING", "sk": "servicenow", "instanceUrl": world.snow.secret["instanceUrl"], "enabledAt": NOW - HOUR, "minPriority": 5,
        "groups": [{"sysId": world.group, "name": "Web shop"}],
        "routes": [{"kind": "group", "sysId": world.group, "name": "Web shop", "repo": REPO}]}
    return world


def only_ticket_case(world):
    (found,) = [c for c in world.db.all("CASE") if c["source"] == "ticket"]
    return found


# --- one alarm ---------------------------------------------------------------------------------

def test_an_alarm_becomes_a_pull_request_is_merged_and_ends_fixed(world):
    world.fire(times=2)
    assert world.minutes(2) == 0
    assert world.heard() == [":mag: We're on it"] and world.case()["state"] == "INVESTIGATING"
    world.now += 10 * MINUTE
    assert world.ends()["status"] == "pr"
    world.minutes()
    assert cases.shown(world.case()) == "Waiting for you"
    assert world.heard() == [":mag: We're on it", ":hammer_and_wrench: Fix ready: please check it"] and len(world.heard("email")) == 1
    message = world.published[-1][2] if world.published[-1][0] == DEFAULT else world.published[-2][2]
    assert "/pull/7" in message and f"https://crew.example.com/#cases/{world.case()['sk']}" in message
    world.merge()
    world.now += 5 * MINUTE
    world.sweep()
    assert world.case()["state"] == "MERGED" and cases.shown(world.case()) == "Working on it"
    assert world.ok()["status"] == "fixed"
    world.minutes(3)
    assert cases.shown(world.case()) == "Fixed" and world.heard()[2:] == [":white_check_mark: Fixed"]
    assert len(world.tasks) == len(world.github.pulls) == 1 and not world.db.jobs() and len(world.heard("email")) == 1


def test_look_and_tell_only_changes_nothing_and_says_what_to_change(world):
    world.db.items[("REPO", REPO)]["policy"] = "look"
    world.fire()
    world.minutes(2)
    world.ends()
    world.minutes()
    case = world.case()
    assert (case["state"], case["reason"]) == ("HANDED_OVER", "policy-look") and case["did"] == "Nothing was changed."
    assert "Makes the disk 4 GB." in case["todo"][0]
    assert world.github.calls == [] and world.heard() == [":mag: We're on it", ACT]


def test_an_unknown_alarm_waits_for_its_project_and_is_then_investigated(world):
    cid = world.fire("api-errors", repo="")
    world.minutes(2)
    case = cases.get(cid)
    assert (case["state"], case["reason"]) == ("HANDED_OVER", "no-project") and not world.tasks
    assert any("devops-agent-repo=NAME-OF-YOUR-PROJECT" in step for step in case["todo"]) and len(world.heard()) == 1
    cases.decide(PREFIX + "api-errors", PERSON, repo=REPO)
    assert cases.restart(cid, PERSON) not in ("open", "other-open")
    world.minutes()
    case = cases.get(cid)
    assert (case["state"], case["repo"], case["how"], case["attempt"]) == ("INVESTIGATING", REPO, "operator", 2)
    world.now += 2 * HOUR
    assert world.fire("api-errors", repo="") == cid  # still the same case, and it knows its project
    world.minutes()
    assert len(world.tasks) == 1 and world.tasks[0]["agentSpaceId"] == "space-pixel"


# --- tickets -----------------------------------------------------------------------------------

def test_a_ticket_is_handed_over_with_one_work_note(tickets):
    world = tickets
    world.answers = [BY_HAND]
    sys_id = world.snow.add_ticket(world.group, "Orders are slow", description="Since this morning.", priority="2")
    world.minutes(4)
    assert only_ticket_case(world)["state"] == "INVESTIGATING" and len(world.tasks) == 1
    (working,) = world.snow.notes(sys_id)
    assert working.startswith("We're on it.")
    world.ends()
    world.event_of()  # AWS sends it twice
    world.minutes(5)
    case = only_ticket_case(world)
    assert case["state"] == "HANDED_OVER" and case["todo"] == ["Stop the report."] and case["ticketDelivery"] == "ok"
    (note, _) = sorted(world.snow.notes(sys_id), key=lambda text: text == working)
    assert note.startswith("Not fixed yet: you need to act.") and "Stop the report." in note
    assert world.heard()[-1] == ACT


@pytest.mark.parametrize("first", ["alarm", "ticket"])
def test_a_ticket_and_an_alarm_about_the_same_thing_get_one_outcome(tickets, first):
    world = tickets
    name = "symptom-orders-5xx"

    def ticket():
        world.sys_id = world.snow.add_ticket(world.group, f"{name} went off", description="Please look.", priority="2")
        world.minutes(3)
    if first == "alarm":
        world.fire(name)
        world.minutes(2)
        ticket()
    else:
        world.states[name] = "OK"  # it exists already, so the ticket can name it
        ticket()
        world.fire(name)
        world.minutes(3)
        # The agent was on the ticket already. The alarm knows more, so it is investigated as well, and the ticket follows it.
        world.ends(2)
        world.minutes(2)
    world.ends(1)
    world.minutes(5)
    assert len(world.tasks) == (1 if first == "alarm" else 2) and len(world.github.pulls) == 1
    states = sorted(c["state"] for c in world.db.all("CASE"))
    assert states == ["JOINED", "PR_OPEN"]
    assert any("/pull/7" in note for note in world.snow.notes(world.sys_id))
    assert world.heard().count(":hammer_and_wrench: Fix ready: please check it") == 1


def test_a_reopened_ticket_goes_to_a_person_once(tickets):
    world = tickets
    world.answers = [BY_HAND]
    sys_id = world.snow.add_ticket(world.group, "Orders are slow", priority="2")
    world.minutes(2)
    world.ends()
    world.minutes(2)
    world.snow.edit(sys_id, state="7")
    world.minutes(2)
    assert cases.shown(only_ticket_case(world)) == "Closed"
    world.now += HOUR
    world.snow.edit(sys_id, state="2")
    world.minutes(5)
    case = only_ticket_case(world)
    assert (case["state"], case["reason"]) == ("HANDED_OVER", "ticket-reopened") and len(world.tasks) == 1
    assert sum("opened again" in message for place, _, message in world.published if place == DEFAULT) == 1


@pytest.mark.parametrize("then", ["merged", "closed", "cancelled", "timed out"])
def test_nobody_is_asked_to_act_on_a_ticket_that_is_closed(tickets, then):
    world = tickets
    sys_id = world.snow.add_ticket(world.group, "Orders are slow", priority="2")
    world.minutes(3)
    if then in ("merged", "closed"):
        world.ends()
        world.minutes(2)
        assert only_ticket_case(world)["state"] == "PR_OPEN"
    before = len(world.published)
    world.snow.edit(sys_id, state="7")
    world.minutes(2)
    if then == "merged":
        world.merge()
    elif then == "closed":
        world.github.closed = True
    elif then == "cancelled":
        world.ends(status="Cancelled")
    else:
        world.now += 2 * HOUR
    for _ in range(4):
        world.sweep()
        world.minutes(15)
    case = only_ticket_case(world)
    assert (case["state"], case["reason"]) == ("SETTLED", "ticket-closed") and len(world.published) == before


# --- the disk ------------------------------------------------------------------------------------

@pytest.mark.parametrize("first", ["disk", "investigation"])
def test_a_disk_that_was_grown_ends_the_case_whoever_is_first(world, aws, monkeypatch, first):  # noqa: F811
    monkeypatch.setattr(dr, "settings", lambda: disk.CFG)
    monkeypatch.setattr(dr, "notify", lambda *a: None)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromtimestamp(world.now, tz)
    monkeypatch.setattr(dr, "datetime", Clock)
    event = disk.with_arn()
    world.states["symptom-orders-disk"], world.tags["symptom-orders-disk"] = "ALARM", {"devops-agent-repo": REPO}
    disk.expect_up_to_decision(aws)
    disk.expect_growing(aws)

    def grow():
        assert dr.handler(event)["action"] == "grown"
    if first == "disk":
        grow()
        alarm_trigger.handler(event)
        world.minutes(2)
        world.ok()
        world.ends()
    else:
        alarm_trigger.handler(event)
        world.minutes(2)
        world.ends()
        grow()
        world.ok()
    world.minutes(3)
    (case,) = world.db.all("CASE")
    assert case["disk"]["result"] == "grown" and "150 GB" in case["disk"]["text"] and len(world.tasks) == 1
    if first == "disk":
        assert (case["state"], case["reason"]) == ("FIXED", "disk-grown") and not world.github.pulls
    else:  # the fix in the code was made before, and it is still wanted: the size in Terraform
        assert case["state"] == "PR_OPEN" and case["okAt"]
    assert sum("made it bigger" in m for place, _, m in world.published if place == DEFAULT) == 1


def test_a_disk_that_fills_up_again_on_the_same_case_is_told_again(world, aws, monkeypatch):  # noqa: F811
    monkeypatch.setattr(dr, "settings", lambda: disk.CFG)
    monkeypatch.setattr(dr, "notify", lambda *a: None)
    world.db.items[("REPO", REPO)]["slackChannel"] = OWN
    world.states["symptom-orders-disk"], world.tags["symptom-orders-disk"] = "ALARM", {"devops-agent-repo": REPO}
    disk.expect_up_to_decision(aws)
    disk.expect_growing(aws)

    def goes_off():
        event = disk.at(world.stamp())
        alarm_trigger.handler(event)  # looking at the disk takes longer than finding its project
        world.minutes(2)
        done = dr.handler(event)["action"]
        world.minutes()
        return done
    assert goes_off() == "grown"
    for _ in range(2):
        world.now += 20 * MINUTE
        disk.expect_still_busy(aws)
        assert goes_off() == "notified"
    (case,) = world.db.all("CASE")
    assert case["disk"]["result"] == "not-grown" and case["firedCount"] == 3 and len(world.tasks) == 1
    assert len(world.read("made it bigger", OWN)) == 1 and world.heard(OWN).count(ACT) == len(world.heard("email")) == 1
    assert world.read("still working on the last change", OWN)


# --- when something does not work -------------------------------------------------------------------

def test_when_slack_fails_the_default_channel_and_then_e_mail_get_the_message(world):
    world.db.items[("REPO", REPO)]["slackChannel"] = OWN
    world.broken = {OWN}
    world.fire()
    world.minutes(8)
    assert world.heard(OWN) == [] and world.heard() == [":mag: We're on it"]
    world.broken = {OWN, DEFAULT}
    world.answers = [BY_HAND]
    world.ends()
    world.minutes(90)
    assert len(world.heard("email")) == 1 and "You need to act" in world.heard("email")[0]
    case = world.case()
    assert case["delivery"] == "ok" and any(line["text"].startswith("Could not send to Slack") for line in case["timeline"])
    assert not world.db.jobs()


def test_when_nothing_gets_through_the_case_and_the_errors_alarm_say_so(world):
    world.broken = {DEFAULT, "email"}
    world.fire("api-errors", repo="")
    assert world.minutes(120) >= 1 and world.published == []
    assert world.case("api-errors")["delivery"] == "failed" and not world.db.jobs()


def test_while_paused_people_get_the_alarm_and_nothing_starts(world):
    cases.set_pause(True, PERSON)
    world.fire()
    world.minutes(3)
    assert (world.case()["state"], world.case()["reason"]) == ("HANDED_OVER", "paused")
    assert world.tasks == [] and world.heard() == [ACT]
    cases.set_pause(False, PERSON)
    cases.restart(world.case()["sk"], PERSON)
    world.minutes(2)
    assert world.case()["state"] == "INVESTIGATING" and len(world.tasks) == 1


def test_above_the_daily_limit_people_get_the_alarm(world, monkeypatch):
    monkeypatch.setenv("MAX_INVESTIGATIONS_PER_DAY", "2")
    for n in range(3):
        world.fire(f"symptom-orders-{n}")
        world.minutes(20)  # far apart: not one storm
    assert len(world.tasks) == 2
    assert (world.case("symptom-orders-2")["state"], world.case("symptom-orders-2")["reason"]) == ("HANDED_OVER", "daily-limit")
    assert sum("investigations for today are used" in m for place, _, m in world.published if place == DEFAULT) == 1
    world.now += 24 * HOUR
    cases.restart(world.case("symptom-orders-2")["sk"], PERSON)
    world.minutes(2)
    assert len(world.tasks) == 3


def test_a_storm_of_alarms_is_a_few_investigations_and_every_alarm_has_a_case(world):
    names = [f"symptom-orders-{n}" for n in range(12)]
    for name in names:
        world.fire(name)
        world.now += 1
    world.minutes(5)
    states = [world.case(name)["state"] for name in names]
    assert len(world.tasks) == states.count("INVESTIGATING") <= 5 and states.count("JOINED") == 12 - len(world.tasks)
    assert len(world.heard()) <= 2 * len(world.tasks)
    for number in range(1, len(world.tasks) + 1):
        world.ends(number, "Failed")
    for name in names:
        world.ok(name)
    world.minutes(5)
    assert all(cases.shown(world.case(name)) != "Working on it" for name in names) and not world.db.jobs()


@pytest.mark.parametrize("why", ["paused", "daily-limit"])
def test_what_nobody_investigates_reaches_the_projects_own_channel(world, monkeypatch, why):
    world.db.items[("REPO", REPO)]["slackChannel"] = OWN
    if why == "paused":
        cases.set_pause(True, PERSON)
    else:
        monkeypatch.setenv("MAX_INVESTIGATIONS_PER_DAY", "1")
        assert cases.count_run(1)
    names = [f"symptom-orders-{n}" for n in range(4)]
    for name in names:  # a storm, but no investigation covers it: every alarm is told by itself
        world.fire(name)
    world.minutes(5)
    assert not world.tasks and {(world.case(n)["state"], world.case(n)["reason"], world.case(n)["repo"]) for n in names} == {("HANDED_OVER", why, REPO)}
    warned = [":information_source: Update"] if why == "daily-limit" else []  # most of today's investigations are used
    assert world.heard(OWN) == [ACT] * 4 and world.heard() == warned and len(world.heard("email")) == 4
    assert all(len(world.read(name, OWN)) == 1 for name in names)
    if why == "paused":
        cases.set_pause(False, PERSON)
    else:
        world.now += 24 * HOUR
    assert cases.restart(world.case(names[0])["sk"], PERSON) == "restarted"
    world.minutes(2)
    assert world.case(names[0])["state"] == "INVESTIGATING" and len(world.tasks) == 1


@pytest.mark.parametrize("default", [True, False])
def test_a_project_without_an_agent_hears_what_the_main_agent_does(world, monkeypatch, default):
    world.db.items[("REPO", REPO)].update(slackChannel=OWN, agent="")
    if not default:
        del world.db.items[("SETTING", "notify")]
        monkeypatch.setenv("ALERT_EMAILS_SET", "false")
    world.fire()
    assert world.minutes(2) == 0
    assert world.tasks[0]["agentSpaceId"] == "space-main" and world.case()["repo"] == REPO
    world.ends()
    assert world.minutes(2) == 0
    case = world.case()
    assert (case["state"], case["reason"], case["repo"], case["delivery"]) == ("HANDED_OVER", "needs-human", REPO, "ok")
    assert f"Put an agent on {REPO}" in case["todo"][1] and world.github.calls == []
    assert world.heard(OWN) == [":mag: We're on it", ACT] and world.heard() == []


@pytest.mark.parametrize("sweep_first", [True, False])
def test_a_start_that_never_worked_gives_its_place_of_the_day_back(world, sweep_first):
    world.busy = True
    world.fire()
    world.minutes(29)
    world.now = world.case()["stateAt"] + 30 * MINUTE
    if sweep_first:
        world.sweep()
    world.minutes(2)
    world.sweep()
    assert world.case()["reason"] == "could-not-start" and world.heard()[-1:] == [ACT] and world.heard().count(ACT) == 1
    assert world.db.get("COUNT", "2026-12-10#investigations")["n"] == 0


def test_a_start_the_desk_never_finishes_is_handed_over_by_the_sweep(world):
    world.busy = True
    world.fire()
    world.minutes(20)  # then the desk does not run any more
    world.now = world.case()["stateAt"] + 45 * MINUTE
    world.sweep()
    assert world.case()["reason"] == "could-not-start"


@pytest.mark.parametrize("slow", [True, False])
def test_an_investigation_that_finds_nothing_ends_the_same_late_and_on_time(world, monkeypatch, slow):
    monkeypatch.setattr(world, "list_journal_records", lambda **_: {"records": []})
    world.fire()
    world.minutes(30)
    world.ok()
    if slow:
        world.now += 2 * HOUR
        world.sweep()
        world.minutes()
        assert world.case()["reason"] == "investigation-timed-out"
    world.ends()
    world.minutes(2)
    assert (world.case()["state"], world.case()["reason"]) == ("SETTLED", "alarm-ok") and cases.count_waiting() == 0
    assert "Back to normal" in world.heard()[-1] and world.heard().count(ACT) == slow


def test_a_storm_that_never_gets_an_investigation_names_every_alarm(world):
    world.busy = True
    names = [f"symptom-orders-{n}" for n in range(4)]
    for name in names:
        world.fire(name)
        world.now += 1
    world.minutes(3)
    assert [world.case(n)["state"] for n in names] == ["NEW", "NEW", "JOINED", "JOINED"]
    world.minutes(35)
    parent = world.case(names[0])
    assert (parent["state"], parent["reason"]) == ("HANDED_OVER", "could-not-start") and world.case(names[1])["state"] == "HANDED_OVER"
    (told,) = [m for m in world.read("Also waiting: ") if names[0] in m]
    assert names[2] in told and names[3] in told
    assert not (world.db.get("COUNT", "2026-12-10#investigations") or {}).get("n")  # nothing was used
    world.busy = False
    world.now += 6 * MINUTE
    world.fire("symptom-orders-9")  # the storm is over, so it is looked at
    world.minutes(2)
    assert world.case("symptom-orders-9")["state"] == "INVESTIGATING" and len(world.tasks) == 1


def fix_is_ready(world):
    world.fire()
    world.minutes(2)
    world.ends()
    world.minutes(2)
    assert world.case()["state"] == "PR_OPEN"


def test_a_fix_that_did_not_help_goes_on_in_one_new_case(world):
    fix_is_ready(world)
    old = world.case()["sk"]
    world.merge()
    world.now += MINUTE
    world.sweep()
    world.now += 10 * MINUTE
    assert world.fire() == old
    world.minutes(2)
    case = world.case()
    assert (case["state"], case["reason"]) == ("HANDED_OVER", "fix-did-not-help") and "Press Merge" not in " ".join(case["todo"])
    world.ok()
    world.minutes()
    assert world.read("back to normal for now") and not world.read("The cause is still there")
    world.now += 10 * MINUTE
    new = world.fire()
    world.minutes(2)
    assert new != old and cases.get(new)["state"] == "INVESTIGATING" and len(world.tasks) == 2
    assert (cases.get(old)["state"], cases.get(old)["joinedTo"]) == ("JOINED", new)
    for _ in range(4):  # nobody is reminded of the old one
        world.minutes(15)
        world.sweep()
    assert not world.read("Nobody has taken this yet") and cases.count_waiting() == 0


def test_the_message_after_a_fix_that_did_not_help_names_its_alarm_once(world, monkeypatch):
    monkeypatch.setenv("MAX_INVESTIGATIONS_PER_DAY", "1")
    fix_is_ready(world)
    world.merge()
    world.now += MINUTE
    world.sweep()
    for _ in range(2):
        world.now += 10 * MINUTE
        world.fire()
        world.minutes(2)
    assert world.case()["reason"] == "daily-limit" and "Also waiting" not in world.case()["reasonText"]


@pytest.mark.parametrize("seen_open", [True, False])
def test_a_fix_that_was_closed_reopened_and_merged_ends_fixed(world, seen_open):
    fix_is_ready(world)
    world.github.closed = True
    world.now += MINUTE
    world.sweep()
    world.minutes()
    assert (world.case()["state"], world.case()["reason"]) == ("HANDED_OVER", "fix-closed")
    world.github.closed = False
    world.now += 20 * MINUTE
    if seen_open:
        world.sweep()
        assert world.case()["state"] == "PR_OPEN" and world.case()["todo"]
    world.merge()
    world.now += 5 * MINUTE
    assert world.ok()["status"] == "fixed"  # before any sweep saw the merge
    world.minutes(3)
    assert cases.shown(world.case()) == "Fixed" and world.case()["todo"] == []
    assert world.heard()[-1] == ":white_check_mark: Fixed" and not world.read("The cause is still there")


def test_a_fix_opened_again_after_investigate_again_gets_no_second_fix_next_to_it(world):
    fix_is_ready(world)
    world.github.closed = True
    world.now += MINUTE
    world.sweep()
    assert cases.restart(world.case()["sk"], PERSON) == "restarted"
    world.minutes()
    world.sweep()  # still closed, and the case is on its second investigation
    world.github.closed = False
    world.now += 15 * MINUTE
    world.sweep()
    world.ends(2)
    assert len(world.github.pulls) == 1 and world.case()["state"] == "PR_OPEN" and world.case()["links"]["pr"].endswith("/pull/7")
    world.minutes()
    assert world.read("A fix for this is already waiting to be merged.")
    world.merge()
    world.now += 5 * MINUTE
    world.sweep()
    world.ok()
    assert cases.shown(world.case()) == "Fixed"


# --- a Lambda that dies ------------------------------------------------------------------------------

def alarm_journey(world, rerun):
    """The journey of one alarm. rerun(step): AWS runs it again when it died."""
    rerun(world.fire)
    rerun(lambda: world.minutes(2))
    rerun(world.ends)
    rerun(lambda: world.minutes(2))
    if not world.github.merged_at:
        world.merge()
    world.now += 5 * MINUTE
    rerun(world.sweep)
    rerun(world.ok)
    rerun(lambda: world.minutes(2))


def test_a_crash_after_any_write_changes_nothing_for_people(world, db, monkeypatch):  # noqa: F811
    start = {key: dict(value) for key, value in db.items.items()}

    def again():
        """An empty world, as at the start."""
        db.items.clear()
        db.items.update({key: dict(value) for key, value in start.items()})
        db.crash_after = None
        World.__init__(world, db)
        monkeypatch.setattr(fixer.github_app, "http", world.github)

    before = db.writes
    alarm_journey(world, lambda step: step())
    writes, usual = db.writes - before, sorted(world.heard())
    assert writes > 15 and len(usual) == 3
    for nth in range(1, writes + 1):
        for lost in (False, True):  # it died after the write, or just before it
            again()
            db.crash_after = nth - 1 if lost else nth
            deaths = []

            def rerun(step):
                stamp = world.now
                try:
                    step()
                except Crash:
                    deaths.append(nth)
                    world.now = max(stamp, world.now) + 6 * MINUTE if step not in (world.fire, world.ok) else stamp
                    step()
            alarm_journey(world, rerun)
            world.now += HOUR  # what a dead run held is free again
            for _ in range(3):
                world.minutes(5)
                world.sweep()
            what = f"write {nth}, {'before' if lost else 'after'} it"
            assert deaths == [nth], what
            assert len(world.tasks) == 1 and len(world.github.pulls) == 1, what
            assert [c["state"] for c in db.all("CASE")] == ["FIXED"] and not db.jobs(), what
            assert sorted(world.heard()) == usual and len(world.heard("email")) == 1, what


# --- the upgrade --------------------------------------------------------------------------------------

def test_an_investigation_from_before_the_upgrade_ends_as_a_case(world):
    alarm = {"name": "symptom-orders-disk", "arn": PREFIX + "symptom-orders-disk", "region": "eu-north-1", "account": "123456789012",
             "timestamp": world.stamp()}
    world.states["symptom-orders-disk"] = "ALARM"
    world.create_backlog_task(clientToken="old", agentSpaceId="space-pixel", description="The symptom alarm went off.")
    before_cases("task-1", alarm, {"repo": REPO, "agent": {"agentSpaceId": "space-pixel", "id": "a1", "name": "Pixel"}}, "exec-1", now=NOW)
    world.now += 10 * MINUTE
    assert world.ends()["status"] == "pr"
    world.minutes(2)
    assert world.case()["state"] == "PR_OPEN" and world.heard() == [":hammer_and_wrench: Fix ready: please check it"]
    world.merge()
    world.now += MINUTE
    world.sweep()
    world.ok()
    world.minutes(2)
    assert cases.shown(world.case()) == "Fixed" and len(world.db.all("CASE")) == 1 and len(world.tasks) == 1


# --- a ticket about an alarm that nobody looks at ----------------------------------------------

LOUD = "symptom-orders-5xx"


def muted(world, hours):  # noqa: F811
    end = datetime.fromtimestamp(world.now + hours * HOUR, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000+0000")
    world.fire(LOUD, state={"value": "ALARM", "reason": "x", "timestamp": world.stamp(), "muteDetail": {"muteWindowEnd": end}})


def test_an_alarm_that_goes_off_after_its_mute_was_lifted_is_looked_at_at_once(world):
    muted(world, 8)
    world.minutes(60)
    world.ok(LOUD)
    world.minutes(30)
    assert not world.tasks
    world.fire(LOUD)
    world.minutes(3)
    assert len(world.tasks) == 1 and world.case(LOUD)["state"] == "INVESTIGATING"


@pytest.mark.parametrize("still_on", [False, True])
def test_a_ticket_does_not_wait_behind_a_muted_alarm(tickets, monkeypatch, still_on):
    monkeypatch.setenv("SERVICENOW_MODE", "read")
    muted(tickets, 2)
    tickets.minutes(5)
    tickets.snow.add_ticket(tickets.group, f"Customers cannot pay, {LOUD} is red", priority="1")
    tickets.minutes(10)
    (case,) = [c for c in tickets.db.all("CASE") if c["source"] == "ticket"]
    assert case["state"] == "INVESTIGATING" and len(tickets.tasks) == 1
    if not still_on:
        tickets.ok(LOUD)
    tickets.minutes(125)
    assert tickets.case(LOUD)["state"] == ("INVESTIGATING" if still_on else "SETTLED")
    assert cases.get(case["sk"])["state"] == ("JOINED" if still_on else "INVESTIGATING")


@pytest.mark.parametrize("closed", [False, True])
def test_a_ticket_is_not_closed_with_the_alarm_aws_skips(tickets, monkeypatch, closed):
    monkeypatch.setenv("SERVICENOW_MODE", "notes")
    tickets.fire(LOUD)
    tickets.minutes(2)
    number = tickets.snow.add_ticket(tickets.group, f"Customers cannot pay, {LOUD} is red", priority="1")
    tickets.minutes(3)
    if closed:
        monkeypatch.setattr(cases, "ticket_closed", lambda case: bool(case.get("ticket")))
    tickets.tasks[0].update(status="SKIPPED", statusReason="Below severity")
    tickets.event_of(1, "Skipped")
    tickets.minutes(3)
    (case,) = [c for c in tickets.db.all("CASE") if c["source"] == "ticket"]
    assert tickets.case(LOUD)["state"] == "IGNORED"
    assert (case["state"], len(tickets.tasks)) == (("JOINED", 1) if closed else ("INVESTIGATING", 2))
    assert closed or not any("Back to normal" in str(n) for n in tickets.snow.notes(number))


def test_a_ticket_with_an_answer_keeps_it_when_the_mute_of_its_alarm_ends(tickets, monkeypatch):
    monkeypatch.setenv("SERVICENOW_MODE", "read")
    muted(tickets, 2)
    tickets.minutes(5)
    tickets.snow.add_ticket(tickets.group, f"Customers cannot pay, {LOUD} is red", priority="1")
    tickets.minutes(5)
    (case,) = [c for c in tickets.db.all("CASE") if c["source"] == "ticket"]
    cases.hand_over(case["sk"], "needs-human", found="A report holds all connections.", todo=["Stop the report."])
    tickets.minutes(125)
    after = cases.get(case["sk"])
    assert after["state"] == "HANDED_OVER" and after["found"] and tickets.case(LOUD)["state"] == "INVESTIGATING"


def test_a_ticket_is_sent_its_own_way_only_once(tickets, monkeypatch):
    monkeypatch.setenv("SERVICENOW_MODE", "notes")
    tickets.fire(LOUD)
    tickets.minutes(2)
    tickets.snow.add_ticket(tickets.group, f"Customers cannot pay, {LOUD} is red", priority="1")
    tickets.minutes(3)
    for _ in range(3):
        task = tickets.tasks.index([t for t in tickets.tasks if t.get("status") != "SKIPPED" and LOUD in t["title"] and "INC" not in t["title"]][-1])
        tickets.tasks[task].update(status="SKIPPED", statusReason="Below severity")
        tickets.event_of(task + 1, "Skipped")
        tickets.minutes(3)
        tickets.ok(LOUD)
        tickets.minutes(90)
        tickets.fire(LOUD)
        tickets.minutes(3)
    (case,) = [c for c in tickets.db.all("CASE") if c["source"] == "ticket"]
    assert case["attempt"] == 2 and case["state"] != "JOINED"
    assert len(tickets.tasks) == 5  # four of the alarm, one of the ticket


# --- the test case of Setup ----------------------------------------------------------------------

@pytest.fixture
def setup(world, monkeypatch):
    """Presses "Start a test case" and returns the id of the case."""
    from types import SimpleNamespace

    from crew_dev import FakeStore
    from devops_agent_lambdas.crew import desk_routes, setup_path
    deps = {"store": FakeStore(world.db), "now_ms": lambda: world.now * 1000}

    def ask(call, body):
        return json.loads(call(desk_routes.Request({"body": json.dumps(body)}, PERSON, deps))["body"])
    asked = []
    for name in ("state", "read"):
        real = getattr(alarms, name)
        monkeypatch.setattr(alarms, name, lambda *a, real=real: (asked.append(a), real(*a))[1])
    monkeypatch.setenv("ALERT_EMAILS_SET", "true")
    world.db.items[("SETTING", "notify")]["channelsConfirmedAt"] = {"slack": NOW - HOUR}
    yield SimpleNamespace(start=lambda: ask(setup_path.try_it, {"repo": REPO})["caseId"], asked=asked,
                          step=lambda: setup_path._try(desk_routes.Request({}, PERSON, deps), cases.setting("setup")))
    assert not world.github.pulls and not any("ServiceNow" in str(m) for m in world.published)
    assert not [a for a in asked if "setup-test" in str(a)]  # AWS was never asked about an alarm that does not exist


def test_a_test_goes_all_the_way_without_asking_anybody_to_act(world, setup):
    case_id = setup.start()
    assert setup.step()["data"] == {"caseId": case_id, "seen": True, "looked": False, "told": False, "lost": "", "lastRealAlarmAt": 0}
    world.minutes(2)
    case = cases.get(case_id)
    assert case["state"] == "INVESTIGATING" and setup.step()["state"] == "waiting"  # its answer may still fail to come
    assert setup.step()["data"] == {"caseId": case_id, "seen": True, "looked": True, "told": True, "lost": "", "lastRealAlarmAt": 0}
    (task,) = world.tasks
    assert task["agentSpaceId"] == "space-pixel" and task["title"].startswith("Test: ") and "do not open issues or pull requests" in task["description"]
    assert world.db.items[("COUNT", f"{time.strftime('%Y-%m-%d', time.gmtime(world.now))}#investigations")]["n"] == 1
    world.now += 10 * MINUTE
    world.ends()
    world.minutes(2)
    case = cases.get(case_id)
    assert (case["state"], case["reason"]) == ("SETTLED", "test-done") and case["found"]
    assert (setup.step()["state"], setup.step()["proof"]) == ("done", "The test went all the way to your team")
    assert world.heard("email") == [] and world.heard() == [":bell: Test message"] * 2
    assert all("Test: " in message for _, _, message in world.published)
    before = len(world.published)
    world.now += 3 * HOUR
    world.minutes(3)
    world.sweep()
    assert len(world.published) == before and cases.get(case_id)["state"] == "SETTLED" and not world.db.jobs()


@pytest.mark.parametrize("status", ["Failed", "Cancelled"])
def test_a_test_that_fails_ends_quietly(world, setup, status):
    case_id = setup.start()
    world.minutes(2)
    world.ends(status=status)
    world.minutes(2)
    assert cases.get(case_id)["state"] == "SETTLED" and world.heard("email") == []
    assert setup.step()["state"] == "problem" and "The test stopped." in setup.step()["help"]  # its first message alone proves nothing
    world.now += 1
    assert setup.start() != case_id  # so it can be tried again at once


def test_a_test_nobody_answers_ends_after_two_hours(world, setup):
    case_id = setup.start()
    world.minutes(1)
    for _ in range(9):
        world.now += 15 * MINUTE
        world.minutes(1)
        world.sweep()
    case = cases.get(case_id)
    assert (case["state"], case["reason"]) == ("SETTLED", "investigation-timed-out")
    assert len(world.heard()) == 2 and world.heard("email") == []  # no "still looking", no reminder


def test_a_test_whose_agent_is_gone_says_so(world, setup):
    case_id = setup.start()
    del world.db.items[("AGENT", "a1")]
    world.minutes(2)
    case = cases.get(case_id)
    assert (case["state"], case["reasonText"]) == ("SETTLED", "The agent of this project is gone.") and not world.tasks


@pytest.mark.parametrize("status", ["LINKED", "SKIPPED", "PENDING_CUSTOMER_APPROVAL"])
def test_a_test_aws_joins_or_skips_ends_too(world, setup, status):
    case_id = setup.start()
    world.minutes(2)
    world.tasks[0].update(status=status, updatedAt=datetime.fromtimestamp(world.now, timezone.utc), primaryTaskId="task-9")
    world.now += 10 * MINUTE
    world.sweep()
    world.minutes(1)
    assert cases.get(case_id)["state"] == "SETTLED" and world.heard("email") == []


def test_a_real_alarm_aws_links_to_the_test_goes_to_a_person(world, setup):
    test_id = setup.start()
    world.minutes(2)
    world.fire()
    world.minutes(2)
    real = world.case()
    link = next(t for t in world.tasks if t["taskId"] == real["taskId"])
    link.update(status="LINKED", updatedAt=datetime.fromtimestamp(world.now, timezone.utc), primaryTaskId=cases.get(test_id)["taskId"])
    world.now += 10 * MINUTE
    world.sweep()
    world.minutes(2)
    real = cases.get(real["sk"])
    assert (real["state"], real["reason"], real["joinedTo"]) == ("HANDED_OVER", "joined-elsewhere", "") and "nobody looked" in real["reasonText"]
    assert any("Press Investigate again" in step for step in real["todo"]) and world.heard("email") != []
    assert not cases.join(real["sk"], test_id) and not cases.join(test_id, real["sk"])
    cases.hand_over(test_id, "test-done")
    world.minutes(2)
    assert cases.get(real["sk"])["state"] == "HANDED_OVER"


def test_a_test_is_kept_apart_from_a_storm_and_from_real_alarms(world, setup):
    for number in range(8):
        world.fire(f"symptom-orders-{number}")
    case_id = setup.start()
    world.minutes(3)
    case = cases.get(case_id)
    assert case["state"] == "INVESTIGATING" and not case["joinedTo"]
    assert not any(c.get("joinedTo") == case_id for c in world.db.all("CASE"))


def test_a_test_waits_while_aws_is_busy(world, setup):
    world.busy = True
    case_id = setup.start()
    world.minutes(3)
    assert cases.get(case_id)["state"] == "NEW"
    world.busy = False
    world.minutes(5)
    assert cases.get(case_id)["state"] == "INVESTIGATING"
