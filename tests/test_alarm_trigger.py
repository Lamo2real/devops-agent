"""alarm_trigger tests. botocore's Stubber validates every request against the
real devops-agent API model, so a wrong parameter name or type fails here."""

from datetime import datetime, timedelta, timezone

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.stub import ANY, Stubber

from devops_agent_lambdas import alarm_trigger as at, alarms, cases
from memory_db import Crash, db  # noqa: F401 - the db fixture

ALARM_ARN = "arn:aws:cloudwatch:eu-north-1:123456789012:alarm:symptom-orders-5xx"


@pytest.fixture(autouse=True)
def lambda_env(monkeypatch):
    monkeypatch.setenv("AGENT_SPACE_ID", "space-1")
    monkeypatch.setenv("ASSOCIATION_ID", "assoc-1")
    monkeypatch.setenv("INVESTIGATION_PRIORITY", "HIGH")
    monkeypatch.setenv("DEDUP_WINDOW_MINUTES", "60")
    monkeypatch.setenv("ALARM_NAME_PREFIXES", "symptom-,sym2-")
    for name in ("CREW_TABLE_NAME", "OWN_ALARM_PREFIX", "NAME_PREFIX", "CODE_FIXES_ENABLED"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def stub(monkeypatch):
    client = boto3.client("devops-agent", region_name="eu-north-1")
    monkeypatch.setattr(at, "_CLIENT", client)
    with Stubber(client) as s:
        yield s
        s.assert_no_pending_responses()


def event(name="symptom-orders-5xx", state="ALARM", **detail):
    return {
        "version": "0",
        "id": "e-1",
        "detail-type": "CloudWatch Alarm State Change",
        "source": "aws.cloudwatch",
        "account": "123456789012",
        "time": "2026-11-25T10:00:00Z",
        "region": "eu-north-1",
        "resources": [f"arn:aws:cloudwatch:eu-north-1:123456789012:alarm:{name}"],
        "detail": {
            "alarmName": name,
            "state": {"value": state, "reason": "Threshold Crossed: 3 datapoints", "timestamp": "2026-11-25T10:00:00.000+0000"},
            "previousState": {"value": "OK"},
            "configuration": {
                "description": "5xx on the orders ALB",
                "metrics": [{
                    "id": "m1",
                    "metricStat": {
                        "metric": {"namespace": "AWS/ApplicationELB", "name": "HTTPCode_Target_5XX_Count",
                                   "dimensions": {"LoadBalancer": "app/orders/abc"}},
                        "period": 60, "stat": "Sum",
                    },
                    "returnData": True,
                }],
            },
            **detail,
        },
    }


def task(task_id="t-1", status="PENDING_START", ref=None):
    now = datetime(2026, 11, 25, 10, 0, tzinfo=timezone.utc)
    return {
        "agentSpaceId": "space-1", "taskId": task_id, "title": "x", "taskType": "INVESTIGATION",
        "priority": "HIGH", "status": status, "createdAt": now, "updatedAt": now, "version": 1,
        "reference": {"system": "CloudWatch", "referenceId": ref or at.reference_id(ALARM_ARN),
                      "referenceUrl": "https://x", "associationId": "assoc-1"},
    }


def expect_list(stub, tasks, next_token=None, expected_extra=None):
    params = {"agentSpaceId": "space-1", "filter": ANY, "limit": 100, "sortField": "CREATED_AT", "order": "DESC"}
    params.update(expected_extra or {})
    response = {"tasks": tasks}
    if next_token:
        response["nextToken"] = next_token
    stub.add_response("list_backlog_tasks", response, params)


def test_creates_investigation_with_full_context(stub):
    expect_list(stub, [])
    stub.add_response("create_backlog_task", {"task": task()}, {
        "agentSpaceId": "space-1", "taskType": "INVESTIGATION", "priority": "HIGH",
        "title": "CloudWatch alarm symptom-orders-5xx is in ALARM",
        "description": ANY, "reference": ANY, "clientToken": ANY,
    })
    result = at.handler(event())
    assert result == {"status": "created", "alarm": "symptom-orders-5xx", "taskId": "t-1"}


def test_request_contents():
    alarm = at.parse_alarm_event(event())
    req = at.build_task(alarm, at._settings())
    assert req["reference"]["referenceId"] == at.reference_id(ALARM_ARN)
    assert len(req["reference"]["referenceId"]) <= 128
    assert req["reference"]["associationId"] == "assoc-1"
    assert req["reference"]["referenceUrl"].endswith("#alarmsV2:alarm/symptom-orders-5xx")
    assert "AWS/ApplicationELB/HTTPCode_Target_5XX_Count" in req["description"]
    assert "5xx on the orders ALB" in req["description"]
    assert "do not change resources" in req["description"]
    assert len(req["clientToken"]) == 64


def test_retry_of_same_event_reuses_client_token():
    a = at.build_task(at.parse_alarm_event(event()), at._settings())
    b = at.build_task(at.parse_alarm_event(event()), at._settings())
    assert a["clientToken"] == b["clientToken"]
    later = event()
    later["detail"]["state"]["timestamp"] = "2026-11-25T11:00:00.000+0000"
    assert at.build_task(at.parse_alarm_event(later), at._settings())["clientToken"] != a["clientToken"]


@pytest.mark.parametrize("status", ["IN_PROGRESS", "WAITING", "PENDING_TRIAGE", "SOME_NEW_STATUS"])
def test_open_investigation_for_same_alarm_is_not_duplicated(stub, status):
    expect_list(stub, [task(ref="cw-alarm-other"), task("t-9", status)])
    assert at.handler(event()) == {"status": "duplicate", "alarm": "symptom-orders-5xx", "taskId": "t-9"}


def test_finished_investigation_does_not_block_new_one(stub):
    expect_list(stub, [task("t-old", "COMPLETED")])
    stub.add_response("create_backlog_task", {"task": task("t-2")}, None)
    assert at.handler(event())["status"] == "created"


def test_dedup_paginates(stub):
    expect_list(stub, [task(ref="cw-alarm-other")], next_token="n1")
    expect_list(stub, [task("t-7", "PENDING_TRIAGE")], expected_extra={"nextToken": "n1"})
    assert at.handler(event())["taskId"] == "t-7"


def test_dedup_failure_fails_open(stub):
    stub.add_client_error("list_backlog_tasks", "AccessDeniedException", http_status_code=403)
    stub.add_response("create_backlog_task", {"task": task("t-3")}, None)
    assert at.handler(event())["status"] == "created"


def test_create_failure_raises_so_lambda_retries(stub):
    expect_list(stub, [])
    stub.add_client_error("create_backlog_task", "ValidationException", http_status_code=400)
    with pytest.raises(Exception):
        at.handler(event())


@pytest.mark.parametrize("evt", [
    event(state="OK"),
    event(state="INSUFFICIENT_DATA"),
    {**event(), "detail-type": "Something else"},
])
def test_irrelevant_events_are_ignored(evt):
    assert at.handler(evt)["status"] == "ignored"


def test_alarm_outside_prefixes_is_ignored():
    assert at.handler(event(name="cpu-high"))["status"] == "ignored"


def test_long_names_are_truncated_to_api_limits():
    long_name = "symptom-" + "x" * 500
    req = at.build_task(at.parse_alarm_event(event(name=long_name)), at._settings())
    assert len(req["title"]) <= 400
    assert len(req["reference"]["title"]) <= 512
    assert len(req["description"]) <= 10000


def test_event_without_resources_builds_arn():
    evt = event()
    evt["resources"] = []
    assert at.parse_alarm_event(evt)["arn"] == ALARM_ARN


def test_find_open_task_uses_window(stub):
    now = datetime(2026, 11, 25, 12, 0, tzinfo=timezone.utc)
    stub.add_response("list_backlog_tasks", {"tasks": []}, {
        "agentSpaceId": "space-1",
        "filter": {"createdAfter": datetime(2026, 11, 25, 11, 30, tzinfo=timezone.utc), "taskType": ["INVESTIGATION"]},
        "limit": 100, "sortField": "CREATED_AT", "order": "DESC",
    })
    assert at.find_open_task("space-1", "r", 30, now=now) is None


# --- linked investigations ------------------------------------------------------------------

@pytest.mark.parametrize("primary,status", [("IN_PROGRESS", "duplicate"), ("COMPLETED", "created")])
def test_a_linked_investigation_is_open_only_while_its_primary_is(stub, primary, status):
    expect_list(stub, [{**task("t-9", "LINKED"), "primaryTaskId": "t-0"}])
    stub.add_response("get_backlog_task", {"task": task("t-0", primary)}, {"agentSpaceId": "space-1", "taskId": "t-0"})
    if status == "created":
        stub.add_response("create_backlog_task", {"task": task("t-10")}, None)
    assert at.handler(event())["status"] == status


# --- what the event says: the samples are those of the AWS documentation ---------------------------
# https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/cloudwatch-and-eventbridge.html

CHILD = "arn:aws:cloudwatch:eu-north-1:123456789012:alarm:ServerCpuTooHigh"
MUTED = {"mutedByArn": "arn:aws:cloudwatch:eu-north-1:123456789012:alarm-mute-rule:testMute",
         "muteWindowStart": "2026-01-01T10:00:00.000+0000", "muteWindowEnd": "2026-01-01T12:00:00.000+0000"}


def composite_event(name="ServiceAggregatedAlarm", **state):
    evt = event(name, configuration={
        "alarmRule": "ALARM(ServerCpuTooHigh) OR ALARM(TotalNetworkTrafficTooHigh)",
        "actionsSuppressor": "ServiceMaintenanceAlarm", "actionsSuppressorWaitPeriod": 120})
    evt["detail"]["state"] = {
        "value": "ALARM", "reason": f"{CHILD} transitioned to ALARM at Friday 22 July, 2022 15:57:45 UTC",
        "reasonData": '{"triggeringAlarms":[{"arn":"%s","state":{"value":"ALARM","timestamp":"2022-07-22T15:57:45.394+0000"}}]}' % CHILD,
        "timestamp": "2022-07-22T15:57:45.394+0000", **state}
    return evt


def log_event(name="HighErrorRate"):
    return event(name, configuration={
        "logGroupIdentifiers": ["/aws/lambda/my-function"], "queryString": "fields @timestamp, @message",
        "aggregationExpression": "count(*)", "threshold": 10.0, "description": "Alarm when error count exceeds threshold"})


def contributor_event(table="orders", **detail):
    """One table of a Metrics Insights alarm over many: AWS sends no previousState with it."""
    evt = event("tables", **{"alarmContributor": {"id": f"id-{table}", "attributes": {"TableName": table}}, **detail})
    evt["detail-type"] = "CloudWatch Alarm Contributor State Change"
    evt["detail"].pop("previousState")
    evt["detail"]["configuration"]["metrics"] = [
        {"id": "m1", "expression": 'SELECT AVG(x) FROM "AWS/DynamoDB" GROUP BY TableName', "returnData": True, "period": 60}]
    return evt


def test_one_table_of_an_alarm_over_many():
    alarm = at.parse_alarm_event(contributor_event())
    assert alarm["contributor"] == {"id": "id-orders", "attributes": {"TableName": "orders"}} and alarm["previous"] == "UNKNOWN"
    assert at.parse_alarm_event(contributor_event(state={"value": "OK"})) is None
    assert "contributor" not in at.parse_alarm_event(event())


@pytest.mark.parametrize("given", [None, {}, {"id": "x"}, {"id": "x", "attributes": None}])
def test_a_contributor_without_attributes_is_still_an_alarm(given):
    alarm = at.parse_alarm_event(contributor_event(alarmContributor=given))
    assert alarm["name"] == "tables" and alarm["contributor"] == {"id": (given or {}).get("id", ""), "attributes": {}}


def test_a_metric_alarm_with_its_tags():
    evt = event(alarmTags={"Environment": "prod", "devops-agent-repo": "orders-service"}, alarmTagsStatus="SUCCESS")
    alarm = at.parse_alarm_event(evt)
    assert alarm["tags"] == {"Environment": "prod", "devops-agent-repo": "orders-service"}
    assert (alarm["alarmRule"], alarm["triggeringAlarms"], alarm["logGroups"], alarm["holdUntil"]) == ("", [], [], 0)


def test_a_composite_alarm_names_its_rule_and_what_set_it_off():
    alarm = at.parse_alarm_event(composite_event())
    assert alarm["triggeringAlarms"] == [CHILD] and alarm["alarmRule"].startswith("ALARM(ServerCpuTooHigh)")
    assert alarm["metrics"] == [] and alarm["description"] == ""


def test_a_log_alarm_names_its_log_groups():
    alarm = at.parse_alarm_event(log_event())
    assert alarm["logGroups"] == ["/aws/lambda/my-function"] and alarm["metrics"] == [] and alarm["alarmRule"] == ""


@pytest.mark.parametrize("data", ["", "not json", "[]", "null", '{"triggeringAlarms": null}', '{"triggeringAlarms": ["x"]}',
                                  '{"version":"1.0","threshold":50.0}', None])
def test_reason_data_that_names_no_alarms(data):
    assert at.parse_alarm_event(composite_event(reasonData=data))["triggeringAlarms"] == []


@pytest.mark.parametrize("change,wait", [
    ({}, 0),
    ({"muteDetail": MUTED}, 2 * 3600 + 180),                       # 3 minutes after the mute window
    ({"muteDetail": {**MUTED, "muteWindowEnd": "?"}}, 300),
])
def test_a_muted_alarm_waits(monkeypatch, change, wait):
    now = alarms.epoch(MUTED["muteWindowStart"])
    monkeypatch.setattr(alarms.time, "time", lambda: now)
    assert at.parse_alarm_event(event(**change))["holdUntil"] == (now + wait if wait else 0)


def test_a_suppressed_composite_alarm_waits_five_minutes(monkeypatch):
    monkeypatch.setattr(alarms.time, "time", lambda: 1_796_985_600)
    evt = composite_event(actionsSuppressedBy="WaitPeriod", actionsSuppressedReason="Actions suppressed by WaitPeriod")
    assert at.parse_alarm_event(evt)["holdUntil"] == 1_796_985_600 + 300


def test_an_event_without_a_name_is_loud():
    evt = event()
    evt["detail"].pop("alarmName")
    with pytest.raises(ValueError):
        at.parse_alarm_event(evt)


# --- the crew room is on: every alarm is stored, and nothing else happens here ----------------------

@pytest.fixture
def crew(monkeypatch, db):  # noqa: F811
    """No AWS client works here: with the crew room on this Lambda only writes to the table."""
    def no_aws(*a, **k):
        raise AssertionError("the alarm Lambda called AWS")
    monkeypatch.setattr(at, "client", no_aws)
    monkeypatch.setattr(alarms, "client", no_aws)
    monkeypatch.setattr(at.projects, "client", no_aws)
    monkeypatch.setattr(cases, "_pause_between", lambda turn: None)
    monkeypatch.setenv("CREW_TABLE_NAME", "acme-pilot-crew")
    monkeypatch.setenv("NAME_PREFIX", "acme-pilot")
    monkeypatch.setenv("OWN_ALARM_PREFIX", "symptom-acme-pilot-")
    return db


def described(name, text):
    evt = event(name)
    evt["detail"]["configuration"]["description"] = text
    return evt


@pytest.mark.parametrize("evt,why", [
    (event(), ""),                                                 # a symptom alarm
    (event("no-prefix-at-all"), ""),                               # any other alarm too
    (composite_event(), ""),
    (contributor_event(), ""),                                     # one table of an alarm over many
    (log_event(), ""),
    (event("orders", muteDetail=MUTED), ""),
    (event("AutoScaling-of-our-shop-fails"), ""),                  # a customer's own name, not one AWS made
    (event("acme-pilotfish-cpu"), ""),                             # not ours: the prefix ends with a dash
    (event("acme-pilot-alarm-trigger-errors"), "internal"),
    (event("acme-pilot-errors", alarmTags={"devops-agent-repo": "orders-service"}), "internal"),
    (event("TargetTracking-table/orders-AlarmHigh-1a2b"), "aws-managed"),
    (event("AWSApplicationAutoScaling-orders"), "aws-managed"),
    (described("cpu", "DO NOT EDIT OR DELETE. For TargetTrackingScaling policy x"), "aws-managed"),
])
def test_every_alarm_leaves_a_case_or_a_line_in_the_crew_room(crew, evt, why):
    out = at.handler(evt)
    row = cases.route_of(evt["resources"][0])
    assert row["ignoredWhy"] == why and row["firedCount"] == 1
    if why:
        assert out == {"status": "ignored", "alarm": evt["detail"]["alarmName"], "why": why}
        assert not crew.all("CASE") and not crew.jobs()
    else:
        assert out == {"status": "new", "alarm": evt["detail"]["alarmName"], "caseId": row["caseId"]}
        assert cases.get(row["caseId"])["state"] == "NEW" and [j["kind"] for j in crew.jobs()] == ["start"]


def test_the_case_keeps_what_the_desk_needs_to_find_the_project(crew):
    kept = cases.get(at.handler(composite_event())["caseId"])["alarm"]
    assert kept["triggeringAlarms"] == [CHILD] and kept["alarmRule"]
    assert cases.get(at.handler(log_event())["caseId"])["alarm"]["logGroups"] == ["/aws/lambda/my-function"]


def test_the_case_keeps_which_table_it_is(crew):
    assert cases.get(at.handler(contributor_event())["caseId"])["alarm"]["contributor"]["attributes"] == {"TableName": "orders"}


def test_a_muted_alarm_starts_only_after_its_mute_window(crew):
    end = datetime.now(timezone.utc) + timedelta(hours=2)
    at.handler(event(muteDetail={**MUTED, "muteWindowEnd": end.strftime("%Y-%m-%dT%H:%M:%S.000+0000")}))
    assert crew.jobs()[0]["dueAt"] == int(end.timestamp()) + 180


def test_an_alarm_a_person_ignores_gets_no_case_until_that_is_undone(crew):
    cases.decide(ALARM_ARN, "ops", ignore=True)
    assert at.handler(event())["why"] == "operator-ignore" and not crew.all("CASE")
    cases.decide(ALARM_ARN, "ops", undo=True)
    evt = event()
    evt["detail"]["state"]["timestamp"] = "2026-11-25T10:20:00.000+0000"
    assert at.handler(evt)["status"] == "new"


def test_a_persons_choice_of_project_still_makes_a_case(crew):
    cases.decide(ALARM_ARN, "ops", repo="orders-service")
    assert at.handler(event())["status"] == "new"


def test_the_same_event_again_and_a_flapping_alarm_make_one_case(crew):
    first = at.handler(event())
    assert at.handler(event()) == {**first, "status": "resumed"}
    later = event()
    later["detail"]["state"]["timestamp"] = "2026-11-25T10:20:00.000+0000"
    assert at.handler(later) == {**first, "status": "repeat"}
    assert cases.get(first["caseId"])["firedCount"] == 2 and len(crew.jobs()) == 1


@pytest.mark.parametrize("writes", [0, 1])
def test_a_crash_while_storing_is_repaired_by_the_retry(crew, writes):
    crew.crash_after = writes
    with pytest.raises(Crash):
        at.handler(event())
    assert at.handler(event())["status"] == ("resumed" if writes else "new")
    assert len(crew.all("CASE")) == 1 and len(crew.jobs()) == 1


@pytest.mark.parametrize("broken", ["get", "transact"])
@pytest.mark.parametrize("name", ["symptom-orders-5xx", "acme-pilot-errors"])
def test_a_table_that_does_not_answer_is_raised_so_that_lambda_tries_again(crew, monkeypatch, broken, name):
    def down(*a, **k):
        raise ClientError({"Error": {"Code": "ProvisionedThroughputExceededException", "Message": ""}}, "GetItem")
    monkeypatch.setattr(crew, broken, down)
    with pytest.raises(ClientError):
        at.handler(event(name))


def test_an_alarm_that_is_ok_makes_no_case(crew):
    assert at.handler(event(state="OK"))["status"] == "ignored" and not crew.items


def test_this_stacks_own_alarm_stays_with_the_main_space(crew, stub, monkeypatch):
    monkeypatch.setattr(at, "client", lambda: at._CLIENT)
    expect_list(stub, [])
    stub.add_response("create_backlog_task", {"task": task()}, None)
    assert at.handler(event("symptom-acme-pilot-smoke-test"))["status"] == "created" and not crew.items
    evt = event("symptom-acme-pilot-smoke-test")
    evt["detail-type"] = "CloudWatch Alarm Contributor State Change"
    assert at.handler(evt) == {"status": "ignored"} and not crew.items


def test_without_the_crew_room_nothing_is_stored(stub, db):  # noqa: F811
    assert at.handler(event("other-alarm"))["status"] == "ignored"
    evt = event()
    evt["detail-type"] = "CloudWatch Alarm Contributor State Change"
    assert at.handler(evt) == {"status": "ignored"}
    expect_list(stub, [])
    stub.add_response("create_backlog_task", {"task": task()}, None)
    assert at.handler(composite_event("symptom-orders"))["status"] == "created" and not db.items


# --- the task of a case ------------------------------------------------------------------------------

REF = "20261125T100000Z-a-0123456789ab/2"
PROJECT = {"repo": "orders-service", "how": "resource tag", "agent": {"name": "Pixel"}}


def test_the_task_tells_the_agent_its_repository():
    request = at.build_task(at.parse_alarm_event(event()), {**at._settings(), "agent_space_id": "space-pixel"}, PROJECT)
    assert "**orders-service** (resource tag)" in request["description"] and request["agentSpaceId"] == "space-pixel"


def test_with_code_fixes_the_agent_is_asked_for_the_exact_change(monkeypatch):
    alarm = at.parse_alarm_event(event())
    monkeypatch.setenv("CODE_FIXES_ENABLED", "true")
    assert "file, current value, new value" in at.build_task(alarm, at._settings(), PROJECT)["description"]
    assert "file, current value, new value" not in at.build_task(alarm, at._settings())["description"]


@pytest.mark.parametrize("project", [None, PROJECT])
def test_the_task_of_a_case_can_be_traced_both_ways(project):
    alarm = at.parse_alarm_event(event())
    request = at.build_task(alarm, at._settings(), project, REF)
    assert cases.parse_ref(request["description"]) == (REF.split("/")[0], 2)
    assert request["clientToken"] == at.build_task(alarm, at._settings(), project, REF)["clientToken"]
    other = at.build_task(alarm, at._settings(), project, REF[:-1] + "3")
    assert len(request["clientToken"]) == 64 and other["clientToken"] != request["clientToken"]
    assert request["reference"]["referenceId"] == at.reference_id(ALARM_ARN)


def test_the_task_of_a_case_says_what_a_composite_or_log_alarm_looks_at():
    text = at.build_task(at.parse_alarm_event(composite_event()), at._settings(), None, REF)["description"]
    assert "Alarm rule: ALARM(ServerCpuTooHigh)" in text and f"Set off by: {CHILD}" in text
    text = at.build_task(at.parse_alarm_event(log_event()), at._settings(), None, REF)["description"]
    assert "Log group: /aws/lambda/my-function" in text


def test_the_task_of_a_case_says_which_table_it_is():
    alarm = at.parse_alarm_event(contributor_event())
    text = at.build_task(alarm, at._settings(), None, REF)["description"]
    assert text.count("Part that is in ALARM: TableName=orders") == 1
    more = [alarm["contributor"], *({"id": str(n), "attributes": {"path": f"a\nCase: x{n} " + "y" * 500}} for n in range(20))]
    lines = at.build_task({**alarm, "contributors": more}, at._settings(), None, REF)["description"].split("\n")
    parts = [line for line in lines if line.startswith("Part that is in ALARM:")]
    assert len(parts) == 10 and parts[0].endswith("TableName=orders") and max(map(len, parts)) < 350
    assert [line for line in lines if line.startswith("Case:")] == [f"Case: {REF}"]


def test_without_a_case_the_task_is_as_before():
    text = at.build_task(at.parse_alarm_event(composite_event("symptom-x")), at._settings())["description"]
    assert text.startswith("The symptom alarm **symptom-x** changed") and "Alarm rule" not in text


def expect_find(stub, tasks, token="", more=""):
    params = {"agentSpaceId": "space-1", "sortField": "CREATED_AT", "order": "DESC", **({"nextToken": token} if token else {}),
              "filter": {"createdAfter": datetime(2026, 11, 25, 9, 59, 59, tzinfo=timezone.utc), "taskType": ["INVESTIGATION"]}}
    stub.add_response("list_backlog_tasks", {"tasks": tasks, **({"nextToken": more} if more else {})}, params)


SINCE = datetime(2026, 11, 25, 10, 0, tzinfo=timezone.utc).timestamp()


@pytest.mark.parametrize("status", ["PENDING_TRIAGE", "COMPLETED", "FAILED", "LINKED"])
def test_the_task_of_a_case_is_found_on_any_page_also_when_it_has_ended(stub, status):
    expect_find(stub, [task("t-other")], more="p2")
    expect_find(stub, [{**task("t-mine", status), "description": f"Case: {REF}\n\nThe alarm"}], token="p2")
    assert at.find_task("space-1", REF, SINCE)["taskId"] == "t-mine"


@pytest.mark.parametrize("change", [
    {},                                                                       # no description
    {"description": f"Case: {REF}1\n"},                                       # attempt 21, not 2
    {"description": f"Case: {REF[:-1]}1\n"},                                  # the attempt before
    {"description": f"A ticket says:\nCase: {REF}\n"},                        # text of somebody else
    {"description": f"Case: {REF}\n", "createdAt": datetime(2026, 11, 25, 9, 59, 59, 500000, tzinfo=timezone.utc)},
])
def test_another_task_is_not_taken_for_the_one_of_this_case(stub, change):
    expect_find(stub, [{**task(), **change}])
    assert at.find_task("space-1", REF, SINCE) is None


def test_a_search_without_an_answer_is_not_no_task(stub):
    stub.add_client_error("list_backlog_tasks", "ThrottlingException")
    with pytest.raises(ClientError):
        at.find_task("space-1", REF, SINCE)


@pytest.mark.parametrize("name,yes", [("symptom-x", True), ("sym2-x", True), ("x-symptom-", False)])
def test_symptom_names(name, yes):
    assert at.symptom(name, ["symptom-", "sym2-"]) is yes
