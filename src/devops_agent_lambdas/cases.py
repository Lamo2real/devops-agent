"""One durable case for every CloudWatch alarm and every ServiceNow ticket, in the crew table.

A case is written before anything slow happens, and ends as FIXED, HANDED_OVER, SETTLED, IGNORED
or JOINED, with a reason a person can read. Three rules keep it right when two Lambdas work at
once, one dies halfway, or an event comes twice, late or in the wrong order:

  1. Every change of a case reads it, decides, and writes only if nobody changed it in between
     (rev). If somebody did, it reads and decides again. See _change().
  2. A change and the messages and jobs it causes are one transaction: all of it, or nothing.
  3. A message has a key, used once per attempt of a case ("<attempt>:<key>" in said). A used key
     drops the message, never the change. A hand-over is never dropped: see _give().

Nothing that runs per alarm, per ticket or per page view reads all cases: CASE holds 90 days of them.
Open and waiting cases are found through their pointers, the others by id or newest first.

Stored (pk, sk):

  CASE     <YYYYMMDDTHHMMSSZ>-<a|t>-<12 hex>          the case, 90 days after its last change
  JOB      <case id>#<attempt>#<key>#<target>         work for the desk (desk.py); never expires
  WORKING, WAITING  <case id>                         a small pointer to every case people see as 'Working on
                                                      it' or 'Waiting for you', written with the case (_commit)
  ROUTE    <alarm ARN>                                an alarm's latest case, and what a person decided
  TICKET   <instance>#<sys_id>                        a ticket's case; 90 days after the ticket closed
  STORM    <repository>                               the alarms of a project that went off together
  COUNT    <YYYY-MM-DD>#investigations | #no-project  what the daily limits count
           <name>#<time>#<key>#reached                a message about no case that people got, or that was mailed
  SETTING  pause | notify | servicenow | poll | ...   see setting()
  LOG      <iso time>#<4 hex>                         who changed what, 400 days

Times are whole seconds since 1970, except where the name says iso.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import random
import re
import secrets
import time
from datetime import datetime, timezone
from typing import Any, Callable, Iterable

import boto3
from botocore.config import Config

from . import channels, notify
from .alarms import SUPPRESSED, console_url, epoch, here
from .table import Op, db, use  # noqa: F401 - cases.db() and cases.use() are how others reach the table

LOG = logging.getLogger(__name__)

DAY = 24 * 3600
KEEP = 90 * DAY
KEEP_LOG = 400 * DAY

# --- states and reasons -----------------------------------------------------------------------

NEW, INVESTIGATING, PR_OPEN, MERGED = "NEW", "INVESTIGATING", "PR_OPEN", "MERGED"
FIXED, HANDED_OVER, SETTLED, IGNORED, JOINED = "FIXED", "HANDED_OVER", "SETTLED", "IGNORED", "JOINED"
OPEN = (NEW, INVESTIGATING, PR_OPEN, MERGED)
ENDED = (FIXED, HANDED_OVER, SETTLED, IGNORED, JOINED)

# What people see (shown()).
WORKING_ON_IT, WAITING_FOR_YOU, SHOWN_FIXED, CLOSED = "Working on it", "Waiting for you", "Fixed", "Closed"
POINTERS = {"WORKING": WORKING_ON_IT, "WAITING": WAITING_FOR_YOU}

# Why a case is where it is: one plain sentence, shown everywhere.
REASONS = {
    # nobody could be put on it
    "no-project": "We do not know which project this belongs to.",
    "conflict": "It seems to belong to more than one project.",
    "not-on-board": "It names a project that is not in the crew room.",
    "no-agent": "The project has no agent at work yet.",
    "other-account": "It comes from another AWS account or Region, which we do not read.",
    "lookup-failed": "We could not find out which project this belongs to, because the lookup failed.",
    "daily-limit": "The limit of investigations for today is reached.",
    "ticket-limit": "Tickets have used their half of today's investigations. The rest is kept for alarms.",
    "could-not-start": "We could not start an investigation.",
    "paused": "The agent is paused.",
    # the investigation
    "investigation-failed": "The investigation failed.",
    "investigation-timed-out": "The investigation took too long.",
    "investigation-canceled": "The investigation was canceled.",
    "needs-approval": "The investigation waits for an approval in AWS.",
    "no-findings": "The agent finished but found nothing we can use.",
    # the fix
    "policy-look": "The agent may only look and tell here, so it did not change the code.",
    "not-on-list": "The fix is not on the list of changes the agent may make.",
    "no-code-fix": "No change in the code fixes this.",
    "needs-human": "A person has to decide or do this.",
    "no-github-access": "We could not reach the repository on GitHub.",
    "fix-failed": "We could not make the fix.",
    "fix-unknown": "GitHub did not answer, so we do not know if the fix was made.",
    "too-many-fixes": "Earlier fixes for this did not last, so a person should look.",
    "fix-waiting": "The fix has been waiting for a week.",
    "fix-closed": "The fix was closed without being merged.",
    "fix-did-not-help": "The fix is merged, but the alarm went off again or is still on.",
    "merged-unproven": "The fix is merged, but the alarm does not say if it helped.",
    "check-ticket": "The change is merged. Check that the problem is gone, then close the ticket.",
    "fixed": "The fix is merged and the alarm is back to normal.",
    "disk-grown": "The disk was made bigger and the alarm is back to normal.",
    # it came back
    "again": "The alarm went off again.",
    "ticket-reopened": "The ticket was opened again.",
    # nothing to do
    "alarm-ok": "The alarm is back to normal.",
    "ticket-closed": "The ticket was closed.",
    "closed-by-person": "A person closed it.",
    "replaced": "The alarm went off again later, and a newer case goes on from there.",
    "joined": "It has the same cause as another case, so they are handled together.",
    "joined-elsewhere": "AWS joined this to another investigation, which we cannot follow.",
    "storm": "Several alarms of this project went off together, so they are handled together.",
    "triage-skipped": "AWS decided that this needs no investigation.",
    "tag-ignore": "The alarm has the tag devops-agent-ignore=true.",
    "operator-ignore": "A person said this alarm is not ours.",
    "aws-managed": "AWS made this alarm for scaling.",
    "internal": "This alarm watches the agent itself.",
    # a test case from Setup
    "test-done": "The test is over. Nothing was wrong.",
    "test-no-agent": "The agent of this project is gone.",
}
UNPLACED = {"no-project", "not-on-board", "other-account"}  # at most 10 a day one by one, no reminder
# An alarm that is OK again closes only a hand-over that found and did nothing, see settles().
SETTLES = {"no-project", "could-not-start", "no-findings", "daily-limit", "lookup-failed", "no-agent", "paused"}
EARLIER = "What was found is from the investigation before."

# --- time limits (overdue()) ------------------------------------------------------------------

START_LIMIT, DESK_GRACE = 30 * 60, 10 * 60
LOOKING_LIMIT, INVESTIGATION_LIMIT = 45 * 60, 2 * 3600
FIX_REMINDER, FIX_LIMIT = DAY, 7 * DAY
OK_PROOF, MERGED_LIMIT, UNPROVEN_LIMIT = 15 * 60, 2 * 3600, DAY
HAND_OVER_REMINDER = 30 * 60
TAKEN_FOR = DAY          # after "I've got it", new firings of the alarm only count, for this long
STORM_SECONDS, STORM_SIZE = 5 * 60, 2
TOLD_FOR = DAY           # the same alarm without a project is told once in this time
UNPLACED_PER_DAY = 10
NAMED, NAMED_CHARS = 10, 350  # joined alarms a message names one by one, and the room for their names
TOLD_TOGETHER = "Told in one message with the others of that day."
FALL_BACK_TRIES = 3      # after so many failed tries a message also goes to the default channels
CONTRIBUTORS, CONTRIBUTOR_NOTES = 40, 10  # parts of one alarm (series, tables): kept, and told one by one
ALARM_BYTES, TIMELINE = 20_000, 40
PAGE_READS = 10          # times 100 cases: the most one page of the list reads

TRIES = 12
GUARDED = {"pk", "sk", "state", "rev", "attempt", "said", "followers", "joinedTo", "expires_at"}
REDACTED = ("title", "found", "did", "reasonText")
COPIED = ("found", "did", "todo", "repo", "agentName", "autoMerge")  # what a joined case takes over (follow())
# What the timeline adds when the state has no reason of its own.
STORY = {INVESTIGATING: "The agent started to look at it.", PR_OPEN: "A fix is ready as a pull request.", MERGED: "The fix was merged."}
CHECK_THE_FIX = ("Check that your pipeline finished putting it live.", "If it did, look at the alarm.")
JIRA_DELAY = 10 * 60     # a person was asked this long ago before a Jira ticket is made: much ends by itself
DELIVERY = {notify.SERVICENOW: "ticketDelivery", notify.JIRA: "jiraDelivery"}  # how the notes on a ticket went
PER_HAND_OVER = ("reminder", "alarm-ok", "settled")  # keys a new hand-over may use again


class Busy(Exception):
    """Others kept changing the same case, or a condition of `also` never held. Nothing is written;
    run it again later."""


# --- small things -----------------------------------------------------------------------------

def _now(now: float | None) -> int:
    return int(now if now is not None else time.time())


def _iso(moment: float) -> str:
    return datetime.fromtimestamp(moment, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _day(moment: float) -> str:
    return datetime.fromtimestamp(moment, timezone.utc).strftime("%Y-%m-%d")


def case_id(source: str, ref: str, timestamp: Any) -> str:
    """The same alarm firing, or the same ticket, has the same id in every Lambda and every retry.
    source: 'alarm' (ref = ARN) or 'ticket' (ref = '<instance>#<sys_id>', timestamp = sys_created_on)."""
    letter = {"alarm": "a", "ticket": "t"}[source]
    stamp = datetime.fromtimestamp(epoch(timestamp), timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{letter}-{hashlib.sha256(f'{ref}|{timestamp}'.encode()).hexdigest()[:12]}"


CASE_ID = re.compile(r"\d{8}T\d{6}Z-[at]-[0-9a-f]{12}")


def ref_of(case: dict[str, Any]) -> str:
    """'<case id>/<attempt>': the FIRST line of every task description is 'Case: ' + this."""
    return f"{case['sk']}/{case['attempt']}"


def parse_ref(description: str) -> tuple[str, int] | None:
    """(case id, attempt) from a task description. Only the first line counts: ticket text comes later
    and could name another case."""
    match = re.match(rf"Case: ({CASE_ID.pattern})/(\d{{1,6}})(?:\n|\Z)", description or "")
    return (match[1], int(match[2])) if match else None


def shown(case: dict[str, Any]) -> str:
    """The one of four states people see."""
    state = case.get("outcome") if case["state"] == JOINED else case["state"]
    if state == HANDED_OVER or (state == PR_OPEN and not case.get("autoMerge")):
        return WAITING_FOR_YOU
    return {FIXED: SHOWN_FIXED, SETTLED: CLOSED, IGNORED: CLOSED}.get(state or "", WORKING_ON_IT)


def settles(case: dict[str, Any]) -> bool:
    """Is this hand-over over when its alarm is OK again? Not with findings: those need a person. The agent
    can be paused before it looked, or after it found something."""
    return case["state"] == HANDED_OVER and case["reason"] in SETTLES and not case["found"]


def _size(value: Any) -> int:
    """Bytes in the table: text is stored as UTF-8, so a letter outside a-z counts 2 to 4."""
    return len(json.dumps(value, default=str, ensure_ascii=False).encode("utf-8", "replace"))


def _short_alarm(alarm: dict[str, Any]) -> dict[str, Any]:
    """The parsed alarm in at most ALARM_BYTES, with everything the project lookup needs."""
    limits = {"reason": 1000, "reason_data": 3000, "description": 1500, "alarmRule": 2000}
    out = {k: (v[:limits.get(k, 600)] if isinstance(v, str) else copy.deepcopy(v)) for k, v in alarm.items()}
    if _size(out.get("tags") or {}) > ALARM_BYTES // 4:
        out.pop("tags")  # they can be asked for again
    lists = [k for k in ("metrics", "triggeringAlarms", "logGroups") if isinstance(out.get(k), list)]
    while _size(out) > ALARM_BYTES:
        longest = max(lists, key=lambda k: _size(out[k]), default="")
        if longest and out[longest]:
            out[longest] = out[longest][:len(out[longest]) // 2]
        else:
            out = {k: v for k, v in out.items() if isinstance(v, (str, int)) or k in lists}
            break
    return out


def _tidy(case: dict[str, Any]) -> None:
    for field in REDACTED:
        if case.get(field):
            case[field] = notify.clip(notify.redact(case[field]), 400 if field == "title" else 4000)
    case["todo"] = [notify.clip(notify.redact(t), 350) for t in case.get("todo") or []][:10]


def _set(case: dict[str, Any], fields: dict[str, Any] | None) -> None:
    fields = fields or {}
    if GUARDED & set(fields):
        raise ValueError(f"not to be set by hand: {', '.join(sorted(GUARDED & set(fields)))}")
    links = {**(case.get("links") or {}), **(fields.get("links") or {})}
    if case["state"] == JOINED:  # what happens to its fix is shown from the case it follows
        fields = {k: v for k, v in fields.items() if k != "autoMerge"}
    case.update(fields, links=links)


def _new_project(case: dict[str, Any], repo: str, now: int) -> None:
    """Call it before the case gets this project. A Jira ticket is read by the team it was made for, so with another
    Jira project the case leaves it behind (as jira._leave does) and gets one of its own, also when the old one is gone."""
    if not repo or repo == case["repo"] or not (notify.has_ticket(case) or case.get("jiraGone")):
        return
    ticket = case.get("jira") or {}
    if case["repo"]:
        old = _jira_project(case["repo"])
    else:  # its tag could not be read the last time: the alarm knows where its ticket was made
        made = ((db().get("ROUTE", case["alarm"]["arn"]) or {}).get("jira") or {}) if case.get("alarm") else {}
        old = made.get("projectKey") if made and ticket.get("key") in (None, made["key"]) else ""
    if old and old == _jira_project(repo):
        return
    if ticket.get("key"):
        case["jiraBefore"] = [*(case.get("jiraBefore") or ()), ticket][-5:]
        _line(case, f"The Jira ticket {ticket['key']} belongs to another project, so it gets no more comments.", now)
    case.update(jira={}, jiraFrom="", jiraAgain="", jiraUnsure={}, jiraGone=False)


def _jira_project(repo: str) -> str:
    return ((db().get("REPO", repo) or {}).get("jira") or {}).get("projectKey") or ""


def _line(case: dict[str, Any], text: str, now: int) -> None:
    case["timeline"] = [*(case.get("timeline") or []), {"at": now, "text": notify.clip(notify.redact(text), 300)}][-TIMELINE:]


# --- one safe change --------------------------------------------------------------------------

def _pause_between(turn: int) -> None:
    time.sleep(random.uniform(0, 0.02) * (turn + 1))


def _begin(case: dict[str, Any]) -> dict[str, Any]:
    """A case that was read, with the number of the change that is being made. Jobs carry it too
    (order), so the messages of one case go out in the order in which they were queued."""
    case["rev"] += 1
    return case


def _save(case: dict[str, Any], now: int) -> Op:
    """The op that writes this change: only if nobody wrote the case since it was read."""
    case.update(updatedAt=now, expires_at=now + KEEP)
    _tidy(case)
    return {"put": case, "if": [("rev", "=", case["rev"] - 1)]}


def _pointers(case: dict[str, Any]) -> list[Op]:
    """The case's row under WORKING or WAITING, and none under the other."""
    row = {"sk": case["sk"], "state": case["state"], "source": case["source"], "createdAt": case["createdAt"],
           "mentions": set(case.get("mentions") or ()), "expires_at": case["expires_at"]}
    return [{"put": {**row, "pk": pk}} if shown(case) == people_see else {"delete": (pk, case["sk"])}
            for pk, people_see in POINTERS.items()]


