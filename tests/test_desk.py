"""The desk: it starts investigations and sends messages, whatever fails, comes twice or dies halfway.

The table is MemoryDb and cases.py is real. The parts of other packages (projects, servicenow, notify.send,
alarm_trigger.build_task and find_task) are small fakes with the agreed signatures."""

import hashlib
import json
import os
import time
from types import SimpleNamespace as NS

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.stub import ANY, Stubber

from devops_agent_lambdas import alarms, cases, desk, notify
from memory_db import Crash, db  # noqa: F401 - the db fixture

NOW = 1_796_985_600  # 2026-12-11T10:40:00Z
MINUTE, HOUR = 60, 3600
ARN = "arn:aws:cloudwatch:eu-north-1:123456789012:alarm:orders-errors"
SYMPTOM = "arn:aws:cloudwatch:eu-north-1:123456789012:alarm:symptom-orders-5xx"
AGENT = {"id": "a1", "name": "Ada", "agentSpaceId": "space-a1", "associationId": "assoc-a1", "appUrl": "https://ada.example.com/"}


def refused(code):
    return ClientError({"Error": {"Code": code, "Message": "no"}}, "CreateBacklogTask")


def decision(verdict="ours", **more):
    base = {"repo": "", "how": "", "code": "", "detail": "", "candidates": (), "agent": None}
    return NS(verdict=verdict, **{**base, **more})


OURS = decision(repo="orders", how="alarm tag", agent=AGENT)
NO_PROJECT = decision("unknown", code="no-project")


class World:
    """AWS, the chat channels and ServiceNow, as far as the desk sees them, and the clock."""

    def __init__(self, db):
        self.db, self.now = db, NOW
        self.decision, self.state, self.watched = OURS, alarms.ALARM, True
        self.tasks, self.by_token, self.create_fails, self.after_create = [], {}, [], None
        self.sent, self.send_fails = [], {}
        self.ticket, self.notes, self.polls, self.poll_fails, self.overdue = None, [], 0, None, False

    # AWS Ops Agent
    def create_backlog_task(self, **request):
        if self.create_fails:
            raise self.create_fails.pop(0)
        if request["clientToken"] not in self.by_token:
            task = {"taskId": f"task-{len(self.tasks) + 1}", "executionId": "ex-1", "priority": request["priority"], "createdAt": self.now}
            self.by_token[request["clientToken"]] = task
            self.tasks.append({**request, **task})
        if self.after_create:
            then, self.after_create = self.after_create, None
            raise then
        return {"task": self.by_token[request["clientToken"]]}

    def find_task(self, space, ref, since):
        return next((t for t in self.tasks if t["agentSpaceId"] == space and t["createdAt"] >= since
                     and t["description"].startswith(f"Case: {ref}\n")), None)

    def build_task(self, alarm, settings, project=None, ref=""):
        return {"agentSpaceId": settings["agent_space_id"], "priority": settings["priority"], "title": alarm["name"],
                "description": f"Case: {ref}\nproject {project and project['repo']}", "clientToken": hashlib.sha256(ref.encode()).hexdigest()}

    def decide(self, *_):
        if isinstance(self.decision, Exception):
            raise self.decision
        return self.decision

    # channels
    def send(self, case, note, target):
        if self.send_fails.get(target):
            raise self.send_fails[target]
        self.sent.append((target, note["key"], note))

    # ServiceNow
    def poll(self):
        self.polls += 1
        if self.poll_fails:
            raise self.poll_fails
        return {"lastError": "", "overdue": self.overdue}

    def load(self, case):
        if isinstance(self.ticket, Exception):
            raise self.ticket
        return self.ticket

    def task_text(self, ticket, decision, ref):
        return f"ServiceNow {ticket['number']}", f"Case: {ref}\n{ticket['text']}", "MEDIUM"

    def write(self, case, note):
        if os.environ.get("SERVICENOW_MODE") != "notes":
            return False
        self.notes.append(note["key"])
        return True

    # the clock
    def tick(self, seconds=MINUTE):
        self.now += seconds

    def minutes(self, count):
        """The desk's run of every minute, so many times. How many runs raised the errors alarm."""
        failed = 0
        for _ in range(count):
            try:
                desk.handler({"detail-type": "Scheduled Event"})
            except desk.DeskFailed:
                failed += 1
            self.tick()
        return failed

    def keys(self, target="slack-default"):
        return [key for where, key, _ in self.sent if where == target]


