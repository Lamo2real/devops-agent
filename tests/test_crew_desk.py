"""Crew room: cases, alarms, channels, pause, history, ServiceNow and setup (crew/desk_routes.py)."""

import json
import re
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError

import crew_dev
import crew_samples
from crew_samples import GAME, PLATFORM, SHOP, alarm, arn_of, ticket
from devops_agent_lambdas import cases, channels, notify, slack
from devops_agent_lambdas.crew import app, desk_routes
from test_crew import call, d, recruit  # noqa: F401 - d is a fixture

TEAMS_LINK = "https://acme.westeurope.api.powerplatform.com/workflows/abc?sig=topsecret"
OWNER = f"/api/repos/{GAME}/owner"
NOTIFY = "/api/settings/notify"
SIGN_IN = {"instanceUrl": "https://acme.service-now.com", "clientId": "the-client", "clientSecret": "hush-hush"}
GROUP = {"sysId": "a1" * 16, "name": "Web shop operations"}
ME = "operator@example.com"


def now():
    return int(time.time())


@pytest.fixture
def full(d, monkeypatch):
    """The crew room with the sample projects and cases."""
    monkeypatch.setenv("CODE_FIXES", "true")
    monkeypatch.setenv("CODE_FIX_AUTO_MERGE", "true")
    crew_samples.fill(d)
    return d


def get(path, **query):
    status, body, _ = call("GET", path, query=query or None)
    assert status == 200, body
    return body


def lines():
    """What the history says. Two lines of one millisecond have no order, so tests don't look at it."""
    return [x["what"] for x in get("/api/history")["lines"]]


def handed_over(name="storefront-checkout-latency", code="needs-human", **more):
    case, _ = cases.open_alarm(alarm(name, now() - 60), 60)
    cases.hand_over(case["sk"], code, **more)
    return case["sk"]


def connect_channel(address, name="", kind="slack", **more):
    """Connect a channel. Returns its id."""
    status, body, _ = call("POST", "/api/channels", {"kind": kind, "address": address, "name": name, **more})
    assert status in (200, 201), body
    return body["channel"]["id"]


def hears(path, *ids, **more):
    """Who hears about a project (OWNER) or about everything else (NOTIFY)."""
    status, body, _ = call("PUT", path, {"channels": list(ids), **more})
    assert status == 200, body
    return body


def arrived(channel="", yes=True):
    """Send a test message and say if it arrived, as the page does. No channel: the alert e-mail."""
    path = f"/api/channels/{channel}" if channel else NOTIFY
    call("POST", f"{path}/test")
    return call("POST", f"{path}/confirm", {"arrived": yes})


def denied(*args, **kwargs):
    raise ClientError({"Error": {"Code": "AccessDeniedException", "Message": "no"}}, "Any")


# --- every route -----------------------------------------------------------------------------

CASE = "20261030T120000Z-a-0123456789ab"
CALLS = [(method, re.sub(r"\(\[A-Za.*?\)", GAME, pattern.replace(f"({cases.CASE_ID.pattern})", CASE).replace("([0-9]{12})", "210987654321")))
         for pattern, methods in desk_routes.ROUTES for method in methods]


@pytest.mark.parametrize("method,path", CALLS)
def test_every_call_needs_a_sign_in(d, method, path):
    before = dict(d["store"].items)
    assert call(method, path, {}, token=None)[0] == 401
    assert call(method, path, {}, token="made.up.token")[0] == 401
    assert d["store"].items == before


@pytest.mark.parametrize("method,path", CALLS)
def test_no_call_breaks_on_an_empty_crew_room(d, method, path):
    assert call(method, path, {})[0] != 500


def test_a_wrong_method_is_refused(d):
    assert call("DELETE", "/api/pause")[0] == 405
    assert call("GET", "/api/alarms/check")[0] == 405


def test_a_busy_table_asks_to_try_again(d, monkeypatch):
    def busy(*args, **kwargs):
        raise cases.Busy("taken")
    monkeypatch.setattr(cases, "restart", busy)
    status, body, _ = call("POST", f"/api/cases/{CASE}/investigate")
    assert status == 503 and "Try again" in body["error"]


# --- cases -----------------------------------------------------------------------------------

def test_the_list_shows_every_state_and_can_be_narrowed(full):
    everything = get("/api/cases")
    assert everything["next"] == "" and len(everything["cases"]) == 17
    assert {c["shown"] for c in everything["cases"]} == {"Working on it", "Waiting for you", "Fixed", "Closed"}
    ids = [c["id"] for c in everything["cases"]]
    assert ids == sorted(ids, reverse=True)
    parts = [get("/api/cases", show=show)["cases"] for show in ("working", "waiting", "done")]
    joined = [c for c in everything["cases"] if c["state"] == "JOINED" and c["shown"] == "Waiting for you"]
    assert joined and not any(c["state"] == "JOINED" for c in parts[1])  # handled through the case it follows
    assert sum(map(len, parts)) + len(joined) == 17
    assert get("/api/board")["waiting"] == len(parts[1])
    assert {c["shown"] for c in parts[1]} == {"Waiting for you"}


def test_a_case_leaves_out_what_only_our_code_needs(full):
    case = next(c for c in get("/api/cases")["cases"] if c["title"] == "storefront-checkout-latency")
    assert not {"pk", "sk", "rev", "said", "reached", "counted", "asked", "associationId", "followers"} & set(case)
    assert "metrics" not in case["alarm"] and "reason_data" not in case["alarm"]
    assert case["firedCount"] == 7
    assert ["Alarm", cases.console_url(arn_of(case["title"]))] in case["links"]
    one = get(f"/api/cases/{case['id']}")
    assert one["also"] == ["INC0010042: Checkout is slow for some customers"] and one["timeline"]


def test_a_joined_case_shows_who_took_the_one_it_follows(full):
    joined = next(c for c in get("/api/cases")["cases"] if c["title"].startswith("INC0010042"))
    status, body, _ = call("POST", f"/api/cases/{joined['id']}/take")
    assert status == 200 and body["takenBy"] == ME
    parent = next(c for c in get("/api/cases")["cases"] if c["title"] == "storefront-checkout-latency")
    assert parent["takenBy"] == ME


def test_the_list_comes_in_pages(d):
    for n in range(53):
        cases.open_ticket(ticket(n, "Slow", now() - 1000 + n))
    first = get("/api/cases")
    assert len(first["cases"]) == 50 and first["next"] == first["cases"][-1]["id"]
    rest = get("/api/cases", before=first["next"])
    assert len(rest["cases"]) == 3 and rest["next"] == ""


@pytest.mark.parametrize("query", [{"show": "mine"}, {"before": "x"}])
def test_a_list_question_we_do_not_know_is_refused(d, query):
    assert call("GET", "/api/cases", query=query)[0] == 400


def test_a_case_that_is_gone_is_a_404(d):
    assert call("GET", f"/api/cases/{CASE}")[0] == 404
    for action in ("investigate", "take", "done"):
        assert call("POST", f"/api/cases/{CASE}/{action}")[0] == 404
    assert call("GET", "/api/cases/../board")[0] == 404


def test_the_summary_counts_what_people_see(d):
    start = now() - 1000
    for n, (minutes, code) in enumerate(((2, "needs-human"), (4, "no-findings"), (12, "no-findings"))):
        case, _ = cases.open_ticket(ticket(n, "Slow", start), now=start)
        cases.hand_over(case["sk"], code, now=start + minutes * 60)
    cases.done(case["sk"], ME)                                     # closed later: the answer came after 12 minutes
    cases.open_ticket(ticket(8, "Slow", start), now=start)          # still working
    ignored, _ = cases.open_alarm(alarm("loadtest-queue-depth", start), 60, now=start)
    cases.move(ignored["sk"], (cases.NEW,), cases.IGNORED, reason="tag-ignore", now=start + 1)
    old = now() - 40 * 86400
    cases.open_ticket(ticket(9, "Old", old), now=old)
    assert get("/api/cases/summary", days="30") == {
        "total": 5, "fixed": 0, "waiting": 2, "working": 1, "closed": 2, "nobodyReached": 0, "medianMinutesToAnswer": 4}
    assert get("/api/cases/summary", days="90")["total"] == 6


def test_the_summary_of_nothing_has_no_median(d):
    assert get("/api/cases/summary")["medianMinutesToAnswer"] is None
    for days in ("0", "91", "ten", "-1"):
        assert call("GET", "/api/cases/summary", query={"days": days})[0] == 400


def test_the_summary_says_when_nobody_was_reached(full):
    assert get("/api/cases/summary")["nobodyReached"] == 1


def test_investigate_again_twice_gives_one_new_attempt(d):
    case_id = handed_over()
    status, body, _ = call("POST", f"/api/cases/{case_id}/investigate")
    assert status == 202 and body["attempt"] == 2 and body["shown"] == "Working on it"
    status, body, _ = call("POST", f"/api/cases/{case_id}/investigate")
    assert status == 409 and "already" in body["error"]
    assert cases.get(case_id)["attempt"] == 2
    assert lines().count("investigate again: storefront-checkout-latency") == 1