def _commit(ops: list[Op]) -> bool:
    """One transaction, with the pointers of the cases in it; then the desk is told about its jobs.
    Every write of a CASE goes through here."""
    if not db().transact([*ops, *(p for op in ops if op.get("put", {}).get("pk") == "CASE" for p in _pointers(op["put"]))]):
        return False
    wake(op["put"]["sk"] for op in ops if op.get("put", {}).get("pk") == "JOB" and op["put"]["dueAt"] <= op["put"]["createdAt"])
    return True


def _change(case_id: str, step: Callable[[dict[str, Any]], tuple[str, list[Op] | None]], now: int) -> str:
    """Read, decide, write if unchanged, else again. step changes the case it gets and returns
    (answer, more ops for the same transaction); None instead of the ops writes nothing."""
    for turn in range(TRIES):
        case = db().get("CASE", case_id)
        if not case:
            return "missing"
        answer, more = step(_begin(case))
        if more is None:
            return answer
        if _commit([_save(case, now), *more]):
            return answer
        _pause_between(turn)
    raise Busy(f"case {case_id} could not be changed")


def _job(case: dict[str, Any], kind: str, key: str, target: str, now: int, due: int = 0,
         note: dict[str, Any] | None = None) -> Op:
    return {"put": {
        "pk": "JOB", "sk": f"{case['sk']}#{case['attempt']}#{key}#{target}", "kind": kind, "caseId": case["sk"],
        "attempt": case["attempt"], "key": key, "target": target, "state": case["state"], "order": case["rev"],
        "dueAt": max(due, now), "leaseUntil": 0, "lease": "", "attempts": 0, "lastError": "", "createdAt": now,
        **({"note": note} if note else {}),
    }}


def _used(case: dict[str, Any], key: str) -> bool:
    return f"{case['attempt']}:{key}" in (case.get("said") or set())


def _use(case: dict[str, Any], key: str) -> None:
    case["said"] = set(case.get("said") or set()) | {f"{case['attempt']}:{key}"}


def _queue(case: dict[str, Any], note: dict[str, Any] | None, now: int, to: Iterable[str] | None = None) -> list[Op]:
    """The jobs that send this note, or none when its key was used in this attempt."""
    if not note or _used(case, note["key"]):
        return []
    if case.get("test"):  # nobody may take it for a real one, whatever wrote it
        note = notify.for_test(note)
    targets = list(to) if to is not None else notify.targets(case, note)
    _use(case, note["key"])
    if notify.NOBODY in targets:
        case["delivery"] = "failed"
        _line(case, "Nobody was reached: no channel and no alert e-mail is set up.", now)
    return [_job(case, "say", note["key"], t, now, _jira_due(case, now) if t == notify.JIRA else 0, note) for t in targets]


def _jira_due(case: dict[str, Any], now: int) -> int:
    """At once when there may be a ticket. A new one waits until a person had ten minutes to act (jira._write)."""
    if case["state"] in (HANDED_OVER, PR_OPEN):
        case["jiraAt"] = case.get("jiraAt") or now
    return now if notify.has_ticket(case) else (case.get("jiraAt") or now) + JIRA_DELAY


def _forget(case: dict[str, Any], keys: Iterable[str]) -> None:
    """These messages may be sent again in this attempt, and fall back to the default channels again."""
    gone = {f"{case['attempt']}:{key}{end}" for key in keys for end in ("", "#default", "#email")}
    for field in ("said", "reached"):
        case[field] = set(case.get(field) or ()) - gone


def _story(case: dict[str, Any], followed: dict[str, Any] | None = None) -> str:
    """The timeline's line for the state a case is in now, or for the state of the case it follows."""
    about = followed or case
    text = about["reasonText"] or STORY.get(about["state"], "")
    if about["state"] == PR_OPEN and about.get("autoMerge") and not about["reasonText"]:
        text = "A fix is ready. It is merged when your checks pass."
    return f"{shown(case)}. {text}".strip()


def _enter(case: dict[str, Any], state: str, now: int, reason: str = "", text: str = "") -> None:
    """Put the case in this state, with its reason."""
    if state == HANDED_OVER and case["state"] != HANDED_OVER:  # a new hand-over belongs to nobody yet
        case.update(takenBy="", takenAt=0, flapping=False)
        _forget(case, PER_HAND_OVER)
    if state not in (HANDED_OVER, PR_OPEN):
        case["jiraAt"] = 0  # nobody has to act now; the next time counts from its own start
    if state in (MERGED, FIXED):
        case["todo"] = []  # "check the pull request, press Merge": that is done
    if state not in (SETTLED, JOINED):
        case.update(closedBy="", closedAt=0)
    # Investigate again found nothing, or did not get as far as looking. A joined case shows what the other one found.
    before = case.pop("lastLook", None) if state in ENDED and state != JOINED else None
    if before and not case["found"]:
        case.update(found=before["found"], did=case["did"] or before["did"], links={**before["links"], **case["links"]})
        text = f"{text} {EARLIER}"
    reasons = " ".join(t for t in (REASONS[reason] if reason else "", text.strip()) if t)
    case.update(state=state, stateAt=now, reason=reason, reasonText=reasons, outcome="",
                endedAt=now if state in ENDED else 0, settledFrom="", newsRev=case["rev"])
    _line(case, _story(case), now)


def _followers(case: dict[str, Any], now: int) -> list[Op]:
    """Joined cases go where this one goes."""
    if not case.get("followers"):
        return []
    return [_job(case, "follow", f"follow-{case['state']}", "desk", now)]


def _changed(case: dict[str, Any], fields: dict[str, Any] | None, now: int) -> list[Op]:
    """The same for a change of something they copy, without a change of state."""
    if not {*COPIED, "links"} & set(fields or ()):
        return []
    case["copyRev"] = case["rev"]
    return _followers(case, now)


# --- reading ----------------------------------------------------------------------------------

def get(case_id: str) -> dict[str, Any] | None:
    return db().get("CASE", case_id)


def root(case: dict[str, Any]) -> dict[str, Any]:
    """The case this one was joined to, over any number of joins; itself when it was not."""
    seen = {case["sk"]}
    while case["state"] == JOINED and case.get("joinedTo") and case["joinedTo"] not in seen:
        seen.add(case["joinedTo"])
        parent = get(case["joinedTo"])
        if not parent:
            break
        case = parent
    return case


def in_states(states: Iterable[str]) -> list[dict[str, Any]]:
    """Every case in one of these states that is not over, oldest first (the sweep). OPEN, HANDED_OVER
    and JOINED only (joined to a case that is not over); the others would mean reading 90 days of them."""
    states = set(states)
    if states - {*OPEN, HANDED_OVER, JOINED}:
        raise ValueError(f"not for cases that are over: {', '.join(sorted(states))}")
    ids = {row["sk"] for pk in POINTERS for row in db().query(pk, where=[("state", "in", sorted(states))])} if states else set()
    return [case for case in map(get, sorted(ids)) if case and case["state"] in states]


def count_waiting() -> int:
    """How many cases wait for a person. A joined one is handled through the case it follows, so it does not count."""
    return len(db().query("WAITING", where=[("state", "in", [HANDED_OVER, PR_OPEN])]))


def page(show: str = "all", before: str = "", limit: int = 50) -> tuple[list[dict[str, Any]], str]:
    """(cases newest first, the id to give as `before` for the next page or ''). show: 'all',
    'working', 'waiting' (without joined cases, like count_waiting) or 'done'. A page of 'done' can be short, even empty, and still have a next one."""
    pointer = {"working": "WORKING", "waiting": "WAITING"}.get(show)
    found: list[dict[str, Any]] = []
    size = 100 if show == "done" else limit + 1
    for _ in range(PAGE_READS):
        batch = db().query(pointer or "CASE", start=before, newest_first=True, limit=size)
        for row in batch:
            if len(found) == limit:
                return found, before
            before = row["sk"]
            if show == "waiting" and row["state"] == JOINED:
                continue
            case = get(before) if pointer else row
            if case and (shown(case) == POINTERS[pointer] if pointer else show != "done" or shown(case) in (SHOWN_FIXED, CLOSED)):
                found.append(case)
        if len(batch) < size:
            return found, ""
    return found, before


# --- alarms ----------------------------------------------------------------------------------

def _new_case(source: str, cid: str, title: str, now: int, **fields: Any) -> dict[str, Any]:
    case = {
        "pk": "CASE", "sk": cid, "source": source, "state": NEW, "stateAt": now, "rev": 1, "attempt": 1, "title": title,
        "reason": "", "reasonText": "", "repo": "", "how": "", "agentId": "", "agentName": "", "agentSpaceId": "",
        "associationId": "", "taskId": "", "executionId": "", "priority": "", "found": "", "did": "", "todo": [], "links": {},
        "outcome": "", "joinedTo": "", "followed": "", "newsRev": 1, "copyRev": 0, "delivery": "", "ticketDelivery": "",
        "firedCount": 0, "lastFiredAt": "", "againAt": 0, "flapping": False, "jiraDelivery": "", "jiraAt": 0,
        "okAt": 0, "mergedAt": 0, "holdUntil": 0, "counted": 0, "autoMerge": False, "outside": False, "asked": False, "settledFrom": "", "takenBy": "", "takenAt": 0, "closedBy": "",
        "closedAt": 0, "endedAt": 0, "timeline": [], "createdAt": now, "updatedAt": now, "expires_at": now + KEEP, **fields,
    }
    _tidy(case)
    return case


