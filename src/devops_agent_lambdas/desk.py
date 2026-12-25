"""The desk: the one Lambda that runs the jobs of cases (cases.py) and sends messages.

Only the desk may send to Slack, Teams, e-mail, ServiceNow and Jira, and only it starts investigations when
the crew room is on. Other Lambdas change a case; the jobs that causes are stored with the change.

handler(event, context) gets one of two events:

    {"jobs": ["<job sk>", ...]}          from cases.wake(), right after jobs were stored. Run these.
                                         One that is gone, not due or taken by another run is no error.
    {"source": "aws.events", "detail-type": "Scheduled Event", ...}
                                         every minute. Run cases.due_jobs() (at most 20, and stop with
                                         60 seconds left), then servicenow.poll() unless SERVICENOW_MODE
                                         is 'off'. This finds everything a lost wake-up left behind.

It returns {"ran": n, "failed": n}, and raises DeskFailed at the END of the run when a message was given
up, nobody could be reached, or ServiceNow was unreadable for 15 minutes: that raises the errors alarm.
One job that fails never stops the others.

A job is claimed first (cases.claim_job: 300 s for start, 120 s for say and follow) and is then one of:

    start    decide the project, then create the investigation
    say      send job["note"] to job["target"]
    follow   cases.follow(job["caseId"])
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from typing import Any

from botocore.exceptions import ClientError

from . import accounts, alarm_trigger, alarms, cases, notify, projects, slack

LOG = logging.getLogger(__name__)
LOG.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

MINUTE = 60
START_LEASE, LEASE = 300, 180                   # seconds a claimed job is ours; one message can take two minutes
START_DELAYS = [m * MINUTE for m in (1, 2, 5)]  # and 5 again until START_LIMIT
START_DELAYED = 10 * MINUTE                     # then people hear that we keep trying
LOOKUP_TRIES = 3
SAY_DELAYS = [m * MINUTE for m in (1, 1, 2, 5, 10, 15, 30)]
SAY_TRIES = 8
MAX_WAIT = 60 * MINUTE                          # whatever the other side asks for
STORE_PAUSES = (1, 2, 4)                        # seconds between the tries to store that a message was sent
ENOUGH_TIME = 60_000                            # milliseconds a job needs to be worth starting
# AWS says no and will say it again: a person gets the case at once.
REFUSED = {"AccessDeniedException", "ResourceNotFoundException", "ValidationException", "InvalidParameterException",
           "ServiceQuotaExceededException"}


class DeskFailed(Exception):
    """Something could not be delivered or read; failing the run raises the desk's errors alarm."""


def _servicenow() -> Any:
    from . import servicenow  # only where SERVICENOW_MODE is on
    return servicenow


def _jira() -> Any:
    from . import jira  # only where Jira is connected
    return jira


def _mode() -> str:
    return os.environ.get("SERVICENOW_MODE") or "off"


def handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    woken = "jobs" in event
    ran = failed = 0
    for sk in event["jobs"] if woken else [job["sk"] for job in cases.due_jobs()]:
        if not _time_left(context):
            break  # the next run finds the rest
        try:
            done = run(sk)
        except Exception:  # noqa: BLE001 - its lease runs out and it is run again; the others go on
            LOG.exception("job %s failed", sk)
            done = False
        ran += done is not None
        failed += done is False
    if not woken and _mode() != "off" and _time_left(context):
        failed += not _poll()
    if ran:
        LOG.info(json.dumps({"msg": "desk run", "ran": ran, "failed": failed}))
    if failed:
        raise DeskFailed(f"{failed} of the things to send or read failed; see the log above and the crew room")
    return {"ran": ran, "failed": 0}


def _time_left(context: Any) -> bool:
    return context is None or context.get_remaining_time_in_millis() > ENOUGH_TIME


def run(sk: str) -> bool | None:
    """None: not ours to run now. False: people have to know that it failed."""
    job = cases.claim_job(sk, START_LEASE if sk.endswith("#start#desk") else LEASE)
    if not job:
        return None
    return {"start": start, "say": say, "follow": follow}[job["kind"]](job)