def test_an_older_case_waits_for_the_newer_one_of_its_alarm(d):
    at = now() - 3 * 3600
    old, _ = cases.open_alarm(alarm("legacy-ftp-cpu", at), 60, now=at)
    cases.hand_over(old["sk"], "no-findings", now=at)
    cases.open_alarm(alarm("legacy-ftp-cpu", now() - 5), 60)
    status, body, _ = call("POST", f"/api/cases/{old['sk']}/investigate")
    assert status == 409 and "newer case" in body["error"]


def test_nothing_is_investigated_while_paused(d):
    case_id = handed_over()
    assert call("PUT", "/api/pause", {"on": True})[0] == 200
    status, body, _ = call("POST", f"/api/cases/{case_id}/investigate")
    assert status == 409 and "paused" in body["error"]
    assert cases.get(case_id)["state"] == cases.HANDED_OVER
    assert call("POST", f"/api/cases/{case_id}/take")[0] == 200  # people go on


def test_one_person_takes_a_case(d):
    case_id = handed_over()
    cases.take(case_id, "colleague@example.com")
    status, body, _ = call("POST", f"/api/cases/{case_id}/take")
    assert status == 409 and "colleague@example.com" in body["error"]


def test_taking_twice_and_closing_twice(d):
    case_id = handed_over()
    for _ in range(2):  # a second click of the same person is no mistake
        status, body, _ = call("POST", f"/api/cases/{case_id}/take")
        assert status == 200 and body["takenBy"] == ME
    status, body, _ = call("POST", f"/api/cases/{case_id}/done")
    assert status == 200 and body["shown"] == "Closed" and body["closedBy"] == ME
    assert call("POST", f"/api/cases/{case_id}/done")[0] == 409
    assert call("POST", f"/api/cases/{case_id}/take")[0] == 409
    assert sorted(lines()) == ["closed: storefront-checkout-latency", "took: storefront-checkout-latency"]


def test_a_colleague_can_take_a_case_over_only_from_who_has_it(d):
    case_id = handed_over()
    cases.take(case_id, "colleague@example.com")
    path = f"/api/cases/{case_id}/take"
    status, body, _ = call("POST", path, {"from": "somebody@example.com"})  # the page was old
    assert status == 409 and "colleague@example.com" in body["error"]
    status, body, _ = call("POST", path, {"from": "colleague@example.com"})
    assert status == 200 and body["takenBy"] == ME
    assert sorted(lines()) == ["took over: storefront-checkout-latency", "took: storefront-checkout-latency"]
    assert not {"countedOn", "earlier", "followers"} & set(body)
    assert call("POST", path, {"from": 7})[0] == 400


def test_a_case_says_what_the_alarm_measured(d):
    data = json.dumps({"recentDatapoints": [97.0], "threshold": 90.0})
    metric = {"metricStat": {"metric": {"name": "CPUUtilization"}}}
    cases.open_alarm({**alarm("legacy-ftp-cpu", now() - 60), "reason": "Threshold Crossed", "reason_data": data, "metrics": [metric]}, 60)
    cases.open_alarm({**alarm("old-office-vpn", now() - 50), "reason": "password=hunter2hunter2 is wrong", "reason_data": ""}, 60)
    cases.open_ticket(ticket(3, "Slow", now() - 40))
    tick, vpn, cpu = get("/api/cases")["cases"]
    assert cpu["happened"] == "CPUUtilization is 97, past the limit of 90." == get(f"/api/cases/{cpu['id']}")["happened"]
    assert "hunter2" not in vpn["happened"] and tick["happened"] == ""


@pytest.mark.parametrize("code", ["no-project", "conflict", "not-on-board"])
def test_a_case_says_which_project_its_alarm_got_meanwhile(d, code):
    call("POST", "/api/repos", {"name": GAME})
    case_id = handed_over("legacy-ftp-cpu", code)
    assert get(f"/api/cases/{case_id}")["decidedRepo"] == ""
    call("POST", "/api/alarms/decide", {"arn": arn_of("legacy-ftp-cpu"), "repo": GAME})
    assert get(f"/api/cases/{case_id}")["decidedRepo"] == GAME
    call("DELETE", f"/api/repos/{GAME}")  # it has to be chosen again
    assert get(f"/api/cases/{case_id}")["decidedRepo"] == ""


def test_a_decision_does_not_change_a_case_that_waits_for_something_else(d):
    call("POST", "/api/repos", {"name": GAME})
    case_id = handed_over("legacy-ftp-cpu")
    call("POST", "/api/alarms/decide", {"arn": arn_of("legacy-ftp-cpu"), "repo": GAME})
    assert get(f"/api/cases/{case_id}")["decidedRepo"] == ""


# --- the board -------------------------------------------------------------------------------

def test_the_board_counts_what_waits_and_shows_the_rest(full):
    board = get("/api/board")
    assert board["waiting"] == len(get("/api/cases", show="waiting")["cases"])
    assert board["paused"] == {"on": False, "by": "", "at": 0} and board["policyCeiling"] == "auto"
    repos = {r["name"]: r for r in board["repos"]}
    assert repos[PLATFORM]["policy"] == "look" and repos[GAME]["policy"] == ""
    assert repos[SHOP]["channels"][0]["name"] == "#shop-oncall" and repos[GAME]["channels"] == []


def test_the_numbers_of_30_days_are_not_counted_on_every_look(d, monkeypatch):
    assert get("/api/cases/summary")["total"] == 0
    case_id = handed_over()
    assert get("/api/cases/summary")["total"] == 0 and get("/api/cases/summary", days="7")["total"] == 1
    call("POST", f"/api/cases/{case_id}/done")
    assert get("/api/cases/summary")["closed"] == 1  # what a person did counts at once
    clock = d["now_ms"]() + 301_000
    monkeypatch.setitem(d, "now_ms", lambda: clock)
    handed_over("leaderboard-queue-age")
    assert get("/api/cases/summary")["waiting"] == 1


def test_the_browser_tests_answer_as_the_real_backend_does(full):
    """tests/browser/fake_desk.py stands in for this API: same keys, or the screens are tested against something else."""
    sys.path.insert(0, str(Path(__file__).parent / "browser"))
    from fake_desk import FakeDesk
    fake = FakeDesk()

    def same(path, only=lambda x: x, **query):
        status, theirs = fake.answer("GET", path, {"show": "all", "q": "", "kind": "service", **query}, {})
        assert status == 200
        ours, theirs = only(get(path, **query)), only(theirs)
        optional = {"alarm", "ticket", "disk", "settledFrom", "decidedRepo", "contributors", "detail", "candidates", "againAt", "remindedAt", "firstSeenAt", "since"}
        assert set(theirs) <= set(ours) | optional, path
        return ours, theirs
    connect()
    call("PUT", "/api/servicenow", {"groups": [GROUP], "routes": [{"kind": "group", **GROUP, "repo": GAME}]})
    call("POST", "/api/alarms/check")
    call("POST", "/api/alarms/decide", {"arn": arn_of("legacy-ftp-cpu"), "repo": GAME})
    same("/api/cases")
    same("/api/cases", lambda x: x["cases"][0])
    same("/api/cases/summary")
    same("/api/alarms")
    for part in ("needsProject", "ignored", "decided"):
        same("/api/alarms", lambda x, part=part: x[part][0])
    same("/api/alarms", lambda x: x["lastCheck"])
    same("/api/alarms", lambda x: x["lastCheck"]["unplaced"][0])
    recruit("Dot", (SHOP,))
    chat = connect_channel("C0123ABCD9", "#ops", default=True)
    assert connect_teams() and hears(OWNER, chat, mentions={chat: "U0456EFGH7"})
    fake.channel("#ops", repos=("orders-service",))["mentions"] = {"orders-service": "U0456EFGH7"}
    same("/api/settings/notify")
    same("/api/settings/notify", lambda x: x["channels"][0])
    same("/api/channels")
    same("/api/channels", lambda x: x["email"])
    same("/api/channels", lambda x: x["channels"][0])
    ours, theirs = next(r for r in get("/api/board")["repos"] if r["name"] == GAME), fake.repo("orders-service")
    assert set(theirs) <= set(ours) and set(theirs["channels"][0]) == set(ours["channels"][0])
    for path, body in (("/api/channels", {"kind": "slack", "address": "C0999ZZZZ9", "name": "#new"}), (f"/api/channels/{chat}/test", {}),
                       (f"/api/channels/{chat}/confirm", {"arrived": True}), (f"/api/channels/{chat}/confirm", {"arrived": False})):
        assert set(call("POST", path, body)[1]) == set(fake.answer("POST", path.replace(chat, fake.rows[0]["id"]), {}, body)[1]), path
    assert set(call("PUT", OWNER, {"channels": []})[1]) >= set(fake.answer("PUT", OWNER, {}, {"channels": []})[1])
    same("/api/pause")
    same("/api/history")
    same("/api/history", lambda x: x["lines"][0])
    same("/api/setup")
    ours, theirs = get("/api/setup"), fake.answer("GET", "/api/setup", {}, {})[1]
    assert [s["id"] for s in ours["steps"]] == [s["id"] for s in theirs["steps"]]
    for mine, fakes in zip(ours["steps"], theirs["steps"]):
        assert set(mine) == set(fakes) and set(fakes["data"]) == set(mine["data"]), mine["id"]
    assert set(fake.answer("PUT", "/api/setup/skip", {}, {"step": "code-fixes", "skip": True})[1]) == set(ours)
    ours, theirs = (x["steps"] for x in same("/api/setup"))
    assert {s["id"] for s in theirs} <= {s["id"] for s in ours}
    same("/api/servicenow")
    same("/api/servicenow", lambda x: x["groups"][0])
    same("/api/servicenow", lambda x: x["routes"][0])