def _new_alarm_case(alarm: dict[str, Any], now: int) -> dict[str, Any]:
    kept = _short_alarm(alarm)
    if alarm.get("test"):  # Setup, "Try it": the alarm is made up, so there is nothing to link to
        case = _new_case("alarm", case_id("alarm", alarm["arn"], alarm["timestamp"]), f"Test: a made-up alarm of {alarm['repo']}", now,
                         alarm=kept, firedCount=1, lastFiredAt=alarm["timestamp"], test=True, repo=alarm["repo"], how="operator")
        _line(case, "The test started.", now)
        return case
    if alarm.get("contributor"):
        kept["contributors"] = [_short_contributor(alarm)]
    case = _new_case("alarm", case_id("alarm", alarm["arn"], alarm["timestamp"]), alarm["name"], now,
                     alarm=kept, firedCount=1, lastFiredAt=alarm["timestamp"],
                     links={"alarm": console_url(alarm["arn"])}, holdUntil=int(alarm.get("holdUntil") or 0))
    _line(case, "The alarm went off.", now)
    return case


def _short_contributor(alarm: dict[str, Any]) -> dict[str, Any]:
    one = alarm["contributor"]
    return {"id": str(one["id"])[:200], "attributes": {str(k)[:100]: str(v)[:200] for k, v in list((one.get("attributes") or {}).items())[:5]}}


def _new_contributor(case: dict[str, Any], alarm: dict[str, Any]) -> bool:
    """Is this firing about a part of the alarm (one series, table or service) this case has not seen?"""
    return bool(alarm.get("contributor") and case.get("alarm")) and _short_contributor(alarm)["id"] not in [
        c["id"] for c in case["alarm"].get("contributors") or []]


def _add_contributor(own: dict[str, Any], case: dict[str, Any], alarm: dict[str, Any], now: int) -> list[Op]:
    """Keep that part on the alarm's own case, for the project lookup, and tell it on the case it follows.
    CloudWatch reports the alarm and its first part apart, with one time: that is no news."""
    if not _new_contributor(own, alarm):
        return []
    one, seen = _short_contributor(alarm), own["alarm"].get("contributors") or []
    if len(seen) < CONTRIBUTORS:
        own["alarm"]["contributors"] = [*seen, one]
    asleep = case["state"] not in (*OPEN, HANDED_OVER) or (case["state"] == HANDED_OVER and not case["asked"])
    if asleep or (not seen and alarm["timestamp"] == own["alarm"]["timestamp"]):
        return []
    told = sum(key.startswith(f"{case['attempt']}:contributor-") for key in case.get("said") or ())
    if told >= CONTRIBUTOR_NOTES:
        return _queue(case, notify.note("contributor-more", notify.UPDATE, f"The alarm {own['title']} went off for more of what it watches. "
                                        "CloudWatch shows all of it."), now)
    what = ", ".join(f"{k} {v}" for k, v in one["attributes"].items()) or "one more thing it watches"
    key = re.sub(r"[^A-Za-z0-9_.-]", "-", one["id"])[:60]
    return _queue(case, notify.note(f"contributor-{key}", notify.UPDATE, f"The alarm {own['title']} also went off for {what}."), now)


def _route_op(route: dict[str, Any] | None, arn: str, now: int, **fields: Any) -> Op:
    """Write an alarm's row, only if nobody wrote it since it was read. A person's decision never expires."""
    row = {"pk": "ROUTE", "sk": arn, "caseId": "", "firedCount": 0, "lastFiredAt": "", "ignoredWhy": "", "toldAt": 0,
           "toldCode": "", **(route or {}), **fields}
    before = row.get("rev", 0)
    row.update(rev=before + 1, seenAt=row.get("seenAt", 0))
    row.pop("expires_at", None)
    if not row.get("decision"):
        row["expires_at"] = now + KEEP
    return {"put": row, "if": [("rev", "=", before) if route else ("pk", "missing")]}


def _newer(timestamp: str, than: str) -> bool:
    """Is this firing later than the last one we counted? A time we cannot read is new when it differs."""
    if not than:
        return True
    a, b = epoch(timestamp), epoch(than)
    return a > b if a and b else timestamp != than


def _went_off_again(case: dict[str, Any], name: str, window: int, now: int) -> dict[str, Any] | None:
    """A message for a firing while the case waits for a person, at most one in this window. name: the alarm
    that went off, which can be one that was joined to the case."""
    if case.get("againAt", 0) > now - window:
        if not _used(case, "alarm-ok") or case.get("flapping"):
            return None
        # The last thing people read is that it is back to normal, so they hear once more. Its next OK is not told.
        case["flapping"] = True
        return notify.note(f"again-{case['firedCount']}", notify.UPDATE, f"The alarm {name} keeps going off and back to normal.",
                           waiting="It may be on now. We do not write about every change.")
    case.update(againAt=now, flapping=False)
    if case["state"] == PR_OPEN:
        pr = (case.get("links") or {}).get("pr") or ""
        return notify.note(f"again-{case['firedCount']}", notify.UPDATE,
                           f"It went off again. The fix is still waiting: {pr}".rstrip(": ") + ("" if pr else "."),
                           waiting="The alarm can go off again until the pull request is merged.")
    key, headline = f"again-{case['firedCount']}", f"The alarm {name} went off again."
    _forget(case, ["alarm-ok"])  # the next OK is news again
    if case.get("takenBy"):
        return notify.note(key, notify.UPDATE, headline, waiting="Nothing new if you are already working on it.")
    return notify.note(key, notify.NEEDS_YOU, headline, found=case["found"], did=case["did"], why=case["reasonText"], todo=case["todo"])


def open_alarm(alarm: dict[str, Any], window_minutes: int, now: float | None = None) -> tuple[dict[str, Any], str]:
    """The case for this firing (alarm: the dict of alarm_trigger.parse_alarm_event), and

    'new'      made now, with its start job (due at alarm['holdUntil'] when it is muted)
    'resumed'  this very firing made this case before (a retry, or the other Lambda got the event too)
    'repeat'   it belongs to a case that exists: counted there, once per firing
    'again'    the same, and that case was handed to a person because of it

    A new case is made when there is none, when the last one is FIXED, was ignored and is not any more, or
    its fix did not help and nobody has it, or when it has ended and began more than window_minutes ago.
    Safe for any number of callers at once."""
    at, window = _now(now), window_minutes * 60
    arn, timestamp = alarm["arn"], alarm["timestamp"]
    cid = case_id("alarm", arn, timestamp)
    for turn in range(TRIES):
        route = db().get("ROUTE", arn)
        mine = get(cid)
        last = mine or (get(route["caseId"]) if route and route.get("caseId") else None)
        case = root(last) if last else None
        replaced = ""
        if mine or (case and not _newer(timestamp, route["lastFiredAt"])):  # counted before, or overtaken by a later one
            answer = (mine, "resumed") if mine else (case, "repeat")
            if not _new_contributor(last, alarm):
                return answer
            both = _pair(last, case)
            more = _add_contributor(last, both[0], alarm, at)
            if _commit([*(_save(c, at) for c in both), *more]):
                return answer
            _pause_between(turn)
            continue
        seen = {"seenAt": at, "name": alarm["name"], "lastFiredAt": timestamp, "ignoredWhy": "",
                "firedCount": int((route or {}).get("firedCount") or 0) + 1, **({"test": True} if alarm.get("test") else {})}
        if not case or _starts_over(case, window, at, int(alarm.get("holdUntil") or 0) > at + SUPPRESSED, _says_ignore(alarm)):
            # Only the alarm's own case: one it was joined to also speaks for other alarms.
            old: list[Op] = []
            if last and last["state"] == HANDED_OVER and untouched(last) and not last.get("followers"):
                _enter(_begin(last), SETTLED, at, "replaced")  # nobody has to act on it any more
                old = [_save(last, at)]
            elif last and last["state"] == HANDED_OVER and (last["reason"] == "fix-did-not-help" or untouched(last)):
                replaced = last["sk"]
            case = _new_alarm_case(alarm, at)
            ops = [{"put": case, "if": [("pk", "missing")]}, _route_op(route, arn, at, **seen, caseId=cid),
                   _job(case, "start", "start", "desk", at, case["holdUntil"]), *old]
            answer = "new"
        else:
            both = _pair(last, case)
            case = both[0]
            answer, more = _count_firing(case, route, alarm, window, at)
            if last is not case:  # its own case knows whether this alarm is on, see still_on()
                last.update(firedCount=last["firedCount"] + 1, lastFiredAt=timestamp, okAt=0)
            more += _add_contributor(last, case, alarm, at)
            ops = [*(_save(c, at) for c in both), _route_op(route, arn, at, **seen), *more]
        if _commit(ops):
            if replaced:  # nobody has to act on the fix that did not help: the new case goes on from here
                join(replaced, cid, now=at)
            return case, answer
        _pause_between(turn)
    raise Busy(f"the alarm {alarm['name']} could not be stored")


def _pair(own: dict[str, Any], case: dict[str, Any]) -> list[dict[str, Any]]:
    """Both begun: the case that is followed, and the alarm's own one when that is another."""
    return [_begin(own)] if own["sk"] == case["sk"] else [_begin(case), _begin(own)]


def untouched(case: dict[str, Any]) -> bool:
    """Nobody looked into it: no investigation, now or before, and no person. The disk fix left no steps."""
    return not (case.get("takenBy") or case["taskId"] or case["found"] or (case.get("disk") or {}).get("todo"))


def _says_ignore(alarm: dict[str, Any]) -> bool:
    """Does the event itself carry the tag that keeps us away? It does not always bring the tags; the desk asks for them."""
    return str((alarm.get("tags") or {}).get("devops-agent-ignore") or "").strip().lower() == "true"


def _starts_over(case: dict[str, Any], window: int, now: int, held: bool = False, ignore: bool = False) -> bool:
    """held: it went off in a mute window. ignore: its event still says that nobody has to look."""
    if case["state"] in OPEN:
        return False
    # An alarm that is still marked "Not ours" never gets here, and one that has the tag is ignored again by the desk.
    if case["state"] == IGNORED and case["reason"] in ("operator-ignore", "tag-ignore") and not ignore:
        return True
    # Nobody looked into it then: it had no project or agent, or was muted and OK again before the start.
    # That can be different now, so the desk decides again. It tells people once a day about the same alarm.
    if case["state"] == SETTLED and case["reason"] == "alarm-ok" and case["settledFrom"] in UNPLACED | {"", "no-agent"}:
        return True
    if case["state"] == SETTLED and case["reason"] == "alarm-ok" and case["settledFrom"] == "paused" and not paused():
        return True
    # In a mute window: a new case waits until that ends. A hand-over only when people read that the alarm is back
    # to normal: before that a firing says nothing, and every part of the alarm would make a case.
    if held and (case["state"] == SETTLED or (case["state"] == HANDED_OVER and not case.get("takenBy") and _used(case, "alarm-ok"))):
        return True
    if case["state"] == HANDED_OVER and case.get("takenBy") and case["takenAt"] > now - TAKEN_FOR:
        return False
    if case["state"] == FIXED or case["reason"] == "fix-did-not-help":
        return True
    return case.get("restartedAt", case["createdAt"]) <= now - window


def _count_firing(case: dict[str, Any], route: dict[str, Any], alarm: dict[str, Any], window: int, now: int) -> tuple[str, list[Op]]:
    case["firedCount"] = case.get("firedCount", 0) + 1
    if (case.get("alarm") or {}).get("arn") == alarm["arn"]:  # not for an alarm that was joined to it
        case.update(lastFiredAt=alarm["timestamp"], okAt=0)
        hold = max(int(alarm.get("holdUntil") or 0), now)
        if case["state"] == NEW and case.get("holdUntil", 0) > hold:  # the mute was lifted, or ends earlier
            parts = case["alarm"].get("contributors")  # those that went off during the mute
            case.update(holdUntil=hold, alarm={**_short_alarm(alarm), **({"contributors": parts} if parts else {})})
            return "repeat", [_job(case, "start", "start", "desk", now, hold)]
    # A firing from before the merge that comes late says nothing about the fix.
    # Neither does a muted one, for now: the sweep looks two hours after the merge.
    if case["state"] == MERGED and not alarm.get("holdUntil") and (epoch(alarm["timestamp"]) or now) >= case["mergedAt"]:
        return "again", _give(case, "fix-did-not-help", now, todo=CHECK_THE_FIX)
    if case["state"] == SETTLED:
        before = case.get("settledFrom")
        if before == "paused":  # and it still is, see _starts_over(). People were asked already, so they only hear that it is on again.
            told = case["flapping"]
            ops = _give(case, "paused", now, tell=False)
            case["flapping"] = True
            return "repeat", ops + ([] if told else _queue(case, notify.note(
                f"again-{case['firedCount']}", notify.UPDATE, f"The alarm {alarm['name']} went off again. The agent is still paused.",
                waiting="It can go on and off. We do not write about every change."), now))
        if before and before == route.get("toldCode") and route["toldAt"] > now - TOLD_FOR:  # told today already
            return "repeat", _give(case, before, now, detail=f"Told on {_day(route['toldAt'])}.", tell=False)
        return "again", _give(case, "again", now, key="again")
    # A case nobody took is told again when the last thing people read is that the alarm is back to normal.
    if case["state"] == PR_OPEN or (case["state"] == HANDED_OVER and (case.get("takenBy") or _used(case, "alarm-ok"))):
        return "repeat", _queue(case, _went_off_again(case, alarm["name"], window, now), now)
    return "repeat", []


