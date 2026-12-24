"""The crew room's API for cases, alarms, channels, pause, history, ServiceNow and setup.

app.route() asks route() first; every call here is behind the sign-in. These answers never hold
a secret: a Teams link and the ServiceNow sign-in are written to Secrets Manager and only used.

    GET    /api/cases?show=all|working|waiting|done&before=<id>
    GET    /api/cases/summary?days=30
    GET    /api/cases/<id>
    POST   /api/cases/<id>/investigate | take {from?: who has it, to take it over} | done
    GET    /api/alarms
    POST   /api/alarms/decide {arn, name?, repo | ignore: true | undo: true}
    POST   /api/alarms/check                       looks at every alarm, in the background
    PUT    /api/repos/<name>/policy {policy}       "" | look | suggest | auto
    /api/channels..., /api/repos/<name>/owner and /api/settings/notify: who hears about it, see channel_routes.py
    GET    /api/pause                              PUT {on}
    GET    /api/history?before=<id>
    GET    /api/servicenow                         PUT, DELETE
    GET    /api/servicenow/groups?q=               /choices?kind=service|ci&q=
    POST   /api/servicenow/check {ticket?, writeTest?}
    GET    /api/setup                              what is connected, and the next step for the rest
"""

from __future__ import annotations

import json
import logging
import os
import re
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from botocore.exceptions import BotoCoreError, ClientError

from .. import alarms, cases, channels, notify, projects, slack
from ..table import db
from . import app, channel_routes, vault
from .agents import CREW_TAG

LOG = logging.getLogger(__name__)

NOT_SHOWN = {"pk", "sk", "rev", "said", "followed", "newsRev", "copyRev", "noteUnsure", "counted", "countedOn", "reached", "asked", "associationId",
             "followers", "earlier"}
NEEDS_PROJECT = cases.UNPLACED | {"conflict"}
POLICIES = ("", "look", "suggest", "auto")
CHECK_SECONDS = 15 * 60       # as long as this Lambda may run
CHECK_KEPT = 300              # alarms listed after a check; the numbers count all of them
CHECK_ERRORS = 5              # so many alarms in a row without an answer: AWS is not answering
WAITING_TTL, SUMMARY_TTL = 30, 300
POLL_LATE = 15 * 60
SYS_ID = re.compile(r"[0-9A-Za-z_-]{1,32}")
INSTANCE = re.compile(r"(?:https://)?([a-z0-9][a-z0-9-]{0,62})\.service-now\.com/?", re.IGNORECASE)

@dataclass(frozen=True)
class Request:
    event: dict[str, Any]
    user: str
    deps: dict[str, Any]

    @property
    def now(self) -> int:
        return self.deps["now_ms"]() // 1000

    def query(self, name: str) -> str:
        return str((self.event.get("queryStringParameters") or {}).get(name) or "")

    def body(self) -> dict[str, Any]:
        return app._body(self.event)


def refuse(status: int, message: str) -> Exception:
    return app.HttpError(status, message)


def _text(data: dict[str, Any], key: str, most: int) -> str:
    value = data.get(key, "")
    if not isinstance(value, str) or len(value.strip()) > most or re.search(r"[\x00-\x1f\x7f]", value.strip()):
        raise refuse(400, f"{key}: one line of at most {most} characters")
    return value.strip()


def _flag(data: dict[str, Any], key: str) -> bool:
    if not isinstance(data.get(key), bool):
        raise refuse(400, f"{key} must be true or false")
    return data[key]


def _log(req: Request, what: str) -> None:
    """A line of history for something that changes no setting."""
    db().transact([cases.log_op(req.user, what, "", "")])


# --- cases -----------------------------------------------------------------------------------

def public_case(case: dict[str, Any]) -> dict[str, Any]:
    out = {k: sorted(v) if isinstance(v, set) else v for k, v in case.items() if k not in NOT_SHOWN}
    if case.get("alarm"):
        out["alarm"] = {k: v for k, v in case["alarm"].items() if k not in ("reason_data", "metrics")}
    if case["state"] == cases.JOINED:  # it is taken and closed through the case it follows
        parent = cases.root(case)
        out.update({k: parent[k] for k in ("takenBy", "takenAt", "closedBy", "closedAt")})
    out["happened"] = notify.redact(slack.reason_of(case["alarm"])) if case.get("alarm") else ""
    return {**out, "id": case["sk"], "shown": cases.shown(case), "links": [list(link) for link in notify.links_of(case)]}


def known_projects(req: Request) -> set[str]:
    return {r["name"] for r in req.deps["store"].list("REPO")}


def decided_repo(req: Request, case: dict[str, Any]) -> str:
    """The project a person chose for this case's alarm since we asked whose it is, or ''."""
    if case["state"] != cases.HANDED_OVER or case["source"] != "alarm" or case["reason"] not in ("no-project", "conflict", "not-on-board"):
        return ""
    repo = (cases.route_of(case["alarm"]["arn"]).get("decision") or {}).get("repo", "")
    return repo if repo and req.deps["store"].get("REPO", repo) else ""