def test_closing_a_case_changes_the_number_at_once(d):
    case_id = handed_over()
    assert get("/api/board")["waiting"] == 1
    call("POST", f"/api/cases/{case_id}/done")
    assert get("/api/board")["waiting"] == 0


# --- alarms ----------------------------------------------------------------------------------

def test_the_alarms_that_need_a_project_say_why_and_which_tag(full):
    body = get("/api/alarms")
    needs = {a["name"]: a for a in body["needsProject"]}
    assert set(needs) == {"legacy-ftp-cpu", "shared-load-balancer-errors"}
    assert needs["legacy-ftp-cpu"]["tag"] == "devops-agent-repo=NAME-OF-YOUR-PROJECT"
    assert "do not know which project" in needs["legacy-ftp-cpu"]["why"] and needs["legacy-ftp-cpu"]["firedCount"] == 1
    ignored = {a["name"]: a for a in body["ignored"]}
    assert ignored["old-office-vpn"]["byPerson"] and not ignored["loadtest-queue-depth"]["byPerson"]
    assert ignored["TargetTracking-storefront-web-AlarmHigh"]["why"] == cases.REASONS["aws-managed"]
    assert body["decided"] == [] and body["lastCheck"] is None


def test_a_person_places_an_alarm_and_takes_it_back(full):
    arn = arn_of("legacy-ftp-cpu")
    status, row, _ = call("POST", "/api/alarms/decide", {"arn": arn, "repo": GAME})
    assert status == 200 and row["repo"] == GAME and row["by"] == ME and row["caseId"]
    body = get("/api/alarms")
    assert body["decided"][0]["name"] == "legacy-ftp-cpu"
    assert "legacy-ftp-cpu" not in {a["name"] for a in body["needsProject"]}
    status, row, _ = call("POST", "/api/alarms/decide", {"arn": arn, "undo": True})
    assert status == 200 and row["repo"] == "" and row["by"] == ""
    assert "legacy-ftp-cpu" in {a["name"] for a in get("/api/alarms")["needsProject"]}
    assert lines().count("alarm legacy-ftp-cpu") == 2


def test_an_ignored_alarm_that_is_taken_back_needs_a_project_again(full):
    arn = arn_of("legacy-ftp-cpu")
    call("POST", "/api/alarms/decide", {"arn": arn, "ignore": True})
    assert "legacy-ftp-cpu" in {a["name"] for a in get("/api/alarms")["ignored"]}
    call("POST", "/api/alarms/decide", {"arn": arn, "undo": True})
    body = get("/api/alarms")
    assert "legacy-ftp-cpu" in {a["name"] for a in body["needsProject"]}
    assert "legacy-ftp-cpu" not in {a["name"] for a in body["ignored"]}


def ignore_and_undo(d, name, state, between=lambda: None, then=None):
    d["read_alarms"] = lambda arns: [{**alarm(name, now() - 600), "state": state}] if arns == [arn_of(name)] else []
    assert call("POST", "/api/alarms/decide", {"arn": arn_of(name), "ignore": True})[0] == 200
    between()
    assert call("POST", "/api/alarms/decide", {"arn": arn_of(name), **(then or {"undo": True})})[0] == 200


@pytest.mark.parametrize("state,ends", [("ALARM", "HANDED_OVER"), ("OK", "SETTLED"), ("INSUFFICIENT_DATA", "HANDED_OVER")])
def test_undo_opens_the_case_again_that_not_ours_closed(d, state, ends):
    cid = handed_over("legacy-ftp-cpu", "no-project", todo=["Add the tag."])
    ignore_and_undo(d, "legacy-ftp-cpu", state, lambda: cases.get(cid)["state"] == "IGNORED" or pytest.fail("still open"))
    case = cases.get(cid)
    assert case["state"] == ends and case["todo"] == ["Add the tag."] and len(cases.page()[0]) == 1
    assert (case["reason"] if ends == "HANDED_OVER" else case["settledFrom"]) == "no-project"
    assert "legacy-ftp-cpu" in {a["name"] for a in get("/api/alarms")["needsProject"]}


@pytest.mark.parametrize("state,made", [("ALARM", 1), ("OK", 0)])
def test_an_alarm_that_went_off_while_it_was_ignored_gets_a_case_with_undo(d, state, made):
    went_off = alarm("legacy-ftp-cpu", now() - 600)
    ignore_and_undo(d, "legacy-ftp-cpu", state, lambda: cases.ignore_alarm(went_off, "operator-ignore"))
    found = cases.page()[0]
    assert [c["state"] for c in found] == ["NEW"] * made
    assert cases.open_alarm(went_off, 60)[1] == "repeat" if made else True  # AWS sends the old event once more


def test_an_alarm_that_went_off_while_it_was_ignored_gets_a_case_with_a_project(d):
    call("POST", "/api/repos", {"name": "orders-service"})
    went_off = alarm("legacy-ftp-cpu", now() - 600)
    ignore_and_undo(d, "legacy-ftp-cpu", "ALARM", lambda: cases.ignore_alarm(went_off, "operator-ignore"), {"repo": "orders-service"})
    assert [c["state"] for c in cases.page()[0]] == ["NEW"]


def test_undo_works_when_aws_does_not_answer(d):
    d["read_alarms"] = denied
    cid = handed_over("legacy-ftp-cpu", "no-project")
    call("POST", "/api/alarms/decide", {"arn": arn_of("legacy-ftp-cpu"), "ignore": True})
    assert call("POST", "/api/alarms/decide", {"arn": arn_of("legacy-ftp-cpu"), "undo": True})[0] == 200
    assert cases.get(cid)["state"] == "HANDED_OVER"


def test_an_alarm_the_main_agent_looks_at_still_needs_a_project(d):
    case, _ = cases.open_alarm(alarm("legacy-ftp-cpu", now() - 5), 60)
    assert get("/api/alarms")["needsProject"] == []  # not looked up yet
    cases.move(case["sk"], (cases.NEW,), cases.INVESTIGATING, {"agentSpaceId": "space-main"})
    assert "main agent" in get("/api/alarms")["needsProject"][0]["why"]


@pytest.mark.parametrize("body", [
    {"arn": arn_of("x")}, {"arn": arn_of("x"), "ignore": True, "undo": True}, {"arn": arn_of("x"), "ignore": "yes"},
    {"arn": "arn:aws:cloudwatch:eu-north-1:999999999999:alarm:x", "ignore": True}, {"arn": "x", "ignore": True}, {"ignore": True},
    {"arn": arn_of("x"), "repo": "not-here"}, {"arn": arn_of("x"), "repo": 7}, {"arn": [], "undo": True},
])
def test_a_decision_that_makes_no_sense_is_refused(d, body):
    assert call("POST", "/api/alarms/decide", body)[0] == 400
    assert cases.routes() == [] and lines() == []


def test_the_check_says_how_many_alarms_have_a_project(full):
    status, body, _ = call("POST", "/api/alarms/check")
    assert status == 202
    check = get("/api/alarms")["lastCheck"]
    assert check["state"] == "done" and (check["placed"], check["total"]) == (9, 12)
    for a in check["unplaced"]:
        assert a["why"].startswith(cases.REASONS[a["code"]]) and a["tag"].startswith("devops-agent-repo=") and "<" not in a["tag"]
    assert {(a["name"], a["code"]) for a in check["unplaced"]} == {
        ("legacy-ftp-cpu", "no-project"), ("shared-load-balancer-errors", "conflict"), ("orders-dead-letters", "not-on-board")}
    # the check's best guess helps to place one that went off
    shared = next(a for a in get("/api/alarms")["needsProject"] if a["name"] == "shared-load-balancer-errors")
    assert shared["candidates"] == [GAME, SHOP]
    # decided since: counted without a new check
    call("POST", "/api/alarms/decide", {"arn": arn_of("orders-dead-letters"), "name": "orders-dead-letters", "repo": GAME})
    call("POST", "/api/alarms/decide", {"arn": arn_of("legacy-ftp-cpu"), "ignore": True})
    check = get("/api/alarms")["lastCheck"]
    assert (check["placed"], check["total"], len(check["unplaced"])) == (10, 11, 1)
    assert "check all alarms" in lines()