def ignore_alarm(alarm: dict[str, Any], code: str, now: float | None = None) -> None:
    """An alarm that gets no case ('internal', 'aws-managed', 'operator-ignore'): seen in the crew room only."""
    at = _now(now)
    if code not in REASONS:
        raise ValueError(f"unknown reason {code!r}")
    for turn in range(TRIES):
        route = db().get("ROUTE", alarm["arn"])
        if route and not _newer(alarm["timestamp"], route["lastFiredAt"]):
            return
        if db().transact([_route_op(route, alarm["arn"], at, seenAt=at, name=alarm["name"], ignoredWhy=code,
                                    lastFiredAt=alarm["timestamp"], firedCount=int((route or {}).get("firedCount") or 0) + 1)]):
            return
        _pause_between(turn)
    raise Busy("the alarm could not be noted")


def route_of(arn: str) -> dict[str, Any]:
    """The alarm's row, {} when it never went off. decision: {repo} or {ignore: True}, with by and at."""
    return db().get("ROUTE", arn) or {}


def note_state(arn: str, state: str, at: Any, name: str = "") -> bool:
    """What an event said about an alarm of another account, which we cannot ask about later (alarms.state).
    An older event changes nothing. False then."""
    now, since = _now(None), int(epoch(at) * 1000)
    for turn in range(TRIES):
        route = db().get("ROUTE", arn)
        if route and since <= int(route.get("stateAt") or 0):
            return False
        fields = {"state": state, "stateAt": since, "name": (route or {}).get("name") or name or arn.split(":", 6)[-1]}
        if db().transact([_route_op(route, arn, now, **fields)]):
            return True
        _pause_between(turn)
    raise Busy("the state of the alarm could not be stored")


def routes(hours: int = 0, now: float | None = None) -> list[dict[str, Any]]:
    """Every alarm we have a row for, or only those that went off in the last hours. Not the made-up ones of Setup."""
    return [row for row in db().query("ROUTE", where=[("seenAt", ">=", _now(now) - hours * 3600)] if hours else ()) if not row.get("test")]


def decide(arn: str, by: str, repo: str = "", ignore: bool = False, undo: bool = False, name: str = "",
           now: float | None = None) -> None:
    """A person says whose alarm this is, that it is nobody's, or takes that back. Exactly one of
    repo, ignore and undo. Ignoring also closes the alarm's case when that only asked for its project;
    undo opens that case again, without a message."""
    if [bool(repo), ignore, undo].count(True) != 1:
        raise ValueError("give one of repo, ignore and undo")
    at = _now(now)
    new = {} if undo else {**({"repo": repo} if repo else {"ignore": True}), "by": by, "at": at}
    for turn in range(TRIES):
        route = db().get("ROUTE", arn)
        old = (route or {}).get("decision") or {}
        fields = {"decision": new, "name": (route or {}).get("name") or name or arn.split(":", 6)[-1]}
        if not new and (route or {}).get("ignoredWhy") == "operator-ignore":
            fields["ignoredWhy"] = ""
        if db().transact([_route_op(route, arn, at, **fields),
                          log_op(by, f"alarm {fields['name']}", {k: v for k, v in old.items() if k in ("repo", "ignore")},
                                 {k: v for k, v in new.items() if k in ("repo", "ignore")}, at)]):
            break
        _pause_between(turn)
    else:
        raise Busy("the decision could not be stored")

    def step(case: dict[str, Any]) -> tuple[str, list[Op] | None]:
        if case["state"] != HANDED_OVER or case["reason"] not in UNPLACED | {"conflict", "lookup-failed"}:
            return "already", None
        before = case["reason"]
        _enter(case, IGNORED, at, "operator-ignore")
        case["settledFrom"] = before
        return "moved", _followers(case, at)

    def back(case: dict[str, Any]) -> tuple[str, list[Op] | None]:
        before = case.get("settledFrom")
        if case["state"] != IGNORED or case["reason"] != "operator-ignore" or not before:
            return "already", None
        _enter(case, HANDED_OVER, at, before)
        case["okAt"] = 0
        return "moved", _followers(case, at)
    if route and route.get("caseId") and (ignore or (undo and old.get("ignore"))):
        _change(route["caseId"], step if ignore else back, at)


def named(titles: list[str]) -> str:
    """The first of these names, as many as a message has room for, and how many more there are."""
    shown = titles[:1]
    for title in titles[1:NAMED]:
        if len(", ".join([*shown, title])) > NAMED_CHARS:
            break
        shown.append(title)
    more = len(titles) - len(shown)
    return ", ".join(shown) + (f" and {more} more" if more else "")


def _joined(case: dict[str, Any]) -> list[dict[str, Any]]:
    """The cases that follow this one now."""
    return [child for child in map(get, sorted(case.get("followers") or ()))
            if child and child["state"] == JOINED and root(child)["sk"] == case["sk"]]


def still_on(case: dict[str, Any]) -> list[str]:
    """The names of the alarms joined to this case that are not OK again. They were joined because they
    went off together, not because one cause is proven, so the case is not over while one of them is on."""
    return [child["title"] for child in _joined(case) if child.get("alarm") and not child["okAt"]
            and route_of(child["alarm"]["arn"]).get("caseId") == child["sk"]]  # else a newer case has it


def alarm_ok(arn: str, ok_since: Any = None, case_id: str = "", now: float | None = None) -> str:
    """The alarm is OK. ok_since: when that began (an event's state timestamp), or None when a check
    found it OK. case_id: that case instead of the alarm's latest one (the sweep, for a merged fix).

    'fixed'    the merged fix worked: the OK began after the merge, or it still holds 15 minutes later
    'settled'  a hand-over without any finding or action is closed
    'told'     a hand-over with something to do stays, and its person hears the alarm is quiet for now;
               or a merged fix is handed over, because an alarm joined to it is still on after two hours
    'noted'    kept on the case (okAt); nothing else to do yet
    'none'     no case, or the alarm went off again after this OK (an old event)

    A case with other alarms joined to it is fixed or settled by the last of them that is OK again."""
    at = _now(now)
    since = at if ok_since is None else epoch(ok_since)
    route = route_of(arn)
    case_id = case_id or route.get("caseId") or ""
    if not case_id or since < epoch(route.get("lastFiredAt")):
        return "none"

    def step(case: dict[str, Any]) -> tuple[str, list[Op] | None]:
        if since < epoch(case["lastFiredAt"]):  # it went off meanwhile
            return "none", None
        noted = bool(case["okAt"])
        case["okAt"] = int(since) if ok_since is not None else case["okAt"] or at
        # A check does not say when the OK began, so on its own it proves nothing about a new merge.
        after = case["okAt"] >= case["mergedAt"] and (ok_since is not None or noted)
        fixed = case["state"] == MERGED and (after or at >= case["mergedAt"] + OK_PROOF)
        settled = settles(case)
        on = still_on(case) if fixed or settled else []
        if on and fixed and at >= case["mergedAt"] + MERGED_LIMIT:
            return "told", _give(case, "fix-did-not-help", at, todo=CHECK_THE_FIX, detail=f"Still on: {named(on)}.")
        if on:
            return "others", None if noted and ok_since is None else []
        if fixed:
            _enter(case, FIXED, at, "fixed")
            ops = _queue(case, notify.note("fixed", notify.FIXED, REASONS["fixed"], found=case["found"], did=case["did"],
                                           todo=["Check that your pipeline finished putting it live."]), at)
            return "fixed", ops + _followers(case, at)
        if settled:
            before = case["reason"]
            _enter(case, SETTLED, at, "alarm-ok")
            case["settledFrom"] = before
            note = notify.note("settled", notify.SETTLED, f"The alarm {case['title']} is back to normal.")
            return "settled", [*(_queue(case, note, at) if case.get("asked") else []), *_followers(case, at)]
        if case["state"] == HANDED_OVER and not _used(case, "alarm-ok"):
            text, then = ("The alarm is back to normal for now. The cause is still there.",
                          "Nothing urgent. The case stays open: remove the cause when you can, then press Done in the crew room.")
            if case["reason"] == "fix-did-not-help":  # perhaps it did, and only took long to go live
                text, then = "The alarm is back to normal for now.", "Check that it stays so, then press Done in the crew room."
            return "told", _queue(case, notify.note("alarm-ok", notify.UPDATE, text, waiting=then), at)
        return "noted", None if noted and ok_since is None else []
    answer = _change(case_id, step, at)
    # Two alarms of one case can be OK at the same moment. Each stores its own OK before it looks at the
    # other's, so the later of the two sees both.
    if answer == "others":
        answer = _change(case_id, step, at)
    elif answer == "noted":
        own = get(case_id)
        top = root(own) if own else {}
        if own and top["sk"] != case_id and top.get("alarm") and top["okAt"] and top["state"] in (MERGED, HANDED_OVER):
            answer = alarm_ok(top["alarm"]["arn"], None, top["sk"], now)
            answer = "noted" if answer == "none" else answer
    return {"missing": "none", "others": "noted"}.get(answer, answer)


def adopt(alarm: dict[str, Any], state: str, fields: dict[str, Any], now: float | None = None) -> dict[str, Any]:
    """A case for an investigation from before there were cases: made in this state, without a start
    job or a message. The same call again returns the same case."""
    at = _now(now)
    for turn in range(TRIES):
        case = _new_alarm_case(alarm, at)
        found, route = get(case["sk"]), db().get("ROUTE", alarm["arn"])
        if found:
            return found
        _set(case, fields)
        case.update(state=state, stateAt=at)
        ops: list[Op] = [{"put": case, "if": [("pk", "missing")]}]
        if not route or not route.get("caseId"):
            ops.append(_route_op(route, alarm["arn"], at, seenAt=at, name=alarm["name"], caseId=case["sk"],
                                 lastFiredAt=alarm["timestamp"], firedCount=1))
        if _commit(ops):
            return case
        _pause_between(turn)
    raise Busy("the investigation could not be adopted")


# --- tickets ---------------------------------------------------------------------------------

def open_ticket(ticket: dict[str, Any], now: float | None = None) -> tuple[dict[str, Any], str]:
    """The one case of this ticket ({} when there is none), and

    'new'       made now, with its start job
    'known'     it has a case; nothing changed that matters here
    'closed'    it is closed (active false): remembered, and a case that waits for a person is closed too,
                unless a ticket joined to it is still open or an alarm joined to it is still on
    'reopened'  it was closed and is active again: its case is handed over, once per time

    ticket: sysId, number, url, instance, short, createdOn, updatedOn, active (false also for the
    states resolved, closed and canceled), priority, groupId, groupName, ciId, serviceId, and mentions
    [alarm ARN]. Its other text is not stored. An older copy than the one last acted on is ignored."""
    at = _now(now)
    key = f"{ticket['instance']}#{ticket['sysId']}"
    updated = str(ticket.get("updatedOn") or "")
    for turn in range(TRIES):
        row = db().get("TICKET", key)
        cid = row["caseId"] if row else case_id("ticket", key, ticket["createdOn"])
        case = get(cid)
        if not row:
            if not ticket["active"]:
                return {}, "closed"
            made = not case
            case = case or _new_ticket_case(ticket, cid, at)
            ops = [{"put": {"pk": "TICKET", "sk": key, "caseId": cid, "number": ticket["number"], "closed": 0, "reopened": 0,
                            "changedOn": updated, "rev": 1, "createdAt": at}, "if": [("pk", "missing")]}]
            if made:
                ops += [{"put": case, "if": [("pk", "missing")]}, _job(case, "start", "start", "desk", at)]
            answer = "new"
            if not made and case["state"] in ENDED:  # its row expired before its case did, and it is active again
                ops += _reopen(_begin(case), "reopened", at)
                answer = "reopened"
        elif bool(row["closed"]) != bool(ticket["active"]) or updated < row["changedOn"]:
            return case or {}, "closed" if row["closed"] and not ticket["active"] else "known"
        else:
            row = {**row, "rev": row["rev"] + 1, "changedOn": updated}
            ops = [{"put": row, "if": [("rev", "=", row["rev"] - 1)]}]
            if ticket["active"]:
                row.update(closed=0, reopened=row["reopened"] + 1)
                row.pop("expires_at", None)
                made = not case
                case = _begin(case) if case else _new_ticket_case(ticket, cid, at)
                if made or case["state"] in ENDED:
                    ops += _reopen(case, f"reopened-{row['reopened']}", at, made)
                answer = "reopened"
            else:
                row.update(closed=at, expires_at=at + KEEP)
                if case and case["state"] in (NEW, HANDED_OVER) and others_done(case):
                    _enter(_begin(case), SETTLED, at, "ticket-closed")
                    ops += [_save(case, at), *_followers(case, at)]
                elif case and case["state"] in (*OPEN, HANDED_OVER):  # handed over: something joined to it still needs its person
                    # Written too, so a hand-over at this moment reads again and sees the closed ticket.
                    _line(_begin(case), "The ticket was closed.", at)
                    ops.append(_save(case, at))
                answer = "closed"
        if _commit(ops):
            return case or {}, answer
        _pause_between(turn)
    raise Busy("the ticket could not be stored")


