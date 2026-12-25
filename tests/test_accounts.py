"""More AWS accounts: the calls, the texts to paste, POST /hooks/alarms, and what an alarm from there becomes."""

import hashlib
import json
import logging
import re
import subprocess
from pathlib import Path

import pytest
from botocore.exceptions import ClientError

import crew_dev
from devops_agent_lambdas import accounts, alarm_trigger, alarms, cases, desk, disk_remediation, fixer, projects
from devops_agent_lambdas.crew import account_routes, account_texts, agents, app
from test_crew import call, d  # noqa: F401

ROOT = Path(__file__).resolve().parent.parent
OTHER, THIRD, MAIN = "210987654321", "333333333333", "123456789012"
APP, ORDERS = "devops-agent-demo-app", "orders-service"
ROLE = f"arn:aws:iam::{OTHER}:role/DevOpsAgentRole-CrewAccount-acme-pilot"
HOST = {"host": "crew.example.com"}


def arn(name="checkout-errors", account=OTHER, region="eu-north-1"):
    return f"arn:aws:cloudwatch:{region}:{account}:alarm:{name}"


def key_in(paste):
    return re.search(r"'CrewKey=([^']+)'", paste)[1]


def connect(account=OTHER, name="Production", repo="", agents=(), **more):
    status, body, headers = call("POST", "/api/accounts", {"id": account, "name": name, "repo": repo, "agents": list(agents), **more}, headers=HOST)
    assert status == 201, body
    assert headers["Cache-Control"] == "no-store"
    return body


def hook(key, event, raw=None, **more):
    res = app.handler({"rawPath": "/hooks/alarms", "requestContext": {"http": {"method": "POST"}}, "headers": {"x-crew-key": key},
                       "body": json.dumps(event) if raw is None else raw, **more})
    assert res["body"] == ""
    return res["statusCode"]


def check(account=OTHER):
    return {"account": account, "region": "eu-north-1", "source": "crew-room.check", "detail-type": "Crew room check", "detail": {}}


def fired(name="checkout-errors", state="ALARM", at="2026-12-20T10:00:00.000+0000", account=OTHER, kind="CloudWatch Alarm State Change", **detail):
    return {"account": account, "region": "eu-north-1", "source": "aws.cloudwatch", "detail-type": kind, "time": at,
            "resources": [arn(name, account)], "detail": {"alarmName": name, "state": {"value": state, "timestamp": at, "reason": "Too many errors."}, **detail}}


def agent_on(repo=APP, name="Pixel"):
    call("POST", "/api/repos", {"name": repo})
    agent = call("POST", "/api/agents", {"name": name, "repos": [repo]})[1]
    status, agent, _ = call("PUT", f"/api/agents/{agent['id']}", {"repos": [repo]})
    assert status == 200, agent
    return agent


def row(account=OTHER):
    return cases.db().get("ACCOUNT", account)


def without_accounts(d, agent):  # noqa: F811
    """An agent that reads the main account only, as every agent did before."""
    d["store"].set_fields("AGENT", agent["id"], {"accounts": []})


def get_agent(agent):
    return cases.db().get("AGENT", agent["id"])


def look():
    account_routes._LOOKED.clear()
    status, body, _ = call("GET", "/api/accounts")
    assert status == 200
    return body


def link(d, agent, account=OTHER, status="valid", replace=False):  # noqa: F811
    """What the admin's text does. replace: AWS keeps one link of the kind aws (P2 in the design)."""
    space = get_agent(agent)["applied"]["agentSpaceId"]
    if replace:
        d["devops"].associations = [a for a in d["devops"].associations if a["agentSpaceId"] != space or a["serviceId"] != "aws"]
    made = d["devops"].associate_service(agentSpaceId=space, serviceId="aws", configuration={"sourceAws": {
        "accountId": account, "accountType": "source", "assumableRoleArn": ROLE.replace(OTHER, account)}})["association"]
    made["status"] = status
    d["devops"].calls.clear()
    return made["associationId"]


@pytest.fixture
def connected(d):  # noqa: F811
    """One account whose test signal arrived, and one agent that waits for its link."""
    agent = agent_on()
    key = key_in(connect(agents=[agent["id"]])["paste"])
    assert hook(key, check()) == 200
    return d, agent, key


# --- connecting ------------------------------------------------------------------------------

def test_a_new_account_waits_for_its_first_signal(d):  # noqa: F811
    agent = agent_on()
    body = connect(id_spaces := OTHER, repo=APP, agents=[agent["id"]])
    assert body["account"] | {"addedAt": 0} == {
        "id": id_spaces, "name": "Production", "repo": APP, "state": "new", "seenAt": 0, "lastAlarmAt": 0, "addedAt": 0, "keyWaits": False,
        "agents": [{"id": agent["id"], "name": "Pixel", "started": True, "state": "waiting-admin", "problem": "", "chosen": True}]}
    assert body["adminPaste"] == ""  # its role may not be there yet
    key = key_in(body["paste"])
    stored = row()
    assert stored["keyHash"] == hashlib.sha256(key.encode()).hexdigest() and stored["roleArn"] == ROLE
    assert key not in json.dumps(d["store"].items[("ACCOUNT", OTHER)])
    everything = json.dumps([call("GET", "/api/accounts")[1], call("GET", "/api/history")[1], call("GET", "/api/setup")[1], call("GET", "/api/board")[1]])
    assert key not in everything and stored["keyHash"] not in everything
    assert "AWS account Production" in everything


@pytest.mark.parametrize("body,words", [
    ({"id": MAIN, "name": "x"}, "main account"), ({"id": "12", "name": "x"}, "12 digits"), ({"id": OTHER, "name": " "}, "Give the account a name"),
    ({"id": OTHER, "name": "x", "repo": "gone"}, "not a project"), ({"id": OTHER, "name": "x", "agents": ["gone"]}, "agents is not there"),
    ({"id": OTHER, "name": "x", "agents": "all"}, "agents is not there"), ({"id": f"{OTHER}\n'; rm", "name": "x"}, "id can be one line")])
def test_what_cannot_be_connected_is_refused(d, body, words):  # noqa: F811
    status, answer, _ = call("POST", "/api/accounts", body, headers=HOST)
    assert status == 400 and words in answer["error"] and not row()


def test_a_number_may_be_typed_with_spaces_or_lines(d):  # noqa: F811
    assert connect("2109 8765-4321")["account"]["id"] == OTHER


def test_limits_and_doubles(d, monkeypatch):  # noqa: F811
    connect()
    assert call("POST", "/api/accounts", {"id": OTHER, "name": "again"}, headers=HOST)[0] == 409
    monkeypatch.setattr(account_routes, "MAX_ACCOUNTS", 1)
    assert call("POST", "/api/accounts", {"id": THIRD, "name": "more"}, headers=HOST)[0] == 409
    monkeypatch.setenv("NAME_PREFIX", "a" * 37)
    status, body, _ = call("POST", "/api/accounts", {"id": THIRD, "name": "more"}, headers=HOST)
    assert status == 400 and "64 characters" in body["error"]


def test_an_agent_somebody_changed_meanwhile_stops_it_and_writes_nothing(d):  # noqa: F811
    agent = agent_on()
    body = {"id": OTHER, "name": "x", "agents": [agent["id"]], "revisions": {agent["id"]: agent["revision"] - 1}}
    status, answer, _ = call("POST", "/api/accounts", body, headers=HOST)
    assert status == 409 and "Pixel was changed" in answer["error"] and not row() and "accounts" not in get_agent(agent)