def one_case(req: Request, case_id: str) -> dict[str, Any]:
    case = cases.get(case_id)
    if not case:
        raise refuse(404, "This case is not here any more. Cases are kept for 90 days.")
    joined = [cases.get(child) for child in sorted(case.get("followers") or ())[:20]]
    return {**public_case(case), "decidedRepo": decided_repo(req, case),
            "also": [c["title"] for c in joined if c and c["state"] == cases.JOINED]}


def list_cases(req: Request) -> dict[str, Any]:
    show, before = req.query("show") or "all", req.query("before")
    if show not in ("all", "working", "waiting", "done"):
        raise refuse(400, "show: all, working, waiting or done")
    if before and not cases.CASE_ID.fullmatch(before):
        raise refuse(400, "before: the id of a case")
    found, following = cases.page(show, before)
    return app.respond(200, {"cases": [public_case(c) for c in found], "next": following})


def _answered(case: dict[str, Any]) -> int:
    """When people first got an outcome: a fix to check, a question, or the end. 0 = not yet."""
    ends = (cases.WAITING_FOR_YOU, cases.SHOWN_FIXED, cases.CLOSED)
    return next((line["at"] for line in case.get("timeline") or [] if line["text"].startswith(tuple(f"{e}." for e in ends))), 0)


def summary(req: Request) -> dict[str, Any]:
    days = req.query("days") or "30"
    if not re.fullmatch(r"\d{1,2}", days) or not 1 <= int(days) <= 90:
        raise refuse(400, "days: 1 to 90")
    held = _SUMMARY.get(days)
    if held and held[0] > req.now:
        return app.respond(200, held[1])
    since = datetime.fromtimestamp(req.now - int(days) * cases.DAY, timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    found = db().query("CASE", start=since)
    shown = [cases.shown(c) for c in found]
    minutes = [(at - c["createdAt"]) / 60 for c in found if c["state"] != cases.IGNORED and (at := _answered(c))]
    answer = {
        "total": len(found), "fixed": shown.count(cases.SHOWN_FIXED), "waiting": shown.count(cases.WAITING_FOR_YOU),
        "working": shown.count(cases.WORKING_ON_IT), "closed": shown.count(cases.CLOSED),
        "nobodyReached": sum(c.get("delivery") == "failed" for c in found),
        "medianMinutesToAnswer": round(statistics.median(minutes), 1) if minutes else None}
    _SUMMARY[days] = (req.now + SUMMARY_TTL, answer)
    return app.respond(200, answer)


def get_case(req: Request, case_id: str) -> dict[str, Any]:
    return app.respond(200, one_case(req, case_id))


def investigate(req: Request, case_id: str) -> dict[str, Any]:
    if cases.paused():
        raise refuse(409, "The agent is paused. Resume it first.")
    answer = cases.restart(case_id, req.user)
    if answer == "open":
        raise refuse(409, "The agent is working on this case already.")
    if answer == "other-open":
        raise refuse(409, "The agent is working on a newer case of this alarm.")
    forget_numbers()
    return app.respond(202, one_case(req, case_id))


def take(req: Request, case_id: str) -> dict[str, Any]:
    """'I've got it'. With from: take it over, only from the person whose name was on the page."""
    holder = _text(req.body(), "from", 320)
    answer = cases.take(case_id, req.user, **({"instead_of": holder} if holder else {}))
    case = one_case(req, case_id)
    if answer == "already" and case["takenBy"] != req.user:
        raise refuse(409, f"{case['takenBy']} has it already.")
    if answer == "wrong-state":
        raise refuse(409, "This case does not wait for a person.")
    return app.respond(200, case)


def done(req: Request, case_id: str) -> dict[str, Any]:
    answer = cases.done(case_id, req.user)
    case = one_case(req, case_id)
    if answer != "closed":
        raise refuse(409, "This case is closed already." if answer == "already" else "This case does not wait for a person.")
    forget_numbers()
    return app.respond(200, case)


# Numbers that take many reads, kept for a moment. A press on Done or Investigate again counts at once.
_WAITING: dict[str, Any] = {}
_SUMMARY: dict[str, tuple[int, dict[str, Any]]] = {}


def forget_numbers() -> None:
    _WAITING.clear()
    _SUMMARY.clear()


def board_fields(d: dict[str, Any]) -> dict[str, Any]:
    """What GET /api/board shows about cases. The number is kept for a moment: the page asks often."""
    now = d["now_ms"]() // 1000
    if _WAITING.get("until", 0) <= now:
        _WAITING.update(until=now + WAITING_TTL, count=cases.count_waiting())
    return {"paused": pause_view(), "policyCeiling": policy_ceiling(), "waiting": _WAITING["count"]}


# --- alarms ----------------------------------------------------------------------------------

def _tag_line(candidates: list[str]) -> str:
    return f"{projects.tag_key()}={candidates[0] if len(candidates) == 1 else 'NAME-OF-YOUR-PROJECT'}"


def _why_no_project(route: dict[str, Any], case: dict[str, Any] | None, checked_at: int = 0) -> str:
    """Why this alarm needs a person to say whose it is, or '' when it does not. checked_at: when a check of
    all alarms last finished; it lists the alarms without a project itself."""
    if case and case["reason"] == "operator-ignore":
        return cases.REASONS["no-project"]  # the decision was taken back
    if not case or route.get("ignoredWhy"):
        return ""
    if case["reason"] in NEEDS_PROJECT:
        return case["reasonText"]
    if case.get("settledFrom") in NEEDS_PROJECT and case["reason"] == "alarm-ok":
        return cases.REASONS[case["settledFrom"]]
    if (case.get("closedFrom") in NEEDS_PROJECT and case["reason"] in ("closed-by-person", "again")
            and checked_at < case["closedFromAt"]):  # Done is no answer to it
        return cases.REASONS[case["closedFrom"]]
    if case.get("agentSpaceId") and not case["repo"]:
        return f"{cases.REASONS['no-project']} The main agent looks at it."
    return ""


def _stands(decision: dict[str, Any], known: set[str]) -> bool:
    """A decision for a project that is not on the board any more places nothing."""
    return bool(decision.get("ignore") or decision.get("repo") in known)


def last_check(now: int, routes: dict[str, dict[str, Any]], known: set[str]) -> dict[str, Any] | None:
    """The result of the last 'Check my alarms', without the alarms a person has decided about since."""
    row = cases.setting("alarm-check")
    if not row.get("at"):
        return None
    decided = {arn: r["decision"] for arn, r in routes.items() if _stands(r.get("decision") or {}, known)}
    unplaced = row.get("unplaced") or []
    since = [decided[a["arn"]] for a in unplaced if a["arn"] in decided]
    fired = lambda arn: {k: routes[arn][k] for k in ("lastFiredAt", "firedCount", "caseId")} if arn in routes else {}  # noqa: E731
    left = [{**a, **fired(a["arn"]), "why": " ".join(t for t in (cases.REASONS.get(a["code"], ""), a["detail"]) if t), "tag": _tag_line(a["candidates"])}
            for a in unplaced if a["arn"] not in decided]
    state = "failed" if row["state"] == "running" and row["at"] <= now - CHECK_SECONDS else row["state"]
    return {"at": row["at"], "state": state, "unplaced": left,
            "total": row.get("total", 0) - sum(bool(x.get("ignore")) for x in since),
            "placed": row.get("placed", 0) + sum(bool(x.get("repo")) for x in since)}


def alarm_row(route: dict[str, Any]) -> dict[str, Any]:
    decision = route.get("decision") or {}
    return {"arn": route["sk"], "name": route["name"], "repo": decision.get("repo", ""), "ignored": bool(decision.get("ignore")),
            "by": decision.get("by", ""), "at": decision.get("at", 0), "caseId": route["caseId"],
            "lastFiredAt": route["lastFiredAt"], "firedCount": route["firedCount"]}


def list_alarms(req: Request) -> dict[str, Any]:
    rows = sorted(cases.routes(), key=lambda r: r["seenAt"], reverse=True)
    known = known_projects(req)
    check = last_check(req.now, {r["sk"]: r for r in rows}, known)
    guesses = {a["arn"]: a.get("candidates") or [] for a in (check or {}).get("unplaced", [])}
    needs, ignored, decided = [], [], []
    # A decision already says where its alarm goes, so only the others need their case.
    db()  # made here, not by ten threads at once
    with ThreadPoolExecutor(10) as pool:
        found = list(pool.map(lambda r: cases.get(r["caseId"]) if r["caseId"] and not r.get("decision") else None, rows))
    for route, case in zip(rows, found):
        decision = route.get("decision") or {}
        seen = {"arn": route["sk"], "name": route["name"], "lastFiredAt": route["lastFiredAt"]}
        if decision.get("repo") and not _stands(decision, known):
            candidates = [c for c in guesses.get(route["sk"]) or [] if c != decision["repo"]]
            needs.append({**seen, "why": f"Your team gave it to {decision['repo']}, which is not in the crew room any more.",
                          "tag": _tag_line(candidates), "candidates": candidates, "caseId": route["caseId"], "firedCount": route["firedCount"]})
            continue
        if decision.get("repo"):
            decided.append({k: v for k, v in alarm_row(route).items() if k in ("arn", "name", "repo", "by", "at")})
            continue
        if decision.get("ignore"):
            ignored.append({**seen, "why": cases.REASONS["operator-ignore"], "byPerson": True})
            continue
        why = _why_no_project(route, case, check["at"] if check and check["state"] == "done" else 0)
        code = route.get("ignoredWhy") or ("tag-ignore" if case and case["reason"] == "tag-ignore" else "")
        if why:
            candidates = guesses.get(route["sk"]) or ([case["repo"]] if case and case["repo"] else [])
            needs.append({**seen, "why": why, "tag": _tag_line(candidates), "candidates": candidates,
                          "caseId": route["caseId"], "firedCount": route["firedCount"]})
        elif code:
            ignored.append({**seen, "why": cases.REASONS[code], "byPerson": False})
    return app.respond(200, {"needsProject": needs, "ignored": ignored, "decided": decided, "lastCheck": check})


def decide(req: Request) -> dict[str, Any]:
    data = req.body()
    arn, name, repo = _text(data, "arn", 600), _text(data, "name", 255), _text(data, "repo", 100)
    if not alarms.here(arn):
        raise refuse(400, "arn: an alarm of this AWS account and Region")
    choice = [bool(repo), data.get("ignore") is True, data.get("undo") is True]
    if choice.count(True) != 1:
        raise refuse(400, "give one of repo, ignore and undo")
    if repo and not req.deps["store"].get("REPO", repo):
        raise refuse(400, f"{repo} is not a project in the crew room. Add it first.")
    before = cases.route_of(arn).get("decision") or {}
    ignored = not choice[1] and bool(before.get("ignore"))
    cases.decide(arn, req.user, repo=repo, ignore=choice[1], undo=choice[2], name=name)
    if ignored:
        _ours_again(req, arn)
    if choice[2] and before:
        _unplace_again(req, arn, before)
    forget_numbers()
    return app.respond(200, alarm_row(cases.route_of(arn)))


def _ours_again(req: Request, arn: str) -> None:
    """'Not ours' was taken back, or a project was chosen instead. CloudWatch sends no event while a state stays the same, so we ask once:
    an alarm that is on and has no live case gets one now, and a case that waited only for the alarm to be
    OK is closed when it is."""
    try:
        alarm = next(iter(req.deps["read_alarms"]([arn])), None)
    except (ClientError, BotoCoreError):
        LOG.warning("could not read an alarm that is ours again", exc_info=True)
        return
    case = cases.get(cases.route_of(arn).get("caseId") or "-")
    live = bool(case) and cases.shown(cases.root(case)) in (cases.WORKING_ON_IT, cases.WAITING_FOR_YOU)
    if not alarm:
        return
    if alarm["state"] == alarms.ALARM and not live and not projects.ignore_code(alarm, None):
        # From now on: the time it went off was counted while it was ignored.
        cases.open_alarm({**alarm, "timestamp": datetime.fromtimestamp(req.now, timezone.utc).isoformat()}, 0)
    elif alarm["state"] == alarms.OK and live and case["state"] == cases.HANDED_OVER and case["reason"] in cases.SETTLES:
        cases.alarm_ok(arn, None, case["sk"])


def _to_place(d: dict[str, Any], alarm: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """The verdict about this alarm, and what the Alarms screen needs when no project is found."""
    found = d["decide_alarm"](alarm)
    if found.verdict != "unknown":
        return found.verdict, {}
    return found.verdict, {"arn": alarm["arn"], "name": alarm["name"], "code": found.code,
                           "detail": notify.clip(found.detail, 300), "candidates": list(found.candidates)[:5]}


def _unplace_again(req: Request, arn: str, before: dict[str, Any]) -> None:
    """A decision was taken back. The last check counted the alarm by that decision, so without this it
    would be in no list, and nobody could choose another project."""
    row = cases.setting("alarm-check")
    unplaced = row.get("unplaced") or []
    if row.get("state") != "done" or arn in {a["arn"] for a in unplaced}:
        return
    try:
        alarm = next(iter(req.deps["read_alarms"]([arn])), None)
        verdict, entry = _to_place(req.deps, alarm) if alarm else ("", {})
    except (ClientError, BotoCoreError):
        LOG.warning("could not look up the project of an alarm that was taken back", exc_info=True)
        verdict, entry = "unknown", {"arn": arn, "name": cases.route_of(arn)["name"], "code": "lookup-failed", "detail": "", "candidates": []}
    if verdict != "unknown":
        return
    counted = bool(before.get("repo")) and before.get("at", 0) <= row["at"]
    _store_check(unplaced=[entry, *unplaced][:CHECK_KEPT], placed=row["placed"] - counted, total=row["total"] + (not counted))


def check_alarms(req: Request) -> dict[str, Any]:
    row = cases.setting("alarm-check")
    if row.get("state") != "running" or row.get("at", 0) <= req.now - CHECK_SECONDS:
        cases.save("SETTING", "alarm-check", {"state": "running", "at": req.now}, req.user, "check all alarms")
        try:
            req.deps["invoke"]({"crew_task": "alarm-check"})
        except Exception:
            _store_check(state="failed")
            raise
    return app.respond(202, {"lastCheck": last_check(req.now, {}, set())})


def _store_check(**fields: Any) -> None:
    db().transact([{"update": ("SETTING", "alarm-check"), "set": fields}])  # a result, not a change by a person


def alarm_check_task(d: dict[str, Any]) -> None:
    """Ask for every alarm which project it belongs to. One run at a time; its result is SETTING/alarm-check."""
    token = cases.lease("alarm-check", CHECK_SECONDS)
    if not token:
        return
    try:
        placed, unplaced, errors = 0, [], 0
        for alarm in d["alarms"]():
            try:
                verdict, entry = _to_place(d, alarm)
                errors = 0
            except (ClientError, BotoCoreError):
                errors += 1
                if errors == CHECK_ERRORS:
                    raise
                LOG.warning("no answer about the project of an alarm", exc_info=True)
                unplaced.append({"arn": alarm["arn"], "name": alarm["name"], "code": "lookup-failed", "detail": "", "candidates": []})
                continue
            if verdict == "ours":
                placed += 1
            elif verdict == "unknown":
                unplaced.append(entry)
        _store_check(state="done", at=int(time.time()), total=placed + len(unplaced), placed=placed, unplaced=unplaced[:CHECK_KEPT])
    except Exception:  # noqa: BLE001 - shown in the crew room; raising would only make AWS run it again
        LOG.exception("the check of all alarms failed")
        _store_check(state="failed")
    finally:
        cases.release("alarm-check", token)


# --- what the agent may do -------------------------------------------------------------------

def _allowed() -> tuple[bool, bool]:
    return os.environ.get("CODE_FIXES") == "true", os.environ.get("CODE_FIX_AUTO_MERGE") == "true"


def policy_ceiling() -> str:
    return cases.effective_policy(None, *_allowed(), "alarm")


def public_repo(repo: dict[str, Any], connected: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """connected: channels.known(), when the caller has it."""
    return {**{k: v for k, v in app._clean(repo).items() if k not in channels.OLD_FIELDS}, "policy": repo.get("policy", ""),
            **channel_routes.of_repo(repo, connected)}


def _repo(req: Request, name: str) -> dict[str, Any]:
    repo = req.deps["store"].get("REPO", name)
    if not repo:
        raise refuse(404, "no such repository on the map")
    return repo


def set_policy(req: Request, name: str) -> dict[str, Any]:
    _repo(req, name)
    policy = req.body().get("policy")
    if policy not in POLICIES:
        raise refuse(400, "policy: look, suggest, auto, or empty for what project.env allows")
    if policy and cases.effective_policy({"policy": policy}, *_allowed(), "alarm") != policy:
        setting = "CODE_FIX_AUTO_MERGE" if _allowed()[0] else "CODE_FIXES_ENABLED"
        raise refuse(409, f"project.env does not allow this. An admin can set {setting}=true there.")
    if not cases.save("REPO", name, {"policy": policy}, req.user, f"what the agent may do in {name}", must_exist=True):
        raise refuse(404, "no such repository on the map")
    return app.respond(200, public_repo(_repo(req, name)))


# --- secrets a person gives us ---------------------------------------------------------------

def save_secret(req: Request, name: str, value: str) -> None:
    try:
        vault.save(req.deps["secrets"], name, value, {CREW_TAG: os.environ["NAME_PREFIX"]})
    except (ClientError, BotoCoreError) as exc:
        LOG.warning("a secret was not saved", exc_info=True)
        if isinstance(exc, ClientError) and exc.response["Error"]["Code"] == vault.BEING_DELETED:
            raise refuse(502, "AWS is still removing the old one. Try again in a minute.") from exc
        raise refuse(502, "It could not be saved. Ask your admin to check the app's permissions.") from exc


# --- pause and history -----------------------------------------------------------------------

def pause_view() -> dict[str, Any]:
    row = cases.setting("pause")
    return {"on": bool(row.get("on")), "by": row.get("by", ""), "at": row.get("at", 0)}


def get_pause(req: Request) -> dict[str, Any]:
    return app.respond(200, pause_view())


def set_pause(req: Request) -> dict[str, Any]:
    on = _flag(req.body(), "on")
    if on != pause_view()["on"]:
        cases.set_pause(on, req.user)
    return app.respond(200, pause_view())


def _shown(text: str) -> str:
    """A change as people read it: without the time by which we recognise a tested channel."""
    text = re.sub(r'"channelsSetAt": (?:\{[^}]*\}|null)(?:, )?', "", text).replace(", }", "}")
    return "" if text == "{}" else text


def history(req: Request) -> dict[str, Any]:
    before = req.query("before")
    if before and not re.fullmatch(r"[0-9T:.-]{10,30}Z#[0-9a-f]{4}", before):
        raise refuse(400, "before: the id of a line")
    lines = cases.history(before, 50)
    return app.respond(200, {
        "lines": [{"id": x["sk"], "at": int(alarms.epoch(x["sk"].split("#")[0])), "by": x["by"], "what": x["what"], "old": _shown(x["old"]), "new": _shown(x["new"])}
                  for x in lines],
        "next": lines[-1]["sk"] if len(lines) == 50 else ""})


# --- ServiceNow ------------------------------------------------------------------------------

def servicenow_mode() -> str:
    return os.environ.get("SERVICENOW_MODE") or "off"


def _servicenow_secret(req: Request) -> dict[str, str] | None:
    try:
        raw = vault.read(req.deps["secrets"], req.deps["servicenow"]().secret_name(os.environ["NAME_PREFIX"]))
    except (ClientError, BotoCoreError) as exc:
        LOG.warning("the ServiceNow sign-in could not be read", exc_info=True)
        raise refuse(502, "The ServiceNow sign-in could not be read. Ask your admin to check the app's permissions.") from exc
    return json.loads(raw) if raw else None


def servicenow_view(req: Request) -> dict[str, Any]:
    row, poll = cases.setting("servicenow"), cases.setting("poll")
    return {"mode": servicenow_mode(), "connected": _servicenow_secret(req) is not None, "instanceUrl": row.get("instanceUrl", ""),
            "groups": row.get("groups") or [], "routes": row.get("routes") or [], "minPriority": row.get("minPriority", 3),
            "lastGoodPoll": poll.get("lastGoodPoll", 0), "lastError": poll.get("lastError", "")}


def get_servicenow(req: Request) -> dict[str, Any]:
    return app.respond(200, servicenow_view(req))


def _connected(req: Request) -> dict[str, str]:
    secret = _servicenow_secret(req)
    if not secret:
        raise refuse(409, "Connect ServiceNow first.")
    return secret


def set_servicenow(req: Request) -> dict[str, Any]:
    if servicenow_mode() == "off":
        raise refuse(409, "ServiceNow is off. An admin can set SERVICENOW_MODE=read in project.env.")
    data = req.body()
    if {"instanceUrl", "clientId", "clientSecret"} & set(data):
        _connect(req, data)
    elif {"groups", "routes", "minPriority"} & set(data):
        fields = _ticket_rules(req, data)
        if fields.get("groups") and not cases.setting("servicenow").get("enabledAt"):
            fields["enabledAt"] = req.now  # tickets from before this are left alone
        cases.save("SETTING", "servicenow", fields, req.user, "which tickets the agent takes")
    else:
        raise refuse(400, "give the sign-in, or groups, routes or minPriority")
    return app.respond(200, servicenow_view(req))


def _connect(req: Request, data: dict[str, Any]) -> None:
    host = INSTANCE.fullmatch(_text(data, "instanceUrl", 200))
    if not host:
        raise refuse(400, "the address looks like https://yourcompany.service-now.com")
    client, secret = _text(data, "clientId", 200), _text(data, "clientSecret", 500)
    if not client or not secret:
        raise refuse(400, "give the client ID and the client secret")
    url = f"https://{host[1].lower()}.service-now.com"
    save_secret(req, req.deps["servicenow"]().secret_name(os.environ["NAME_PREFIX"]),
                  json.dumps({"instanceUrl": url, "clientId": client, "clientSecret": secret}))
    fields: dict[str, Any] = {"instanceUrl": url}
    if cases.setting("servicenow").get("instanceUrl") not in (None, "", url):
        # Groups of another instance would match nothing here, in silence.
        fields.update(groups=[], routes=[], enabledAt=0)
    cases.save("SETTING", "servicenow", fields, req.user, "the ServiceNow sign-in")


def _ticket_rules(req: Request, data: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}

    def items(key: str, most: int) -> list[dict[str, Any]]:
        found = data[key]
        if not isinstance(found, list) or len(found) > most or not all(isinstance(x, dict) for x in found):
            raise refuse(400, f"{key}: a list of at most {most}")
        for x in found:
            if not SYS_ID.fullmatch(_text(x, "sysId", 32)):
                raise refuse(400, f"{key}: choose from the list")
        return found

    if "groups" in data:
        # Tickets from before a group was chosen are left alone. A group without a time counts from enabledAt.
        since = {g["sysId"]: g.get("since") for g in cases.setting("servicenow").get("groups") or []}
        out["groups"] = [{"sysId": g["sysId"], "name": _text(g, "name", 200),
                          **({"since": at} if (at := since.get(g["sysId"], req.now)) else {})} for g in items("groups", 50)]
    if "routes" in data:
        known, seen = known_projects(req), set()
        # The page sends the whole list. A rule to a project that was removed since must not hold up the others.
        kept = {(r["kind"], r["sysId"], r["repo"]) for r in cases.setting("servicenow").get("routes") or []}
        out["routes"] = []
        for x in items("routes", 200):
            route = {"kind": x.get("kind"), "sysId": _text(x, "sysId", 32), "name": _text(x, "name", 200), "repo": _text(x, "repo", 100)}
            if route["kind"] not in ("group", "service", "ci"):
                raise refuse(400, "kind: group, service or ci")
            if route["repo"] not in known and (route["kind"], route["sysId"], route["repo"]) not in kept:
                raise refuse(400, f"{route['repo'] or 'This'} is not a project in the crew room. Add it first.")
            if (route["kind"], route["sysId"]) in seen:
                raise refuse(400, f"{route['name'] or 'This choice'} is there twice. Keep one project for it.")
            seen.add((route["kind"], route["sysId"]))
            out["routes"].append(route)
    if "minPriority" in data:
        if type(data["minPriority"]) is not int or not 1 <= data["minPriority"] <= 5:
            raise refuse(400, "minPriority: 1 to 5")
        out["minPriority"] = data["minPriority"]
    return out


def remove_servicenow(req: Request) -> dict[str, Any]:
    try:
        vault.forget(req.deps["secrets"], req.deps["servicenow"]().secret_name(os.environ["NAME_PREFIX"]))
    except (ClientError, BotoCoreError) as exc:
        LOG.warning("the ServiceNow sign-in was not deleted", exc_info=True)
        raise refuse(502, "The sign-in could not be removed. Ask your admin to check the app's permissions.") from exc
    _log(req, "removed the ServiceNow sign-in")
    return app.respond(200, servicenow_view(req))


def _ask_servicenow(req: Request, ask: Callable[[Any], list[dict[str, Any]]]) -> dict[str, Any]:
    servicenow, secret = req.deps["servicenow"](), _connected(req)
    try:
        found = ask(servicenow.Client(secret))
    except servicenow.ServiceNowError as exc:
        raise refuse(502, exc.plain) from exc
    return app.respond(200, {"items": [{"sysId": x["sysId"], "name": x["name"]} for x in found]})


def servicenow_groups(req: Request) -> dict[str, Any]:
    return _ask_servicenow(req, lambda client: client.groups(req.query("q")[:100]))


def servicenow_choices(req: Request) -> dict[str, Any]:
    kind = req.query("kind")
    if kind not in ("service", "ci"):
        raise refuse(400, "kind: service or ci")
    return _ask_servicenow(req, lambda client: client.choices(kind, req.query("q")[:100]))


def check_servicenow(req: Request) -> dict[str, Any]:
    data = req.body()
    ticket, write = _text(data, "ticket", 2000), _flag(data, "writeTest") if "writeTest" in data else False
    linked = re.search(r"(?:sys_id(?:=|%3D)|/record/incident/)([0-9a-f]{32})", ticket)  # people paste the ticket's link
    if "://" in ticket and not linked:
        raise refuse(400, "We cannot find the ticket in this link. Give its number, for example INC0010001.")
    ticket = linked[1] if linked else ticket
    if ticket and not SYS_ID.fullmatch(ticket):
        raise refuse(400, "Give the number of the ticket, or its link.")
    if write and not ticket:
        raise refuse(400, "Name a ticket for the test note.")
    servicenow = req.deps["servicenow"]()
    try:
        steps = servicenow.check(sys_id=ticket, write_test=write)
    except servicenow.ServiceNowError as exc:
        raise refuse(502, exc.plain) from exc
    _log(req, "ServiceNow check" + (" with a test note" if write else ""))
    return app.respond(200, {"steps": steps})


# --- setup -----------------------------------------------------------------------------------

def setup(req: Request) -> dict[str, Any]:
    """One list of everything that has to be connected, most important first. help is the one next step."""
    steps: list[dict[str, str]] = []

    def step(name: str, title: str, state: str, help: str = "") -> None:
        steps.append({"id": name, "state": state, "title": title, "help": help})

    board, notices = req.deps["store"], channel_routes.notify_view()
    problem = next((c["problem"] for c in notices["channels"] if c["problem"]), "")
    if not notices["emailsSet"]:
        step("alert-email", "Alert e-mail", "todo", "An admin sets ALERT_EMAILS in project.env. It is the last way to reach you when a channel fails.")
    elif notices["emailProblem"]:
        step("alert-email", "Alert e-mail", "warn", notices["emailProblem"])
    elif not notices["emailConfirmedAt"]:
        step("alert-email", "Alert e-mail", "warn", "Send a test e-mail and say if it arrived.")
    else:
        step("alert-email", "Alert e-mail", "ok")

    if not notices["channels"]:
        step("default-channel", "Default channel", "todo", "Choose a Slack or Teams channel for alarms and tickets without a channel of their own.")
    elif problem:
        step("default-channel", "Default channel", "warn", problem)
    elif not all(c["confirmedAt"] for c in notices["channels"]):
        step("default-channel", "Default channel", "warn", "Send a test message and say if it arrived.")
    else:
        step("default-channel", "Default channel", "ok")

    if os.environ.get("GITHUB_SERVICE_ID"):
        step("github", "GitHub", "ok")
    else:
        step("github", "GitHub", "todo", "An admin connects GitHub to AWS Ops Agent. The guide has the steps.")

    agents = [app.refresh_slack(a) for a in board.list("AGENT")]
    if any((a.get("applied") or {}).get("agentSpaceId") for a in agents):
        step("agent", "First agent", "ok")
    else:
        step("agent", "First agent", "todo", "Add a project and an agent, then press Start agent.")

    check = last_check(req.now, {r["sk"]: r for r in cases.routes()}, known_projects(req))
    if not check:
        step("alarms", "Alarms", "todo", "Press Check my alarms to see which ones have a project.")
    elif check["state"] == "running":
        step("alarms", "Alarms", "warn", "The check is running.")
    elif check["state"] == "failed":
        step("alarms", "Alarms", "warn", "The last check did not finish. Press Check my alarms again.")
    elif check["placed"] < check["total"]:
        step("alarms", "Alarms", "warn", f"{check['placed']} of {check['total']} alarms have a project. Say whose the others are.")
    else:
        step("alarms", "Alarms", "ok")

    _servicenow_steps(req, step)
    _code_fix_step(step)

    states = [link.get("status", "") for a in agents for link in channels.slack_links(a.get("applied") or {}).values()]
    if not states:
        step("slack-agent", "Agent in Slack", "off", "Optional. The agent can also post its own findings in a project's Slack channel.")
    elif "pending-confirmation" in states:
        step("slack-agent", "Agent in Slack", "todo", "Press Authorize on the message from AWS in your channel.")
    elif "invalid" in states:
        step("slack-agent", "Agent in Slack", "warn", "AWS says the link to Slack does not work. Save the project's channel again.")
    else:
        step("slack-agent", "Agent in Slack", "ok")
    return app.respond(200, {"steps": steps})


def _servicenow_steps(req: Request, step: Callable[..., None]) -> None:
    if servicenow_mode() == "off":
        return step("servicenow", "ServiceNow", "off", "Optional. An admin can set SERVICENOW_MODE=read in project.env.")
    try:
        view = servicenow_view(req)
    except app.HttpError as exc:
        return step("servicenow", "ServiceNow sign-in", "warn", exc.message)
    if not view["connected"]:
        return step("servicenow", "ServiceNow sign-in", "todo", "Enter the address, the client ID and the client secret.")
    step("servicenow", "ServiceNow sign-in", "ok")
    if not view["groups"]:
        return step("servicenow-groups", "ServiceNow groups", "todo", "Choose the groups whose tickets the agent takes.")
    if not view["routes"]:
        step("servicenow-groups", "ServiceNow groups", "todo", "Say which project the tickets of a group belong to.")
    else:
        step("servicenow-groups", "ServiceNow groups", "ok")
    if view["lastError"]:
        step("servicenow-read", "ServiceNow tickets", "warn", view["lastError"])
    elif view["lastGoodPoll"] <= req.now - POLL_LATE:
        step("servicenow-read", "ServiceNow tickets", "warn", "No tickets were read in the last 15 minutes. Press Check connection.")
    else:
        step("servicenow-read", "ServiceNow tickets", "ok")


def _code_fix_step(step: Callable[..., None]) -> None:
    if os.environ.get("CODE_FIXES") != "true":
        return step("code-fixes", "Code fixes", "off", "Optional. An admin can set CODE_FIXES_ENABLED=true in project.env.")
    try:
        secret = app.github_secret()
    except (ClientError, BotoCoreError):
        LOG.warning("the GitHub key for code fixes could not be read", exc_info=True)
        return step("code-fixes", "Code fixes", "warn", "The GitHub key could not be read. Ask your admin to check the app's permissions.")
    if secret:
        return step("code-fixes", "Code fixes", "ok")
    step("code-fixes", "Code fixes", "todo", "An admin puts the GitHub key for code fixes in AWS Secrets Manager. The guide has the steps.")


# --- routes ----------------------------------------------------------------------------------

_CASE, _NAME, _CHANNEL = rf"({cases.CASE_ID.pattern})", r"([A-Za-z0-9_.-]{1,100})", rf"({channels.ID.pattern})"
ROUTES: list[tuple[str, dict[str, Callable[..., dict[str, Any]]]]] = [
    (r"/api/cases", {"GET": list_cases}),
    (r"/api/cases/summary", {"GET": summary}),
    (rf"/api/cases/{_CASE}", {"GET": get_case}),
    (rf"/api/cases/{_CASE}/investigate", {"POST": investigate}),
    (rf"/api/cases/{_CASE}/take", {"POST": take}),
    (rf"/api/cases/{_CASE}/done", {"POST": done}),
    (r"/api/alarms", {"GET": list_alarms}),
    (r"/api/alarms/decide", {"POST": decide}),
    (r"/api/alarms/check", {"POST": check_alarms}),
    (rf"/api/repos/{_NAME}/policy", {"PUT": set_policy}),
    (rf"/api/repos/{_NAME}/owner", {"PUT": channel_routes.set_owner}),
    (rf"/api/repos/{_NAME}/owner/test", {"POST": channel_routes.test_owner}),
    (rf"/api/repos/{_NAME}/owner/confirm", {"POST": channel_routes.confirm_owner}),
    (r"/api/settings/notify", {"GET": channel_routes.get_notify, "PUT": channel_routes.set_notify}),
    (r"/api/settings/notify/test", {"POST": channel_routes.test_notify}),
    (r"/api/settings/notify/confirm", {"POST": channel_routes.confirm_notify}),
    (r"/api/channels", {"GET": channel_routes.listing, "POST": channel_routes.connect}),
    (rf"/api/channels/{_CHANNEL}", {"PUT": channel_routes.rename, "DELETE": channel_routes.remove}),
    (rf"/api/channels/{_CHANNEL}/test", {"POST": channel_routes.test}),
    (rf"/api/channels/{_CHANNEL}/confirm", {"POST": channel_routes.confirm}),
    (r"/api/pause", {"GET": get_pause, "PUT": set_pause}),
    (r"/api/history", {"GET": history}),
    (r"/api/servicenow", {"GET": get_servicenow, "PUT": set_servicenow, "DELETE": remove_servicenow}),
    (r"/api/servicenow/groups", {"GET": servicenow_groups}),
    (r"/api/servicenow/choices", {"GET": servicenow_choices}),
    (r"/api/servicenow/check", {"POST": check_servicenow}),
    (r"/api/setup", {"GET": setup}),
]


def route(method: str, path: str, event: dict[str, Any], user: str, deps: dict[str, Any]) -> dict[str, Any] | None:
    """The answer, or None when this path is not one of these."""
    for pattern, methods in ROUTES:
        match = re.fullmatch(pattern, path)
        if not match:
            continue
        if method not in methods:
            raise refuse(405, "method not allowed")
        try:
            return methods[method](Request(event, user, deps), *match.groups())
        except cases.Busy as exc:
            LOG.warning("%s %s: %s", method, path, exc)
            raise refuse(503, "Others are changing this right now. Try again in a moment.") from exc
    return None