def _reopen(case: dict[str, Any], key: str, now: int, made: bool = False) -> list[Op]:
    case["joinedTo"] = ""
    more = _give(case, "ticket-reopened", now, key=key,
                 todo=["Look at the ticket.", "Press Investigate again in the crew room if the agent should look once more."])
    return [{"put": case, "if": [("pk", "missing")]} if made else _save(case, now), *more]


def _new_ticket_case(ticket: dict[str, Any], cid: str, now: int) -> dict[str, Any]:
    kept = {k: ticket.get(k) or "" for k in ("sysId", "number", "url", "instance", "priority", "groupId", "groupName", "ciId", "serviceId")}
    case = _new_case("ticket", cid, f"{ticket['number']}: {ticket.get('short') or ''}".rstrip(": "), now, ticket=kept,
                     mentions=set(ticket.get("mentions") or []), links={"ticket": ticket.get("url") or ""})
    _line(case, "The ticket came in.", now)
    return case


def ticket_closed(case: dict[str, Any]) -> bool:
    """Was the case's ticket closed by a person, as far as the last poll saw? Then its findings need nobody."""
    ticket = case.get("ticket") or {}
    return bool(ticket and (db().get("TICKET", f"{ticket['instance']}#{ticket['sysId']}") or {}).get("closed"))


def others_done(case: dict[str, Any]) -> bool:
    """Every ticket joined to it is closed, and no alarm joined to it is on. One that a newer case has does not count."""
    return not still_on(case) and all(ticket_closed(child) for child in _joined(case) if child.get("ticket"))


def needs_nobody(case: dict[str, Any]) -> bool:
    """Its ticket is closed, and nothing joined to it is still open or on."""
    return ticket_closed(case) and others_done(case)


def tickets_about(arn: str, now: float | None = None) -> list[dict[str, Any]]:
    """Ticket cases of the last 24 hours that name this alarm and are not over, oldest first, to join to
    its case."""
    where = [("source", "=", "ticket"), ("mentions", "has", arn), ("createdAt", ">=", _now(now) - DAY)]
    return [case for case in map(get, sorted({row["sk"] for pk in POINTERS for row in db().query(pk, where=where)})) if case]


# --- moving on -------------------------------------------------------------------------------

def move(case_id: str, from_states: Iterable[str], to_state: str, fields: dict[str, Any] | None = None,
         note: dict[str, Any] | None = None, *, reason: str = "", detail: str = "", attempt: int | None = None,
         also: Iterable[Op] = (), now: float | None = None) -> str:
    """'moved', 'already' (it is in to_state), 'wrong-state' (or another attempt), or 'missing'.

    Whether it moves depends only on the state, and on the attempt when you give it: always do for
    an event about one investigation, or a late one changes the attempt after it. A note whose key was
    used is dropped, the move is not. also: more ops for the same transaction (Busy when a condition
    of theirs does not hold). MERGED needs fields={'mergedAt': seconds}."""
    at, from_states, also = _now(now), tuple(from_states), list(also)
    if to_state == MERGED and not (fields or {}).get("mergedAt"):
        raise ValueError("MERGED needs mergedAt")

    def step(case: dict[str, Any]) -> tuple[str, list[Op] | None]:
        if attempt is not None and case["attempt"] != attempt:
            return "wrong-state", None
        if case["state"] not in from_states:
            return "already" if case["state"] == to_state else "wrong-state", None
        _set(case, fields)
        _enter(case, to_state, at, reason, detail)
        if "todo" in (fields or {}):  # steps that belong to the new state
            case["todo"] = fields["todo"]
        return "moved", [*_queue(case, note, at), *_followers(case, at), *also]
    return _change(case_id, step, at)


def incident_op(case: dict[str, Any], task: dict[str, Any], now: float | None = None) -> Op:
    """The record the fixer works on (incidents.py), for move(NEW -> INVESTIGATING, also=[this]): the case
    and its investigation are stored together. case: as read, with the project and agent the move sets;
    task: what CreateBacklogTask or a search returned. It is kept as long as a case. The main agent (no
    agentId) gets no repository here: it must not change a project's code."""
    at, alarm, ticket = _now(now), case.get("alarm") or {}, case.get("ticket") or {}
    item = {
        "pk": "INCIDENT", "sk": task["taskId"], "state": "INVESTIGATING", "caseId": case["sk"], "attempt": case["attempt"],
        "source": case["source"], "subject": alarm.get("name") or ticket.get("number") or case["title"],
        "fixKey": alarm.get("arn") or f"ticket:{ticket.get('sysId', '')}", "agentSpaceId": case["agentSpaceId"], "agentId": case["agentId"],
        "agentName": case["agentName"], "repo": case["repo"] if case["agentId"] else "", "alarmName": alarm.get("name", ""), "alarmArn": alarm.get("arn", ""),
        "region": alarm.get("region", ""), "account": alarm.get("account", ""), "since": alarm.get("timestamp", ""),
        "createdAt": at, "updatedAt": at, "expires_at": at + KEEP,
        **({"executionId": task["executionId"]} if task.get("executionId") else {}),
    }
    return {"put": item, "if": [("pk", "missing")]}


def say(case_id: str, note: dict[str, Any], fields: dict[str, Any] | None = None, *, attempt: int | None = None,
        to: Iterable[str] | None = None, now: float | None = None) -> bool:
    """Queue a message without a move, and store these fields with it. True when it was queued by this
    call; False (nothing written) when its key was used, or for another attempt."""
    at = _now(now)

    def step(case: dict[str, Any]) -> tuple[str, list[Op] | None]:
        if _used(case, note["key"]) or (attempt is not None and case["attempt"] != attempt):
            return "already", None
        _set(case, fields)
        return "said", [*_queue(case, note, at, to), *_changed(case, fields, at)]
    return _change(case_id, step, at) == "said"


def update(case_id: str, fields: dict[str, Any], *, line: str = "", attempt: int | None = None,
           now: float | None = None) -> bool:
    """Store these fields (links are added to those there), and a line for the timeline."""
    at = _now(now)

    def step(case: dict[str, Any]) -> tuple[str, list[Op] | None]:
        if attempt is not None and case["attempt"] != attempt:
            return "wrong-state", None
        _new_project(case, fields.get("repo") or "", at)
        _set(case, fields)
        if line:
            _line(case, line, at)
        return "saved", _changed(case, fields, at)
    return _change(case_id, step, at) == "saved"


def edit(case_id: str, fields: dict[str, Any], *, was: dict[str, Any], line: str = "", route: dict[str, Any] | None = None,
         now: float | None = None) -> bool:
    """update(), but only while the case still has these values (empty = none), and with these fields of its
    alarm's row in the same transaction. False, and nothing is written, when somebody changed them."""
    at = _now(now)

    def step(case: dict[str, Any]) -> tuple[str, list[Op] | None]:
        if any((case.get(k) or None) != (v or None) for k, v in was.items()):
            return "changed", None
        _set(case, fields)
        if line:
            _line(case, line, at)
        row = db().get("ROUTE", case["alarm"]["arn"]) if route and case.get("alarm") else None
        return "saved", [_route_op(row, case["alarm"]["arn"], at, **(route or {}))] if row else []
    return _change(case_id, step, at) == "saved"


def _give(case: dict[str, Any], code: str, now: int, *, key: str = "hand-over", headline: str = "", happened: str = "",
          found: str = "", did: str = "", todo: Iterable[str] = (), detail: str = "", tell: bool = True) -> list[Op]:
    """HANDED_OVER, with the one message that asks a person to act. A case can be handed over again in the
    same attempt (a late fix that did not help, a second firing after Done): that is news, so a key that
    was used gets the number of this change."""
    todo = [todo] if isinstance(todo, str) else list(todo)
    case.update({k: v for k, v in (("found", found), ("did", did), ("todo", todo)) if v}, asked=tell)
    if tell and case["state"] == NEW:  # no investigation covers the alarms that joined it, and no message named them all
        earlier = case.get("earlier") or ()  # the same alarm, not one more
        others = [child["title"] for child in _joined(case) if child["sk"] not in earlier]
        if others:
            detail = f"{detail} Also waiting: {named(others)}.".strip()
    _enter(case, HANDED_OVER, now, code, detail)
    if not tell:
        return _followers(case, now)
    headline = headline or REASONS[code]
    if _used(case, key):
        key = f"{key}-r{case['rev']}"
    note = notify.note(key, notify.NEEDS_YOU, headline, happened=happened, found=case["found"], did=case["did"],
                       why="" if case["reasonText"].endswith(headline) else case["reasonText"], todo=case["todo"] or ["Look at it and decide what to do."])
    return _queue(case, note, now) + _followers(case, now)


def hand_over(case_id: str, code: str, *, headline: str = "", happened: str = "", found: str = "", did: str = "",
              todo: Iterable[str] = (), detail: str = "", from_states: Iterable[str] = OPEN, attempt: int | None = None,
              late: bool = False, key: str = "", now: float | None = None) -> str:
    """Give the case to a person: move()'s answers, with one message per hand-over. A case whose ticket
    was closed meanwhile is SETTLED instead ('moved'), without a message.

    late: for findings, which may come after the case ended. A case that is HANDED_OVER or JOINED then
    stays so and gets them as one UPDATE ('already'); one AWS had skipped is handed over after all; a
    FIXED or SETTLED one only stores them. key: names these findings (the execution id), so the same
    ones are told once and new ones of the same investigation are told again."""
    at, from_states = _now(now), tuple(from_states)
    todo = [todo] if isinstance(todo, str) else list(todo)  # used by every try
    if code not in REASONS:
        raise ValueError(f"unknown reason {code!r}")
    key = f"findings-{re.sub(r'[^A-Za-z0-9_.-]', '-', key)[:60]}" if key else ""

    def step(case: dict[str, Any]) -> tuple[str, list[Op] | None]:
        if attempt is not None and case["attempt"] != attempt:
            return "wrong-state", None
        skipped = late and case["state"] == IGNORED and case["reason"] == "triage-skipped"
        if case["state"] in from_states and case.get("test"):
            return "moved", _end_test(case, code, found, detail, at)
        if case["state"] in from_states or skipped:
            if needs_nobody(case):
                case.update({k: v for k, v in (("found", found), ("did", did)) if v})
                _enter(case, SETTLED, at, "ticket-closed")
                return "moved", _followers(case, at)
            ops = _give(case, code, at, headline=headline, happened=happened, found=found, did=did, todo=todo, detail=detail)
            if key:
                _use(case, key)
            return "moved", ops
        answer = "already" if case["state"] == HANDED_OVER else "wrong-state"
        fresh = {k: v for k, v in (("found", found), ("did", did), ("todo", todo)) if v}
        name = key or f"update-{code}"
        if not late or case["state"] in OPEN or _used(case, name) or (not key and case["reason"] == code):
            return answer, None
        case.update(fresh)
        if case["state"] not in (HANDED_OVER, JOINED):
            _use(case, name)
            _line(case, "What the agent found came in later.", at)
            return answer, _changed(case, fresh, at)
        if case["state"] == HANDED_OVER:
            case.update(reason=code, reasonText=f"{REASONS[code]} {detail}".strip(), newsRev=case["rev"])
        note = notify.note(name, notify.UPDATE, headline or REASONS[code], happened=happened, found=found, did=did,
                           why=f"{REASONS[code]} {detail}".strip(), todo=todo)
        return answer, [*_queue(case, note, at), *(_followers(case, at) if case["state"] == HANDED_OVER else [])]
    return _change(case_id, step, at)


TEST_START, TEST_END = "working", "test-end"  # the two messages of a test case


def _end_test(case: dict[str, Any], code: str, found: str, detail: str, now: int) -> list[Op]:
    """However a test case of Setup ends, no person has to act: it is closed, with one message."""
    case["found"] = found or case["found"]
    _enter(case, SETTLED, now, code, detail)
    good = code == "test-done"
    return [*_queue(case, notify.note(TEST_END, notify.TEST, "The agent is done. Nothing is wrong." if good else "It stopped before the end. Nothing is wrong with your project.",
                                      found=case["found"], why="" if good else case["reasonText"]), now), *_followers(case, now)]