def test_rename_and_choose_the_project(d):  # noqa: F811
    call("POST", "/api/repos", {"name": APP})
    connect()
    assert call("PUT", f"/api/accounts/{OTHER}", {"name": "Live", "repo": APP})[1]["account"]["name"] == "Live"
    assert call("PUT", f"/api/accounts/{OTHER}", {"repo": ""})[1]["account"] | {"addedAt": 0} == {
        "id": OTHER, "name": "Live", "repo": "", "state": "new", "seenAt": 0, "lastAlarmAt": 0, "addedAt": 0, "keyWaits": False, "agents": []}
    assert call("PUT", f"/api/accounts/{THIRD}", {"name": "x"})[0] == 404
    assert call("PUT", f"/api/accounts/{OTHER}", {"repo": "gone"})[0] == 400


# --- the address for alarms ------------------------------------------------------------------

def test_wrong_calls_get_an_empty_401_and_the_log_holds_no_values(connected, caplog, monkeypatch):
    d, _, key = connected  # noqa: F811
    third = key_in(connect(THIRD, "Test")["paste"])
    handed = []
    d["hand_on"] = lambda *a: handed.append(a)
    caplog.set_level(logging.INFO)
    caplog.clear()
    wrong = [("", fired()), (key[:-1], fired()), (key[:-1] + "!", fired()), ("A" * 43, fired()), (third, fired()), (key, fired(account=THIRD)),
             (key, {**fired(), "region": "eu-west-1"}), (key, {**fired(), "source": "aws.ec2"}), (key, {**fired(), "account": 210987654321}),
             (key, fired(account="444444444444")), (key, [fired()])]
    assert [hook(k, e) for k, e in wrong] == [401] * len(wrong)
    assert hook(key, None, raw="{not json") == 401
    assert hook(key, None, raw="%%%", isBase64Encoded=True) == 401
    assert hook(key, None, raw=json.dumps({**fired(), "pad": "x" * 256_000})) == 401
    assert hook(key, None, raw="[" * 100_000) == 401
    assert not handed
    for secret in (key, third, OTHER, THIRD, "checkout-errors"):
        assert secret not in caplog.text


@pytest.mark.parametrize("where", [arn(account=THIRD), arn(region="eu-west-1"), arn(account=MAIN), "arn:aws:s3:::bucket", 7, None])
def test_an_alarm_that_is_not_of_that_account_is_refused(connected, where):
    d, _, key = connected  # noqa: F811
    d["hand_on"] = lambda *a: pytest.fail("handed on")
    assert hook(key, {**fired(), "resources": [where] if where else []}) == 400


def test_a_call_of_the_wrong_shape_reads_no_table(d, monkeypatch):  # noqa: F811
    monkeypatch.setattr(account_routes, "db", lambda: pytest.fail("the table was read"))
    for key, event in (("short", check()), ("A" * 43, {"account": "x"}), ("A" * 43, {**check(), "region": "eu-west-1"})):
        assert hook(key, event) == 401


def test_an_unknown_account_is_looked_up_once_a_minute(d, monkeypatch):  # noqa: F811
    seen = []
    get = cases.db().get
    monkeypatch.setattr(cases.db(), "get", lambda pk, sk: seen.append(pk) or get(pk, sk))
    for _ in range(5):
        assert hook("A" * 43, check()) == 401
    assert seen == ["ACCOUNT"]


def test_only_post_is_answered(d):  # noqa: F811
    assert app.handler({"rawPath": "/hooks/alarms", "requestContext": {"http": {"method": "GET"}}, "headers": {}})["statusCode"] == 405


def test_the_old_key_works_until_the_new_one_is_used(connected):
    _, _, old = connected
    status, body, headers = call("POST", f"/api/accounts/{OTHER}/paste", {}, headers=HOST)
    new = key_in(body["paste"])
    assert status == 200 and headers["Cache-Control"] == "no-store" and new != old
    assert hook(old, check()) == 200 and hook(new, check()) == 200
    assert hook(old, check()) == 401 and hook(new, check()) == 200
    assert row()["keyHash"] == hashlib.sha256(new.encode()).hexdigest() and row()["nextKeys"] == []


def new_key():
    status, body, _ = call("POST", f"/api/accounts/{OTHER}/paste", {}, headers=HOST)
    assert status == 200
    return key_in(body["paste"])


def key_waits():
    return call("GET", "/api/accounts")[1]["accounts"][0]["keyWaits"]


def test_every_text_that_was_sent_works_until_a_newer_one_is_used(connected):
    _, _, old = connected
    first, second = new_key(), new_key()
    assert hook(old, check()) == 200
    assert hook(first, check()) == 200 and hook(old, check()) == 401
    assert hook(second, check()) == 200 and hook(first, check()) == 401 and hook(second, check()) == 200


def test_the_newest_text_ends_all_older_ones(connected):
    _, _, old = connected
    first, second = new_key(), new_key()
    assert hook(second, check()) == 200
    assert [hook(k, check()) for k in (old, first)] == [401, 401]


def test_only_the_last_five_new_keys_wait(connected):
    keys = [new_key() for _ in range(6)]
    assert len(row()["nextKeys"]) == 5
    assert hook(keys[0], check()) == 401 and hook(keys[1], check()) == 200


def test_a_new_key_made_while_another_is_first_used_is_kept(connected):
    first = new_key()
    made = []
    cases.db().before_write.append(lambda: made.append(new_key()))
    assert hook(first, check()) == 200
    assert hook(made[0], check()) == 200 and hook(first, check()) == 401


def test_a_new_key_from_before_the_list_still_works(connected):
    d, _, old = connected  # noqa: F811
    stored = row()
    del stored["nextKeys"]
    before = "B" * 43
    d["store"].put("ACCOUNT", OTHER, {**stored, "nextKeyHash": hashlib.sha256(before.encode()).hexdigest()})
    account_routes.forget()
    assert key_waits()
    after = new_key()
    assert hook(before, check()) == 200 and hook(old, check()) == 401
    assert hook(after, check()) == 200 and hook(before, check()) == 401 and not key_waits()


def test_the_page_hears_that_a_new_key_waits(connected):
    _, _, old = connected
    assert key_waits() is False
    new = new_key()
    assert key_waits() is True
    assert hook(old, check()) == 200 and key_waits() is True
    assert hook(new, check()) == 200 and key_waits() is False


def test_an_event_goes_to_the_lambda_that_handles_it_and_says_whose_it_is(connected):
    d, _, key = connected  # noqa: F811
    handed = []
    d["hand_on"] = lambda function, event: handed.append((function, event))
    contributor = "CloudWatch Alarm Contributor State Change"
    assert hook(key, {**fired(), "crewAccount": MAIN}) == 200
    assert [hook(key, e) for e in (fired(state="OK"), fired(kind=contributor), fired(kind=contributor, state="OK"),
                                   fired(state="INSUFFICIENT_DATA"), {**fired(), "detail": "x"}, {**fired(), "detail-type": "Other"})] == [200] * 6
    assert [f for f, _ in handed] == ["TRIGGER_FUNCTION_NAME", "FIXER_FUNCTION_NAME", "TRIGGER_FUNCTION_NAME"]
    assert {e["crewAccount"] for _, e in handed} == {OTHER} and row()["lastAlarmAt"] > 0