def test_an_alarm_of_a_project_that_was_removed_needs_one_again(full):
    call("POST", "/api/repos", {"name": "orders-service"})
    call("POST", "/api/alarms/check")
    before = get("/api/alarms")["lastCheck"]
    for name in ("legacy-ftp-cpu", "shared-load-balancer-errors"):
        call("POST", "/api/alarms/decide", {"arn": arn_of(name), "repo": "orders-service"})
    assert steps()["alarms"]["state"] == "done" and steps()["alarms"]["data"]["unplaced"] == 0
    assert call("DELETE", "/api/repos/orders-service")[0] == 200
    body = get("/api/alarms")
    row = next(a for a in body["needsProject"] if a["name"] == "legacy-ftp-cpu")
    assert row["why"] == "Your team gave it to orders-service, which is not in the crew room any more." and row["caseId"] and row["firedCount"] == 1
    shared = next(a for a in body["needsProject"] if a["name"] == "shared-load-balancer-errors")
    assert shared["candidates"] == [GAME, SHOP]
    assert body["decided"] == [] and body["lastCheck"] == before and steps()["alarms"]["data"]["unplaced"] > 0
    call("POST", "/api/alarms/decide", {"arn": arn_of("legacy-ftp-cpu"), "repo": GAME})
    assert [a["repo"] for a in get("/api/alarms")["decided"]] == [GAME]


def test_one_check_runs_at_a_time(d):
    asked = []
    d["invoke"] = asked.append
    for _ in range(2):
        status, body, _ = call("POST", "/api/alarms/check")
        assert status == 202 and body["lastCheck"]["state"] == "running"
    assert asked == [{"crew_task": "alarm-check"}]
    token = cases.lease("alarm-check", 60)
    app.handler(asked[0])  # another run has it
    assert cases.setting("alarm-check")["state"] == "running" and token


def test_a_check_that_died_can_be_started_again(d):
    d["invoke"] = lambda payload: None
    call("POST", "/api/alarms/check")
    cases.db().transact([{"update": ("SETTING", "alarm-check"), "set": {"at": now() - 3600}}])
    assert get("/api/alarms")["lastCheck"]["state"] == "failed"
    call("POST", "/api/alarms/check")
    assert get("/api/alarms")["lastCheck"]["state"] == "running"


def test_a_check_that_cannot_start_does_not_say_it_runs(d):
    d["invoke"] = denied
    assert call("POST", "/api/alarms/check")[0] == 500
    assert get("/api/alarms")["lastCheck"]["state"] == "failed"


def test_one_alarm_without_an_answer_is_named_and_the_check_goes_on(d):
    ours = SimpleNamespace(verdict="ours", repo=GAME)
    d["alarms"] = lambda: [alarm("legacy-ftp-cpu", 1), alarm("old-office-vpn", 1)]
    d["decide_alarm"] = lambda a: denied() if a["name"] == "old-office-vpn" else ours
    call("POST", "/api/alarms/check")
    check = get("/api/alarms")["lastCheck"]
    assert (check["placed"], check["total"], check["unplaced"][0]["code"]) == (1, 2, "lookup-failed")


@pytest.mark.parametrize("broken", ["alarms", "decide_alarm"])
def test_a_check_without_answers_from_aws_fails_and_keeps_the_last_result(full, broken):
    call("POST", "/api/alarms/check")
    full[broken] = denied
    call("POST", "/api/alarms/check")
    check = get("/api/alarms")["lastCheck"]
    assert check["state"] == "failed" and check["total"] == 12
    assert cases.lease("alarm-check", 60)  # given back


# --- what the agent may do -------------------------------------------------------------------

def test_the_policy_is_stored_and_in_the_history(d, monkeypatch):
    recruit()
    monkeypatch.setenv("CODE_FIXES", "true")
    status, repo, _ = call("PUT", f"/api/repos/{GAME}/policy", {"policy": "suggest"})
    assert status == 200 and repo["policy"] == "suggest"
    line = next(x for x in get("/api/history")["lines"] if "what the agent may do" in x["what"])
    assert line["by"] == ME and json.loads(line["new"]) == {"policy": "suggest"}
    assert call("PUT", f"/api/repos/{GAME}/policy", {"policy": ""})[1]["policy"] == ""


@pytest.mark.parametrize("fixes,auto,policy,names", [
    ("false", "false", "suggest", "CODE_FIXES_ENABLED"), ("false", "true", "auto", "CODE_FIXES_ENABLED"), ("true", "false", "auto", "CODE_FIX_AUTO_MERGE")])
def test_the_server_refuses_more_than_project_env_allows(d, monkeypatch, fixes, auto, policy, names):
    recruit()
    monkeypatch.setenv("CODE_FIXES", fixes)
    monkeypatch.setenv("CODE_FIX_AUTO_MERGE", auto)
    status, body, _ = call("PUT", f"/api/repos/{GAME}/policy", {"policy": policy})
    assert status == 409 and names in body["error"]
    assert "policy" not in d["store"].get("REPO", GAME)
    assert call("PUT", f"/api/repos/{GAME}/policy", {"policy": "look"})[0] == 200


def test_an_unknown_policy_or_project_is_refused(d):
    recruit()
    for policy in ("everything", None, ["look"]):
        assert call("PUT", f"/api/repos/{GAME}/policy", {"policy": policy})[0] == 400
    assert call("PUT", "/api/repos/nope/policy", {"policy": "look"})[0] == 404


# --- channels --------------------------------------------------------------------------------

def secrets_named(d, word):
    return [name for name in d["secrets"].secrets if word in name]


def connect_teams(name="Game operations", link=TEAMS_LINK, **more):
    return connect_channel(link, name, kind="teams", **more)


def test_a_project_can_have_slack_and_teams(d):
    recruit()
    chat, ops = connect_channel("C0123ABCD9"), connect_teams()
    repo = hears(OWNER, chat, ops, mentions={chat: "U0456EFGH7"})
    assert [(c["kind"], c["name"], c["confirmedAt"]) for c in repo["channels"]] == [
        ("slack", "C0123ABCD9", 0), ("teams", "Game operations", 0)]
    assert repo["mentions"] == {chat: "U0456EFGH7"}
    name = secrets_named(d, "crew-teams")[0]
    assert d["secrets"].secrets[name] == {"value": TEAMS_LINK, "tags": [{"Key": "devops-agent-crew", "Value": "acme-pilot"}]}
    # removing one keeps the other
    repo = hears(OWNER, ops)
    assert [c["kind"] for c in repo["channels"]] == ["teams"] and repo["mentions"] == {}
    call("DELETE", f"/api/channels/{ops}")
    assert get("/api/board")["repos"][0]["channels"] == [] and not secrets_named(d, "crew-teams")


def test_the_teams_link_is_in_no_answer_history_or_log(d, caplog):
    recruit()
    ops = connect_teams()
    evil = {"kind": "teams", "name": "x", "address": "https://evil.example/x?sig=topsecret"}
    answers = [hears(OWNER, ops), hears(NOTIFY, ops), call("POST", "/api/channels", evil)[1],
               call("PUT", f"/api/channels/{ops}", {"address": evil["address"]})[1], call("PUT", f"/api/channels/{ops}", {"address": TEAMS_LINK})[1],
               call("POST", f"/api/channels/{ops}/test")[1], get("/api/board"), get(NOTIFY), get("/api/channels"), get("/api/history"), get("/api/setup")]
    d["teams"]().error = OSError(f"no route to {TEAMS_LINK}")
    answers.append(call("POST", f"/api/channels/{ops}/test")[1])
    stored = {k: v for k, v in d["store"].items.items()}
    assert "topsecret" not in json.dumps([answers, list(stored.values())], default=str) + caplog.text


def test_a_link_from_elsewhere_is_refused_with_its_host(d):
    status, body, _ = call("POST", "/api/channels", {"kind": "teams", "name": "Ops", "address": "https://evil.example/hook"})
    assert status == 400 and "evil.example" in body["error"]
    assert not secrets_named(d, "crew-teams") and get("/api/channels")["channels"] == []
    assert call("POST", "/api/channels", {"kind": "teams", "name": "Ops"})[0] == 400


def test_a_teams_link_that_cannot_be_stored_changes_nothing(d):
    d["secrets"].fail = True
    status, body, _ = call("POST", "/api/channels", {"kind": "teams", "name": "Ops", "address": TEAMS_LINK})
    assert status == 502 and "permissions" in body["error"]
    assert get("/api/channels")["channels"] == []


@pytest.mark.parametrize("path", [OWNER, NOTIFY])
def test_a_page_from_before_the_lists_is_told_to_reload(d, path):
    recruit()
    for old in ({"slackChannel": "C0123ABCD9"}, {"slackMention": "U0456EFGH7"}, {"teamsUrl": TEAMS_LINK}, {"teamsLabel": "Ops"}):
        status, body, _ = call("PUT", path, old)
        assert status == 400 and "Reload it" in body["error"]


def test_a_new_link_has_to_be_confirmed_again_and_a_new_name_does_not(d):
    chat, ops = connect_channel("C0123ABCD9"), connect_teams()
    for channel in (chat, ops):
        assert arrived(channel)[1]["channel"]["confirmedAt"]

    def confirmed():
        return {c["id"]: bool(c["confirmedAt"]) for c in get("/api/channels")["channels"]}
    call("PUT", f"/api/channels/{ops}", {"name": "New name"})  # nothing that matters
    assert confirmed() == {chat: True, ops: True}
    call("PUT", f"/api/channels/{ops}", {"address": TEAMS_LINK})
    assert confirmed() == {chat: True, ops: False}
    assert connect_channel("C0999ZZZZ9") and confirmed()[chat]