def unplaced(case_id: str, code: str, *, headline: str = "", happened: str = "", todo: Iterable[str] = (), detail: str = "",
             repo: str = "", now: float | None = None) -> str:
    """Hand over an ALARM that no agent can take, without flooding a channel. The same alarm is told
    once a day per reason. Of the reasons in UNPLACED at most 10 a day are told one by one, then one
    message says there are more. Every one of them stays HANDED_OVER in the crew room.

    'told', 'summary' (this one's message says there are more), 'quiet', or move()'s 'already',
    'wrong-state' and 'missing'."""
    at, todo = _now(now), list(todo)

    def step(case: dict[str, Any]) -> tuple[str, list[Op] | None]:
        if case["state"] != NEW:
            return "already" if case["state"] == HANDED_OVER else "wrong-state", None
        arn = case["alarm"]["arn"]
        route = db().get("ROUTE", arn)
        _new_project(case, repo, at)
        case["repo"] = repo or case["repo"]
        told = int((route or {}).get("toldAt") or 0)
        if told > at - TOLD_FOR and route.get("toldCode") == code:
            return "quiet", _give(case, code, at, todo=todo, detail=f"{detail} Told on {_day(told)}.".strip(), tell=False)
        count = f"{_day(at)}#no-project"
        row = db().get("COUNT", count) or {}
        extra: list[Op] = []
        text, message, answer = headline, detail, "told"
        if code in UNPLACED:
            if int(row.get("n") or 0) < UNPLACED_PER_DAY:
                extra = [{"update": ("COUNT", count), "add": {"n": 1}, "set": {"expires_at": at + 7 * DAY},
                          "if": [("n", "<?", UNPLACED_PER_DAY)]}]
            elif not row.get("summary"):
                extra = [{"update": ("COUNT", count), "set": {"summary": 1, "expires_at": at + 7 * DAY},
                          "if": [("summary", "missing")]}]
                text, answer = "More alarms today have no project. The crew room shows all of them.", "summary"
            else:
                return "quiet", _give(case, code, at, todo=todo, detail=f"{detail} {TOLD_TOGETHER}".strip(), tell=False)
        ops = _give(case, code, at, headline=text, happened=happened, todo=todo, detail=message)
        return answer, [*ops, *extra, _route_op(route, arn, at, name=case["alarm"]["name"], toldAt=at, toldCode=code)]
    return _change(case_id, step, at)


# --- joining ---------------------------------------------------------------------------------

def join(child_id: str, parent_id: str, why: str = "joined", now: float | None = None) -> bool:
    """The child follows the parent (or the case that one was joined to) from now on. why: a REASONS
    code. False when it cannot: one of them is gone, they are the same, or the child has a fix of its
    own or has ended in another way than HANDED_OVER. A ticket gets a line in ServiceNow, and so does the child's
    own Jira ticket. When the parent has ended already, the child gets its outcome at once, and people hear
    about it: what was said about the parent was said before. In a storm people hear once that more alarms
    went off; it is also False when no investigation covers the storm any more."""
    at = _now(now)
    for turn in range(TRIES):
        child, parent = get(child_id), get(parent_id)
        parent = root(parent) if parent else None
        if not child or not parent or parent["sk"] == child_id:
            return False
        if child.get("test") or parent.get("test"):  # it ends as "nothing is wrong", and the real one would with it
            return False
        if child["state"] == JOINED:
            return root(child)["sk"] == parent["sk"]
        if child["state"] not in (NEW, INVESTIGATING, HANDED_OVER) or (why == "storm" and not _covers(parent)):
            return False
        _begin(child), _begin(parent)
        parent["followers"] = set(parent.get("followers") or set()) | {child_id} | set(child.get("followers") or set())
        # Earlier cases of the same alarm are not more alarms, see notify.about().
        own = child.get("alarm") and (parent.get("alarm") or {}).get("arn") == child["alarm"]["arn"]
        parent["earlier"] = set(parent.get("earlier") or ()) | set(child.get("earlier") or ()) | ({child_id} if own else set())
        if child["links"].get("ticket"):
            parent["links"].setdefault("ticket", child["links"]["ticket"])
        # Its text is part of this investigation now, so a person merges the fix. A ticket that was never
        # investigated has not reached the agent.
        if child.get("outside") or (child.get("ticket") and child["taskId"]) or (child.get("alarm") and not here(child["alarm"]["arn"])):
            parent["outside"] = True
        _line(parent, f"Joined by {child['title']}.", at)
        _enter(child, JOINED, at, why, f"See {parent['title']}.")
        child.update(joinedTo=parent["sk"], followed="")
        ops: list[Op] = []
        tickets = _own_tickets(child, parent)
        # With only a Jira ticket, a storm and a parent that has ended keep their own message: that one goes to Jira too.
        if notify.SERVICENOW in tickets or (tickets and why != "storm" and parent["state"] not in ENDED):
            ops = _queue(child, notify.note("joined", notify.WORKING, f"This has the same cause as {parent['title']}. "
                                            "We handle them together."), at, to=tickets)
        elif why == "storm":
            ops = _queue(parent, notify.note(
                "storm", notify.UPDATE, f"More alarms of {parent['repo'] or 'this project'} went off: {child['title']}. They are handled together.",
                waiting="The crew room lists every alarm that joins."), at)
        elif parent["state"] in ENDED:
            child["repo"] = child["repo"] or parent["repo"]  # its channel
            what = child["ticket"]["number"] if child.get("ticket") else f"The alarm {child['title']}"
            ops = _queue(child, notify.note("joined", notify.UPDATE, f"{what} is about the same thing as {parent['title']}.",
                                            happened=parent["reasonText"],
                                            todo=["If the problem is still there, press Investigate again in the crew room."]), at)
        if _commit([_save(child, at), _save(parent, at), *ops, *_followers(parent, at)]):
            return True
        _pause_between(turn)
    raise Busy("the cases could not be joined")


def _own_tickets(child: dict[str, Any], parent: dict[str, Any]) -> list[str]:
    """The tickets of a joined case itself, which hear what happens to the case it follows: the one in ServiceNow,
    and a Jira ticket the other case does not write to."""
    found = [notify.SERVICENOW] if child.get("ticket") and os.environ.get("SERVICENOW_MODE") == "notes" else []
    key = (child.get("jira") or {}).get("key")
    theirs = (parent.get("jira") or {}).get("key")
    if key and not theirs and parent.get("alarm") and shown(parent) == WAITING_FOR_YOU:
        theirs = (route_of(parent["alarm"]["arn"]).get("jira") or {}).get("key")  # it goes on in this one, see jira._ticket_of_the_alarm
    return [*found, notify.JIRA] if key and key != theirs else found


def follow(parent_id: str, now: float | None = None) -> int:
    """The 'follow' job: every joined case gets the parent's outcome, and its own tickets the parent's
    message. How many were changed. Can run any number of times, also side by side. An ignored alarm says
    nothing about a ticket that a person wrote: while that is open, it is investigated by itself."""
    at, first = _now(now), get(parent_id)
    if not first or first["state"] == JOINED:  # the case that one was joined to has its followers now
        return 0

    def step(case: dict[str, Any]) -> tuple[str, list[Op] | None]:
        if case["state"] != JOINED:
            return "already", None
        # Whatever it follows by now, read after the case itself. A run that saw an older parent than another
        # run did cannot write any more: that other run has changed the case since.
        parent = root(case)
        if parent["state"] == JOINED:  # the case it follows expired
            return "already", None
        news = f"{parent['sk'][-12:]}-{parent['attempt']}-{parent['state']}-{parent['newsRev']}"
        mark = f"{news}-{parent['copyRev']}"
        if case["followed"] == mark:
            return "already", None
        case["autoMerge"] = parent["autoMerge"]
        _set(case, {**{k: parent[k] for k in COPIED},
                    "links": {k: v for k, v in parent["links"].items() if k in ("pr", "repo", "investigation") and v}})
        case.update(outcome=parent["state"], followed=mark, reasonText=parent["reasonText"] or f"{REASONS[case['reason']]} See {parent['title']}.")
        _line(case, _story(case, parent), at)
        tickets = _own_tickets(case, parent)
        if not tickets or parent["state"] not in (*ENDED, PR_OPEN):
            return "moved", []
        ready = parent["state"] == PR_OPEN and not parent["autoMerge"]
        kind = {FIXED: notify.FIXED, HANDED_OVER: notify.NEEDS_YOU, SETTLED: notify.SETTLED, IGNORED: notify.SETTLED}.get(
            parent["state"], notify.PR_READY if ready else notify.UPDATE)
        note = notify.note(f"joined-{news}", kind, parent["reasonText"] or f"There is a fix for {parent['title']}.",
                           found=parent["found"], did=parent["did"], todo=[] if kind == notify.SETTLED else parent["todo"])
        return "moved", _queue(case, note, at, to=tickets)
    if first["state"] == IGNORED:
        for child in _joined(first):
            if child.get("ticket") and not ticket_closed(child):
                restart(child["sk"], "The agent", at)
    return sum(_change(child, step, at) == "moved" for child in sorted(first.get("followers") or set()))


def _covers(case: dict[str, Any]) -> bool:
    """Is or was this case investigated (or about to be), so that other alarms of a storm can follow it?"""
    return case["state"] in OPEN or (case["state"] == HANDED_OVER and bool(case["taskId"]))


def storm_parent(case: dict[str, Any], repo: str, now: float | None = None) -> str:
    """'' = investigate this alarm. Otherwise the case to join it to: it is the third or a later new
    alarm of this project within 5 minutes. Asking again gives the same answer. Not for tickets, and not
    for a case a person restarted (attempt > 1)."""
    at = _now(now)
    if case["source"] != "alarm" or case["attempt"] > 1:
        return ""
    for turn in range(TRIES):
        row = db().get("STORM", repo)
        ids = list((row or {}).get("caseIds") or []) if row and row["since"] > at - STORM_SECONDS else []
        if case["sk"] in ids:
            return ""
        if len(ids) >= STORM_SIZE:
            first = next((c for c in map(get, ids) if c and _covers(c)), None)
            if first:
                return first["sk"]
            ids = []  # those are over, or nobody looks at them: this one goes its own way
        rev = row["rev"] if row else 0
        new = {"pk": "STORM", "sk": repo, "caseIds": [*ids, case["sk"]], "since": row["since"] if ids else at,
               "rev": rev + 1, "expires_at": at + DAY}
        if db().transact([{"put": new, "if": [("rev", "=", rev) if row else ("pk", "missing")]}]):
            return ""
        _pause_between(turn)
    raise Busy("the storm of alarms could not be stored")


# --- people ----------------------------------------------------------------------------------

def restart(case_id: str, by: str, now: float | None = None) -> str:
    """Investigate again: a new attempt, back to NEW, with a start job. 'restarted', 'open' (it is being
    worked on), 'other-open' (a newer case of the same alarm is), or 'missing'. A newer case that waits for
    a person is joined to this one: an alarm has one live case, the one its next OK reaches."""
    # `outside` stays as it is: AWS may go on with the first investigation (fixer.linked), and what that one read counts.
    at = _now(now)
    waiting = ""

    def step(case: dict[str, Any]) -> tuple[str, list[Op] | None]:
        nonlocal waiting
        waiting = ""
        if root(case)["state"] in OPEN:
            return "open", None
        more: list[Op] = []
        chosen = ""
        if case["source"] == "alarm":
            route = db().get("ROUTE", case["alarm"]["arn"])
            other = get(route["caseId"]) if route and route.get("caseId") not in ("", None, case["sk"]) else None
            if other and root(other)["state"] in OPEN and root(other)["sk"] != case["sk"]:
                return "other-open", None
            waiting = other["sk"] if other and other["state"] == HANDED_OVER else ""
            # Always written: a firing that makes a new case at this moment writes the same row, so one of us reads again.
            fields = {} if route else {"name": case["alarm"]["name"], "lastFiredAt": case["lastFiredAt"]}
            more = [_route_op(route, case["alarm"]["arn"], at, **fields, caseId=case["sk"])]
            chosen = ((route or {}).get("decision") or {}).get("repo") or ""
        if chosen and chosen != case["repo"]:  # what a person chose since is shown at once, not only when the desk has run
            _new_project(case, chosen, at)
            case.update(repo=chosen, how="operator", agentName="", links={k: v for k, v in case["links"].items() if k != "repo"})
        if case["found"]:  # kept until the agent finds something new: it may not get that far
            case["lastLook"] = {"found": case["found"], "did": case["did"],
                                "links": {k: v for k, v in case["links"].items() if k in ("pr", "investigation") and v}}
        case.update(attempt=case["attempt"] + 1, restartedAt=at, joinedTo="", taskId="", executionId="", found="", did="", todo=[], closedFrom="",
                    takenBy="", takenAt=0, delivery="", ticketDelivery="", jiraDelivery="", okAt=0, mergedAt=0, holdUntil=0, againAt=0, flapping=False, autoMerge=False,
                    disk={}, links={k: v for k, v in case["links"].items() if k not in ("pr", "investigation")})
        _enter(case, NEW, at)
        return "restarted", [_job(case, "start", "start", "desk", at), log_op(by, f"investigate again: {case['title']}", "", "", at),
                             *_followers(case, at), *more]
    answer = _change(case_id, step, at)
    if answer == "restarted" and waiting:
        join(waiting, case_id, now=at)
    return answer


def _person(case_id: str, act: Callable[[dict[str, Any]], tuple[str, list[Op] | None]], now: int) -> str:
    """Joined cases are taken and closed through the case they follow."""
    case = get(case_id)
    return _change(root(case)["sk"], act, now) if case else "missing"