@pytest.fixture
def world(db, monkeypatch):  # noqa: F811
    w = World(db)
    for name, value in {"AGENT_SPACE_ID": "space-main", "ASSOCIATION_ID": "assoc-main", "ALARM_NAME_PREFIXES": "symptom-", "GITHUB_OWNER": "acme-ab",
                        "AWS_REGION": "eu-north-1", "ACCOUNT_ID": "123456789012", "NAME_PREFIX": "acme-pilot", "CREW_TABLE_NAME": "t"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("MAX_INVESTIGATIONS_PER_DAY", raising=False)
    monkeypatch.setattr(time, "time", lambda: w.now)
    monkeypatch.setattr(cases, "_pause_between", lambda turn: None)
    monkeypatch.setattr(desk.alarm_trigger, "client", lambda: w)
    monkeypatch.setattr(desk.alarm_trigger, "find_task", w.find_task, raising=False)
    monkeypatch.setattr(desk.alarm_trigger, "build_task", w.build_task)
    monkeypatch.setattr(desk.projects, "decide_alarm", w.decide, raising=False)
    monkeypatch.setattr(desk.projects, "decide_ticket", w.decide, raising=False)
    monkeypatch.setattr(desk.projects, "repo_item", lambda repo: {}, raising=False)
    monkeypatch.setattr(desk.projects, "Decision", decision, raising=False)
    monkeypatch.setattr(desk.projects, "can_tell_what_it_watches", lambda alarm: w.watched, raising=False)
    monkeypatch.setattr(desk, "_servicenow", lambda: w)
    monkeypatch.setattr(notify, "send", w.send)
    monkeypatch.setattr(alarms, "state", lambda arn: w.state)
    monkeypatch.setattr(alarms, "every", lambda children_of="": [])
    db.items[("SETTING", "notify")] = {"pk": "SETTING", "sk": "notify", "slackChannel": "C0123ABCD"}
    return w


def alarm(world, arn=ARN, **more):
    return {"name": arn.split(":", 6)[6], "arn": arn, "region": "eu-north-1", "account": "123456789012",
            "timestamp": cases._iso(world.now), "previous": "OK", "reason": "over the limit", "reason_data": "",
            "description": "", "metrics": [], **more}


def fire(world, arn=ARN, **more):
    case, _ = cases.open_alarm(alarm(world, arn, **more), 60)
    return case["sk"]


def storm(world, count):
    """So many alarms of one project, a second apart."""
    ids = []
    for n in range(count):
        ids.append(fire(world, f"{ARN}-{n}"))
        world.tick(1)
    return ids


def ticket(world, **more):
    world.ticket = {"sysId": "a" * 32, "number": "INC0010001", "url": "https://example.service-now.com/x", "instance": "example",
                    "short": "Orders are slow", "text": "Since this morning.", "createdOn": "2026-12-11 10:30:00",
                    "updatedOn": "2026-12-11 10:40:00", "active": True, **more}
    return cases.open_ticket(world.ticket)[0]["sk"]


# --- start -------------------------------------------------------------------------------------

def test_an_alarm_of_a_project_is_investigated_by_its_agent_and_people_hear_it(world):
    cid = fire(world)
    assert world.minutes(2) == 0
    case, (task,) = cases.get(cid), world.tasks
    assert (case["state"], case["repo"], case["how"], case["taskId"], case["agentName"]) == ("INVESTIGATING", "orders", "alarm tag", "task-1", "Ada")
    assert task["agentSpaceId"] == "space-a1" and task["description"].startswith(f"Case: {cid}/1\n")
    assert case["links"]["repo"] == "https://github.com/acme-ab/orders" and case["links"]["investigation"] == AGENT["appUrl"]
    incident = world.db.get("INCIDENT", "task-1")
    assert (incident["caseId"], incident["attempt"], incident["repo"], incident["agentSpaceId"]) == (cid, 1, "orders", "space-a1")
    assert world.keys() == ["working"] and not world.db.jobs()
    assert "Ada is finding out why." in world.sent[0][2]["did"]


def test_a_case_that_moved_on_or_has_another_attempt_is_left_alone(world):
    first, second = fire(world), fire(world, SYMPTOM)
    cases.hand_over(first, "paused")
    world.db.items[("CASE", second)]["attempt"] = 2
    world.minutes(1)
    assert not world.tasks and not world.db.jobs("start")


@pytest.mark.parametrize("writes", range(1, 10))
def test_a_crash_after_any_write_gives_one_task_and_one_message(world, writes):
    cid = fire(world)
    world.db.crash_after = writes
    try:
        world.minutes(1)
    except Crash:
        pass
    world.db.crash_after = None
    world.tick(6 * MINUTE)  # the lease of the dead run is over
    assert world.minutes(4) == 0
    assert cases.get(cid)["state"] == "INVESTIGATING" and len(world.tasks) == 1
    assert world.db.get("COUNT", "2026-12-11#investigations")["n"] == 1
    assert not world.db.jobs() and set(world.keys()) == {"working"}


def test_a_task_whose_answer_was_lost_is_found_again_also_while_paused(world):
    cid = fire(world)
    world.after_create = TimeoutError("read timeout")
    world.minutes(1)
    assert cases.get(cid)["state"] == "NEW" and len(world.tasks) == 1
    world.by_token.clear()  # AWS has forgotten the token
    cases.set_pause(True, "op")
    world.minutes(2)
    assert cases.get(cid)["state"] == "INVESTIGATING" and len(world.tasks) == 1


def test_the_agent_space_of_an_earlier_attempt_may_be_gone(world, monkeypatch):
    cid = fire(world)
    world.minutes(2)
    cases.hand_over(cid, "no-findings")
    cases.restart(cid, "op")
    world.create_fails = [refused("ThrottlingException")]

    def gone(*_, **__):
        raise refused("AccessDeniedException")
    monkeypatch.setattr(desk.alarm_trigger, "find_task", gone)
    world.minutes(3)
    assert cases.get(cid)["state"] == "INVESTIGATING" and len(world.tasks) == 2


def test_two_desks_at_once_run_a_job_once(world):
    fire(world)
    (job,) = world.db.jobs("start")
    world.db.before_write.append(lambda: desk.run(job["sk"]))
    assert desk.run(job["sk"]) is None
    assert len(world.tasks) == 1


@pytest.mark.parametrize("code", ["ValidationException", "InvalidParameterException", "AccessDeniedException",
                                  "ResourceNotFoundException", "ServiceQuotaExceededException"])
def test_a_refusal_goes_to_a_person_at_once(world, code):
    cid = fire(world)
    world.create_fails = [refused(code)]
    world.minutes(2)
    case = cases.get(cid)
    assert (case["state"], case["reason"]) == ("HANDED_OVER", "could-not-start") and code in case["reasonText"]
    assert world.keys() == ["hand-over"] and not world.db.jobs()


def test_other_errors_are_retried_then_told_then_handed_over(world):
    cid = fire(world)
    world.create_fails = [refused("ThrottlingException")] * 99
    seen = {}
    for minute in range(40):
        world.minutes(1)
        for key in world.keys():
            seen.setdefault(key, minute)
        if minute == 10:
            assert cases.get(cid)["state"] == "NEW"
    tries = 99 - len(world.create_fails)
    assert seen["start-delayed"] in (10, 11) and seen["hand-over"] in (30, 31, 32) and 6 <= tries <= 10
    assert cases.get(cid)["reason"] == "could-not-start" and world.keys() == ["start-delayed", "hand-over"]
    assert world.db.get("COUNT", "2026-12-11#investigations")["n"] == 0  # none was made
    note = world.sent[0][2]
    assert note["headline"] == "We could not start on the alarm orders-errors yet. We keep trying."
    assert note["todo"] == ["If this is urgent, look at it yourself now."] and "30 minutes" in note["waiting"]


def test_a_start_that_works_on_a_later_try_uses_the_same_token(world):
    fire(world)
    world.create_fails = [refused("ThrottlingException")] * 2
    world.minutes(6)
    assert len(world.tasks) == 1 and world.keys() == ["working"]


def test_paused_means_no_investigation_but_a_person_hears_it(world):
    cid = fire(world)
    cases.set_pause(True, "op")
    world.minutes(2)
    assert cases.get(cid)["reason"] == "paused" and not world.tasks and world.keys() == ["hand-over"]


@pytest.mark.parametrize("state, ends", [(alarms.OK, "SETTLED"), (alarms.ALARM, "INVESTIGATING"), (alarms.UNKNOWN, "INVESTIGATING")])
def test_a_muted_alarm_is_looked_at_after_the_mute(world, state, ends):
    cid = fire(world, holdUntil=NOW + 20 * MINUTE)
    world.state = state
    world.minutes(19)
    assert cases.get(cid)["state"] == "NEW"
    world.minutes(3)
    assert cases.get(cid)["state"] == ends
    assert world.keys() == ([] if ends == "SETTLED" else ["working"])


def test_an_ignored_alarm_is_closed_without_a_message(world):
    cid = fire(world)
    world.decision = decision("ignored", code="tag-ignore")
    world.minutes(2)
    assert cases.get(cid)["state"] == "IGNORED" and not world.sent and not world.tasks


@pytest.mark.parametrize("answer, words", [
    (NO_PROJECT, "devops-agent-repo=NAME-OF-YOUR-PROJECT to the alarm or to what it watches"),
    (decision("unknown", code="conflict", candidates=("orders", "web")), "orders, web"),
    (decision("unknown", code="not-on-board", repo="ordrs"), "Add ordrs in the crew room"),
    (decision(repo="orders", code="no-agent"), "Put an agent on orders"),
    (decision("unknown", code="other-account"), "account and Region"),
])
def test_an_alarm_no_agent_can_take_goes_to_a_person_with_what_to_do(world, answer, words):
    cid = fire(world)
    world.decision = answer
    world.minutes(2)
    case = cases.get(cid)
    assert (case["state"], case["reason"]) == ("HANDED_OVER", answer.code) and not world.tasks
    ((_, key, note),) = world.sent
    assert key == "hand-over" and "orders-errors" in note["headline"] and words in note["todo"][0]


def test_only_the_alarm_can_carry_the_tag_when_nobody_can_tell_what_it_watches(world):
    fire(world)
    world.decision, world.watched = NO_PROJECT, False
    world.minutes(2)
    (step,) = world.sent[0][2]["todo"]
    assert "to the alarm, or choose its project" in step and "what it watches" not in step


@pytest.mark.parametrize("answer, ends", [(NO_PROJECT, "SETTLED"), (decision("unknown", code="conflict", candidates=("orders", "web")), "HANDED_OVER")])
def test_an_alarm_that_was_already_ok_again_does_not_wait_for_a_person(world, answer, ends):
    """Its OK event came first, or while the case was still new; no other one follows."""
    cid = fire(world)
    world.decision, world.state = answer, alarms.OK
    world.tick(20)
    assert cases.alarm_ok(ARN, cases._iso(world.now)) == "noted"
    world.minutes(3)
    assert cases.get(cid)["state"] == ends and not world.db.jobs()
    assert world.keys()[0] == "hand-over"  # the person still hears that it went off


def test_an_alarm_that_is_ok_after_half_an_hour_of_failed_starts_is_settled(world):
    cid = fire(world)
    world.create_fails, world.state = [refused("ThrottlingException")] * 99, alarms.OK
    world.minutes(35)
    assert (cases.get(cid)["state"], cases.get(cid)["settledFrom"]) == ("SETTLED", "could-not-start")


def test_a_failed_look_at_the_alarm_after_the_hand_over_starts_nothing_again(world, monkeypatch):
    cid = fire(world)
    world.decision, world.state = NO_PROJECT, alarms.OK

    def busy(*_, **__):
        raise cases.Busy("again later")
    monkeypatch.setattr(cases, "alarm_ok", busy)
    world.tick(11 * MINUTE)
    assert world.minutes(3) == 0
    assert cases.get(cid)["state"] == "HANDED_OVER" and world.keys() == ["hand-over"] and not world.db.jobs()


def test_a_symptom_alarm_without_a_project_goes_to_the_main_agent_and_the_person_learns_the_tag(world):
    cid = fire(world, SYMPTOM)
    world.decision = NO_PROJECT
    world.minutes(2)
    case = cases.get(cid)
    assert case["state"] == "INVESTIGATING" and world.tasks[0]["agentSpaceId"] == "space-main" and case["repo"] == ""
    ((_, key, note),) = world.sent
    assert key == "working" and "devops-agent-repo=NAME-OF-YOUR-PROJECT" in note["todo"][0]
    assert case["todo"] == []  # a later hand-over does not repeat it


def test_a_failed_lookup_is_tried_three_times_and_is_never_no_project(world, capsys):
    plain, symptom = fire(world), fire(world, SYMPTOM)
    world.decision = refused("ThrottlingException")
    world.minutes(2)
    assert cases.get(plain)["state"] == cases.get(symptom)["state"] == "NEW" and not world.sent
    world.minutes(4)
    assert cases.get(plain)["reason"] == "lookup-failed" and cases.get(symptom)["state"] == "INVESTIGATING"
    (line,) = [json.loads(row) for row in capsys.readouterr().out.splitlines() if "RoutingFailures" in row]
    assert line["Deployment"] == "acme-pilot" and line["RoutingFailures"] == 1


def test_a_lookup_that_works_on_the_second_try_changes_nothing_else(world):
    cid = fire(world)
    world.decision = refused("ThrottlingException")
    world.minutes(1)
    world.decision = OURS
    world.minutes(2)
    assert cases.get(cid)["repo"] == "orders" and world.keys() == ["working"]


def test_the_third_alarm_of_a_storm_joins_the_first(world):
    ids = storm(world, 4)
    world.minutes(2)
    assert [cases.get(i)["state"] for i in ids] == ["INVESTIGATING", "INVESTIGATING", "JOINED", "JOINED"]
    assert cases.get(ids[3])["joinedTo"] == ids[0] and len(world.tasks) == 2


def test_above_the_daily_limit_a_person_gets_the_alarm(world, monkeypatch):
    monkeypatch.setenv("MAX_INVESTIGATIONS_PER_DAY", "1")
    fire(world)
    world.minutes(1)
    second = fire(world, SYMPTOM)
    world.minutes(2)
    assert cases.get(second)["reason"] == "daily-limit" and len(world.tasks) == 1 and "hand-over" in world.keys()


def own_channel(world, default=True):
    world.db.items[("REPO", "orders")] = {"pk": "REPO", "sk": "orders", "slackChannel": "C0ORDERS1"}
    if not default:
        world.db.items.pop(("SETTING", "notify"))


@pytest.mark.parametrize("default", [True, False])
@pytest.mark.parametrize("why", ["daily-limit", "paused"])
@pytest.mark.parametrize("source", ["alarm", "ticket"])
def test_the_projects_own_channel_hears_that_nothing_starts(world, monkeypatch, why, default, source):
    own_channel(world, default)
    if why == "paused":
        cases.set_pause(True, "op")
    else:
        world.db.items[("COUNT", "2026-12-11#investigations")] = {"pk": "COUNT", "sk": "2026-12-11#investigations", "n": 20, "told": 1}
    cid = fire(world) if source == "alarm" else ticket(world)
    assert world.minutes(2) == 0
    case = cases.get(cid)
    assert (case["reason"], case["repo"], case["how"], case["delivery"]) == (why, "orders", "alarm tag", "ok") and not world.tasks
    assert case["links"]["repo"] == "https://github.com/acme-ab/orders" and [(to, key) for to, key, _ in world.sent] == [("slack", "hand-over")]


def test_a_project_without_an_agent_hears_the_limit_too_but_the_main_agent_never_gets_its_code(world):
    own_channel(world)
    world.decision = decision(repo="orders", code="no-agent")
    cases.set_pause(True, "op")
    cid = fire(world, SYMPTOM)
    world.minutes(2)
    assert cases.get(cid)["reason"] == "paused" and world.keys("slack") == ["hand-over"]
    cases.set_pause(False, "op")
    cases.restart(cid, "op")
    world.minutes(2)
    # The case keeps the project, for its channel. The fixer's record has none, so it never opens that repository.
    assert cases.get(cid)["state"] == "INVESTIGATING" and cases.get(cid)["repo"] == "orders" and world.db.get("INCIDENT", "task-1")["repo"] == ""
    assert world.tasks[0]["agentSpaceId"] == "space-main" and "project None" in world.tasks[0]["description"]
    assert world.keys("slack") == ["hand-over", "working"] and "you get a fix" not in world.sent[-1][2]["waiting"]


def test_a_pause_changes_nothing_for_alarms_nobody_has_to_act_on(world):
    cases.set_pause(True, "op")
    ignored = fire(world)
    world.decision = decision("ignored", code="tag-ignore")
    world.minutes(2)
    assert cases.get(ignored)["state"] == "IGNORED" and not world.sent
    world.decision = NO_PROJECT
    ids = [fire(world, f"{ARN}-{n}") for n in range(12)]
    world.minutes(3)
    assert {cases.get(i)["reason"] for i in ids} == {"no-project"} and len(world.sent) == 11  # ten, and one about the rest


@pytest.mark.parametrize("error", ["AccessDeniedException", "InternalServerException"])
def test_every_alarm_of_a_storm_that_cannot_be_started_is_named(world, error):
    world.create_fails = [refused(error)] * 999
    storm(world, 5)
    world.minutes(60)
    said = json.dumps([note for _, _, note in world.sent])
    assert not world.tasks and all(f"orders-errors-{n}" in said for n in range(5))


def used(world):
    return world.db.get("COUNT", "2026-12-11#investigations")["n"]


def test_refused_starts_leave_the_days_investigations_for_later(world, monkeypatch):
    monkeypatch.setenv("MAX_INVESTIGATIONS_PER_DAY", "2")
    world.create_fails = [refused("AccessDeniedException")] * 3
    ids = [fire(world, f"{ARN}-{n}") for n in range(3)]
    world.minutes(3)
    assert {cases.get(i)["reason"] for i in ids} == {"could-not-start"} and used(world) == 0 and "limit-80" not in world.keys()
    cases.restart(ids[0], "op")
    world.minutes(2)
    assert cases.get(ids[0])["state"] == "INVESTIGATING" and used(world) == 1


@pytest.mark.parametrize("code", ["AccessDeniedException", "ThrottlingException"])
def test_a_start_nobody_can_be_sure_about_stays_counted(world, monkeypatch, code):
    cid = fire(world)
    world.after_create = TimeoutError("read timeout")
    world.minutes(1)

    def no_answer(*_, **__):
        raise refused(code)
    monkeypatch.setattr(desk.alarm_trigger, "find_task", no_answer)
    world.create_fails = [refused(code)] * 99
    world.minutes(40)
    assert cases.get(cid)["reason"] == "could-not-start" and used(world) == 1


def test_a_task_that_shows_up_at_the_last_look_is_used(world, monkeypatch):
    cid = fire(world)
    world.after_create = TimeoutError("read timeout")
    world.minutes(1)
    # AWS lists it only from the moment the start is given up.
    monkeypatch.setattr(desk.alarm_trigger, "find_task", lambda *_, **__: None)
    look = desk._last_look
    monkeypatch.setattr(desk, "_last_look", lambda c: monkeypatch.setattr(desk.alarm_trigger, "find_task", world.find_task) or look(c))
    world.create_fails = [refused("ThrottlingException")] * 99
    world.minutes(40)
    assert cases.get(cid)["state"] == "INVESTIGATING" and used(world) == 1 and "hand-over" not in world.keys()


# --- tickets -----------------------------------------------------------------------------------

def test_a_ticket_is_investigated_and_the_request_fits_the_real_api(world, monkeypatch):
    client = boto3.client("devops-agent", region_name="eu-north-1")
    monkeypatch.setattr(desk.alarm_trigger, "client", lambda: client)
    cid = ticket(world, text="x" * 20_000)
    with Stubber(client) as stub:
        stub.add_response("create_backlog_task", {"task": {
            "agentSpaceId": "space-a1", "taskId": "t-1", "title": "x", "taskType": "INVESTIGATION", "priority": "MEDIUM",
            "status": "PENDING_START", "createdAt": 0, "updatedAt": 0, "version": 1}}, {
            "agentSpaceId": "space-a1", "taskType": "INVESTIGATION", "title": "ServiceNow INC0010001", "description": ANY, "priority": "MEDIUM",
            "reference": {"system": "ServiceNow", "title": "INC0010001", "referenceId": "a" * 32,
                          "referenceUrl": "https://example.service-now.com/x", "associationId": "assoc-a1"},
            "clientToken": hashlib.sha256(f"{cid}/1".encode()).hexdigest()})
        world.minutes(2)
        stub.assert_no_pending_responses()
    assert cases.get(cid)["state"] == "INVESTIGATING" and world.db.get("INCIDENT", "t-1")["source"] == "ticket"


def test_a_closed_ticket_needs_nobody(world):
    cid = ticket(world)
    world.ticket = {**world.ticket, "active": False}
    world.minutes(2)
    assert (cases.get(cid)["state"], cases.get(cid)["reason"]) == ("SETTLED", "ticket-closed") and not world.sent


def test_a_closed_ticket_with_an_alarm_that_is_still_on_is_looked_into_again(world):
    cid, on = ticket(world), fire(world, SYMPTOM)
    world.minutes(1)
    assert cases.join(on, cid)
    cases.hand_over(cid, "no-findings")
    assert cases.restart(cid, "op") == "restarted"
    world.ticket = {**world.ticket, "active": False, "updatedOn": "2026-12-11 10:50:00"}
    cases.open_ticket(world.ticket)
    assert cases.get(cid)["state"] == "NEW"
    world.minutes(2)
    assert cases.get(cid)["state"] == "INVESTIGATING" and cases.shown(cases.get(on)) == "Working on it"


@pytest.mark.parametrize("answer", [None, RuntimeError("ServiceNow is down")])
def test_a_ticket_we_cannot_read_goes_to_a_person(world, answer):
    cid = ticket(world)
    world.ticket = answer
    world.minutes(6)
    case = cases.get(cid)
    assert case["reason"] == "could-not-start" and "could not be read in ServiceNow" in case["reasonText"]
    assert world.keys() == ["hand-over"]


def test_a_ticket_without_a_project_asks_a_person(world):
    cid = ticket(world)
    world.decision = decision("unknown", code="no-project", detail="It mentions acme-ab/orders.")
    world.minutes(2)
    assert cases.get(cid)["reason"] == "no-project" and "acme-ab/orders" in world.sent[0][2]["why"]
    assert "group" in world.sent[0][2]["todo"][0]


def test_a_ticket_that_names_an_alarm_joins_its_case(world):
    alarm_case = fire(world)
    world.minutes(1)
    cid = ticket(world, text="The alarm orders-errors is on")
    world.minutes(1)
    assert cases.get(cid)["joinedTo"] == alarm_case and len(world.tasks) == 1


def test_an_alarm_after_the_ticket_takes_the_ticket_with_it(world, monkeypatch):
    monkeypatch.setenv("SERVICENOW_MODE", "read")
    monkeypatch.setattr(alarms, "every", lambda children_of="": [alarm(world)])
    cid = ticket(world, text="The alarm orders-errors worries me")
    world.minutes(1)
    assert cases.get(cid)["state"] == "INVESTIGATING"
    alarm_case = fire(world)
    world.minutes(1)
    assert cases.get(cid)["joinedTo"] == alarm_case


def test_a_ticket_that_joins_while_the_alarm_starts_keeps_the_fix_for_a_person(world, monkeypatch):
    monkeypatch.setenv("SERVICENOW_MODE", "read")
    monkeypatch.setattr(alarms, "every", lambda children_of="": [alarm(world)])
    monkeypatch.setattr(desk.accounts, "outside", lambda *a: False)
    cid = ticket(world, text="The alarm orders-errors worries me")
    world.minutes(1)
    assert cases.get(cid)["taskId"] and not cases.get(cid)["outside"]
    alarm_case = fire(world)
    world.minutes(1)
    assert cases.get(cid)["joinedTo"] == alarm_case and cases.get(alarm_case)["state"] == "INVESTIGATING"
    assert cases.get(alarm_case)["outside"] is True


def apart(world, monkeypatch, for_alarm=NO_PROJECT):
    """The ticket's group has a project with an agent, the alarm has none."""
    monkeypatch.setenv("SERVICENOW_MODE", "read")
    monkeypatch.setattr(alarms, "every", lambda children_of="": [alarm(world)])
    monkeypatch.setattr(desk.projects, "decide_alarm", lambda alarm: for_alarm)


@pytest.mark.parametrize("when", ["waits for a person", "over again", "at the same time"])
def test_a_ticket_with_an_agent_does_not_follow_an_alarm_nobody_looks_into(world, monkeypatch, when):
    apart(world, monkeypatch)
    alarm_case = fire(world)
    if when != "at the same time":
        world.minutes(1)
        assert cases.get(alarm_case)["state"] == "HANDED_OVER"
    if when == "over again":
        cases.alarm_ok(ARN)
        assert cases.get(alarm_case)["state"] == "SETTLED"
    cid = ticket(world, text="The alarm orders-errors is on")
    if when == "at the same time":
        desk.run(f"{cid}#1#start#desk")
    world.minutes(2)
    assert cases.get(cid)["state"] == "INVESTIGATING" and len(world.tasks) == 1


def test_an_alarm_without_an_agent_does_not_take_a_ticket_away_from_its_agent(world, monkeypatch):
    apart(world, monkeypatch)
    cid = ticket(world, text="The alarm orders-errors worries me")
    world.minutes(1)
    alarm_case = fire(world)
    world.minutes(2)
    assert (cases.get(cid)["state"], cases.get(cid)["taskId"]) == ("INVESTIGATING", "task-1")
    assert cases.get(alarm_case)["reason"] == "no-project"


@pytest.mark.parametrize("why", ["paused", "daily-limit", "no-findings"])
def test_an_alarm_without_an_agent_does_not_close_a_ticket_that_waits_for_a_person(world, monkeypatch, why):
    """The ticket has a project of its own. An alarm that nobody looked into says nothing about it when it is OK again."""
    apart(world, monkeypatch)
    cid = ticket(world, text="The alarm orders-errors worries me")
    if why == "no-findings":
        world.minutes(1)
    cases.hand_over(cid, why)
    cases.update(cid, {"mentions": {ARN}})
    fire(world)
    world.minutes(2)
    cases.alarm_ok(ARN)
    world.minutes(2)
    assert cases.get(cid)["state"] == "HANDED_OVER" and cases.shown(cases.get(cid)) == "Waiting for you"


def test_a_ticket_without_an_agent_still_follows_an_alarm_without_one(world, monkeypatch):
    apart(world, monkeypatch)
    alarm_case = fire(world)
    world.minutes(1)
    world.decision = NO_PROJECT
    cid = ticket(world, text="The alarm orders-errors is on")
    world.minutes(1)
    assert cases.get(cid)["joinedTo"] == alarm_case


def test_without_servicenow_no_alarm_looks_for_tickets(world, monkeypatch):
    """That reads every ticket case, and there are none."""
    monkeypatch.setattr(cases, "tickets_about", lambda arn: 1 / 0)
    cid = fire(world)
    assert world.minutes(1) == 0 and cases.get(cid)["state"] == "INVESTIGATING"


def test_a_ticket_does_not_follow_an_ignored_or_old_alarm(world):
    ignored = fire(world)
    cases.move(ignored, ("NEW",), "IGNORED", reason="tag-ignore")
    old = fire(world, SYMPTOM)
    world.minutes(1)
    world.tick(25 * HOUR)
    world.db.items[("ROUTE", ARN)]["seenAt"] = world.now
    cid = ticket(world, text="orders-errors and symptom-orders-5xx")
    world.minutes(1)
    assert cases.get(cid)["state"] == "INVESTIGATING" and old


def test_investigate_again_does_not_join_the_ticket_once_more(world):
    fire(world)
    world.minutes(1)
    cid = ticket(world, text="orders-errors")
    world.minutes(1)
    cases.hand_over(cases.get(cid)["joinedTo"], "no-findings")
    assert cases.restart(cid, "op") == "restarted"
    world.minutes(2)
    assert cases.get(cid)["state"] == "INVESTIGATING" and cases.get(cid)["attempt"] == 2


# --- say ---------------------------------------------------------------------------------------

def told(world, code="no-code-fix"):
    """A handed-over case of a project with its own Slack channel."""
    world.db.items[("REPO", "orders")] = {"pk": "REPO", "sk": "orders", "slackChannel": "C0ORDERS1"}
    cid = fire(world)
    world.minutes(2)
    world.sent.clear()
    cases.hand_over(cid, code)
    return cid


def test_a_message_about_no_case_goes_to_the_alert_email_when_the_default_channel_fails(world, monkeypatch):
    monkeypatch.setenv("ALERT_EMAILS_SET", "true")
    world.send_fails["slack-default"] = notify.NotDelivered("Slack did not take it.")
    cases.tell("limit-x", notify.note("limit-80", notify.UPDATE, "16 of 20 investigations for today are used."))
    world.minutes(90)
    assert world.keys("email") == ["limit-80"] and not world.db.jobs()


def test_a_failing_channel_is_retried_and_the_default_channel_hears_it_after_three(world):
    cid = told(world)
    world.send_fails["slack"] = notify.NotDelivered("Slack did not take it.")
    assert world.minutes(3) == 0 and not world.sent
    world.minutes(2)
    assert world.keys("slack-default") == ["hand-over"]
    failed = world.minutes(80)
    case = cases.get(cid)
    assert failed == 1 and case["delivery"] == "ok" and not world.db.jobs()  # one e-mail; somebody was reached
    assert any("Slack did not take it." in line["text"] for line in case["timeline"])


def test_a_channel_that_works_again_gets_the_message_once(world):
    told(world)
    world.send_fails["slack"] = notify.NotDelivered("busy", retry_after=300)
    world.minutes(1)
    world.send_fails.clear()
    world.minutes(4)
    assert not world.sent  # it asked for five minutes
    world.minutes(3)
    assert world.keys("slack") == ["hand-over"] and not world.keys("slack-default")


def test_an_unexpected_error_never_shows_its_text(world, caplog):
    cid = told(world)
    world.send_fails["slack"] = ValueError("https://secret.example.com/?sig=abc")
    world.minutes(1)
    (job,) = world.db.jobs("say")
    assert "ValueError" in job["lastError"] and "secret" not in job["lastError"] + caplog.text + str(cases.get(cid)["timeline"])


@pytest.mark.parametrize("fails,times", [(3, 1), (4, 2)])
def test_a_sent_message_is_stored_when_the_table_fails_a_few_times(world, monkeypatch, fails, times):
    told(world)
    real, left, waited = cases.sent, [None] * fails, []

    def flaky(job):
        if left:
            left.pop()
            raise ClientError({"Error": {"Code": "InternalServerError", "Message": "no"}}, "TransactWriteItems")
        return real(job)
    monkeypatch.setattr(cases, "sent", flaky)
    monkeypatch.setattr(desk.time, "sleep", waited.append)
    (sk,) = [j["sk"] for j in world.db.jobs("say") if j["target"] == "slack"]
    if times == 1:
        assert desk.handler({"jobs": [sk]}) == {"ran": 1, "failed": 0}
    else:  # it stays in the list, and the run says so
        with pytest.raises(desk.DeskFailed):
            desk.handler({"jobs": [sk]})
    assert world.keys("slack") == ["hand-over"] and waited == [1, 2, 4]
    assert bool([j for j in world.db.jobs("say") if j["sk"] == sk]) == (times == 2)


@pytest.mark.parametrize("make,first,again", [
    (fire, "The alarm orders-5xx went off.", "The agent looks at the alarm orders-5xx now."),
    (ticket, "The ticket INC0010001 came in.", "The agent looks at the ticket INC0010001 now."),
])
def test_a_second_look_does_not_say_that_it_just_came_in(world, make, first, again):
    cid = make(world)
    world.minutes(2)
    cases.hand_over(cid, "no-findings")
    cases.restart(cid, "op")
    world.minutes(2)
    assert [note["headline"].replace(ARN.split(":", 6)[6], "orders-5xx") for where, key, note in world.sent
            if (where, key) == ("slack-default", "working")] == [first, again]


def test_nobody_reached_is_red_and_fails_the_run(world):
    world.db.items.pop(("SETTING", "notify"))
    cid = fire(world)
    world.decision = NO_PROJECT
    assert world.minutes(2) == 1
    assert cases.get(cid)["delivery"] == "failed" and not world.db.jobs()


def test_one_failing_job_does_not_stop_the_others(world, monkeypatch):
    first, second = fire(world), fire(world, SYMPTOM)
    real = cases.get
    monkeypatch.setattr(cases, "get", lambda cid: 1 / 0 if cid == first else real(cid))
    with pytest.raises(desk.DeskFailed):
        desk.handler({"jobs": [j["sk"] for j in world.db.jobs()]})
    assert real(second)["state"] == "INVESTIGATING"


def test_messages_of_a_case_go_out_in_order_and_a_late_working_note_is_dropped(world):
    cid = told(world)
    world.send_fails["slack"] = notify.NotDelivered("down")
    world.minutes(1)
    cases.say(cid, notify.note("update-1", notify.UPDATE, "More is known."))
    world.send_fails.clear()
    (later,) = [j["sk"] for j in world.db.jobs("say") if j["key"] == "update-1"]
    assert desk.handler({"jobs": [later]}) == {"ran": 1, "failed": 0} and not world.sent
    world.minutes(3)
    assert world.keys("slack") == ["hand-over", "update-1"]
    cases.restart(cid, "op")
    world.minutes(1)
    cases.hand_over(cid, "no-findings")
    world.sent.clear()
    world.minutes(3)
    assert world.keys("slack") == ["hand-over"]


@pytest.mark.parametrize("meanwhile", ["taken", "closed", "handed over again", "nothing"])
def test_a_reminder_that_could_not_be_sent_is_dropped_when_it_is_no_longer_true(world, meanwhile):
    cid = told(world)
    world.minutes(1)
    cases.say(cid, notify.note("reminder", notify.NEEDS_YOU, "Nobody has taken this yet."))
    world.send_fails["slack"] = notify.NotDelivered("down")
    world.minutes(1)
    if meanwhile == "taken":
        cases.take(cid, "a person")
    elif meanwhile == "closed":
        cases.done(cid, "a person")
    elif meanwhile == "handed over again":
        cases.move(cid, ("HANDED_OVER",), "PR_OPEN")
        cases.hand_over(cid, "fix-closed", late=True)
    world.send_fails.clear()
    world.minutes(3)
    assert ("reminder" in world.keys("slack")) == (meanwhile == "nothing") and not world.db.jobs("say")


def test_a_message_about_no_case_is_sent(world):
    cases.tell("test-1", notify.note("test", notify.TEST, "Hello"), to=["email"])
    world.minutes(1)
    assert world.keys("email") == ["test"] and not world.db.jobs()


def test_ticket_notes_follow_the_mode_and_the_pause(world, monkeypatch):
    monkeypatch.setenv("SERVICENOW_MODE", "notes")
    ticket(world)
    world.minutes(1)
    cases.set_pause(True, "op")
    world.minutes(20)
    assert not world.notes and world.keys() == ["working"]
    cases.set_pause(False, "op")
    world.minutes(16)
    assert world.notes == ["working"]
    cid = world.db.all("CASE")[0]["sk"]
    cases.hand_over(cid, "no-findings")
    monkeypatch.setenv("SERVICENOW_MODE", "read")  # changed while a note waits
    world.minutes(2)
    assert world.notes == ["working"] and not world.db.jobs()
    assert not any("sent" in line["text"].lower() and "servicenow" in line["text"].lower() for line in cases.get(cid)["timeline"][-2:])


# --- follow, poll and the run itself --------------------------------------------------------------

def test_a_follow_job_is_retried_until_it_works(world, monkeypatch):
    ids = storm(world, 3)
    world.minutes(2)
    cases.hand_over(ids[0], "no-findings")
    real, down = cases.follow, [True]
    monkeypatch.setattr(cases, "follow", lambda cid: 1 / 0 if down else real(cid))
    assert world.minutes(3) == 0
    assert world.minutes(90) >= 1  # after a while the operators hear it
    down.clear()
    world.minutes(32)
    assert cases.get(ids[2])["outcome"] == "HANDED_OVER" and not world.db.jobs()


def test_servicenow_is_read_only_by_the_run_of_every_minute_and_only_when_on(world, monkeypatch):
    world.minutes(1)
    assert world.polls == 0
    monkeypatch.setenv("SERVICENOW_MODE", "read")
    desk.handler({"jobs": []})
    assert world.polls == 0
    world.minutes(1)
    assert world.polls == 1


@pytest.mark.parametrize("trouble", ["overdue", "raises"])
def test_servicenow_that_cannot_be_read_fails_the_run_after_the_jobs_are_done(world, monkeypatch, trouble):
    monkeypatch.setenv("SERVICENOW_MODE", "read")
    fire(world)
    if trouble == "raises":
        world.poll_fails = RuntimeError("our table did not answer")
    world.overdue = trouble == "overdue"
    assert world.minutes(2) == 2 and len(world.tasks) == 1
    world.poll_fails, world.overdue = None, False
    assert world.minutes(2) == 0


def test_a_job_that_is_gone_is_no_error(world):
    assert desk.handler({"jobs": ["gone#1#start#desk"]}) == {"ran": 0, "failed": 0}


def test_it_stops_before_its_time_is_up_and_the_next_run_goes_on(world):
    fire(world), fire(world, SYMPTOM)
    left = [200_000, 50_000, 50_000]
    desk.handler({"detail-type": "Scheduled Event"}, NS(get_remaining_time_in_millis=lambda: left.pop(0)))
    assert len(world.tasks) == 1
    world.minutes(1)
    assert len(world.tasks) == 2


def test_a_ticket_hears_that_only_the_tickets_have_used_their_part(world, monkeypatch):
    monkeypatch.setenv("MAX_INVESTIGATIONS_PER_DAY", "4")
    world.db.items[("COUNT", "2026-12-11#investigations")] = {"pk": "COUNT", "sk": "2026-12-11#investigations", "n": 2, "tickets": 2, "told": 1}
    cid = ticket(world)
    world.minutes(2)
    case = cases.get(cid)
    assert case["reason"] == "ticket-limit" and "their half" in case["reasonText"] and "tomorrow" in case["todo"][0] and not world.tasks
# --- agents with other tools --------------------------------------------------------------------------

def test_the_case_remembers_that_its_agent_could_read_outside(world):
    row = {"pk": "AGENT", "sk": "a1", "id": "a1", "name": "Pixel"}
    world.db.items[("AGENT", "a1")] = row
    cid = fire(world)
    world.minutes(1)
    assert cases.get(cid)["outside"] is False and world.tasks


@pytest.mark.parametrize("agent", [{"tools": ["svc-1"]}, {"applied": {"tools": {"svc-1": {}}}}, None])
def test_the_case_is_marked_before_the_task_is_made(world, agent):
    if agent is not None:
        world.db.items[("AGENT", "a1")] = {"pk": "AGENT", "sk": "a1", "id": "a1", "name": "Pixel", **agent}
    seen, real = [], world.create_backlog_task
    world.create_backlog_task = lambda **kw: seen.append(cases.get(cid)["outside"]) or real(**kw)
    cid = fire(world)
    world.minutes(1)
    assert seen == [True] and cases.get(cid)["outside"] is True


def test_a_tool_taken_off_between_two_tries_of_one_start_still_counts(world):
    row = world.db.items[("AGENT", "a1")] = {"pk": "AGENT", "sk": "a1", "id": "a1", "name": "Pixel", "tools": ["svc-1"]}
    world.create_fails = [refused("ThrottlingException")]
    cid = fire(world)
    world.minutes(1)
    assert not world.tasks and cases.get(cid)["outside"] is True
    row["tools"] = []
    world.minutes(3)
    assert world.tasks and cases.get(cid)["outside"] is True


def test_investigate_again_after_the_tool_is_gone_still_counts_as_outside(world):
    row = world.db.items[("AGENT", "a1")] = {"pk": "AGENT", "sk": "a1", "id": "a1", "name": "Pixel", "tools": ["svc-1"]}
    cid = fire(world)
    world.minutes(1)
    cases.hand_over(cid, "investigation-failed", now=world.now)
    row["tools"] = []
    assert cases.restart(cid, "a person", now=world.now) == "restarted"
    world.minutes(2)
    assert len(world.tasks) == 2 and cases.get(cid)["outside"] is True