def test_it_arrived_counts_only_for_the_link_that_was_tested(d, monkeypatch):
    clock = d["now_ms"]()
    monkeypatch.setitem(d, "now_ms", lambda: clock)  # also within one millisecond
    ops = connect_teams()
    call("PUT", f"/api/channels/{ops}", {"address": TEAMS_LINK + "2"})  # a colleague
    for yes in (True, False):
        status, body, _ = call("POST", f"/api/channels/{ops}/confirm", {"arrived": yes})
        assert status == 409 and body["error"] == "Send a test message first."
    assert arrived(ops)[1]["channel"]["confirmedAt"]
    shown = json.dumps([get("/api/board"), get(NOTIFY), get("/api/channels"), get("/api/history")])
    assert "setAt" not in shown and "testedAt" not in shown
    changes = [x["new"] for x in get("/api/history")["lines"] if x["new"]]
    assert changes and all(isinstance(json.loads(text), dict) for text in changes)


def test_a_channel_from_before_this_release_can_be_confirmed(d):
    cases.save("SETTING", "notify", {"slackChannel": "C0123ABCD9"}, ME, "x")
    channel = get("/api/channels")["channels"][0]["id"]
    assert arrived(channel)[1]["channel"]["confirmedAt"]


def failing(target, at):
    job = {"target": target, "caseId": ""}
    cases.db().transact(cases._went(job, {}, at, "the channel does not exist any more."))


def test_a_default_channel_that_fails_is_not_shown_as_working(d, monkeypatch):
    chat, ops = connect_channel("C0123ABCD9"), connect_teams(default=True)
    for channel in (chat, ops, ""):
        arrived(channel)
    failing(f"{notify.SLACK_DEFAULT}:{chat}", now() - 60)  # before it was confirmed
    assert steps()["messages"]["state"] == "done"
    words = "The last message could not be sent: the channel does not exist any more. Send a test message."
    failing(f"{notify.TEAMS_DEFAULT}:{ops}", now() + 5)
    step = steps()["messages"]
    assert (step["state"], step["proof"]) == ("done", "C0123ABCD9 and 1 more")  # on the way one that works is enough
    assert any(x["ok"] is False and words in x["plain"] for x in step["details"])
    cases.db().transact([{"update": ("SETTING", "setup"), "set": {"readyAt": now()}}])
    assert steps()["messages"]["state"] == "problem" and words in steps()["messages"]["help"]
    assert {x["id"]: x["ok"] for x in steps()["messages"]["details"]} == {chat: True, ops: False, "email": True, "slack-agent": None}
    assert [c["problem"] for c in get(NOTIFY)["channels"]] == ["", words] and get(NOTIFY)["emailProblem"] == ""
    failing(notify.EMAIL, now() + 5)
    assert get(NOTIFY)["emailProblem"] == next(x["plain"] for x in steps()["messages"]["details"] if x["id"] == "email") == words
    later = d["now_ms"]() + 60_000
    monkeypatch.setitem(d, "now_ms", lambda: later)
    arrived()
    call("PUT", f"/api/channels/{ops}", {"address": TEAMS_LINK})  # another link: the old one's failure says nothing about it
    assert get(NOTIFY)["emailProblem"] == "" and [c["problem"] for c in get(NOTIFY)["channels"]] == ["", ""]


def test_a_test_message_goes_to_one_channel(d):
    assert call("POST", "/api/channels/slack-C0123ABCD9/test")[0] == 404
    connect_channel("C0123ABCD9", "#shop")
    ops = connect_teams()
    assert len(d["devops"].slack_messages) == 1 and d["teams"]().posts[0][0] == TEAMS_LINK
    assert call("POST", f"/api/channels/{ops}/test")[1] == {"sent": True, "problem": ""}
    assert len(d["devops"].slack_messages) == 1 and len(d["teams"]().posts) == 2
    assert "test message to Game operations in Teams" in lines()


def test_a_test_that_fails_says_what_it_was(d):
    chat, ops = connect_channel("C0123ABCD9"), connect_teams()
    d["slack_publish"] = denied
    assert "Slack" in call("POST", f"/api/channels/{chat}/test")[1]["problem"]
    d["teams"]().error = notify.NotDelivered("Teams says this workflow is gone.")
    assert call("POST", f"/api/channels/{ops}/test")[1] == {"sent": False, "problem": "Teams says this workflow is gone."}
    d["secrets"].secrets.clear()
    assert "missing" in call("POST", f"/api/channels/{ops}/test")[1]["problem"]


def test_a_message_that_did_not_arrive_shows_the_causes(d):
    recruit()
    assert call("POST", "/api/channels/slack-C0123ABCD9/confirm", {"arrived": True})[0] == 404  # no channel yet
    channel = connect_channel("C0123ABCD9", "#shop")
    hears(OWNER, channel)
    arrived(channel)
    status, body, _ = arrived(channel, yes=False)
    assert status == 200 and any("@Amazon Q" in cause for cause in body["causes"])
    assert get("/api/board")["repos"][0]["channels"][0]["confirmedAt"] == 0
    assert "test message to #shop in Slack: it did not arrive" in lines()
    assert call("POST", f"/api/channels/{channel}/confirm", {"arrived": "yes"})[0] == 400


def test_the_default_channel_works_like_a_projects_own(d):
    channel = connect_channel("C0123ABCD9")
    assert hears(NOTIFY, channel, mentions={channel: "U0456EFGH7"}) == {
        "alwaysEmail": True, "emailConfirmedAt": 0, "emailsSet": True, "emailProblem": "",
        "channels": [{"id": channel, "kind": "slack", "name": "C0123ABCD9", "confirmedAt": 0, "problem": ""}]}
    assert get("/api/channels")["channels"][0]["mentions"] == {"": "U0456EFGH7"}
    assert notify.default_targets() == [f"{notify.SLACK_DEFAULT}:{channel}"]
    assert get("/api/board")["channels"] == [{"id": channel, "kind": "slack", "name": "C0123ABCD9", "confirmedAt": 0}]
    assert arrived(channel)[1]["channel"]["default"] is True and get(NOTIFY)["channels"][0]["confirmedAt"]


def test_a_slack_problem_with_the_default_channel_is_explained(d):
    def refuse(channel, team):
        raise slack.SlackSetupError("Slack is not connected to this crew room yet.")
    d["slack_setup"] = refuse
    status, body, _ = call("POST", "/api/channels", {"kind": "slack", "address": "C0123ABCD9"})
    assert status == 409 and "not connected" in body["error"] and get(NOTIFY)["channels"] == []


def test_email_stays_on_until_a_channel_is_confirmed(d):
    assert call("PUT", NOTIFY, {"alwaysEmail": False})[0] == 409
    channel = connect_channel("C0123ABCD9")
    assert call("PUT", NOTIFY, {"alwaysEmail": False})[0] == 409
    arrived(channel)
    assert call("PUT", NOTIFY, {"alwaysEmail": False})[1]["alwaysEmail"] is False
    assert call("PUT", NOTIFY, {"alwaysEmail": "no"})[0] == 400


@pytest.mark.parametrize("lose", ["none", "other", "removed", "did-not-arrive"])
def test_email_comes_back_when_the_confirmed_channel_is_lost(d, lose):
    channel = connect_channel("C0123ABCD9")
    arrived(channel)
    call("PUT", NOTIFY, {"alwaysEmail": False})
    {"none": lambda: hears(NOTIFY), "other": lambda: hears(NOTIFY, connect_channel("C0999ZZZZ9")),
     "removed": lambda: call("DELETE", f"/api/channels/{channel}"), "did-not-arrive": lambda: arrived(channel, yes=False)}[lose]()
    assert get(NOTIFY)["alwaysEmail"] is True


def test_the_test_email_is_sent_by_the_desk(d, monkeypatch):
    assert call("POST", f"{NOTIFY}/test")[1] == {"sent": True}
    job = cases.due_jobs()[0]
    assert job["target"] == notify.EMAIL and job["note"]["kind"] == notify.TEST and job["caseId"] == ""
    assert lines() == ["test e-mail"]
    assert call("POST", f"{NOTIFY}/confirm", {"arrived": True})[1]["emailConfirmedAt"]
    assert any("spam" in c for c in call("POST", f"{NOTIFY}/confirm", {"arrived": False})[1]["causes"])
    monkeypatch.setenv("ALERT_EMAILS_SET", "false")
    assert call("POST", f"{NOTIFY}/test")[0] == 409
    assert call("POST", f"{NOTIFY}/confirm", {"arrived": True})[0] == 409


def test_removing_a_project_keeps_the_channels_others_use(d):
    call("POST", "/api/repos", {"name": GAME})
    ops = connect_teams(default=True)
    hears(OWNER, ops)
    assert call("DELETE", f"/api/repos/{GAME}")[0] == 200
    assert secrets_named(d, "crew-teams") == [channels.secret_name("acme-pilot", ops)]