def _poll() -> bool:
    """Read new tickets. False when ServiceNow could not be read for 15 minutes, or its tickets not stored."""
    try:
        return not _servicenow().poll().get("overdue")
    except Exception:  # noqa: BLE001 - the jobs of this run are done; the next run reads the same tickets
        LOG.exception("could not read the tickets of ServiceNow")
        return False


# --- say and follow --------------------------------------------------------------------------

def say(job: dict[str, Any]) -> bool:
    case = cases.get(job["caseId"]) if job["caseId"] else None
    target = job["target"]
    ticket = target in notify.TICKETS
    if cases.outdated(job, case):
        cases.finish_job(job)
        return True
    if target == notify.NOBODY:
        return not cases.gave_up(job, "no channel and no alert e-mail is set up")
    if cases.waits_for(job, case):
        cases.postpone_job(job, MINUTE)
        return True
    if ticket and cases.paused():
        cases.postpone_job(job, 15 * MINUTE)
        return True
    final = False
    try:
        wanted = True
        if ticket:
            module = _jira() if target == notify.JIRA else _servicenow()
            wanted = module.write(case, job["note"])  # False: not wanted any more
        else:
            notify.send(case or {}, job["note"], target)
    except notify.ChannelGone as exc:
        cases.gave_up(job, str(exc), gone=True)
        return True
    except notify.NotYet as exc:
        cases.postpone_job(job, exc.seconds)
        return True
    except notify.NotDelivered as exc:
        error, wait, final = str(exc), min(exc.retry_after, MAX_WAIT), exc.final
    except Exception as exc:  # noqa: BLE001 - its text could hold an address, so it stays out of the log and the crew room
        LOG.error("could not send %s: %s", job["sk"], type(exc).__name__)
        error, wait = f"an unexpected error ({type(exc).__name__})", 0
    else:
        _store(cases.sent if wanted else cases.finish_job, job)
        return True
    if final or job["attempts"] >= SAY_TRIES:
        return not cases.gave_up(job, error)
    if job["attempts"] >= cases.FALL_BACK_TRIES:
        cases.fall_back(job)
    cases.retry_job(job, error, max(wait, SAY_DELAYS[job["attempts"] - 1]))
    return True


def _store(step: Any, job: dict[str, Any]) -> None:
    """The message is out. While that is not stored it is sent again later, so a table that fails now and then is asked a few times."""
    for pause in STORE_PAUSES:
        try:
            step(job)
            return
        except Exception:  # noqa: BLE001 - the last try below raises
            LOG.warning("could not store that %s was sent; trying again", job["sk"], exc_info=True)
            time.sleep(pause)
    step(job)


def follow(job: dict[str, Any]) -> bool:
    try:
        cases.follow(job["caseId"])
    except Exception as exc:  # noqa: BLE001 - tried until it works: a joined ticket waits for it
        LOG.exception("could not update the cases joined to %s", job["caseId"])
        cases.retry_job(job, str(exc), SAY_DELAYS[min(job["attempts"], len(SAY_DELAYS)) - 1])
        return job["attempts"] < SAY_TRIES
    cases.finish_job(job)
    return True


# --- start -----------------------------------------------------------------------------------

def start(job: dict[str, Any]) -> bool:
    """Every way out leaves the case investigated, ended or handed over, or the job due again."""
    case = cases.get(job["caseId"])
    if case and case["state"] == cases.NEW and case["attempt"] == job["attempt"]:
        try:
            _start(job, case)
        except Exception as exc:  # noqa: BLE001 - whatever it is, a person hears about it in time
            LOG.exception("could not start case %s", case["sk"])
            if _again_later(job, case, exc):
                return True
    cases.finish_job(job)
    return True