def take(case_id: str, by: str, now: float | None = None, *, instead_of: str = "") -> str:
    """'I've got it' on a HANDED_OVER case: 'taken', 'already' (somebody has it: takenBy), 'wrong-state', 'missing'.
    instead_of: take it over from this person, and from nobody else."""
    at = _now(now)

    def step(case: dict[str, Any]) -> tuple[str, list[Op] | None]:
        if case["state"] != HANDED_OVER:
            return "wrong-state", None
        holder = case.get("takenBy") or ""
        if holder and (holder != instead_of or holder == by):
            return "already", None
        case.update(takenBy=by, takenAt=at)
        _line(case, "A person took it over." if holder else "A person took it.", at)
        if holder:
            return "taken", [log_op(by, f"took over: {case['title']}", holder, by, at)]
        return "taken", [log_op(by, f"took: {case['title']}", "", "", at)]
    return _person(case_id, step, at)


def done(case_id: str, by: str, now: float | None = None) -> str:
    """'Done' on a HANDED_OVER case: it is SETTLED. 'closed', 'already' (closed before), 'wrong-state', 'missing'."""
    at = _now(now)

    def step(case: dict[str, Any]) -> tuple[str, list[Op] | None]:
        if case["state"] != HANDED_OVER:
            return "already" if case["state"] == SETTLED else "wrong-state", None
        before = case["reason"]
        _enter(case, SETTLED, at, "closed-by-person")
        if before != "again":  # an alarm that went off again after Done still has the question from before
            case.update(closedFrom=before, closedFromAt=at)
        case.update(closedBy=by, closedAt=at)
        return "closed", [*_followers(case, at), log_op(by, f"closed: {case['title']}", "", "", at)]
    return _person(case_id, step, at)


def effective_policy(repo_item: dict[str, Any] | None, fixes_on: bool, auto_on: bool, source: str, outside: bool = False) -> str:
    """What the agent may do here: 'look', 'suggest' or 'auto'. The project's own choice, never more than
    project.env allows, and never 'auto' for a ticket or when the agent read something from outside this
    AWS account (outside): others decide what is written there. No choice = what project.env allows. (The disk
    fix is different: it stops only for a stored 'look'.)"""
    order = ["look", "suggest", "auto"]
    ceiling = 0 if not fixes_on else 1 if not auto_on or source == "ticket" or outside else 2
    chosen = str((repo_item or {}).get("policy") or "")
    return order[min(ceiling, order.index(chosen) if chosen in order else 0 if chosen else ceiling)]


# --- deadlines -------------------------------------------------------------------------------

def overdue(case: dict[str, Any], now: float | None = None) -> str:
    """What the sweep has to do about this case, or ''. Every answer is safe to act on twice.

    'could-not-start', 'investigation-timed-out', 'fix-waiting', 'merged-unproven'
                       hand_over() with this code
    'still-looking'    say a WORKING note with this key (45 minutes)
    'fix-reminder'     say a PR_READY note with this key (a day)
    'reminder'         say a NEEDS_YOU note with this key: nobody took the hand-over in 30 minutes
    'check-alarm'      a merged fix: OK -> alarm_ok(arn, now); ALARM two hours (MERGED_LIMIT) after
                       mergedAt -> hand_over('fix-did-not-help')"""
    at = _now(now)
    age = at - case["stateAt"]
    if case.get("test") and (case["state"] != INVESTIGATING or age < INVESTIGATION_LIMIT):
        return "could-not-start" if case["state"] == NEW and age >= START_LIMIT else ""
    if case["state"] == NEW and at - max(case["stateAt"], case.get("holdUntil", 0)) >= START_LIMIT:
        return "could-not-start"
    if case["state"] == INVESTIGATING:
        if age >= INVESTIGATION_LIMIT:
            return "investigation-timed-out"
        return "still-looking" if age >= LOOKING_LIMIT and not _used(case, "still-looking") else ""
    if case["state"] == PR_OPEN:
        if age >= FIX_LIMIT:
            return "fix-waiting"
        return "fix-reminder" if age >= FIX_REMINDER and not _used(case, "fix-reminder") else ""
    if case["state"] == MERGED:
        since = at - case["mergedAt"]
        return "merged-unproven" if since >= UNPROVEN_LIMIT else "check-alarm" if since >= OK_PROOF else ""
    if (case["state"] == HANDED_OVER and age >= HAND_OVER_REMINDER and not case.get("takenBy") and case["reason"] not in UNPLACED
            and case.get("asked") and not _used(case, "reminder")):
        return "reminder"
    return ""


def desk_tries(case: dict[str, Any], now: float | None = None) -> bool:
    """Is the desk still trying to start this overdue case? Then it hands the case over itself, after a last
    look for a task, and gives the place of the day back. Not believed for longer than DESK_GRACE."""
    job = db().get("JOB", f"{case['sk']}#{case['attempt']}#start#desk")
    since = max(case["stateAt"], case.get("holdUntil", 0))
    return bool(job and job["attempts"]) and _now(now) < since + START_LIMIT + DESK_GRACE


# --- limits ----------------------------------------------------------------------------------