# --- pause and history -----------------------------------------------------------------------

def test_pause_and_resume(d):
    status, body, _ = call("PUT", "/api/pause", {"on": True})
    assert status == 200 and body["on"] and body["by"] == ME and cases.paused()
    assert get("/api/board")["paused"] == body == get("/api/pause")
    call("PUT", "/api/pause", {"on": True})  # already: no second line, and who did it stays
    assert call("PUT", "/api/pause", {"on": False})[1]["on"] is False and not cases.paused()
    assert sorted(lines()) == ["pause", "resume"]
    for bad in ({}, {"on": "true"}, {"on": 1}):
        assert call("PUT", "/api/pause", bad)[0] == 400


def test_the_history_comes_in_pages(d):
    for n in range(55):
        cases.db().transact([cases.log_op(ME, f"line {n}", "a", "b", now=1_800_000_000 + n)])
    first = get("/api/history")
    assert len(first["lines"]) == 50 and first["lines"][0] == {
        "id": first["lines"][0]["id"], "at": 1_800_000_054, "by": ME, "what": "line 54", "old": "a", "new": "b"}
    rest = get("/api/history", before=first["next"])
    assert [x["what"] for x in rest["lines"]] == [f"line {n}" for n in range(4, -1, -1)] and rest["next"] == ""
    assert call("GET", "/api/history", query={"before": "'"})[0] == 400


# --- ServiceNow ------------------------------------------------------------------------------

def connect():
    status, body, _ = call("PUT", "/api/servicenow", SIGN_IN)
    assert status == 200, body
    return body


def test_the_servicenow_sign_in_is_stored_and_never_shown(d, caplog):
    assert get("/api/servicenow") == {"mode": "notes", "connected": False, "instanceUrl": "", "groups": [], "routes": [],
                                      "minPriority": 3, "lastGoodPoll": 0, "signedIn": False, "lastError": "", "late": False}
    body = connect()
    assert body["connected"] and body["instanceUrl"] == SIGN_IN["instanceUrl"]
    assert json.loads(d["secrets"].secrets["acme-pilot-crew-servicenow"]["value"]) == SIGN_IN
    shown = json.dumps([body, get("/api/servicenow"), get("/api/setup"), get("/api/history"), list(d["store"].items.values())], default=str)
    for secret in ("the-client", "hush-hush"):
        assert secret not in shown + caplog.text
    assert lines() == ["the ServiceNow sign-in"]


@pytest.mark.parametrize("address", ["http://acme.service-now.com", "https://acme.service-now.com.evil.example", "https://evil.example/acme.service-now.com",
                                     "https://me:pw@acme.service-now.com", "https://acme.service-now.com:8443", "https://acme.service-now.com/login", ""])
def test_a_wrong_instance_address_is_refused(d, address):
    assert call("PUT", "/api/servicenow", {**SIGN_IN, "instanceUrl": address})[0] == 400
    assert not d["secrets"].secrets


def test_a_servicenow_sign_in_needs_all_its_parts(d):
    for part in SIGN_IN:
        assert call("PUT", "/api/servicenow", {k: v for k, v in SIGN_IN.items() if k != part})[0] == 400
    assert call("PUT", "/api/servicenow", {})[0] == 400
    d["secrets"].fail = True
    assert call("PUT", "/api/servicenow", SIGN_IN)[0] == 502
    assert call("GET", "/api/servicenow")[0] == 502


def test_servicenow_switched_off_cannot_be_set_up(d, monkeypatch):
    monkeypatch.setenv("SERVICENOW_MODE", "off")
    status, body, _ = call("PUT", "/api/servicenow", SIGN_IN)
    assert status == 409 and "SERVICENOW_MODE" in body["error"]


def test_the_first_groups_say_from_when_tickets_count(d):
    connect()
    assert call("PUT", "/api/servicenow", {"minPriority": 2})[1]["minPriority"] == 2
    assert "enabledAt" not in cases.setting("servicenow")
    assert call("PUT", "/api/servicenow", {"groups": [GROUP]})[1]["groups"] == [{**GROUP, "since": cases.setting("servicenow")["groups"][0]["since"]}]
    first = cases.setting("servicenow")["enabledAt"]
    assert first >= now() - 5
    cases.db().transact([{"update": ("SETTING", "servicenow"), "set": {"enabledAt": 5}}])
    call("PUT", "/api/servicenow", {"groups": []})
    call("PUT", "/api/servicenow", {"groups": [GROUP]})
    assert cases.setting("servicenow")["enabledAt"] == 5


def test_a_group_counts_from_when_it_was_chosen(d):
    connect()
    other = {"sysId": "b2" * 16, "name": "Network"}
    cases.db().transact([{"update": ("SETTING", "servicenow"), "set": {"enabledAt": 5, "groups": [GROUP]}}])
    old, new = call("PUT", "/api/servicenow", {"groups": [{**GROUP, "since": 1}, {**other, "since": 1}]})[1]["groups"]
    assert old == GROUP and new["since"] >= now() - 5  # never what the browser says
    cases.db().transact([{"update": ("SETTING", "servicenow"), "set": {"groups": [{**other, "since": 7}]}}])
    assert call("PUT", "/api/servicenow", {"groups": [other, GROUP]})[1]["groups"][0]["since"] == 7


def test_another_instance_starts_without_the_groups_of_the_old_one(d):
    connect()
    call("PUT", "/api/servicenow", {"groups": [GROUP]})
    call("PUT", "/api/servicenow", {**SIGN_IN, "clientSecret": "new"})
    assert [g["sysId"] for g in get("/api/servicenow")["groups"]] == [GROUP["sysId"]]
    body = call("PUT", "/api/servicenow", {**SIGN_IN, "instanceUrl": "other.service-now.com"})[1]
    assert body["groups"] == [] and body["instanceUrl"] == "https://other.service-now.com"
    assert cases.setting("servicenow")["enabledAt"] == 0


@pytest.mark.parametrize("body", [
    {"groups": "all"}, {"groups": [{"sysId": "a^ORactive=true", "name": "x"}]}, {"groups": [{"name": "x"}]}, {"groups": ["x"]},
    {"minPriority": 0}, {"minPriority": True}, {"minPriority": "3"},
    {"routes": [{"kind": "group", **GROUP, "repo": "nope"}]}, {"routes": [{"kind": "person", **GROUP, "repo": GAME}]},
    {"routes": [{"kind": "group", **GROUP, "repo": GAME}, {"kind": "group", **GROUP, "repo": SHOP}]},
])
def test_ticket_rules_that_make_no_sense_are_refused(d, body):
    for name in (GAME, SHOP):
        call("POST", "/api/repos", {"name": name})
    assert call("PUT", "/api/servicenow", body)[0] == 400
    assert not cases.setting("servicenow")


def test_a_group_is_linked_to_a_project(d):
    call("POST", "/api/repos", {"name": GAME})
    route = {"kind": "group", **GROUP, "repo": GAME}
    assert call("PUT", "/api/servicenow", {"routes": [{**route, "extra": 1}]})[1]["routes"] == [route]
    assert "which tickets the agent takes" in lines()


def test_rules_to_a_removed_project_do_not_hold_up_the_others(d):
    connect()
    for name in ("orders-service", GAME):
        call("POST", "/api/repos", {"name": name})
    other = {"sysId": "b2" * 16, "name": "Network"}
    old = [{"kind": "group", **g, "repo": "orders-service"} for g in (GROUP, other)]
    call("PUT", "/api/servicenow", {"groups": [GROUP, other], "routes": old})
    assert call("DELETE", "/api/repos/orders-service")[0] == 200
    moved = [{**old[0], "repo": GAME}, old[1]]
    status, body, _ = call("PUT", "/api/servicenow", {"routes": moved})
    assert status == 200 and body["routes"] == moved
    third = {"kind": "service", "sysId": "d4" * 16, "name": "Web shop", "repo": "orders-service"}
    for wrong in ([*moved, third], old):  # new or changed: only to a project that is here
        assert call("PUT", "/api/servicenow", {"routes": wrong})[0] == 400
    assert call("PUT", "/api/servicenow", {"groups": [other], "routes": [old[1]]})[0] == 200
    assert call("PUT", "/api/servicenow", {"routes": []})[1]["routes"] == []


class Deleting:
    """AWS Secrets Manager while it still deletes: every call about a deleted name is refused `times` times."""

    def __init__(self, secrets, times):
        self.secrets, self.left, self.times, self.gone = secrets, {}, times, secrets.delete_secret
        for name in ("create_secret", "put_secret_value", "get_secret_value"):
            setattr(secrets, name, self.guard(getattr(secrets, name)))
        secrets.delete_secret = self.delete

    def guard(self, real):
        def ask(**kw):
            name = kw.get("Name") or kw["SecretId"]
            if self.left.get(name, 0) > 0:
                if real.__name__ != "get_secret_value":
                    self.left[name] -= 1
                raise ClientError({"Error": {"Code": "InvalidRequestException", "Message": "scheduled for deletion"}}, "Any")
            return real(**kw)
        return ask

    def delete(self, **kw):
        self.gone(**kw)
        self.left[kw["SecretId"]] = self.times


