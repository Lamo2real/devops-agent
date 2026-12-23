"""Start an AWS DevOps Agent investigation when a symptom alarm fires.

Trigger: EventBridge rule on "CloudWatch Alarm State Change" events whose
alarm name starts with one of ALARM_NAME_PREFIXES and whose new state is ALARM.

Design notes (from the Norway lab, 30 Oct 2026):
* Flapping alarms created 7 to 12 extra incidents. We skip a new investigation
  while one for the same alarm, created within DEDUP_WINDOW_MINUTES, is open.
* EventBridge and Lambda retry on failure. The client token is derived from
  the alarm and the state change time, so a retry never creates a second task.
* If the duplicate check itself fails (for example missing permission), we
  still start the investigation: a duplicate is cheaper than a missed incident.
* For the same reason a symptom alarm goes to the main Agent Space when its
  project cannot be looked up, or its agent's space refuses it.

Projects (crew room on, CREW_TABLE_NAME set): every alarm is considered, of any
kind. One that belongs to a project (projects.py: tagged devops-agent-repo, on
the alarm or on what it watches) goes to the one agent on that repository, in
its own Agent Space. Any other alarm, or one on a repository without a deployed
agent, is handled as without the crew room: it starts an investigation in the
main Agent Space when its name starts with one of ALARM_NAME_PREFIXES, and is
ignored otherwise.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from . import incidents, projects, slack

LOG = logging.getLogger(__name__)
LOG.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

# Every other status (PENDING_TRIAGE, IN_PROGRESS, WAITING, ... and any the service
# adds later) is an investigation that is still open.
CLOSED_STATUSES = {"COMPLETED", "FAILED", "TIMED_OUT", "CANCELED", "SKIPPED"}
REFERENCE_SYSTEM = "CloudWatch"
# create_backlog_task answers that prove no task was made, so another space may take the alarm.
REFUSED = {"AccessDeniedException", "ResourceNotFoundException", "ValidationException", "InvalidParameterException",
           "ServiceQuotaExceededException"}
MAX_TITLE = 400
MAX_DESCRIPTION = 10000
MAX_REFERENCE_TITLE = 512

_CLIENT = None


def client():
    """DevOps Agent client, created once per container (tests replace it)."""
    global _CLIENT
    if _CLIENT is None:
        _CLIENT = boto3.client(
            "devops-agent",
            config=Config(retries={"mode": "standard", "max_attempts": 5}, connect_timeout=5, read_timeout=20),
        )
    return _CLIENT


def _settings() -> dict[str, Any]:
    return {
        "agent_space_id": os.environ["AGENT_SPACE_ID"],
        "association_id": os.environ["ASSOCIATION_ID"],
        "priority": os.environ.get("INVESTIGATION_PRIORITY", "HIGH"),
        "dedup_minutes": int(os.environ.get("DEDUP_WINDOW_MINUTES", "60")),
        "prefixes": [p for p in os.environ.get("ALARM_NAME_PREFIXES", "").split(",") if p],
        "projects": bool(os.environ.get("CREW_TABLE_NAME")),
    }


def reference_id(alarm_arn: str) -> str:
    """Stable id for an alarm, within the 128 character API limit."""
    return "cw-alarm-" + hashlib.sha256(alarm_arn.encode()).hexdigest()[:40]


def client_token(alarm_arn: str, state_timestamp: str) -> str:
    """Same alarm + same state change = same token, so retries are idempotent."""
    return hashlib.sha256(f"{alarm_arn}|{state_timestamp}".encode()).hexdigest()[:64]


def console_url(region: str, alarm_name: str) -> str:
    quoted = urllib.parse.quote(alarm_name, safe="")
    return f"https://{region}.console.aws.amazon.com/cloudwatch/home?region={region}#alarmsV2:alarm/{quoted}"


def parse_alarm_event(event: dict[str, Any]) -> dict[str, Any] | None:
    """Pull out what we need. Returns None for events we should ignore."""
    if event.get("detail-type") != "CloudWatch Alarm State Change":
        LOG.info("ignoring event with detail-type %r", event.get("detail-type"))
        return None
    detail = event.get("detail") or {}
    state = detail.get("state") or {}
    if state.get("value") != "ALARM":
        LOG.info("ignoring alarm %s in state %s", detail.get("alarmName"), state.get("value"))
        return None
    name = detail.get("alarmName")
    region = event.get("region")
    account = event.get("account")
    resources = event.get("resources") or []
    if not name or not region:
        raise ValueError("alarm event without alarmName or region")
    arn = resources[0] if resources else f"arn:aws:cloudwatch:{region}:{account}:alarm:{name}"
    previous = (detail.get("previousState") or {}).get("value", "UNKNOWN")
    config = detail.get("configuration") or {}
    return {
        "name": name,
        "arn": arn,
        "region": region,
        "account": account,
        "reason": state.get("reason", ""),
        "reason_data": state.get("reasonData", ""),
        "timestamp": state.get("timestamp") or event.get("time", ""),
        "previous": previous,
        "description": config.get("description") or "",
        "metrics": config.get("metrics") or [],
    }


def _metric_summary(metrics: list[dict[str, Any]]) -> str:
    lines = []
    for metric in metrics[:5]:
        stat = metric.get("metricStat") or {}
        m = stat.get("metric") or {}
        if m:
            dims = ", ".join(f"{k}={v}" for k, v in (m.get("dimensions") or {}).items())
            lines.append(f"- {m.get('namespace')}/{m.get('name')} ({dims}) {stat.get('stat', '')} per {stat.get('period', '?')}s")
        elif metric.get("expression"):
            lines.append(f"- expression {metric.get('id')}: {metric['expression']}")
    return "\n".join(lines) or "- (not included in the event)"


# Alarms AWS creates and manages itself (scaling policies): they go to ALARM as part
# of normal scaling, so they are never an incident.
MANAGED_ALARM_PREFIXES = ("TargetTracking-", "AWSApplicationAutoScaling-", "AutoScaling-")


def is_managed(alarm: dict[str, Any]) -> bool:
    return alarm["name"].startswith(MANAGED_ALARM_PREFIXES) or "DO NOT EDIT OR DELETE" in alarm["description"]


def build_task(alarm: dict[str, Any], settings: dict[str, Any], project: dict[str, Any] | None = None) -> dict[str, Any]:
    url = console_url(alarm["region"], alarm["name"])
    title = f"CloudWatch alarm {alarm['name']} is in ALARM"[:MAX_TITLE]
    scope = [
        f"Project: this alarm belongs to the repository **{project['repo']}** ({project['how']}), "
        "the one repository you are responsible for. Only look at and propose changes for this "
        "repository and the AWS resources it deploys.",
        "",
    ] if project else []
    description = "\n".join(scope + [
        f"The symptom alarm **{alarm['name']}** changed from {alarm['previous']} to ALARM at {alarm['timestamp']}.",
        "",
        f"Account: {alarm['account']}  Region: {alarm['region']}",
        f"Alarm: {alarm['arn']}",
        f"Console: {url}",
        f"Alarm description: {alarm['description'] or '(none)'}",
        f"Reason: {alarm['reason']}",
        "",
        "Metrics:",
        _metric_summary(alarm["metrics"]),
        "",
        "Investigate the root cause and write a mitigation plan. Correlate with recent deployments, "
        "commits and configuration changes. Say which code or configuration change in the repository "
        "would fix the cause (file, current value, new value); do not change resources yourself."
        if project and os.environ.get("CODE_FIXES_ENABLED") == "true" else
        "Investigate the root cause and write a mitigation plan. Correlate with recent deployments, "
        "commits and configuration changes. Propose code or configuration fixes as a GitHub issue; "
        "do not change resources.",
    ])[:MAX_DESCRIPTION]
    return {
        "agentSpaceId": settings["agent_space_id"],
        "taskType": "INVESTIGATION",
        "title": title,
        "description": description,
        "priority": settings["priority"],
        "reference": {
            "system": REFERENCE_SYSTEM,
            "title": f"CloudWatch alarm {alarm['name']}"[:MAX_REFERENCE_TITLE],
            "referenceId": reference_id(alarm["arn"]),
            "referenceUrl": url,
            "associationId": settings["association_id"],
        },
        "clientToken": client_token(alarm["arn"], alarm["timestamp"]),
    }


def is_open(agent_space_id: str, task: dict[str, Any]) -> bool:
    status = task.get("status")
    if status == "LINKED" and task.get("primaryTaskId"):  # only as open as the investigation it was joined to
        status = client().get_backlog_task(agentSpaceId=agent_space_id, taskId=task["primaryTaskId"])["task"].get("status")
    return status not in CLOSED_STATUSES


def find_open_task(agent_space_id: str, ref_id: str, window_minutes: int, now: datetime | None = None) -> dict[str, Any] | None:
    """Open investigation for the same alarm created within the window, if any."""
    now = now or datetime.now(timezone.utc)
    kwargs: dict[str, Any] = {
        "agentSpaceId": agent_space_id,
        "filter": {"createdAfter": now - timedelta(minutes=window_minutes), "taskType": ["INVESTIGATION"]},
        "limit": 100,
        "sortField": "CREATED_AT",
        "order": "DESC",
    }
    for _ in range(10):  # at most 1000 recent tasks
        page = client().list_backlog_tasks(**kwargs)
        for task in page.get("tasks", []):
            ref = task.get("reference") or {}
            if ref.get("referenceId") == ref_id and is_open(agent_space_id, task):
                return task
        token = page.get("nextToken")
        if not token:
            return None
        kwargs["nextToken"] = token
    return None


def remember(task: dict[str, Any], alarm: dict[str, Any], project: dict[str, Any]) -> bool | None:
    """Code fixes on: keep what the fixer needs when this investigation ends. True when this
    call made the record, False when it was there, None when there is none (fixes off)."""
    if os.environ.get("CODE_FIXES_ENABLED") != "true":
        return None
    try:
        made = incidents.record(task["taskId"], alarm, project, task.get("executionId") or "")
    except (ClientError, BotoCoreError):
        raise  # Lambda tries again; the open investigation is found then and only the record is made
    except Exception:  # noqa: BLE001 - the investigation runs anyway; only the code fix is lost
        LOG.warning("could not record the incident for %s", task.get("taskId"), exc_info=True)
        return None
    if made:
        try:
            incidents.set_alarm_state(alarm["arn"], {"investigatedAt": int(time.time())})
        except (ClientError, BotoCoreError):  # only means one investigation more while a fix waits
            LOG.warning("could not note the investigation of %s", alarm["name"], exc_info=True)
    return made


def waiting_fix(alarm: dict[str, Any], project: dict[str, Any]) -> str:
    """The pull request that already fixes this alarm and waits to be merged, or "". A day after
    the last investigation the alarm is looked into again: the cause may be another one."""
    if os.environ.get("CODE_FIXES_ENABLED") != "true":
        return ""
    try:
        state = incidents.alarm_state(alarm["arn"])
        url = state.get("openPrUrl") or ""
        if not url or int(state.get("investigatedAt") or 0) <= time.time() - 24 * 3600:
            return ""
        if state.get("openTask") and incidents.remind(state["openTask"]):
            slack.tell_owner(project["repo"], slack.NEEDS_YOU,
                             f"the alarm *{alarm['name']}* went off again. Its fix is waiting to be merged.",
                             [f"*The fix:* <{url}|See the change>"], [f"Check and merge the fix: {url}"],
                             thread=slack.thread_for(alarm["region"], alarm["account"] or "", alarm["name"], alarm["timestamp"]))
        return url
    except (ClientError, BotoCoreError):
        LOG.warning("could not check for an open fix of %s, investigating", alarm["name"], exc_info=True)
        return ""


def symptom(name: str, prefixes: list[str]) -> bool:
    """A name ALARM_NAME_PREFIXES lets through; the list is never empty (config and Terraform check it)."""
    return any(name.startswith(p) for p in prefixes)


def disk_fix_will_answer(alarm: dict[str, Any], prefixes: list[str]) -> bool:
    """True when the disk fix gets this same alarm and can act on it, so it will post
    the next message: same name filter as its rule, one disk metric with server and path."""
    if os.environ.get("DISK_FIX_ENABLED") != "true" or len(alarm["metrics"]) != 1 or not symptom(alarm["name"], prefixes):
        return False
    metric = ((alarm["metrics"][0] or {}).get("metricStat") or {}).get("metric") or {}
    dims = metric.get("dimensions") or {}
    return metric.get("name") == "disk_used_percent" and bool(dims.get("InstanceId")) and bool(dims.get("path"))


def tell_working(alarm: dict[str, Any], project: dict[str, Any], prefixes: list[str]) -> None:
    """'We're on it' in the repository's owner channel. Never fails the alarm."""
    try:
        metric = next((((m.get("metricStat") or {}).get("metric") or {}).get("name", "")
                       for m in alarm["metrics"] if isinstance(m, dict)), "")
        owner = slack.owner_of(project["repo"]) or {}
        # Promise a next message only where one will come.
        if disk_fix_will_answer(alarm, prefixes):
            waiting = "We post here again when the disk is fixed, or if you need to act."
        elif project.get("fixing"):
            waiting = "When it knows the cause, it makes a fix in the code and we post it here."
        elif owner.get("channel") and project["agent"].get("slackChannel") == owner["channel"]:
            waiting = f"{project['agent']['name']} posts what it finds here."
        else:
            waiting = f"{project['agent']['name']}'s findings are in the AWS DevOps Agent web app."
        slack.tell_owner(project["repo"], slack.WORKING, f"the alarm *{alarm['name']}* went off.", [
            f"*What happened:* {slack.plain_reason(alarm['reason'], alarm['reason_data'], metric)}",
            f"*Who is on it:* {project['agent']['name']}, the agent on this repository, is finding out why "
            f"and how to fix it. <{console_url(alarm['region'], alarm['name'])}|See the alarm>",
        ], thread=slack.thread_for(alarm["region"], alarm["account"] or "", alarm["name"], alarm["timestamp"]),
            waiting=waiting)
    except Exception:  # noqa: BLE001 - Slack is a courtesy; the investigation already started
        LOG.warning("could not tell the owner of %s", project.get("repo"), exc_info=True)


def find_project(alarm: dict[str, Any]) -> dict[str, Any]:
    """{"status": "project", repo, how, agent}, or why there is none, to log and return."""
    if is_managed(alarm):
        return {"status": "ignored", "why": "managed by AWS"}
    repo, how = projects.project_of(alarm)
    if not repo:
        return {"status": "not-in-project", "why": how}
    agent = projects.agent_for(repo)
    if not agent:
        return {"status": "no-agent", "repo": repo}
    return {"status": "project", "repo": repo, "how": how, "agent": agent}


def routing_failed(alarm: dict[str, Any], exc: Exception) -> None:
    """Loud, because the run itself succeeds: a metric in the log line (CloudWatch embedded
    metric format) that the routing-failures alarm watches."""
    LOG.error("alarm %s goes to the main Agent Space, its project's agent could not take it: %s", alarm["name"], exc)
    print(json.dumps({
        "_aws": {"Timestamp": int(time.time() * 1000), "CloudWatchMetrics": [{
            "Namespace": "DevOpsAgent/Alarms", "Dimensions": [["Deployment"]],
            "Metrics": [{"Name": "RoutingFailures", "Unit": "Count"}]}]},
        "Deployment": os.environ.get("NAME_PREFIX", ""), "RoutingFailures": 1}), flush=True)


def handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    settings = _settings()
    alarm = parse_alarm_event(event)
    if alarm is None:
        return {"status": "ignored"}
    project = None
    own = os.environ.get("OWN_ALARM_PREFIX", "")
    is_symptom = symptom(alarm["name"], settings["prefixes"])
    # This stack's own alarms (the smoke test) always stay with the main Agent Space.
    if settings["projects"] and not (own and alarm["name"].startswith(own)):
        try:
            found = find_project(alarm)
        except (ClientError, BotoCoreError) as exc:
            if not is_symptom:
                raise
            routing_failed(alarm, exc)
            found = {"status": "unknown"}
        if found["status"] == "project":
            project = found
        elif found["status"] == "ignored" or not is_symptom:
            LOG.info(json.dumps({"msg": "alarm ignored", "alarm": alarm["name"], **found}))
            return {**found, "alarm": alarm["name"]}
        else:
            LOG.info(json.dumps({"msg": "alarm goes to the main Agent Space", "alarm": alarm["name"], **found}))
    elif not is_symptom:
        LOG.info("alarm %s does not match ALARM_NAME_PREFIXES, ignored", alarm["name"])
        return {"status": "ignored", "alarm": alarm["name"]}

    if project:
        try:
            return investigate(alarm, {**settings, "agent_space_id": project["agent"]["agentSpaceId"],
                                       "association_id": project["agent"]["associationId"]}, project)
        except Refused as exc:
            if not is_symptom:
                raise exc.__cause__ from None
            routing_failed(alarm, exc)
    return investigate(alarm, settings)


class Refused(Exception):
    """The agent's space answered that it made no task."""