def test_an_alarm_that_cannot_be_handed_on_is_sent_again(connected):
    d, _, key = connected  # noqa: F811

    def busy(*args):
        raise ClientError({"Error": {"Code": "TooManyRequestsException", "Message": ""}}, "Invoke")
    d["hand_on"] = busy
    assert hook(key, fired()) == 503


# --- an alarm there that has no data, or whose account is gone -------------------------------

NO_DATA = "INSUFFICIENT_DATA"
LATER, EARLIER = "2026-12-20T11:00:00.000+0000", "2026-12-20T09:00:00.000+0000"


def merged_case(key):
    """The alarm went off, and its fix was merged just now."""
    assert hook(key, fired()) == 200
    case = the_case()
    now = cases._now(None)
    assert cases.move(case["sk"], ("NEW",), cases.MERGED, {"mergedAt": now}) == "moved"
    return case["sk"], now


def ends_unproven(cid, merged):
    fixer.deadline(cases.get(cid), merged + cases.MERGED_LIMIT + 100)
    assert cases.get(cid)["state"] == "MERGED"  # we do not know that the fix did not help
    fixer.deadline(cases.get(cid), merged + cases.UNPROVEN_LIMIT + 100)
    assert (cases.get(cid)["state"], cases.get(cid)["reason"]) == ("HANDED_OVER", "merged-unproven")


def test_a_merged_fix_is_not_called_useless_when_its_alarm_has_no_data(connected):
    _, _, key = connected
    cid, merged = merged_case(key)
    assert hook(key, fired(state=NO_DATA, at=LATER)) == 200
    assert alarms.state(arn()) == NO_DATA
    ends_unproven(cid, merged)


def test_a_merged_fix_is_not_called_useless_when_its_account_was_removed(connected):
    _, _, key = connected
    cid, merged = merged_case(key)
    assert call("DELETE", f"/api/accounts/{OTHER}")[0] == 200
    assert alarms.state(arn()) == "UNKNOWN"
    ends_unproven(cid, merged)


def test_no_data_changes_nothing_that_is_newer_or_never_went_off(connected):
    _, _, key = connected
    assert hook(key, fired(state=NO_DATA)) == 200 and not cases.route_of(arn())
    assert hook(key, fired()) == 200
    assert hook(key, fired(state=NO_DATA, at=EARLIER)) == 200 and alarms.state(arn()) == "ALARM"
    odd = fired(state=NO_DATA, at=LATER)
    odd["detail"]["state"]["timestamp"], odd["time"] = {"x": 1}, 7
    assert hook(key, odd) == 200 and alarms.state(arn()) == "ALARM"


@pytest.mark.parametrize("error", [cases.Busy("busy"), ClientError({"Error": {"Code": "Throttling", "Message": ""}}, "TransactWriteItems")])
def test_no_data_that_cannot_be_stored_is_sent_again(connected, monkeypatch, error):
    _, _, key = connected
    hook(key, fired())

    def broken(*args, **more):
        raise error
    monkeypatch.setattr(cases, "note_state", broken)
    assert hook(key, fired(state=NO_DATA, at=LATER)) == 503


# --- what an alarm from there becomes --------------------------------------------------------

def the_case():
    return cases.get(cases.route_of(arn())["caseId"])


def test_an_alarm_becomes_one_case_and_its_ok_closes_it(connected):
    _, _, key = connected
    assert hook(key, fired()) == hook(key, fired()) == 200
    case = the_case()
    assert case["state"] == "NEW" and case["firedCount"] == 1 and alarms.state(arn()) == "ALARM"
    cases.hand_over(case["sk"], "no-project", from_states=("NEW",))
    assert hook(key, fired(state="OK", at="2026-12-20T09:00:00.000+0000")) == 200  # late: from before it went off
    assert alarms.state(arn()) == "ALARM" and the_case()["state"] == "HANDED_OVER"
    assert hook(key, fired(state="OK", at="2026-12-20T10:05:00.000+0000")) == 200
    assert alarms.state(arn()) == "OK" and the_case()["state"] == "SETTLED"


def test_a_part_of_an_alarm_reaches_the_case_and_its_ok_closes_nothing(connected):
    _, _, key = connected
    kind = "CloudWatch Alarm Contributor State Change"
    part = {"alarmContributor": {"id": "c1", "attributes": {"TableName": "orders"}}}
    assert hook(key, fired(kind=kind, **part)) == 200
    case = the_case()
    assert case["alarm"]["contributors"][0]["attributes"] == {"TableName": "orders"}
    cases.hand_over(case["sk"], "no-project", from_states=("NEW",))
    assert hook(key, fired(kind=kind, state="OK", at="2026-12-20T10:05:00.000+0000", **part)) == 200
    assert the_case()["state"] == "HANDED_OVER"


def test_an_alarm_that_arrives_after_its_ok_makes_no_case(connected):
    _, _, key = connected
    assert hook(key, fired(state="OK", at="2026-12-20T10:05:00.000+0000")) == 200
    assert hook(key, fired(at="2026-12-20T10:00:00.000+0000")) == 200
    assert not cases.route_of(arn()).get("caseId") and alarms.state(arn()) == "OK"
    assert hook(key, fired(at="2026-12-20T10:10:00.000+0000")) == 200  # it really goes off again
    assert the_case()["state"] == "NEW"


def test_the_sweep_sees_an_ok_it_was_told_about(connected):
    _, _, key = connected
    hook(key, fired())
    cases.hand_over(the_case()["sk"], "no-project", from_states=("NEW",))
    assert fixer.missed_ok() == []
    cases.note_state(arn(), "OK", "2026-12-20T10:05:00.000+0000")
    assert [c["sk"] for c in fixer.missed_ok()] == [the_case()["sk"]]
    assert alarms.state(arn("never-heard-of")) == "UNKNOWN" and alarms.read([arn("never-heard-of")]) == []


@pytest.mark.parametrize("name", ["symptom-acme-pilot-smoke-test", "acme-pilot-desk-errors"])
def test_our_own_names_mean_nothing_in_another_account(connected, monkeypatch, name):
    _, _, key = connected
    monkeypatch.setenv("CREW_TABLE_NAME", "dev-crew")
    monkeypatch.setenv("OWN_ALARM_PREFIX", "symptom-acme-pilot-")
    monkeypatch.setenv("ALARM_NAME_PREFIXES", "symptom-")
    monkeypatch.setenv("AGENT_SPACE_ID", "space-main")
    monkeypatch.setenv("ASSOCIATION_ID", "assoc-main")
    monkeypatch.setattr(alarm_trigger, "investigate", lambda *a: {"status": "main"})
    assert hook(key, fired(name)) == 200
    assert cases.route_of(arn(name))["caseId"]
    here = {**fired(name, account=MAIN), "account": MAIN}
    out = alarm_trigger.handler(here)
    assert out["status"] == ("main" if name.startswith("symptom") else "ignored")


def test_a_tag_in_the_event_is_used(connected):
    tagged = fired(alarmTags={projects.PROJECT_TAG: APP})
    assert projects.decide_alarm(alarm_trigger.parse_alarm_event(tagged)).repo == APP


def alarm(**more):
    return {**alarm_trigger.parse_alarm_event(fired()), **more}