def test_a_secret_can_be_saved_again_while_aws_still_deletes_the_old_one(d, monkeypatch):
    waits = []
    monkeypatch.setattr("devops_agent_lambdas.crew.vault.time", SimpleNamespace(sleep=waits.append))
    Deleting(d["secrets"], 2)
    recruit()
    connect()
    status, body, _ = call("DELETE", "/api/servicenow")
    assert status == 200 and not body["connected"] and steps()["servicenow"]["state"] == "todo"
    assert connect()["connected"] and waits == [1, 2]
    call("DELETE", f"/api/channels/{connect_teams()}")
    assert connect_teams()


def test_a_secret_aws_goes_on_deleting_asks_to_wait_a_minute(d, monkeypatch):
    waits = []
    monkeypatch.setattr("devops_agent_lambdas.crew.vault.time", SimpleNamespace(sleep=waits.append))
    Deleting(d["secrets"], 99)
    connect()
    call("DELETE", "/api/servicenow")
    status, body, _ = call("PUT", "/api/servicenow", SIGN_IN)
    assert status == 502 and body["error"] == "AWS is still removing the old one. Try again in a minute." and sum(waits) == 10


def test_disconnecting_keeps_the_groups(d):
    connect()
    call("PUT", "/api/servicenow", {"groups": [GROUP]})
    status, body, _ = call("DELETE", "/api/servicenow")
    assert status == 200 and not body["connected"] and body["groups"][0]["sysId"] == GROUP["sysId"] and not d["secrets"].secrets
    assert call("DELETE", "/api/servicenow")[0] == 200  # gone already
    assert "removed the ServiceNow sign-in" in lines()


def test_groups_and_services_can_be_looked_up(d):
    assert call("GET", "/api/servicenow/groups")[0] == 409  # not connected
    connect()
    assert get("/api/servicenow/groups", q="shop") == {"items": [GROUP]}
    assert get("/api/servicenow/choices", kind="service", q="leader")["items"][0]["name"] == "Leaderboard"
    assert call("GET", "/api/servicenow/choices", query={"kind": "users"})[0] == 400
    d["servicenow"]().error = "ServiceNow did not answer."
    status, body, _ = call("GET", "/api/servicenow/groups")
    assert status == 502 and body["error"] == "ServiceNow did not answer."


def test_the_connection_check_names_each_step(d):
    connect()
    asked = d["servicenow"]().checks
    body = call("POST", "/api/servicenow/check")[1]
    assert body["steps"][0]["ok"] and asked == [("", False)]
    link = f"https://acme.service-now.com/nav_to.do?uri=incident.do%3Fsys_id%3D{'ab' * 16}%26sysparm_view%3D"
    body = call("POST", "/api/servicenow/check", {"ticket": link, "writeTest": True})[1]
    assert body["steps"][-1]["ok"] is False and asked[-1] == ("ab" * 16, True)
    for path in ("now/sow/record/incident/", "now/workspace/agent/record/incident/"):
        assert call("POST", "/api/servicenow/check", {"ticket": f"https://acme.service-now.com/{path}{'cd' * 16}/params/x"})[0] == 200
        assert asked.pop() == ("cd" * 16, False)
    status, body, _ = call("POST", "/api/servicenow/check", {"ticket": "https://acme.service-now.com/now/sow/home"})
    assert status == 400 and "INC0010001" in body["error"]
    call("POST", "/api/servicenow/check", {"ticket": "INC0010023"})
    assert asked[-1] == ("INC0010023", False)
    assert call("POST", "/api/servicenow/check", {"ticket": "INC1^ORactive=true"})[0] == 400
    assert call("POST", "/api/servicenow/check", {"writeTest": True})[0] == 400
    assert {"ServiceNow check", "ServiceNow check with a test note"} < set(lines())


# --- setup (more in test_setup_path.py) ------------------------------------------------------

def steps():
    return {s["id"]: s for s in get("/api/setup")["steps"]}


# --- make crew-dev ---------------------------------------------------------------------------

@pytest.mark.parametrize("source,ends,state,reason", [
    ("alarm", "fixed", cases.FIXED, "fixed"), ("alarm", "pr", cases.PR_OPEN, ""), ("alarm", "hand-over", cases.HANDED_OVER, "needs-human"),
    ("alarm", "no-project", cases.HANDED_OVER, "no-project"), ("ticket", "merged", cases.HANDED_OVER, "check-ticket"),
    ("ticket", "hand-over", cases.HANDED_OVER, "needs-human"), ("ticket", "no-project", cases.HANDED_OVER, "no-project")])
def test_a_test_alarm_or_ticket_goes_through_its_life(full, monkeypatch, source, ends, state, reason):
    monkeypatch.setattr(crew_samples, "ALARMS", dict(crew_samples.ALARMS))
    desk = crew_samples.DevDesk(full)
    status, body = crew_dev.dev_route(desk, "POST", f"/api/dev/{source}", json.dumps({"ends": ends}))
    assert status == 202
    start = time.time()
    for second in range(20):
        desk.tick(start + second)
    case = cases.get(body["id"])
    assert (case["state"], case["reason"]) == (state, reason) and case["delivery"] == "ok"
    assert not cases.db().query("JOB")
    messages = crew_dev.dev_route(desk, "GET", "/api/dev/messages", "")[1]["messages"]
    assert messages and all(m["about"] == case["title"] for m in messages)


def test_the_demo_shows_a_restart_and_a_pause(full):
    desk = crew_samples.DevDesk(full)
    case_id = next(c["id"] for c in get("/api/cases")["cases"] if c["title"] == "storefront-checkout-latency")
    call("PUT", "/api/pause", {"on": True})
    test = desk.send_test("alarm", "fixed")
    desk.tick(time.time())
    assert cases.get(test)["reason"] == "paused"
    call("PUT", "/api/pause", {"on": False})
    call("POST", f"/api/cases/{case_id}/investigate")
    for second in range(10):
        desk.tick(time.time() + second)
    assert cases.get(case_id)["attempt"] == 2 and cases.get(case_id)["state"] == cases.HANDED_OVER


def test_the_demo_refuses_what_it_does_not_know(d):
    desk = crew_samples.DevDesk(d)
    assert crew_dev.dev_route(desk, "POST", "/api/dev/alarm", '{"ends": "badly"}')[0] == 400
    assert crew_dev.dev_route(desk, "POST", "/api/dev/alarm", "{")[0] == 400
    assert crew_dev.dev_route(desk, "GET", "/api/dev/alarm", "")[0] == 404
    assert call("POST", "/api/dev/alarm", {})[0] == 404  # not in the Lambda


# --- questions about a project that stay until they are answered -----------------------------

def shown_alarm(name):
    body = get("/api/alarms")
    rows = [*body["needsProject"], *[a for a in (body["lastCheck"] or {}).get("unplaced", []) if a["arn"] not in {n["arn"] for n in body["needsProject"]}]]
    return next((a for a in rows if a["name"] == name), None)


def test_done_is_no_answer_to_which_project_an_alarm_belongs_to(full):
    cid = shown_alarm("legacy-ftp-cpu")["caseId"]
    assert call("POST", f"/api/cases/{cid}/done")[0] == 200
    row = shown_alarm("legacy-ftp-cpu")  # also before a check
    assert row["caseId"] == cid and row["lastFiredAt"]
    call("POST", "/api/alarms/check")
    row = shown_alarm("legacy-ftp-cpu")
    assert row["caseId"] == cid and row["lastFiredAt"] and row["why"].startswith(cases.REASONS["no-project"])
    went_off = {**alarm("legacy-ftp-cpu", now()), "arn": arn_of("legacy-ftp-cpu")}
    case, answer = cases.open_alarm(went_off, 60)
    assert (case["sk"], answer) == (cid, "again")  # still told, as after any Done
    assert shown_alarm("legacy-ftp-cpu")["caseId"] == cid


def test_a_tag_added_before_done_is_an_answer(full):
    cid = shown_alarm("legacy-ftp-cpu")["caseId"]
    call("POST", f"/api/cases/{cid}/done")
    decide_alarm = full["decide_alarm"]
    full["decide_alarm"] = lambda a: SimpleNamespace(verdict="ours", repo=GAME) if a["name"] == "legacy-ftp-cpu" else decide_alarm(a)
    call("POST", "/api/alarms/check")
    assert shown_alarm("legacy-ftp-cpu") is None
    cases.open_alarm({**alarm("legacy-ftp-cpu", now()), "arn": arn_of("legacy-ftp-cpu")}, 60)
    assert cases.get(cid)["reason"] == "again" and shown_alarm("legacy-ftp-cpu") is None