def _again_later(job: dict[str, Any], case: dict[str, Any], exc: Exception) -> bool:
    """Due again. After 10 minutes people hear that we keep trying, after 30 a person gets the case (False)."""
    cid, attempt = case["sk"], case["attempt"]
    age = int(time.time()) - max(case["stateAt"], case.get("holdUntil") or 0)
    if age >= cases.START_LIMIT:
        sure, task = _last_look(cid)
        if task:
            _under_way(cid, attempt, task)
            return False
        if sure:
            cases.unreserve(cid, attempt)
        _give(case, "could-not-start")
        return False
    if age >= START_DELAYED:
        # WORKING, so that it is dropped when the start works before it is sent.
        cases.say(cid, notify.note("start-delayed", notify.WORKING, f"We could not start on the {_name(case)} yet. We keep trying.",
                                   happened=_happened(case), todo=["If this is urgent, look at it yourself now."],
                                   waiting="If it has not started after 30 minutes, you get it."), attempt=attempt)
    delay = START_DELAYS[min(job["attempts"], len(START_DELAYS)) - 1]
    # Not later than the next of the two limits.
    cases.retry_job(job, str(exc), min([delay, *(limit - age for limit in (START_DELAYED, cases.START_LIMIT) if limit > age)]))
    return True


def _start(job: dict[str, Any], case: dict[str, Any]) -> None:
    cid, attempt, alarm = case["sk"], case["attempt"], case.get("alarm")
    if job["attempts"] > 1:
        task = _started_before(case)
        if task:
            return _under_way(cid, attempt, task)
    if case.get("test"):
        return _start_test(job, case)
    if alarm and case.get("holdUntil") and alarms.state(alarm["arn"]) == alarms.OK:
        cases.move(cid, (cases.NEW,), cases.SETTLED, reason="alarm-ok", attempt=attempt)
        return None

    ticket: dict[str, Any] = {}
    if not alarm:
        try:
            ticket = _servicenow().load(case) or {}
        except Exception:
            if job["attempts"] < LOOKUP_TRIES:
                raise
            LOG.exception("could not read the ticket of case %s", cid)
        if not ticket:
            return _give(case, "could-not-start", detail="The ticket could not be read in ServiceNow.")
        if not ticket["active"] and cases.others_done(case):  # else an alarm or ticket joined to it still needs an answer
            cases.move(cid, (cases.NEW,), cases.SETTLED, reason="ticket-closed", attempt=attempt)
            return None
    decision = _decide(job, case, ticket)
    if decision.verdict == "ignored":
        cases.move(cid, (cases.NEW,), cases.IGNORED, reason=decision.code, detail=decision.detail, attempt=attempt)
        return None
    if attempt == 1 and _joined(job, case, ticket, decision):
        return None

    agent, todo = decision.agent, []
    if not agent:
        todo = _how_to_place(case, decision)
        # The main agent cannot read another account, so a person is asked about an alarm from there.
        if not alarm or not alarms.here(alarm["arn"]) or not alarm_trigger.symptom(alarm["name"], _prefixes()):
            return _unplaced(case, decision, todo)
        if decision.code == "lookup-failed":
            routing_failed(alarm["name"])
        agent = _main_agent()
    # Stored before anything can hand the case over: its project's own channel hears it.
    owner = os.environ.get("GITHUB_OWNER", "")
    address = f"https://github.com/{owner}/{decision.repo}" if owner and decision.agent else ""
    cases.update(cid, {"repo": decision.repo, "how": decision.how, "links": {"repo": address}}, attempt=attempt)
    if cases.paused():
        return _give(case, "paused")
    if decision.agent and alarm:
        parent = cases.storm_parent(case, decision.repo)
        if parent and cases.join(cid, parent, "storm"):
            return None
    limit = int(os.environ.get("MAX_INVESTIGATIONS_PER_DAY") or 20)
    if not cases.reserve(cid, limit):
        return _give(case, "ticket-limit" if not alarm and cases.tickets_full(limit) else "daily-limit")

    # Stored before the task is made: a run after a crash looks for the task in this Agent Space.
    # Without an agent of its own the project stays on the case, for its channel. The main agent has no id,
    # and that keeps it away from the project's code (cases.incident_op).
    unread = accounts.cannot_read(agent["id"], alarm["arn"]) if alarm else ""
    todo = [f"{unread} Finish the link in the crew room (Setup, More AWS accounts)."] if unread else todo
    cases.update(cid, {
        "agentId": agent["id"], "agentName": agent["name"], "agentSpaceId": agent["agentSpaceId"],
        "associationId": agent["associationId"], "todo": todo,
        "links": {"investigation": agent.get("appUrl") or ""},
        # Never taken back: the task may exist since an earlier run of this job, or go on from an earlier attempt, and
        # a ticket that joined a moment ago can have set it since we read the case.
        **({"outside": True} if accounts.outside(agent["id"], alarm["arn"] if alarm else "") else {}),
    }, line=unread, attempt=attempt)
    try:
        task = alarm_trigger.client().create_backlog_task(**_task(case, ticket, decision, agent, unread))["task"]
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in REFUSED:
            raise
        LOG.error("AWS refused the investigation of case %s: %s", cid, exc)
        sure, task = _last_look(cid) if job["attempts"] > 1 else (True, None)
        if task:
            return _under_way(cid, attempt, task)
        if sure:
            cases.unreserve(cid, attempt)
        return _give(case, "could-not-start", detail=f"AWS refused it ({exc.response['Error']['Code']}).")
    return _under_way(cid, attempt, task)