def investigate(alarm: dict[str, Any], settings: dict[str, Any], project: dict[str, Any] | None = None) -> dict[str, Any]:
    """Start the investigation in this Agent Space, unless one is open or a fix is waiting."""
    ref_id = reference_id(alarm["arn"])
    try:
        existing = find_open_task(settings["agent_space_id"], ref_id, settings["dedup_minutes"])
    except (ClientError, BotoCoreError) as exc:
        LOG.warning("duplicate check failed, starting investigation anyway: %s", exc)
        existing = None
    if existing:
        # It may be this same event's, from a try that was cut off before it was remembered.
        if project and remember(existing, alarm, project):
            project["fixing"] = True
            tell_working(alarm, project, settings["prefixes"])
        LOG.info(json.dumps({"msg": "open investigation exists", "alarm": alarm["name"], "taskId": existing["taskId"]}))
        return {"status": "duplicate", "alarm": alarm["name"], "taskId": existing["taskId"]}
    waiting = waiting_fix(alarm, project) if project else ""
    if waiting:
        LOG.info(json.dumps({"msg": "a fix is waiting to be merged", "alarm": alarm["name"], "pr": waiting}))
        return {"status": "fix-waiting", "alarm": alarm["name"], "pr": waiting}

    try:
        task = client().create_backlog_task(**build_task(alarm, settings, project))["task"]
    except ClientError as exc:
        if project and exc.response["Error"]["Code"] in REFUSED:
            raise Refused(str(exc)) from exc
        raise
    routed = {"repo": project["repo"], "agent": project["agent"]["name"]} if project else {}
    if project:
        remembered = remember(task, alarm, project)
        project["fixing"] = remembered is not None
        if remembered is not False:  # False: a retry got its own task back, and the owner knows
            tell_working(alarm, project, settings["prefixes"])
    LOG.info(json.dumps({"msg": "investigation started", "alarm": alarm["name"], "taskId": task["taskId"], "status": task["status"], **routed}))
    return {"status": "created", "alarm": alarm["name"], "taskId": task["taskId"], **routed}