@pytest.mark.parametrize("name", ["legacy-ftp-cpu", "orders-dead-letters"])
def test_a_project_taken_back_after_a_check_can_be_chosen_again(full, name):
    if name == "legacy-ftp-cpu":  # its case is past the question
        call("POST", f"/api/cases/{shown_alarm(name)['caseId']}/done")
        cases.update(cases.route_of(arn_of(name))["caseId"], {"closedFrom": "needs-human"})
    full["read_alarms"] = lambda arns: [a for a in full["alarms"]() if a["arn"] in arns]
    call("POST", "/api/alarms/decide", {"arn": arn_of(name), "name": name, "repo": GAME})
    call("POST", "/api/alarms/check")
    before = get("/api/alarms")["lastCheck"]
    assert shown_alarm(name) is None
    call("POST", "/api/alarms/decide", {"arn": arn_of(name), "undo": True})
    after = get("/api/alarms")["lastCheck"]
    row = shown_alarm(name)
    assert row and bool(row.get("lastFiredAt")) == (name == "legacy-ftp-cpu")
    assert (after["placed"], after["total"]) == (before["placed"] - 1, before["total"])


def test_an_alarm_its_tag_places_is_not_asked_about_after_undo(full):
    full["read_alarms"] = lambda arns: [a for a in full["alarms"]() if a["arn"] in arns]
    call("POST", "/api/alarms/check")
    before = get("/api/alarms")["lastCheck"]
    asked = {a["arn"] for a in before["unplaced"]}
    placed = next(a for a in full["alarms"]() if a["arn"] not in asked and full["decide_alarm"](a).verdict == "ours")
    call("POST", "/api/alarms/decide", {"arn": placed["arn"], "name": placed["name"], "repo": GAME})
    call("POST", "/api/alarms/decide", {"arn": placed["arn"], "undo": True})
    after = get("/api/alarms")["lastCheck"]
    assert (after["placed"], after["total"], len(after["unplaced"])) == (before["placed"], before["total"], len(before["unplaced"]))


# --- what the check of all alarms leaves open -------------------------------------------------

def any_alarm(name, at=1):
    return {**alarm("legacy-ftp-cpu", at), "name": name, "arn": arn_of(name)}


def check_with(d, verdicts, project=GAME):
    """Check alarms with these answers: name -> verdict."""
    d["alarms"] = lambda: [any_alarm(name) for name in verdicts]
    d["decide_alarm"] = lambda a: SimpleNamespace(verdict=verdicts[a["name"]], repo=project if verdicts[a["name"]] == "ours" else "",
                                                  code="no-project", detail="Its tag names typo-shop.", candidates=("typo-shop",))
    assert call("POST", "/api/alarms/check")[0] == 202
    return get("/api/alarms")["lastCheck"]


def test_the_check_names_projects_without_an_agent_and_counts_what_is_left_alone(d):
    agent = recruit("Pixel", (GAME,))
    check = check_with(d, {"a": "ours", "b": "ours", "c": "ignored", "e": "unknown"})
    assert (check["placed"], check["total"], check["ignored"], check["noAgent"]) == (2, 3, 1, [{"name": GAME, "count": 2}])
    call("POST", "/api/alarms/decide", {"arn": arn_of("e"), "repo": GAME})
    assert get("/api/alarms")["lastCheck"]["noAgent"] == [{"name": GAME, "count": 3}]
    assert "no agent at work" in {s["id"]: s for s in get("/api/setup")["steps"]}["alarms"]["proof"]
    assert call("PUT", f"/api/agents/{agent['id']}", {"repos": [GAME]})[0] == 200
    assert get("/api/alarms")["lastCheck"]["noAgent"] == []
    assert "no agent at work" not in {s["id"]: s for s in get("/api/setup")["steps"]}["alarms"]["proof"]


def test_only_alarms_that_are_left_alone_are_not_called_no_alarms(d):
    check_with(d, {"a": "ignored", "b": "ignored"})
    assert {s["id"]: s for s in get("/api/setup")["steps"]}["alarms"]["proof"] == "No alarm here needs a project. 2 are left alone."


def test_the_tag_to_copy_never_names_an_unknown_project(d):
    recruit("Pixel", (GAME,))
    (row,) = check_with(d, {"a": "unknown"})["unplaced"]
    assert row["candidates"] == ["typo-shop"] and row["tag"].endswith("=NAME-OF-YOUR-PROJECT")


def test_an_alarm_whose_project_was_found_later_says_so(d):
    recruit("Pixel", (GAME,))
    case, _ = cases.open_alarm(any_alarm("orders-age", now() - 60), 60)
    cases.hand_over(case["sk"], "no-project")
    cases.db().transact([{"update": ("CASE", case["sk"]), "set": {"stateAt": now() - 60}}])
    row = lambda: get("/api/alarms")["needsProject"][0]  # noqa: E731
    assert row()["why"].startswith(cases.REASONS["no-project"])
    assert "found" not in check_with(d, {"orders-age": "ours"})
    assert row()["why"] == "The last check found its project. Open its case and press Investigate again."
    check_with(d, {"other": "ours"})  # the alarm is gone in AWS: no such promise
    assert row()["why"].startswith(cases.REASONS["no-project"])


def test_the_main_agent_looks_only_while_the_case_is_open(d):
    case, _ = cases.open_alarm(any_alarm("orders-age", now() - 60), 60)
    cid = case["sk"]
    cases.move(cid, ("NEW",), "INVESTIGATING", {"taskId": "t", "agentSpaceId": "space-main"})
    row = lambda: get("/api/alarms")["needsProject"][0]["why"]  # noqa: E731
    assert row().endswith("The main agent looks at it.")
    check_with(d, {"orders-age": "unknown"})
    assert "Its tag names typo-shop." in row()
    cases.move(cid, ("INVESTIGATING",), "SETTLED", reason="alarm-ok")
    assert row().endswith("The main agent looked at it.")


def test_an_alarm_we_could_not_look_up_can_get_its_project(d):
    recruit("Pixel", (GAME,))
    case, _ = cases.open_alarm(any_alarm("orders-age", now() - 60), 60)
    cases.hand_over(case["sk"], "lookup-failed")
    assert [a["name"] for a in get("/api/alarms")["needsProject"]] == ["orders-age"]
    assert call("POST", "/api/alarms/decide", {"arn": arn_of("orders-age"), "repo": GAME})[0] == 200
    assert get(f"/api/cases/{case['sk']}")["decidedRepo"] == GAME


def test_an_alarm_of_another_account_asks_for_no_project(d):
    case, _ = cases.open_alarm(any_alarm("orders-age", now() - 60), 60)
    cases.hand_over(case["sk"], "other-account")
    assert get("/api/alarms")["needsProject"] == []


def test_the_board_says_how_much_of_today_is_used(d, monkeypatch):
    monkeypatch.setenv("MAX_INVESTIGATIONS_PER_DAY", "5")
    cases.count_run(5)
    assert get("/api/board")["today"] == {"used": 1, "limit": 5}


# --- ServiceNow, in plain words ---------------------------------------------------------------

def test_a_new_sign_in_forgets_the_trouble_of_the_old_one(d):
    connect()
    cases.db().transact([{"update": ("SETTING", "poll"), "set": {"lastError": "ServiceNow refused our sign-in.", "notBefore": now() + 900}}])
    assert get("/api/servicenow")["lastError"] == "ServiceNow refused our sign-in."
    assert connect()["lastError"] == "" and cases.setting("poll")["notBefore"] == 0


@pytest.mark.parametrize("body, said", [
    ({**SIGN_IN, "instanceUrl": "acme"}, "The address looks like https://yourcompany.service-now.com."),
    ({**SIGN_IN, "clientSecret": ""}, "Fill in the client ID and the client secret."),
    ({"groups": [GROUP] * 51}, "You can choose up to 50 groups. Take one out first."),
    ({"routes": [{"kind": "group", **GROUP, "repo": GAME}] * 201}, "You can have up to 200 rules. Remove one first."),
    ({"groups": "all"}, "groups: a list of at most 50"),
])
def test_servicenow_says_plainly_what_to_change(d, body, said):
    connect()
    status, answer, _ = call("PUT", "/api/servicenow", body)
    assert (status, answer["error"]) == (400, said)


def test_a_new_sign_in_only_counts_once_it_has_read_tickets(d):
    connect()
    polled = lambda at: cases.db().transact([{"update": ("SETTING", "poll"), "set": {"lastGoodPoll": at}}])  # noqa: E731
    polled(now() + 5)
    assert get("/api/servicenow")["signedIn"] is True
    polled(now() - 5)
    call("PUT", "/api/servicenow", {**SIGN_IN, "instanceUrl": "https://real.service-now.com", "clientSecret": "wrong"})
    after = get("/api/servicenow")
    assert after["signedIn"] is False and after["lastGoodPoll"]  # the poll goes on from there
    polled(now() + 5)
    assert get("/api/servicenow")["signedIn"] is True


def test_tickets_that_are_not_read_are_said_on_the_servicenow_page_too(d):
    connect()
    call("PUT", "/api/servicenow", {"groups": [GROUP]})
    late = lambda **poll: (cases.db().transact([{"update": ("SETTING", "poll"), "set": poll}]), get("/api/servicenow")["late"])[1]  # noqa: E731
    assert late(lastGoodPoll=0) is False  # the first look is on its way
    cases.db().transact([{"update": ("SETTING", "servicenow"), "set": {"connectedAt": now() - 3600}}])
    assert late(lastGoodPoll=0) is True and late(lastGoodPoll=now() - 1800) is True and late(lastGoodPoll=now()) is False