def _start_test(job: dict[str, Any], case: dict[str, Any]) -> None:
    """The test case of Setup: made for one project, about an alarm that does not exist. So nothing is looked
    up or joined, and AWS is not asked about the alarm. The rest is the way of every case."""
    cid, attempt = case["sk"], case["attempt"]
    agent = projects.agent_for(case["repo"])
    if not agent:
        return _give(case, "test-no-agent")
    if cases.paused():
        return _give(case, "paused")
    if not cases.reserve(cid, int(os.environ.get("MAX_INVESTIGATIONS_PER_DAY") or 20)):
        return _give(case, "daily-limit")
    cases.update(cid, {"agentId": agent["id"], "agentName": agent["name"], "agentSpaceId": agent["agentSpaceId"],
                       "associationId": agent["associationId"], "links": {"investigation": agent.get("appUrl") or ""}}, attempt=attempt)
    try:
        task = alarm_trigger.client().create_backlog_task(**_test_task(case, agent))["task"]
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in REFUSED:
            raise
        LOG.error("AWS refused the test case %s: %s", cid, exc)
        sure, task = _last_look(cid) if job["attempts"] > 1 else (True, None)
        if not task:
            if sure:
                cases.unreserve(cid, attempt)
            return _give(case, "could-not-start", detail=f"AWS refused it ({exc.response['Error']['Code']}).")
    return _under_way(cid, attempt, task)


def _test_task(case: dict[str, Any], agent: dict[str, Any]) -> dict[str, Any]:
    ref = cases.ref_of(case)
    settings = {"agent_space_id": agent["agentSpaceId"], "association_id": agent["associationId"],
                "priority": os.environ.get("INVESTIGATION_PRIORITY") or "HIGH"}
    return {**alarm_trigger.build_task(case["alarm"], settings, None, ref=ref), "title": case["title"][:alarm_trigger.MAX_TITLE], "description": "\n".join([
        f"Case: {ref}", "",
        "This is a test from the crew room. Nothing is wrong, and the alarm it names does not exist in CloudWatch.",
        f"It checks that you can work on the repository {case['repo']} and that your answer reaches the team.", "",
        "Keep it short. Say in two or three sentences what this repository does and what you can see of it, and that this was a test.",
        "Do not look for a cause, do not propose changes, and do not open issues or pull requests."])}


def _started_before(case: dict[str, Any]) -> dict[str, Any] | None:
    """The task an earlier run of this attempt made, when that run did not live to store it."""
    if not case["agentSpaceId"]:
        return None
    try:
        return alarm_trigger.find_task(case["agentSpaceId"], cases.ref_of(case), since=case["stateAt"])
    except ClientError as exc:
        if exc.response["Error"]["Code"] in REFUSED:
            return None  # the space of an earlier attempt can be gone
        raise