def test_whose_alarm_it_is_in_this_order(connected, monkeypatch):
    _, agent, _ = connected
    call("POST", "/api/repos", {"name": ORDERS})
    monkeypatch.setattr(projects, "client", lambda name: pytest.fail("AWS was asked"))
    monkeypatch.setattr(alarms, "client", lambda: pytest.fail("CloudWatch was asked"))
    asks = projects.decide_alarm(alarm())
    assert (asks.verdict, asks.code, asks.detail) == ("unknown", "no-project", "This alarm is in Production. Which project is it?")
    call("PUT", f"/api/accounts/{OTHER}", {"repo": APP})
    found = projects.decide_alarm(alarm())
    assert (found.repo, found.how, found.agent["id"]) == (APP, "its AWS account", agent["id"])
    tagged = alarm(tags={projects.PROJECT_TAG: ORDERS})
    assert projects.decide_alarm(tagged).repo == ORDERS
    assert projects.decide_alarm(alarm(tags={projects.IGNORE_TAG: "true"})).code == "tag-ignore"
    assert call("POST", "/api/alarms/decide", {"arn": arn(), "repo": APP})[0] == 200
    assert projects.decide_alarm(tagged).how == "operator"
    assert projects.decide_alarm(alarm(name="TargetTracking-x")).code == "aws-managed"
    assert call("POST", "/api/alarms/decide", {"arn": arn(), "ignore": True})[0] == 200
    assert projects.decide_alarm(tagged).code == "operator-ignore"


def test_an_account_that_is_not_connected_stays_unknown(connected):
    elsewhere = alarm(arn=arn(account=THIRD), account=THIRD)
    assert projects.decide_alarm(elsewhere).code == "other-account"
    assert call("POST", "/api/alarms/decide", {"arn": arn(account=THIRD), "ignore": True})[0] == 400
    connect(THIRD, "Test")
    assert projects.decide_alarm(elsewhere).code == "other-account"  # no signal yet


def test_the_alarms_page_names_the_account(connected):
    _, _, key = connected
    hook(key, fired())
    cases.unplaced(the_case()["sk"], "no-project", detail="This alarm is in Production. Which project is it?")
    needs, = call("GET", "/api/alarms")[1]["needsProject"]
    assert needs["account"] == {"id": OTHER, "name": "Production"} and "Which project is it?" in needs["why"]


class Tasks:
    def __init__(self):
        self.made = []

    def create_backlog_task(self, **request):
        self.made.append(request)
        return {"task": {"taskId": "t-1", "status": "PENDING_TRIAGE", "executionId": "e-1"}}


@pytest.fixture
def tasks(monkeypatch):
    monkeypatch.setenv("AGENT_SPACE_ID", "space-main")
    monkeypatch.setenv("ASSOCIATION_ID", "assoc-main")
    monkeypatch.setenv("ALARM_NAME_PREFIXES", "symptom-")
    monkeypatch.setenv("SERVICENOW_MODE", "off")
    monkeypatch.setenv("CREW_TABLE_NAME", "dev-crew")
    made = Tasks()
    monkeypatch.setattr(alarm_trigger, "client", lambda: made)
    return made


def run_desk():
    cases.db()
    for job in cases.due_jobs():
        if "#start#" in job["sk"]:
            desk.run(job["sk"])


def test_the_main_agent_never_gets_an_alarm_from_there(connected, tasks):
    _, _, key = connected
    hook(key, fired("symptom-orders-5xx"))
    run_desk()
    case = cases.get(cases.route_of(arn("symptom-orders-5xx"))["caseId"])
    assert not tasks.made and case["state"] == "HANDED_OVER" and case["reason"] == "no-project"
    assert "Which project is it?" in case["reasonText"] and "Choose its project" in case["todo"][0]


def test_the_agent_and_the_case_say_what_it_cannot_read(connected, tasks):
    d, agent, key = connected  # noqa: F811
    call("PUT", f"/api/accounts/{OTHER}", {"repo": APP})
    hook(key, fired())
    run_desk()
    task, = tasks.made
    case = the_case()
    assert "The agent cannot read Production yet." in task["description"] and case["state"] == "INVESTIGATING" and case["outside"] is True
    assert any("cannot read Production yet" in line["text"] for line in case["timeline"])
    crew_dev.check_shape("CreateBacklogTask", task)
    link(d, agent)
    look()
    assert cases.restart(case["sk"], "a person") in ("open", "restarted")
    assert accounts.cannot_read(agent["id"], arn()) == ""


# --- fixes wait for a person -----------------------------------------------------------------

def test_no_fix_goes_live_by_itself_when_text_came_from_outside(connected):
    d, agent, _ = connected  # noqa: F811
    without_accounts(d, agent)
    chosen = {"policy": "auto"}
    assert cases.effective_policy(chosen, True, True, "alarm") == "auto"
    assert cases.effective_policy(chosen, True, True, "alarm", outside=True) == "suggest"
    assert cases.effective_policy({"policy": "look"}, True, True, "alarm", outside=True) == "look"
    assert accounts.outside(agent["id"], arn()) and not accounts.outside(agent["id"], arn(account=MAIN))
    for fields in ({"tools": ["svc-1"]}, {"applied": {**get_agent(agent)["applied"], "tools": {"svc-1": {}}}}):
        before = get_agent(agent)
        d["store"].set_fields("AGENT", agent["id"], fields)
        assert accounts.outside(agent["id"], arn(account=MAIN))
        d["store"].put("AGENT", agent["id"], before)
    assert accounts.outside("gone", arn(account=MAIN))


def test_a_row_that_cannot_be_read_counts_as_outside(connected, monkeypatch):
    def broken():
        raise RuntimeError("no table")
    monkeypatch.setattr(accounts, "db", broken)
    assert accounts.outside("a1", arn(account=MAIN))


def test_the_fixer_asks_again_when_it_makes_the_fix(connected, monkeypatch):
    d, agent, _ = connected  # noqa: F811
    monkeypatch.setattr(fixer, "settings", lambda: {"fixes": True, "auto_merge": True})
    without_accounts(d, agent)
    d["store"].set_fields("REPO", APP, {"policy": "auto"})
    case, _ = cases.open_alarm(alarm(arn=arn(account=MAIN), account=MAIN), 60)
    incident = {"repo": APP, "agentId": agent["id"], "alarmArn": arn(account=MAIN), "caseId": case["sk"]}
    assert fixer.policy_of(incident, "alarm") == "auto"
    d["store"].set_fields("AGENT", agent["id"], {"tools": ["svc-1"]})  # added during the investigation
    assert fixer.policy_of(incident, "alarm") == "suggest"
    d["store"].set_fields("AGENT", agent["id"], {"tools": []})
    cases.update(case["sk"], {"outside": True})
    assert fixer.policy_of(incident, "alarm") == "suggest"


def test_the_board_says_when_a_project_waits_for_a_person(connected, monkeypatch):
    d, agent, _ = connected  # noqa: F811
    without_accounts(d, agent)
    monkeypatch.setenv("CODE_FIXES", "true")
    monkeypatch.setenv("CODE_FIX_AUTO_MERGE", "true")
    waits = lambda: next(r for r in call("GET", "/api/board")[1]["repos"] if r["name"] == APP)["waitsForPerson"]  # noqa: E731
    assert waits() is False
    d["store"].set_fields("AGENT", agent["id"], {"tools": ["svc-1"]})
    assert waits() is True


def test_the_disk_fix_stays_in_the_main_account(connected, monkeypatch):
    monkeypatch.setattr(disk_remediation, "settings", lambda: {"prefixes": []})
    monkeypatch.setattr(disk_remediation, "open_case", lambda event: pytest.fail("it went on"))
    disk = {"configuration": {"metrics": [{"metricStat": {"metric": {"name": "disk_used_percent", "dimensions": {"InstanceId": "i-1"}}}}]}}
    assert disk_remediation.handler(fired(**disk)) == {"action": "ignored"}


