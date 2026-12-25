"""One record per investigation and the fix that came out of it, in the crew table.

  pk INCIDENT, sk <task id>   what was investigated, by whom, how far the fix got (state), and the
                              case it belongs to (caseId, attempt). Made by cases.incident_op
  pk ALARM,    sk <fixKey>    the open fix, when fixes were tried (loop guard), and how big the
                              alarm's disk really is (diskGib). fixKey: alarm ARN or ticket:<sys_id>
  pk ASKED,    sk <repo>#<n>  we asked GitHub to merge this pull request by itself (on)
  pk LEFT,     sk <branch>    a fix that nobody follows any more (open) and may still merge by itself

States: INVESTIGATING -> FIXING -> PR_OPEN -> MERGED, or NEEDS_YOU / NO_FIX at any step. PARKED: joined
to another investigation, skipped by AWS, or never finished; nobody looks at it any more, but findings
that come after all are still handled. closedAt: the pull request was closed, but the record stays PR_OPEN
for a week, because people may open it again. What people see is the case, not this record.
"""

from __future__ import annotations

import time
from typing import Any

from . import cases

KEEP_SECONDS = cases.KEEP  # never shorter than its case
INVESTIGATING, FIXING, PR_OPEN, MERGED, FIXED, NEEDS_YOU, NO_FIX, PARKED = (
    "INVESTIGATING", "FIXING", "PR_OPEN", "MERGED", "FIXED", "NEEDS_YOU", "NO_FIX", "PARKED")


def _now(now: float | None) -> int:
    return int(now if now is not None else time.time())


def get(task_id: str) -> dict[str, Any] | None:
    return cases.db().get("INCIDENT", task_id)


def adopt(incident: dict[str, Any]) -> str:
    """The case id for a record from before there were cases. Makes the case, and stores on the
    record (and in this dict) what a new one has."""
    state = {INVESTIGATING: cases.INVESTIGATING, FIXING: cases.INVESTIGATING, PR_OPEN: cases.PR_OPEN,
             MERGED: cases.MERGED, FIXED: cases.FIXED}.get(incident["state"], cases.HANDED_OVER)
    alarm = {"name": incident["alarmName"], "arn": incident["alarmArn"], "region": incident.get("region", ""),
             "account": incident.get("account", ""), "timestamp": incident.get("since", ""), "previous": "", "reason": "",
             "reason_data": "", "description": "", "metrics": []}
    fields: dict[str, Any] = {
        "repo": incident["repo"], "agentId": incident.get("agentId", ""), "agentName": incident.get("agentName", ""),
        "agentSpaceId": incident["agentSpaceId"], "taskId": incident["sk"], "executionId": incident.get("executionId", ""),
        "found": incident.get("reason", ""), "autoMerge": bool(incident.get("autoMerge")),
        "links": {"pr": incident["prUrl"]} if incident.get("prUrl") else {}}
    if state == cases.MERGED:  # merged before mergedAt was kept: the last update was the merge
        fields["mergedAt"] = int(incident.get("mergedAt") or incident.get("updatedAt") or time.time())
    case = cases.adopt(alarm, state, fields)
    new = {"caseId": case["sk"], "attempt": case["attempt"], "source": "alarm", "subject": incident["alarmName"],
           "fixKey": incident["alarmArn"], "expires_at": int(time.time()) + KEEP_SECONDS}
    update(incident["sk"], new)
    incident.update(new)
    return case["sk"]


def claim(task_id: str, stale_before: int, now: float | None = None, fields: dict[str, Any] | None = None) -> bool:
    """INVESTIGATING or PARKED -> FIXING, or take over a FIXING run that died before stale_before.
    True for exactly one caller, whose fields are stored with it."""
    at, item = _now(now), get(task_id)
    if not item or not (item["state"] in (INVESTIGATING, PARKED)
                        or (item["state"] == FIXING and item.get("fixingSince", 0) < stale_before)):
        return False
    tries = item.get("attempts", 0)
    return cases.db().transact([{
        "update": ("INCIDENT", task_id), "set": {**(fields or {}), "state": FIXING, "fixingSince": at, "updatedAt": at, "attempts": tries + 1},
        "if": [("state", "=", item["state"]), ("attempts", "=?", tries)]}])


def update_op(task_id: str, fields: dict[str, Any], now: float | None = None) -> dict[str, Any]:
    return {"update": ("INCIDENT", task_id), "set": {**fields, "updatedAt": _now(now)}}


def update(task_id: str, fields: dict[str, Any], now: float | None = None) -> None:
    cases.db().transact([update_op(task_id, fields, now)])


def open_ones(state: str) -> list[dict[str, Any]]:
    return cases.db().query("INCIDENT", where=[("state", "=", state)])


def with_more() -> list[dict[str, Any]]:
    """Records with new findings (moreFrom, an execution id) that people have not heard yet."""
    return cases.db().query("INCIDENT", where=[("moreFrom", ">", "")])


def _pull_key(repo: str, number: int) -> tuple[str, str]:
    return "ASKED", f"{repo.lower()}#{int(number)}"


def set_asked(repo: str, number: int, on: bool) -> None:
    cases.db().transact([{"update": _pull_key(repo, number), "set": {"on": on, "expires_at": _now(None) + KEEP_SECONDS}}])


def asked(repo: str, number: int) -> bool:
    return bool((cases.db().get(*_pull_key(repo, number)) or {}).get("on"))


def asked_in(repo: str) -> bool:
    """Did we ask that for any pull request of this repository? For one whose number we never learned."""
    return any(row["sk"].startswith(f"{repo.lower()}#") for row in cases.db().query("ASKED", where=[("on", "=", True)]))


def leave_fix(incident: dict[str, Any], branch: str) -> None:
    """This record stops following its fix, or ends before we know if there is one."""
    number = incident.get("prNumber")
    told = bool(number) or bool((cases.db().get("LEFT", branch) or {}).get("told"))
    cases.db().transact([{"update": ("LEFT", branch), "set": {
        "open": True, "told": told, "repo": incident["repo"], "caseId": incident["caseId"], "did": incident.get("did") or "",
        "autoMerge": bool(incident.get("autoMerge") or (number and asked(incident["repo"], number))), "leftAt": _now(None), "expires_at": _now(None) + KEEP_SECONDS}}])


def left_fixes() -> list[dict[str, Any]]:
    return cases.db().query("LEFT", where=[("open", "=", True)])


def left_fix_done(branch: str) -> None:
    cases.db().transact([{"update": ("LEFT", branch), "set": {"open": False, "told": True}}])


def alarm_state(fix_key: str) -> dict[str, Any]:
    return cases.db().get("ALARM", fix_key) or {}


def set_alarm_state(fix_key: str, fields: dict[str, Any], now: float | None = None) -> None:
    """Only these fields: the router, the fixer and the disk fix write to the same record."""
    cases.db().transact([{"update": ("ALARM", fix_key), "set": {**fields, "expires_at": _now(now) + KEEP_SECONDS}}])