def _last_look(cid: str) -> tuple[bool, dict[str, Any] | None]:
    """(are we sure, the task of this attempt or None), before a start is given up. An earlier try can
    have made a task and lost the answer; when AWS does not say, its place of the day stays counted."""
    case = cases.get(cid)
    if not case or not case["agentSpaceId"]:
        return True, None  # that is stored before a task is made
    try:
        return True, alarm_trigger.find_task(case["agentSpaceId"], cases.ref_of(case), since=case["stateAt"])
    except Exception:  # noqa: BLE001 - a person gets the case either way
        LOG.warning("could not look for a task of case %s", cid, exc_info=True)
        return False, None


def _under_way(cid: str, attempt: int, task: dict[str, Any]) -> None:
    """The case, the record for the fixer and the message are stored together."""
    case = cases.get(cid)
    if not case:
        return
    if case.get("test"):
        note = notify.note(cases.TEST_START, notify.TEST, "Test: this is how a message looks. Nothing is wrong.",
                           did=f"{case['agentName']} looks at a made-up alarm of {case['repo']}.", waiting="You get one more message when it is done.")
        cases.move(cid, (cases.NEW,), cases.INVESTIGATING, {"taskId": task["taskId"], "executionId": task.get("executionId") or "",
                                                          "priority": task.get("priority") or ""}, note, attempt=attempt, also=[cases.incident_op(case, task)])
        return
    # The project's own choice; what a merge does is said with the pull request.
    fixes = case["agentId"] and case["repo"] and cases.effective_policy(
        projects.repo_item(case["repo"]), os.environ.get("CODE_FIXES_ENABLED") == "true", False, case["source"]) != "look"
    note = notify.note(
        "working", notify.WORKING, f"The agent looks at the {_name(case)} now." if case["attempt"] > 1 else f"{_subject(case)}.", happened=_happened(case),
        did=f"{case['agentName']} is finding out why.", todo=case["todo"],
        waiting="When the cause is known, you get a fix to check or are told what to do." if fixes
        else "When the cause is known, you are told what it is and what to do.")
    cases.move(cid, (cases.NEW,), cases.INVESTIGATING, {
        "taskId": task["taskId"], "executionId": task.get("executionId") or "", "priority": task.get("priority") or "",
        "todo": [],  # said now; a later hand-over has its own
    }, note, attempt=attempt, also=[cases.incident_op(case, task)])


def _decide(job: dict[str, Any], case: dict[str, Any], ticket: dict[str, Any]) -> Any:
    try:
        return projects.decide_ticket(ticket, cases.setting("servicenow")) if ticket else projects.decide_alarm(case["alarm"])
    except Exception:
        if job["attempts"] < LOOKUP_TRIES:
            raise
        LOG.exception("could not look up the project of case %s", case["sk"])
        return projects.Decision(verdict="unknown", code="lookup-failed")


NO_AGENT = {"no-project", "conflict", "not-on-board", "no-agent", "lookup-failed"}  # what _decide says about a ticket no agent takes


def _joined(job: dict[str, Any], case: dict[str, Any], ticket: dict[str, Any], decision: Any) -> bool:
    """A ticket that names an alarm of the last 24 hours follows that alarm's case, whichever came first.
    Both sides write before they read, so when they come together one of them sees the other.
    A ticket with an agent of its own does not follow an alarm that no agent looks into."""
    if not ticket:
        for other in cases.tickets_about(case["alarm"]["arn"]) if _mode() != "off" else ():
            # Not one that has its answer or its person, or that was sent its own way before (attempt 2 and later):
            # an alarm that AWS skips each time would start its investigation over and over. For an alarm without
            # an agent, one that is being looked into stays there, and one that has not started decides itself. One
            # that had an agent waits for its own person: it would be closed when this alarm is OK again.
            if not decision.agent and not (other["state"] == cases.HANDED_OVER and other["reason"] in NO_AGENT):
                continue
            if other["attempt"] == 1 and not (other["state"] == cases.HANDED_OVER and (other["found"] or other["takenBy"])):
                cases.join(other["sk"], case["sk"])
        return False
    known = {row["sk"]: row["name"] for row in cases.routes(hours=24)}
    try:
        known.update({a["arn"]: a["name"] for a in alarms.every()})
    except Exception:
        if job["attempts"] < LOOKUP_TRIES:
            raise
        LOG.exception("could not list the alarms, so only those that went off today are looked for in the ticket")
    arns = alarms.mentioned(f"{ticket.get('short') or ''}\n{ticket.get('text') or ''}", [(name, arn) for arn, name in known.items()])
    if not arns:
        return False
    cases.update(case["sk"], {"mentions": set(arns)}, attempt=case["attempt"])
    found = []
    for route in map(cases.route_of, arns):
        last = cases.get(route["caseId"]) if route.get("caseId") and route["seenAt"] >= time.time() - cases.DAY else None
        if last:
            found.append(cases.root(last))
    # Behind an ignored alarm, or one that waits for the end of a mute, nobody would answer the ticket.
    # If that alarm is still on after the mute, its own start joins the ticket (above).
    found = [c for c in found if c["state"] != cases.IGNORED and not (c["state"] == cases.NEW and c.get("holdUntil"))]
    if decision.agent:
        found = [c for c in found if not _nobody_looks(job, c)]
    if not found:
        return False
    return cases.join(case["sk"], max(found, key=lambda c: (c["state"] in cases.OPEN, c["sk"]))["sk"])