# --- linking the agents ----------------------------------------------------------------------

def test_the_admins_text_has_exactly_the_links_that_wait(connected):
    d, agent, _ = connected  # noqa: F811
    second = agent_on(ORDERS, "Dot")
    connect(THIRD, "Test", agents=[agent["id"]])  # no signal yet
    text = look()["adminPaste"]
    space = get_agent(agent)["applied"]["agentSpaceId"]
    pairs = re.findall(r"^link '([^']+)' '([^']+)' '([^']+)'$", text, re.M)
    assert [(s, a) for s, a, _ in pairs] == [(space, OTHER)]
    crew_dev.check_shape("AssociateService", {"agentSpaceId": pairs[0][0], "serviceId": "aws", "configuration": json.loads(pairs[0][2])})
    assert call("PUT", f"/api/agents/{second['id']}", {"accounts": [OTHER]})[1]["accounts"] == [{"id": OTHER, "state": "waiting-admin", "problem": "", "chosen": True}]
    assert len(re.findall(r"^link '", look()["adminPaste"], re.M)) == 2
    d["store"].set_fields("AGENT", second["id"], {"applied": {**get_agent(second)["applied"], "agentSpaceId": "space-main"}})
    assert "space-main" not in account_routes.admin_text(d["store"].list("ACCOUNT"), d["store"].list("AGENT"))
    link(d, agent)
    body = look()
    assert body["accounts"][0]["agents"][0]["state"] == "linked" and "link '" + space not in body["adminPaste"]


def test_the_crew_room_never_makes_a_link_to_another_account(connected):
    d, agent, key = connected  # noqa: F811
    look()
    call("PUT", f"/api/agents/{agent['id']}", {"accounts": [OTHER]})
    call("PUT", f"/api/agents/{agent['id']}", {"orders": "Be kind."})
    sent = [kw for name, kw in d["devops"].calls if name in ("associate_service", "update_association")]
    assert sent and not any("sourceAws" in kw["configuration"] for kw in sent)


def test_missing_accounts_stay_and_a_conflict_writes_nothing(connected):
    _, agent, _ = connected
    path = f"/api/agents/{agent['id']}"
    now = get_agent(agent)
    assert call("PUT", path, {"orders": "x"})[1]["accounts"][0]["id"] == OTHER
    assert call("PUT", path, {"accounts": [], "revision": now["revision"] - 1})[0] == 409 and accounts.wanted(get_agent(agent)) == [OTHER]
    assert call("PUT", path, {"accounts": [THIRD]})[0] == 400 and call("PUT", path, {"accounts": "all"})[0] == 400


def test_taking_the_tick_off_removes_only_that_link(connected):
    d, agent, _ = connected  # noqa: F811
    extra = link(d, agent)
    main = get_agent(agent)["applied"]["monitorAssociationId"]
    look()
    assert call("PUT", f"/api/agents/{agent['id']}", {"accounts": []})[1]["accounts"] == []
    assert [kw["associationId"] for name, kw in d["devops"].calls if name == "disassociate_service"] == [extra]
    assert any(a["associationId"] == main for a in d["devops"].associations)


def test_a_link_made_after_the_tick_was_taken_off_is_removed_again(connected):
    d, agent, _ = connected  # noqa: F811
    call("PUT", f"/api/agents/{agent['id']}", {"accounts": []})
    extra = link(d, agent)
    look()
    assert ("disassociate_service", {"agentSpaceId": get_agent(agent)["applied"]["agentSpaceId"], "associationId": extra}) in d["devops"].calls


def test_a_lost_main_link_is_made_again_and_the_account_shows_a_problem(connected):
    d, agent, _ = connected  # noqa: F811
    link(d, agent, replace=True)
    shown = look()["accounts"][0]["agents"][0]
    assert shown["state"] == "failed" and "made that link again" in shown["problem"]
    made = [kw["configuration"] for name, kw in d["devops"].calls if name == "associate_service"]
    assert made == [{"aws": {"assumableRoleArn": "arn:aws:iam::123456789012:role/DevOpsAgentRole-AgentSpace-acme-pilot", "accountId": MAIN, "accountType": "monitor"}}]
    monitor = next(a for a in d["devops"].associations if "aws" in a["configuration"])
    assert get_agent(agent)["applied"]["monitorAssociationId"] == monitor["associationId"]
    # AWS had dropped the other one by then in this story, and Save changes offers the text once more.
    d["devops"].associations = [a for a in d["devops"].associations if "sourceAws" not in a["configuration"]]
    assert look()["accounts"][0]["agents"][0]["state"] == "failed" and look()["adminPaste"] == ""
    call("PUT", f"/api/agents/{agent['id']}", {})
    assert look()["accounts"][0]["agents"][0]["state"] == "waiting-admin" and look()["adminPaste"]


def test_a_link_aws_cannot_use_is_a_problem(connected):
    d, agent, _ = connected  # noqa: F811
    link(d, agent, status="invalid")
    shown = look()["accounts"][0]["agents"][0]
    assert shown["state"] == "failed" and "cannot use the access" in shown["problem"]


def test_when_aws_does_not_answer_the_list_still_comes(connected):
    d, _, _ = connected  # noqa: F811
    d["devops"].fail_on = "list_associations"
    body = look()
    assert body["problem"] == "We could not look just now. Try again." and body["accounts"][0]["agents"][0]["state"] == "waiting-admin"


def test_an_agent_that_could_not_be_unlinked_is_shown_as_not_chosen(connected):
    d, agent, _ = connected  # noqa: F811
    link(d, agent)
    assert look()["accounts"][0]["agents"][0]["chosen"] is True
    d["devops"].fail_on = "disassociate_service"
    status, body, _ = call("PUT", f"/api/accounts/{OTHER}", {"agents": []})
    shown, = body["account"]["agents"]
    assert status == 200 and shown["chosen"] is False and "can still read" in shown["problem"]
    step = next(s for s in call("GET", "/api/setup")[1]["steps"] if s["id"] == "accounts")
    assert step["state"] == "problem" and "can still read" in step["help"]


def test_an_unticked_agent_that_never_had_a_link_is_not_said_to_read_the_account(connected):
    d, agent, _ = connected  # noqa: F811
    applied = {**get_agent(agent)["applied"], "accounts": {OTHER: {"associationId": "", "state": "failed", "problem": agents.REPLACED}}}
    d["store"].set_fields("AGENT", agent["id"], {"applied": applied})
    d["devops"].fail_on = "list_associations"  # so what we stored stays as it is
    assert call("PUT", f"/api/accounts/{OTHER}", {"agents": []})[1]["account"]["agents"] == []