def reserve(case_id: str, limit: int, now: float | None = None) -> bool:
    """May this attempt start an investigation today? Counted once per attempt, however often it is
    asked. Tickets may use at most half of the limit."""
    at = _now(now)
    count = f"{_day(at)}#investigations"

    def step(case: dict[str, Any]) -> tuple[str, list[Op] | None]:
        if case.get("counted") == case["attempt"]:
            return "yes", None
        row = db().get("COUNT", count) or {}
        ticket, half = case["source"] == "ticket", max(1, limit // 2)
        if int(row.get("n") or 0) >= limit or (ticket and int(row.get("tickets") or 0) >= half):
            return "full", None
        case.update(counted=case["attempt"], countedOn=count)
        return "yes", [{"update": ("COUNT", count), "add": {"n": 1, **({"tickets": 1} if ticket else {})},
                        "set": {"expires_at": at + 7 * DAY},
                        "if": [("n", "<?", limit), *([("tickets", "<?", half)] if ticket else [])]}]
    may = _change(case_id, step, at) == "yes"
    _tell_limit(limit, at)
    return may


def tickets_full(limit: int, now: float | None = None) -> bool:
    """Is there still room today, only not for tickets?"""
    row = db().get("COUNT", f"{_day(_now(now))}#investigations") or {}
    return int(row.get("n") or 0) < limit


def _tell_limit(limit: int, at: int) -> None:
    """At 80 % the default channel is told, once a day, whatever used the last places."""
    count = f"{_day(at)}#investigations"
    row = db().get("COUNT", count) or {}
    if int(row.get("n") or 0) * 10 >= limit * 8 and not row.get("told"):
        tell(f"limit-{_day(at)}", notify.note(
            "limit-80", notify.UPDATE, f"{row['n']} of {limit} investigations for today are used.",
            waiting="Above the limit, people get the alarm or ticket directly. An admin can change MAX_INVESTIGATIONS_PER_DAY."),
            also=[{"update": ("COUNT", count), "set": {"told": 1}, "if": [("told", "missing")]}], now=at)


def unreserve(case_id: str, attempt: int, now: float | None = None) -> bool:
    """Give the place of reserve() back, to the day it was taken from: this attempt surely has no task.
    True when this call did it; the same call again changes nothing."""
    def step(case: dict[str, Any]) -> tuple[str, list[Op] | None]:
        count = case.get("countedOn")
        if case["attempt"] != attempt or case.get("counted") != attempt or case["taskId"] or not count:
            return "kept", None
        case.update(counted=0, countedOn="")
        if not db().get("COUNT", count):
            return "given", []
        return "given", [{"update": ("COUNT", count), "add": {"n": -1, **({"tickets": -1} if case["source"] == "ticket" else {})}}]
    return _change(case_id, step, _now(now)) == "given"


def investigations_today(now: float | None = None) -> int:
    """How many places of the daily limit are used."""
    return int((db().get("COUNT", f"{_day(_now(now))}#investigations") or {}).get("n") or 0)


def count_run(limit: int, now: float | None = None) -> bool:
    """May one more investigation start today that has no case (a failed GitHub Actions run)? Counts it."""
    at = _now(now)
    may = db().transact([{"update": ("COUNT", f"{_day(at)}#investigations"), "add": {"n": 1},
                          "set": {"expires_at": at + 7 * DAY}, "if": [("n", "<?", limit)]}])
    try:
        _tell_limit(limit, at)
    except Exception:  # noqa: BLE001 - the run is counted; failing here would count it again on the next delivery
        LOG.warning("could not say that most investigations of today are used", exc_info=True)
    return may


def uncount_run(now: float) -> None:
    """Give the place of count_run() back, for the same `now`: AWS surely did not start that run."""
    db().transact([{"update": ("COUNT", f"{_day(now)}#investigations"), "add": {"n": -1}}])


def tell(name: str, note: dict[str, Any], to: Iterable[str] | None = None, also: Iterable[Op] = (),
         now: float | None = None) -> bool:
    """A message about no case, to these targets or the default channels. name: its own, for the job.
    `also` has to hold what makes it go out once."""
    at = _now(now)
    subject = {"sk": name, "attempt": 1, "state": "", "rev": 0}
    targets = list(notify.default_targets() if to is None else to)
    jobs = [_job(subject, "say", note["key"], t, at, note=note) for t in targets]
    for job in jobs:
        job["put"].update(caseId="", mailed=notify.EMAIL in targets)
    return _commit([*jobs, *also]) if jobs or also else False


# --- jobs (only the desk runs them) ------------------------------------------------------------

def due_jobs(now: float | None = None, limit: int = 20) -> list[dict[str, Any]]:
    """Jobs that can be run now, the longest waiting first."""
    at = _now(now)
    found = db().query("JOB", where=[("dueAt", "<=", at), ("leaseUntil", "<=", at)])
    return sorted(found, key=lambda j: (j["dueAt"], j["order"]))[:limit]


def claim_job(sk: str, seconds: int, now: float | None = None) -> dict[str, Any] | None:
    """The job, for this caller alone for so many seconds; None when it is done, not due, or taken.
    attempts counts the claims, so a run that died counts too."""
    at, job = _now(now), db().get("JOB", sk)
    if not job or job["dueAt"] > at or job["leaseUntil"] > at:
        return None
    mine = {"lease": secrets.token_hex(8), "leaseUntil": at + seconds, "attempts": job["attempts"] + 1}
    held = [("lease", "=", job["lease"]), ("leaseUntil", "=", job["leaseUntil"]), ("dueAt", "=", job["dueAt"]), ("order", "=", job["order"])]
    return {**job, **mine} if db().transact([{"update": ("JOB", sk), "set": mine, "if": held}]) else None


def _mine(job: dict[str, Any]) -> list[tuple[Any, ...]]:
    """Still ours: not taken over after its lease ran out, and not queued anew meanwhile."""
    return [("lease", "=", job["lease"])]


def finish_job(job: dict[str, Any]) -> bool:
    """It is done, or not needed any more. False when it is no longer ours; then leave it."""
    return db().transact([{"delete": ("JOB", job["sk"]), "if": _mine(job)}])


def retry_job(job: dict[str, Any], error: str, seconds: int, now: float | None = None) -> bool:
    """It failed: due again in so many seconds."""
    return db().transact([{"update": ("JOB", job["sk"]), "if": _mine(job), "set": {
        "dueAt": _now(now) + seconds, "leaseUntil": 0, "lease": "", "lastError": notify.clip(notify.redact(error), 300)}}])


def postpone_job(job: dict[str, Any], seconds: int, now: float | None = None) -> bool:
    """It has to wait (for an older message, or because the agent is paused): not a failed try."""
    return db().transact([{"update": ("JOB", job["sk"]), "if": _mine(job), "set": {
        "dueAt": _now(now) + seconds, "leaseUntil": 0, "lease": "", "attempts": max(0, job["attempts"] - 1)}}])


def waits_for(job: dict[str, Any], case: dict[str, Any] | None) -> bool:
    """Is an older message of this case to the same target still unsent, and worth sending? Then
    postpone_job(job, 60). One that failed FALL_BACK_TRIES times holds nothing back: the channel is
    broken, and the newer message has to get to the default channels too."""
    return bool(job["caseId"]) and any(
        other["kind"] == "say" and other["target"] == job["target"] and other["order"] < job["order"]
        and other["attempts"] < FALL_BACK_TRIES and not outdated(other, case)
        for other in db().query("JOB", prefix=f"{job['caseId']}#"))


def outdated(job: dict[str, Any], case: dict[str, Any] | None) -> bool:
    """A 'we're on it' for a case that has moved on since, or a 'nobody has taken this yet' that somebody
    took or that was handed over anew since: finish_job(job) without sending."""
    if not case or not (job["note"]["kind"] == notify.WORKING or job["key"] == "reminder"):
        return False
    return case["attempt"] != job["attempt"] or case["state"] != job["state"] or (
        job["key"] == "reminder" and bool(case.get("takenBy") or case["stateAt"] > job["createdAt"]))


def sent(job: dict[str, Any], now: float | None = None) -> bool:
    """The message went out: the job is gone and the case says so, in one transaction."""
    at = _now(now)

    def step(case: dict[str, Any]) -> str:
        if job["target"] in notify.TICKETS:
            case[DELIVERY[job["target"]]] = "ok"
        else:
            case["reached"] = set(case.get("reached") or set()) | {f"{job['attempt']}:{job['key']}"}
            case["delivery"] = "ok"
            if case.get("test"):  # Setup asks if a person ever confirmed that messages arrive there
                before = case.get("sentTo") or {}
                case["sentTo"] = {**before, job["key"]: sorted({*(before.get(job["key"]) or ()), job["target"]})}
        _line(case, f"Sent to {_place(job)}: {notify.heading(job['note'])}.", at)
        return "sent"
    return _end_job(job, step, at, lambda case: [*_went(job, case, at), *([] if job["caseId"] else [_reached(job, at)])])


def _reached(job: dict[str, Any], at: int) -> Op:
    """A message about no case has no case to say that it got through, so this row does. createdAt: the same
    message can be needed again another day."""
    return {"update": ("COUNT", f"{job['sk'].rsplit('#', 1)[0]}#{job['createdAt']}#reached"), "set": {"expires_at": at + 7 * DAY}}


def gave_up(job: dict[str, Any], error: str, now: float | None = None, gone: bool = False) -> bool:
    """The message cannot be sent and is not tried again. The case shows 'Nobody was reached'
    (delivery 'failed') when no other channel got this message or still tries to send it. A default
    channel or the alert e-mail that fails is also shown in Setup, until a message gets through again.
    gone: somebody removed the channel, so nothing is broken."""
    at = _now(now)

    def step(case: dict[str, Any]) -> str:
        this = f"{job['attempt']}:{job['key']}"
        if job["target"] in notify.TICKETS:
            case[DELIVERY[job["target"]]] = "failed"
        elif this not in (case.get("reached") or set()) and not any(
                other["sk"] != job["sk"] and other["target"] not in notify.TICKETS
                for other in db().query("JOB", prefix=f"{job['caseId']}#{job['attempt']}#{job['key']}#")):
            case["delivery"] = "failed"
        if job["target"] != notify.NOBODY:
            _line(case, error if gone else f"Could not send to {_place(job)}: {error}", at)
        return "gave-up"
    return _end_job(job, step, at, lambda case: [] if gone else _went(job, case, at, notify.clip(notify.redact(error), 300) or "no reason given"))


def _went(job: dict[str, Any], case: dict[str, Any], at: int, error: str = "") -> list[Op]:
    """What Setup shows about the place a message went to: with its channel, or in SETTING/channel-failures for
    the alert e-mail and for default channels from before there could be several."""
    target = job["target"]
    channel = _channel_of(job, case)
    if channel:
        ops = channels.went(channel, at, error)
        if ops:
            return ops
    if target != notify.EMAIL and not notify.is_default(target):
        return []
    if error:
        return [{"update": ("SETTING", "channel-failures"), "set": {target: {"at": at, "error": error}}}]
    return [{"update": ("SETTING", "channel-failures"), "remove": [target]}] if target in setting("channel-failures") else []


def _channel_of(job: dict[str, Any], case: dict[str, Any]) -> str:
    """The id of the channel this message goes to; '' for e-mail and the ticket."""
    kind, named = notify.kind_of(job["target"]), notify.channel_of(job["target"])
    if named or kind not in (notify.SLACK, notify.TEAMS):
        return named
    repo = "" if notify.is_default(job["target"]) else str(case.get("repo") or "")
    row = (db().get("REPO", repo) if repo else setting("notify")) or {}
    return next((c["id"] for c in channels.of(row, repo) if c["kind"] == kind), "")


def _place(job: dict[str, Any]) -> str:
    kind, named = notify.kind_of(job["target"]), notify.channel_of(job["target"])
    if kind in (notify.SLACK, notify.TEAMS):
        words = channels.in_words(kind, channels.name_of(named) if named else "")
        return f"the default {words} channel" if notify.is_default(job["target"]) and words == channels.in_words(kind, "") else words
    return {notify.EMAIL: "e-mail", notify.SERVICENOW: "the ticket", notify.JIRA: "Jira"}.get(kind, kind)


def _end_job(job: dict[str, Any], step: Callable[[dict[str, Any]], str], now: int, also: Callable[[dict[str, Any]], list[Op]]) -> bool:
    """The job is gone, the case says how it went, and `also` is written: all in one transaction."""
    def ops(case: dict[str, Any]) -> list[Op]:
        return [{"delete": ("JOB", job["sk"]), "if": _mine(job)}, *also(case)]


    def checked(case: dict[str, Any]) -> tuple[str, list[Op] | None]:
        held = db().get("JOB", job["sk"])
        if not held or held["lease"] != job["lease"]:
            return "lost", None
        return step(case), ops(case)
    answer = _change(job["caseId"], checked, now) if job["caseId"] else "missing"
    if answer != "missing":
        return answer != "lost"
    # Once more when it failed: the channel may have been removed in this very moment.
    return db().transact(ops({})) or db().transact(ops({}))


def fall_back(job: dict[str, Any], now: float | None = None) -> bool:
    """A project's own channel failed FALL_BACK_TRIES times: the default channels (or e-mail) get the message too,
    once, whichever of its channels fail. A default channel that failed so often: the alert e-mail gets it, unless
    it did already or another channel reached people. The job itself goes on trying. True when this call queued it."""
    at, own = _now(now), not notify.is_default(job["target"])
    if notify.kind_of(job["target"]) not in (notify.SLACK, notify.TEAMS):
        return False

    def copy_to(target: str) -> Op:
        return {"put": {**job, "sk": f"{job['sk'].rsplit('#', 1)[0]}#{target}", "target": target, "dueAt": at, "leaseUntil": 0,
                        "lease": "", "attempts": 0, "lastError": "", "createdAt": at}}
    if not job["caseId"]:
        if own or job.get("mailed") or os.environ.get("ALERT_EMAILS_SET") != "true":
            return False
        return _commit([copy_to(notify.EMAIL), {**_reached(job, at), "if": [("expires_at", "missing")]}])

    def step(case: dict[str, Any]) -> tuple[str, list[Op] | None]:
        # No note can have this key. The attempt of the message: the case may have been started again since.
        this, said = f"{job['attempt']}:{job['key']}", set(case.get("said") or ())
        mark = f"{this}#{'default' if own else 'email'}"
        if mark in said or (not own and this in (case.get("reached") or ())):
            return "before", None
        case["said"] = said | {mark}
        mailed = notify.asks(job["note"]) and setting("notify").get("alwaysEmail") is not False
        mail = [notify.EMAIL] if os.environ.get("ALERT_EMAILS_SET") == "true" else []
        targets = [t for t in (notify.default_targets(str(case.get("repo") or "")) if own else mail) if not (t == notify.EMAIL and mailed)]
        jobs = [copy_to(t) for t in targets]
        return "queued" if jobs else "nowhere", jobs
    return _change(job["caseId"], step, at) == "queued"


_LAMBDA: list[Any] = []


def wake(job_sks: Iterable[str]) -> None:
    """Ask the desk to run these jobs now. Never raises: its run every minute finds them anyway."""
    jobs, name = list(job_sks), os.environ.get("DESK_FUNCTION_NAME", "")
    if not jobs or not name:
        return
    try:
        if not _LAMBDA:
            _LAMBDA.append(boto3.client("lambda", config=Config(retries={"max_attempts": 2}, connect_timeout=3, read_timeout=5)))
        _LAMBDA[0].invoke(FunctionName=name, InvocationType="Event", Payload=json.dumps({"jobs": jobs}).encode())
    except Exception:  # noqa: BLE001 - only makes it a minute slower
        LOG.warning("could not wake the desk", exc_info=True)


# --- settings, pause, history ------------------------------------------------------------------

def setting(name: str) -> dict[str, Any]:
    return db().get("SETTING", name) or {}


def paused() -> dict[str, Any]:
    """{on: True, by, at} while the agent is paused, else {}. When this cannot be read the agent is not
    paused: an alarm nobody looks at is worse."""
    try:
        row = setting("pause")
    except Exception:  # noqa: BLE001 - see above
        LOG.error("could not read whether the agent is paused; going on", exc_info=True)
        return {}
    return row if row.get("on") else {}


def set_pause(on: bool, by: str, now: float | None = None) -> None:
    at = _now(now)
    save("SETTING", "pause", {"on": bool(on), "by": by, "at": at}, by, "pause" if on else "resume", now=at)


def save(pk: str, sk: str, fields: dict[str, Any], by: str, what: str, *, must_exist: bool = False,
         now: float | None = None) -> bool:
    """Store what a person changed in a SETTING or REPO row, with its line in the history. Never give it
    a secret or an address that is one. False when must_exist and there is no such row."""
    at = _now(now)
    for turn in range(TRIES):
        row = db().get(pk, sk)
        if not row and must_exist:
            return False
        old = {k: (row or {}).get(k) for k in fields}
        unchanged = [(k, "=", v) if row and k in row else (k, "missing") for k, v in old.items()]
        if db().transact([{"update": (pk, sk), "set": fields, "if": unchanged + ([("pk", "exists")] if row else [])},
                          log_op(by, what, {k: v for k, v in old.items() if v != fields[k]},
                                 {k: v for k, v in fields.items() if v != old[k]}, at)]):
            return True
        _pause_between(turn)
    raise Busy("the setting could not be stored")


LOG_TEXT, LOG_JSON = 1000, 20_000  # characters of one value in the history


def _logged(value: Any) -> str:
    """A value for the history. What is not a text becomes JSON that is always whole, or nobody could read it:
    of a list only what the page shows is kept, and a very long one ends with 'and N more'."""
    if isinstance(value, str):
        return notify.clip(notify.redact(value), LOG_TEXT)

    def text_of(key: str, text: str) -> str:
        """Looked at with its key, which can say that this is a password."""
        try:
            return json.loads(notify.redact(json.dumps({key: notify.clip(text, LOG_TEXT)})))[key]
        except ValueError:
            return notify.REMOVED

    def small(v: Any) -> Any:
        if isinstance(v, dict):
            return {k: text_of(k, x) if isinstance(x, str) else small(x) for k, x in v.items()}
        if isinstance(v, (list, tuple, set)):
            return [small({k: x[k] for k in ("name", "repo") if k in x} if isinstance(x, dict) else x) for x in v]
        return notify.clip(notify.redact(v), LOG_TEXT) if isinstance(v, str) else v
    value = small(value)
    lists = [v for v in value.values() if isinstance(v, list)] if isinstance(value, dict) else []
    left_out = {id(v): 0 for v in lists}
    while len(text := json.dumps(value, default=str, sort_keys=True)) > LOG_JSON and any(len(v) > 1 for v in lists):
        longest = max((v for v in lists if len(v) > 1), key=lambda v: len(json.dumps(v, default=str)))
        if left_out[id(longest)]:
            longest.pop()
        cut = max(1, len(longest) // 10)
        del longest[-cut:]
        left_out[id(longest)] += cut
        longest.append({"name": f"and {left_out[id(longest)]} more"})
    return text


def log_op(by: str, what: str, old: Any, new: Any, now: float | None = None) -> Op:
    """One line of the history, to put in the transaction of the change it is about."""
    moment, clock = now if now is not None else time.time(), time.time()
    if abs(clock - moment) < 60:
        moment = clock  # callers round to seconds; several lines in one second keep their order
    text = [_logged(v) for v in (old, new)]
    return {"put": {"pk": "LOG", "sk": f"{_iso(moment)}#{secrets.token_hex(2)}", "by": by, "what": notify.clip(notify.redact(what), 300),
                    "old": text[0], "new": text[1], "expires_at": int(moment) + KEEP_LOG}}


def history(before: str = "", limit: int = 50) -> list[dict[str, Any]]:
    """Newest first: {sk, by, what, old, new}. before: the sk of the last line you have."""
    return db().query("LOG", start=before, newest_first=True, limit=limit)


def lease(name: str, seconds: int, now: float | None = None) -> str:
    """One runner at a time for SETTING/<name> (the ServiceNow poll): a token, or '' when another has it.
    Writes that must not happen after it was lost take ("lease", "=", token) as a condition."""
    at, token = _now(now), secrets.token_hex(8)
    free = db().transact([{"update": ("SETTING", name), "set": {"lease": token, "leaseUntil": at + seconds},
                           "if": [("leaseUntil", "<=?", at)]}])
    return token if free else ""


def release(name: str, token: str) -> None:
    db().transact([{"update": ("SETTING", name), "set": {"lease": "", "leaseUntil": 0}, "if": [("lease", "=", token)]}])