def _nobody_looks(job: dict[str, Any], case: dict[str, Any]) -> bool:
    """Did this case end, or go to a person, before anybody looked into it? Or will it, because its alarm has no agent?"""
    if case["state"] == cases.NEW:
        return bool(case.get("alarm")) and not _decide(job, case, {}).agent
    return case["state"] in (cases.HANDED_OVER, cases.SETTLED) and cases.untouched(case)


def _task(case: dict[str, Any], ticket: dict[str, Any], decision: Any, agent: dict[str, Any],
          unread: str = "") -> dict[str, Any]:
    ref = cases.ref_of(case)
    if not ticket:
        settings = {"agent_space_id": agent["agentSpaceId"], "association_id": agent["associationId"],
                    "priority": os.environ.get("INVESTIGATION_PRIORITY") or "HIGH",
                    **({"note": f"{unread} Work from this alarm and the code, and say what you could not check."} if unread else {})}
        project = {"repo": decision.repo, "how": decision.how, "agent": agent} if decision.agent else None
        return alarm_trigger.build_task(case["alarm"], settings, project, ref=ref)
    title, description, priority = _servicenow().task_text(ticket, decision, ref)
    return {
        "agentSpaceId": agent["agentSpaceId"], "taskType": "INVESTIGATION", "title": title[:alarm_trigger.MAX_TITLE],
        "description": description[:alarm_trigger.MAX_DESCRIPTION], "priority": priority,
        "reference": {"system": "ServiceNow", "title": ticket["number"], "referenceId": ticket["sysId"],
                      "referenceUrl": ticket["url"], "associationId": agent["associationId"]},
        "clientToken": hashlib.sha256(ref.encode()).hexdigest(),  # the same on every try of this attempt
    }


def _main_agent() -> dict[str, Any]:
    region, space = os.environ.get("AWS_REGION", ""), os.environ["AGENT_SPACE_ID"]
    return {"id": "", "name": "The main agent", "agentSpaceId": space, "associationId": os.environ["ASSOCIATION_ID"],
            "appUrl": f"https://{region}.console.aws.amazon.com/aidevops/home?region={region}#/agentspaces/{space}"}


def _prefixes() -> list[str]:
    return [p for p in os.environ.get("ALARM_NAME_PREFIXES", "").split(",") if p]


def routing_failed(name: str) -> None:
    """The run itself succeeds, so this is a metric in a log line (CloudWatch embedded metric format)
    that the routing-failures alarm watches."""
    LOG.error("the project of alarm %s could not be looked up; the main Agent Space gets it", name)
    print(json.dumps({
        "_aws": {"Timestamp": int(time.time() * 1000), "CloudWatchMetrics": [{
            "Namespace": "DevOpsAgent/Alarms", "Dimensions": [["Deployment"]],
            "Metrics": [{"Name": "RoutingFailures", "Unit": "Count"}]}]},
        "Deployment": os.environ.get("NAME_PREFIX", ""), "RoutingFailures": 1}), flush=True)


# --- what people read ------------------------------------------------------------------------