def test_a_save_changes_only_the_ticks_that_were_changed(connected):
    _, pixel, _ = connected
    bolt = agent_on(ORDERS, "Bolt")
    path = f"/api/accounts/{OTHER}"
    readers = lambda: {a["name"] for a in (pixel, bolt) if OTHER in accounts.wanted(get_agent(a))}  # noqa: E731
    call("PUT", f"/api/agents/{bolt['id']}", {"accounts": [OTHER]})  # a colleague, while the form was open
    assert call("PUT", path, {"name": "Live", "was": [pixel["id"]], "agents": [pixel["id"]]})[0] == 200 and readers() == {"Pixel", "Bolt"}
    assert call("PUT", path, {"was": [pixel["id"]], "agents": []})[0] == 200 and readers() == {"Bolt"}
    assert call("PUT", path, {"was": [pixel["id"], bolt["id"]], "agents": [bolt["id"], pixel["id"]]})[0] == 200 and readers() == {"Bolt"}
    assert call("PUT", path, {"was": [], "agents": [pixel["id"]]})[0] == 200 and readers() == {"Pixel", "Bolt"}
    assert call("PUT", path, {"agents": [pixel["id"]]})[0] == 200 and readers() == {"Pixel"}  # without was: exactly these
    for wrong in ("all", [7], None):
        assert call("PUT", path, {"was": wrong, "agents": []})[0] == 400
    assert readers() == {"Pixel"}


# --- removal ---------------------------------------------------------------------------------

def lose_workspace(d, agent, monkeypatch, code="ResourceNotFoundException", gone=True):  # noqa: F811
    """Somebody deleted the Agent Space of this agent in the AWS console."""
    space, listed = get_agent(agent)["applied"]["agentSpaceId"], d["devops"].list_associations

    def list_associations(**kw):
        if kw["agentSpaceId"] == space:
            raise ClientError({"Error": {"Code": code, "Message": ""}}, "ListAssociations")
        return listed(**kw)
    monkeypatch.setattr(d["devops"], "list_associations", list_associations)
    if gone:
        del d["devops"].spaces[space]


@pytest.mark.parametrize("ticked", [True, False])
def test_an_agent_whose_workspace_is_gone_does_not_stop_a_removal(connected, monkeypatch, ticked):
    d, agent, _ = connected  # noqa: F811
    if not ticked:
        without_accounts(d, agent)
    lose_workspace(d, agent, monkeypatch)
    status, body, _ = call("DELETE", f"/api/accounts/{OTHER}")
    assert status == 200 and "delete-stack" in body["paste"] and row() is None


def test_an_agent_whose_workspace_is_gone_says_so(connected, monkeypatch):
    d, agent, _ = connected  # noqa: F811
    link(d, agent)
    look()
    lose_workspace(d, agent, monkeypatch)
    body = look()
    shown, = body["accounts"][0]["agents"]
    assert body["problem"] == "" and shown["state"] == "failed" and shown["problem"] == agents.SPACE_GONE and body["adminPaste"] == ""
    assert get_agent(agent)["applied"]["outsideUntil"] > 0
    monkeypatch.setattr(d["store"], "set_fields", lambda *a, **k: pytest.fail("nothing changed, so nothing is written"))
    assert look()["accounts"][0]["agents"] == [shown]


def test_a_refusal_while_the_workspace_is_there_still_stops_a_removal(connected, monkeypatch):
    d, agent, _ = connected  # noqa: F811
    lose_workspace(d, agent, monkeypatch, code="AccessDeniedException", gone=False)
    status, body, _ = call("DELETE", f"/api/accounts/{OTHER}")
    assert status == 502 and "Pixel can still read it" in body["error"] and look()["problem"]


def test_a_removed_account_loses_its_links_first_then_its_key(connected):
    d, agent, key = connected  # noqa: F811
    hook(key, fired())
    extra = link(d, agent)
    look()
    status, body, _ = call("DELETE", f"/api/accounts/{OTHER}")
    assert status == 200 and body["ok"] and "delete-stack" in body["paste"] and "acme-pilot-crew-account" in body["paste"]
    assert [kw["associationId"] for name, kw in d["devops"].calls if name == "disassociate_service"] == [extra]
    assert row() is None and accounts.wanted(get_agent(agent)) == [] and hook(key, check()) == 401
    assert the_case()["state"] == "NEW"


def test_an_agent_that_cannot_be_unlinked_keeps_the_account_in_the_list(connected):
    d, agent, key = connected  # noqa: F811
    link(d, agent)
    look()
    d["devops"].fail_on = "disassociate_service"
    status, body, _ = call("DELETE", f"/api/accounts/{OTHER}")
    assert status == 502 and "not fully removed" in body["error"] and "Pixel" in body["error"]
    assert row()["state"] == "removing" and hook(key, check()) == 401 and row()["state"] == "removing"
    assert call("POST", f"/api/accounts/{OTHER}/paste", {}, headers=HOST)[0] == 409
    shown, = look()["accounts"][0]["agents"]
    assert shown["state"] == "failed" and "can still read" in shown["problem"]
    d["devops"].fail_on = None
    assert call("DELETE", f"/api/accounts/{OTHER}")[0] == 200 and row() is None
    assert call("DELETE", f"/api/accounts/{OTHER}")[0] == 404


def test_a_removal_waits_a_moment_for_an_agent_that_is_being_looked_at(connected, monkeypatch):
    d, agent, _ = connected  # noqa: F811
    link(d, agent)
    look()
    slept = []

    def sleep(seconds):
        slept.append(seconds)
        d["store"].release("AGENT", agent["id"], "applying")
    monkeypatch.setattr(account_routes.time, "sleep", sleep)
    assert d["store"].claim("AGENT", agent["id"], "applying", d["now_ms"](), 60_000)
    assert call("DELETE", f"/api/accounts/{OTHER}")[0] == 200 and slept
    connect(agents=[agent["id"]])
    monkeypatch.setattr(account_routes, "BUSY_WAIT", 0)
    assert d["store"].claim("AGENT", agent["id"], "applying", d["now_ms"](), 60_000)
    assert call("DELETE", f"/api/accounts/{OTHER}")[0] == 502


# --- the step in Setup -----------------------------------------------------------------------

def test_the_step_is_done_when_a_signal_arrived_and_an_agent_is_linked(d):  # noqa: F811
    def step():
        return next((s["state"], s["help"]) for s in call("GET", "/api/setup")[1]["steps"] if s["id"] == "accounts")
    agent = agent_on()
    assert step()[0] == "todo"
    key = key_in(connect()["paste"])
    assert step() == ("todo", "Run the text in the other account.")
    hook(key, check())
    assert step()[0] == "todo" and "No agent" in step()[1]
    call("PUT", f"/api/agents/{agent['id']}", {"accounts": [OTHER]})
    assert step()[0] == "waiting" and "Waiting for your AWS admin" in step()[1]
    link(d, agent)
    look()
    assert step() == ("done", "")


# --- the texts, run for real in bash ---------------------------------------------------------

@pytest.fixture
def shell(tmp_path):
    """A bash with a pretend aws that notes what it was asked."""
    fake = tmp_path / "bin" / "aws"
    fake.parent.mkdir()
    fake.write_text(f"""#!/usr/bin/env bash
echo "$*" >> '{tmp_path}/calls'
case "$*" in
  "sts "*) cat '{tmp_path}/account';;
  *"describe-stacks"*) cat '{tmp_path}/stack' 2>/dev/null || exit 254;;
  *"list-associations"*) cat '{tmp_path}/links' 2>/dev/null || true;;
  *"cloudformation deploy"*) while [ "$1" != --template-file ]; do shift; done; cp "$2" '{tmp_path}/template';;
  *"associate-service"*) [ -f '{tmp_path}/refuse' ] && {{ echo "AccessDenied" >&2; exit 254; }}; echo '{{}}';;
esac
""")
    fake.chmod(0o755)
    sleep = fake.parent / "sleep"
    sleep.write_text("#!/bin/sh\n")
    sleep.chmod(0o755)

    def run(text, account=OTHER, **files):
        (tmp_path / "account").write_text(account + "\n")
        (tmp_path / "calls").write_text("")
        for name, value in files.items():
            (tmp_path / name).write_text(value)
        done = subprocess.run(["bash"], input=text + "\necho still-open\n", capture_output=True, text=True,
                              env={"PATH": f"{fake.parent}:/usr/bin:/bin", "TMPDIR": str(tmp_path)})
        assert "still-open" in done.stdout  # the window of the person stays open
        return done, (tmp_path / "calls").read_text().splitlines()
    run.dir = tmp_path
    return run