def _name(case: dict[str, Any]) -> str:
    return f"alarm {case['alarm']['name']}" if case.get("alarm") else f"ticket {case['ticket']['number']}"


def _subject(case: dict[str, Any]) -> str:
    return f"The {_name(case)} {'went off' if case.get('alarm') else 'came in'}"


def _happened(case: dict[str, Any]) -> str:
    alarm = case.get("alarm")
    if not alarm:
        return case["title"]
    return slack.reason_of(alarm)


NAME_HERE = "NAME-OF-YOUR-PROJECT"  # no < and >: chat apps may show those with a backslash


def _how_to_place(case: dict[str, Any], decision: Any) -> list[str]:
    """What a person does so that the right agent gets it. `again` works for this case and for the next one."""
    again, tag, repo = "then press Investigate again.", projects.tag_key(), decision.repo
    if decision.code == "no-agent":
        return [f"Put an agent on {repo} in the crew room, {again}"]
    if decision.code == "lookup-failed":
        return ["Press Investigate again in the crew room. If this comes back, ask an AWS administrator to look at the desk's log."]
    if decision.code == "other-account":
        return ["Look at it in the AWS account and Region it comes from."]
    if not case.get("alarm"):
        return [f"Choose the project of this ticket's group in the crew room (Setup, ServiceNow), {again}"]
    if decision.code == "not-on-board":
        return [f"Add {repo or 'the project'} in the crew room, or correct the tag {tag}, {again}"]
    if decision.candidates:
        return [f"Add the tag {tag}={NAME_HERE} to the alarm itself, with one of {', '.join(decision.candidates)}, {again}"]
    if not alarms.here(case["alarm"]["arn"]):
        return [f"Choose its project in the crew room (Alarms), {again}"]
    where = "the alarm or to what it watches" if projects.can_tell_what_it_watches(case["alarm"]) else "the alarm"
    return [f"Add the tag {tag}={NAME_HERE} to {where}, or choose its project in the crew room, {again}"]


def _unplaced(case: dict[str, Any], decision: Any, todo: list[str]) -> None:
    if case.get("alarm"):
        cases.unplaced(case["sk"], decision.code, headline=_no_agent(case), happened=_happened(case), todo=todo,
                       detail=decision.detail, repo=decision.repo)
        return _over_already(case, decision.code)
    if decision.repo:  # the project's own channel hears it
        cases.update(case["sk"], {"repo": decision.repo, "how": decision.how}, attempt=case["attempt"])
    _give(case, decision.code, detail=decision.detail, todo=todo)


def _no_agent(case: dict[str, Any]) -> str:
    return f"{_subject(case)}, and no agent is looking at it."


TODO = {
    "paused": "Look at it yourself, or end the pause in the crew room and press Investigate again.",
    "daily-limit": "Look at it yourself, or press Investigate again tomorrow. An admin can change MAX_INVESTIGATIONS_PER_DAY.",
    "ticket-limit": "Look at it yourself, or press Investigate again tomorrow. An admin can change MAX_INVESTIGATIONS_PER_DAY.",
    "could-not-start": "Look at it yourself, or press Investigate again in the crew room.",
}


def _give(case: dict[str, Any], code: str, detail: str = "", todo: list[str] | None = None) -> None:
    cases.hand_over(case["sk"], code, headline=_no_agent(case), happened=_happened(case), detail=detail,
                    todo=todo or ([TODO[code]] if code in TODO else []), from_states=(cases.NEW,), attempt=case["attempt"])
    _over_already(case, code)


def _over_already(case: dict[str, Any], code: str) -> None:
    """The alarm can be OK again before its case is handed over. No other OK event follows then, so
    nothing else would close a case that needs nobody any more."""
    if not case.get("alarm") or case.get("test") or code not in cases.SETTLES or alarms.state(case["alarm"]["arn"]) != alarms.OK:
        return
    try:
        cases.alarm_ok(case["alarm"]["arn"], None, case["sk"])
    except Exception:  # noqa: BLE001 - the case waits for a person then; the start itself is done
        LOG.exception("could not close case %s, whose alarm is OK again", case["sk"])