TEXTS = {
    "connect": lambda: account_texts.connect(prefix="acme-pilot", region="eu-north-1", main=MAIN, account=OTHER,
                                             address="https://crew.example.com/hooks/alarms", key="k" * 43),
    "link": lambda: account_texts.link(region="eu-north-1", main=OTHER, pairs=[("space-1", ROLE), ("space-2", ROLE)]),
    "remove": lambda: account_texts.remove(prefix="acme-pilot", region="eu-north-1", account=OTHER),
}


@pytest.mark.parametrize("name", TEXTS)
def test_a_text_in_the_wrong_account_changes_nothing(shell, name):
    done, calls = shell(TEXTS[name](), account=THIRD)
    assert len(calls) == 1 and calls[0].startswith("sts get-caller-identity")
    assert done.stdout.splitlines()[0].startswith("Nothing was changed. This is account 333333333333.")


@pytest.mark.parametrize("name", TEXTS)
def test_a_text_survives_an_interactive_shell(name):
    """An interactive bash replaces "!" and completes at a tab, also inside a here-document."""
    assert "!" not in TEXTS[name]() and "\t" not in TEXTS[name]() and TEXTS[name]().isascii()


def test_the_first_text_makes_the_stack_and_sends_the_signal_three_times(shell):
    done, calls = shell(TEXTS["connect"]())
    assert done.returncode == 0 and not done.stderr, done.stderr
    deploy, = [c for c in calls if c.startswith("cloudformation deploy")]
    assert "--stack-name acme-pilot-crew-account --region eu-north-1" in deploy and "CAPABILITY_NAMED_IAM" in deploy
    assert f"Prefix=acme-pilot MainAccount={MAIN} CrewAddress=https://crew.example.com/hooks/alarms CrewKey={'k' * 43}" in deploy
    assert (shell.dir / "template").read_text() == account_texts.TEMPLATE.read_text()
    sent = [c for c in calls if c.startswith("events put-events")]
    entry = json.loads(re.search(r"--entries (\[.*?\]) --output", sent[0])[1])[0]
    assert len(sent) == 3 and entry == {"Source": "crew-room.check", "DetailType": "Crew room check", "Detail": "{}"}


def test_a_first_try_that_was_rolled_back_is_cleaned_up(shell):
    _, calls = shell(TEXTS["connect"](), stack="ROLLBACK_COMPLETE\n")
    order = [next(i for i, c in enumerate(calls) if word in c) for word in ("delete-stack", "stack-delete-complete", "cloudformation deploy")]
    assert order == sorted(order)
    _, calls = shell(TEXTS["connect"](), stack="UPDATE_COMPLETE\n")
    assert not any("delete-stack" in c for c in calls)


def test_the_admins_text_skips_what_is_linked_and_says_what_failed(shell):
    done, calls = shell(TEXTS["link"]())
    assert len([c for c in calls if "associate-service" in c]) == 2 and "Done." in done.stdout
    done, calls = shell(TEXTS["link"](), links="assoc-9\n")
    assert not any("associate-service" in c for c in calls) and "linked already" in done.stdout
    done, _ = shell(TEXTS["link"](), links="None\n", refuse="")
    assert "Not everything was linked" in done.stdout


@pytest.mark.parametrize("change", [
    {"prefix": "a'; rm -rf ~; '"}, {"region": "eu-north-1$(id)"}, {"main": "123"}, {"account": "1" * 11 + "'"}, {"key": "k" * 42 + "'"},
    {"key": "k" * 43 + "\n"}, {"address": "https://crew.example.com/'/hooks/alarms"}, {"address": "http://crew.example.com/hooks/alarms"}])
def test_nothing_can_break_out_of_a_text(change):
    good = {"prefix": "acme-pilot", "region": "eu-north-1", "main": MAIN, "account": OTHER, "address": "https://crew.example.com/hooks/alarms", "key": "k" * 43}
    with pytest.raises(ValueError):
        account_texts.connect(**{**good, **change})
    for pairs in ([("space'", ROLE)], [("space-1", ROLE + "'")]):
        with pytest.raises(ValueError):
            account_texts.link(region="eu-north-1", main=MAIN, pairs=pairs)


# --- the template ----------------------------------------------------------------------------

def small_yaml(text):
    """Only what the template uses: there is no YAML library here, and none is worth adding for one file."""
    lines = [(len(x) - len(x.lstrip()), x.strip()) for x in text.splitlines() if x.strip() and not x.strip().startswith("#")]

    def flow(value):
        words = re.findall(r'"[^"]*"|[{}\[\],]|:(?=\s)|[^\s{}\[\],"]+?(?=:\s|[\s{}\[\],]|$)', value)
        if value[:1] not in "{[":
            return json.loads(value) if value[:1] == '"' else {"true": True, "false": False}.get(value, int(value) if value.isdigit() else value)
        return json.loads("".join(w if w in "{}[],:" or w[0] == '"' else json.dumps(flow(w)) for w in words))

    def block(indent):
        out = [] if lines[0][1].startswith("- ") else {}
        while lines and lines[0][0] == indent:
            here = lines.pop(0)[1]
            if isinstance(out, list):
                assert here.startswith("- "), here
                here = here[2:]
                if re.match(r"[\w-]+: ", here) and here[0] not in '{["':
                    lines.insert(0, (indent + 2, here))
                    out.append(block(indent + 2))
                else:
                    out.append(flow(here))
                continue
            key, value = re.fullmatch(r'("[^"]+"|[\w-]+):(?: (.*))?', here).groups()
            if value == ">-":
                value = '""'
                while lines[0][0] > indent:
                    lines.pop(0)
            assert flow(key) not in out, key
            out[flow(key)] = flow(value) if value else block(lines[0][0])
        return out
    found = block(0)
    assert not lines
    return found


def test_the_template_gives_no_more_than_it_should():
    text = account_texts.TEMPLATE.read_text()
    assert len(text) < 51_200  # what CloudFormation takes without a bucket
    found = small_yaml(text)
    parts, params = found["Resources"], found["Parameters"]
    assert params["CrewKey"]["NoEcho"] is True and not re.search(r"[0-9]{12}\b", text)
    role = parts["AgentRole"]["Properties"]
    assert role["RoleName"] == {"Fn::Sub": "DevOpsAgentRole-CrewAccount-${Prefix}"}
    assert "DevOpsAgentRole-SecondaryAccount-" in (ROOT / "terraform/modules/secondary-account-role/main.tf").read_text()
    trust, = role["AssumeRolePolicyDocument"]["Statement"]
    assert trust["Principal"] == {"Service": "aidevops.amazonaws.com"} and trust["Action"] == "sts:AssumeRole"
    assert trust["Condition"] == {
        "StringEquals": {"aws:SourceAccount": {"Ref": "MainAccount"}},
        "ArnLike": {"aws:SourceArn": {"Fn::Sub": "arn:${AWS::Partition}:aidevops:${AWS::Region}:${MainAccount}:agentspace/*"}}}
    deny = next(s for s in role["Policies"][0]["PolicyDocument"]["Statement"] if s["Effect"] == "Deny")
    boundary = (ROOT / "terraform/bootstrap/main.tf").read_text().split('sid    = "DenySecretsAndStoredData"')[1].split("]")[0]
    assert set(deny["Action"]) == set(re.findall(r'"([\w-]+:[\w*]+)"', boundary)) and deny["Resource"] == "*"
    send, = parts["SendRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
    assert send["Action"] == "events:InvokeApiDestination" and send["Resource"] == {"Fn::GetAtt": ["Destination", "Arn"]}
    assert set(parts["AlarmRule"]["Properties"]["EventPattern"]["detail-type"]) == {alarm_trigger.STATE_CHANGE, alarm_trigger.CONTRIBUTOR_CHANGE}
    assert parts["Connection"]["Properties"]["AuthParameters"]["ApiKeyAuthParameters"] == {"ApiKeyName": "x-crew-key", "ApiKeyValue": {"Ref": "CrewKey"}}
    for rule in ("AlarmRule", "CheckRule"):
        target, = parts[rule]["Properties"]["Targets"]
        assert target["RetryPolicy"]["MaximumEventAgeInSeconds"] == 3600 and target["DeadLetterConfig"]
    assert parts["Missed"]["Properties"]["MessageRetentionPeriod"] == 14 * 86400


def test_the_guide_has_every_button_and_the_words_of_the_page():
    web = ROOT / "src/devops_agent_lambdas/crew/web"
    assert 'export const TEXT_FOR_THEM = "Copy the text for them";' in (web / "path.js").read_text()
    page = (web / "accounts.js").read_text().replace("TEXT_FOR_THEM)", '"Copy the text for them")')
    guide = (ROOT / "docs/START-HERE.md").read_text().split("### 12.4 More AWS accounts")[1].split("## Part 13")[0]
    for name in ("Connect an account", "Add another", "Next", "Copy", "Ask me each time", "Look again", "Copy the text for them", "Show the text again",
                 "Check", "Change", "New key", "Remove", "Remove the account", "Try again", "Done", "Finish later", "Alarms reach us"):
        assert f'"{name}"' in page, name
        assert name == "Try again" or f"**{name}**" in " ".join(guide.split()), name
    assert "One more paste, in your main account." in page and "One more paste, in your main account." in guide
    assert not re.search(r"[0-9]{12}", guide)


def test_an_agent_that_reads_another_account_waits_for_a_person_with_its_fixes(d, monkeypatch):  # noqa: F811
    monkeypatch.setenv("CODE_FIXES", "true")
    monkeypatch.setenv("CODE_FIX_AUTO_MERGE", "true")
    monkeypatch.setattr(accounts, "db", lambda: d["store"])
    agent, mine = agent_on(), arn(account=MAIN)
    waits = lambda: next(r for r in call("GET", "/api/board")[1]["repos"] if r["name"] == APP)["waitsForPerson"]  # noqa: E731
    assert not accounts.outside(agent["id"], mine) and waits() is False
    key = key_in(connect(agents=[agent["id"]])["paste"])
    assert accounts.outside(agent["id"], mine) and waits() is True  # the admin may link it at any moment
    hook(key, check())
    link(d, agent)
    look()
    assert accounts.outside(agent["id"], mine)
    before = int(cases.time.time())
    assert call("DELETE", f"/api/accounts/{OTHER}")[0] == 200
    assert not accounts.outside(agent["id"], mine) and waits() is False
    # An investigation from before may have read it. One that starts later did not.
    assert accounts.outside(agent["id"], mine, since=before) and not accounts.outside(agent["id"], mine, since=before + 3600)


def test_looking_does_not_hold_an_agent_whose_links_are_as_stored(connected, monkeypatch):
    d, agent, _ = connected  # noqa: F811
    link(d, agent)
    assert look()["accounts"][0]["agents"][0]["state"] == "linked"
    held = []
    claim = d["store"].claim
    monkeypatch.setattr(d["store"], "claim", lambda *a: held.append(a) or claim(*a))
    assert look()["problem"] == "" and not held
    d["devops"].associations = [a for a in d["devops"].associations if "sourceAws" not in a["configuration"]]
    assert look()["accounts"][0]["agents"][0]["state"] == "waiting-admin" and held  # only what changed is stored


def test_an_agent_that_was_never_started_can_be_ticked_and_stays_so(d):  # noqa: F811
    call("POST", "/api/repos", {"name": APP})
    draft = call("POST", "/api/agents", {"name": "Draft", "repos": [APP]})[1]
    started = agent_on(ORDERS, "Pixel")
    connect(agents=[started["id"]])
    d["devops"].calls.clear()
    status, body, _ = call("PUT", f"/api/accounts/{OTHER}", {"agents": [draft["id"]], "revisions": {draft["id"]: get_agent(draft)["revision"]}})
    assert status == 200 and [(a["name"], a["started"]) for a in body["account"]["agents"]] == [("Draft", False)]
    assert not (get_agent(draft).get("applied") or {}).get("agentSpaceId") and not [n for n, _ in d["devops"].calls if n == "create_agent_space"]
    assert accounts.wanted(get_agent(started)) == []
    assert call("PUT", f"/api/accounts/{OTHER}", {"agents": ["nobody"]})[0] == 400
    assert call("PUT", f"/api/accounts/{OTHER}", {"agents": [], "revisions": {draft["id"]: -1}})[0] == 409
    assert accounts.wanted(get_agent(draft)) == [OTHER]


def test_unticking_under_change_takes_the_link_away(connected):
    d, agent, _ = connected  # noqa: F811
    extra = link(d, agent)
    look()
    status, body, _ = call("PUT", f"/api/accounts/{OTHER}", {"agents": []})
    assert status == 200 and body["account"]["agents"] == []
    assert [kw["associationId"] for name, kw in d["devops"].calls if name == "disassociate_service"] == [extra]


def test_the_clean_up_text_stays_until_somebody_ran_it(d):  # noqa: F811
    connect()
    paste = call("DELETE", f"/api/accounts/{OTHER}")[1]["paste"]
    assert look()["removed"] == [{"id": OTHER, "name": "Production", "paste": paste}]
    assert call("DELETE", f"/api/accounts/{OTHER}/removed")[0] == 200 and look()["removed"] == []
    connect()
    call("DELETE", f"/api/accounts/{OTHER}")
    connect()
    assert look()["removed"] == []  # connected again: deleting the stack now would cut it off
    call("DELETE", f"/api/accounts/{OTHER}")
    d["store"].set_fields("ACCOUNT-GONE", OTHER, {"expires_at": 1})
    assert look()["removed"] == []


def test_a_removed_project_no_longer_owns_the_alarms_of_an_account(d):  # noqa: F811
    call("POST", "/api/repos", {"name": APP})
    connect(repo=APP)
    assert call("DELETE", f"/api/repos/{APP}")[0] == 200
    assert row()["repo"] == ""
    d["store"].set_fields("ACCOUNT", OTHER, {"repo": APP})  # from before this was cleaned up
    assert call("PUT", f"/api/accounts/{OTHER}", {"name": "Live", "repo": APP})[0] == 200 and row()["name"] == "Live"
    assert call("PUT", f"/api/accounts/{OTHER}", {"repo": "another-one"})[0] == 400
