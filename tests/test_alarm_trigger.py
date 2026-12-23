"""alarm_trigger tests. botocore's Stubber validates every request against the
real devops-agent API model, so a wrong parameter name or type fails here."""

from datetime import datetime, timezone

import json
import time

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.stub import ANY, Stubber

from devops_agent_lambdas import alarm_trigger as at

ALARM_ARN = "arn:aws:cloudwatch:eu-north-1:123456789012:alarm:symptom-orders-5xx"


@pytest.fixture(autouse=True)
def lambda_env(monkeypatch):
    monkeypatch.setenv("AGENT_SPACE_ID", "space-1")
    monkeypatch.setenv("ASSOCIATION_ID", "assoc-1")
    monkeypatch.setenv("INVESTIGATION_PRIORITY", "HIGH")
    monkeypatch.setenv("DEDUP_WINDOW_MINUTES", "60")
    monkeypatch.setenv("ALARM_NAME_PREFIXES", "symptom-,sym2-")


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


# --- projects: an alarm goes only to the agent on its own repository -----------------------

class FakeTags:
    """cloudwatch + resourcegroupstaggingapi, the calls projects.py makes."""

    def __init__(self, alarm_tags=None, resource_tags=None):
        self.alarm_tags = alarm_tags or {}
        self.resource_tags = resource_tags or {}
        self.asked = []

    def list_tags_for_resource(self, ResourceARN):
        return {"Tags": [{"Key": k, "Value": v} for k, v in self.alarm_tags.get(ResourceARN, {}).items()]}

    def get_resources(self, ResourceARNList=None, ResourceTypeFilters=None, TagFilters=None):
        if ResourceTypeFilters:  # listing by type and tag key
            kind = ResourceTypeFilters[0].split(":")[1]
            wanted = [arn for arn, tags in self.resource_tags.items()
                      if f":{kind}:" in arn and TagFilters[0]["Key"] in tags]
        else:
            self.asked.extend(ResourceARNList)
            wanted = [arn for arn in ResourceARNList if arn in self.resource_tags]
        return {"ResourceTagMappingList": [
            {"ResourceARN": arn, "Tags": [{"Key": k, "Value": v} for k, v in self.resource_tags[arn].items()]}
            for arn in wanted]}


class FakeTable:
    def __init__(self, items):
        self.items = items

    def get_item(self, Key, ConsistentRead=False):
        item = self.items.get((Key["pk"], Key["sk"]))
        return {"Item": item} if item else {}


PIXEL = {"name": "Pixel", "repos": ["orders-service"],
         "applied": {"agentSpaceId": "space-pixel", "monitorAssociationId": "assoc-pixel", "repos": {"orders-service": {}}}}


@pytest.fixture
def crew(monkeypatch):
    from devops_agent_lambdas import projects
    monkeypatch.setenv("CREW_TABLE_NAME", "acme-pilot-crew")
    tags = FakeTags()
    table = FakeTable({("REPO", "orders-service"): {"name": "orders-service", "agent": "a1"}, ("AGENT", "a1"): PIXEL})
    monkeypatch.setattr(projects, "_CLIENTS", {"cloudwatch": tags, "resourcegroupstaggingapi": tags, "dynamodb": table})
    return tags, table


def expect_create_in(stub, space, association):
    stub.add_response("list_backlog_tasks", {"tasks": []},
                      {"agentSpaceId": space, "filter": ANY, "limit": 100, "sortField": "CREATED_AT", "order": "DESC"})
    now = datetime(2026, 11, 25, 10, 0, tzinfo=timezone.utc)
    stub.add_response("create_backlog_task", {"task": {
        "agentSpaceId": space, "taskId": "t-9", "title": "x", "taskType": "INVESTIGATION", "priority": "HIGH",
        "status": "PENDING_START", "createdAt": now, "updatedAt": now, "version": 1}},
        {"agentSpaceId": space, "taskType": "INVESTIGATION", "title": ANY, "description": ANY, "priority": "HIGH",
         "reference": {"system": "CloudWatch", "title": ANY, "referenceId": ANY, "referenceUrl": ANY, "associationId": association},
         "clientToken": ANY})


def disk_event(name="orders-disk-80", **dims):
    evt = event(name=name)
    evt["detail"]["configuration"]["metrics"][0]["metricStat"]["metric"] = {
        "namespace": "CWAgent", "name": "disk_used_percent", "dimensions": dims or {"InstanceId": "i-0abc", "path": "/"}}
    return evt


def test_any_alarm_tagged_with_a_repo_goes_to_its_agent(stub, crew):
    tags, _ = crew
    arn = "arn:aws:cloudwatch:eu-north-1:123456789012:alarm:no-prefix-at-all"
    tags.alarm_tags[arn] = {"devops-agent-repo": "orders-service"}
    expect_create_in(stub, "space-pixel", "assoc-pixel")
    out = at.handler(event(name="no-prefix-at-all"))
    assert out["status"] == "created" and out["repo"] == "orders-service" and out["agent"] == "Pixel"
    assert tags.asked == []  # the alarm's own tag is enough


def test_alarm_on_a_tagged_resource_goes_to_its_agent(stub, crew):
    tags, _ = crew
    tags.resource_tags["arn:aws:ec2:eu-north-1:123456789012:instance/i-0abc"] = {"devops-agent-repo": "orders-service"}
    expect_create_in(stub, "space-pixel", "assoc-pixel")
    assert at.handler(disk_event())["status"] == "created"


def test_the_task_tells_the_agent_its_repository(crew):
    alarm = at.parse_alarm_event(disk_event())
    request = at.build_task(alarm, {**at._settings(), "agent_space_id": "space-pixel", "association_id": "assoc-pixel"},
                            {"repo": "orders-service", "how": "resource tag", "agent": {}})
    assert "**orders-service**" in request["description"] and request["agentSpaceId"] == "space-pixel"


def test_alarm_outside_every_project_is_ignored(crew):
    out = at.handler(disk_event())  # no stub: nothing may be called on DevOps Agent
    assert out["status"] == "not-in-project" and "devops-agent-repo" in out["why"]


def test_alarm_on_resources_of_two_projects_is_ignored(crew):
    tags, _ = crew
    tags.resource_tags["arn:aws:ec2:eu-north-1:123456789012:instance/i-0abc"] = {"devops-agent-repo": "orders-service"}
    tags.resource_tags["arn:aws:ec2:eu-north-1:123456789012:volume/vol-1"] = {"devops-agent-repo": "billing"}
    out = at.handler(disk_event(InstanceId="i-0abc", VolumeId="vol-1"))
    assert out["status"] == "not-in-project" and "more than one project" in out["why"]


@pytest.mark.parametrize("change", [
    lambda t: t.items.pop(("REPO", "orders-service")),                            # repo not on the board
    lambda t: t.items[("REPO", "orders-service")].update(agent=""),                # no agent on it
    lambda t: t.items[("AGENT", "a1")].update(applied={}),                         # agent never deployed
    lambda t: t.items[("AGENT", "a1")].update(repos=["billing"]),                  # agent moved away
])
def test_project_without_a_deployed_agent_is_ignored(crew, change):
    tags, table = crew
    table.items = {k: dict(v) for k, v in table.items.items()}
    change(table)
    arn = "arn:aws:cloudwatch:eu-north-1:123456789012:alarm:orders-5xx"
    tags.alarm_tags[arn] = {"devops-agent-repo": "orders-service"}
    assert at.handler(event(name="orders-5xx"))["status"] == "no-agent"


def test_symptom_alarm_of_a_project_without_an_agent_goes_to_the_main_space(stub, crew):
    tags, table = crew
    table.items.pop(("REPO", "orders-service"))
    tags.alarm_tags[ALARM_ARN] = {"devops-agent-repo": "orders-service"}
    expect_create_in(stub, "space-1", "assoc-1")
    out = at.handler(event())
    assert out["status"] == "created" and "repo" not in out


def test_symptom_alarm_outside_every_project_still_goes_to_the_main_space(stub, crew):
    expect_create_in(stub, "space-1", "assoc-1")
    assert at.handler(disk_event(name="symptom-orders-disk"))["status"] == "created"


def test_resource_arns_cover_common_services():
    from devops_agent_lambdas import projects
    alarm = {"arn": ALARM_ARN, "region": "eu-north-1", "account": "123456789012", "metrics": [
        {"metricStat": {"metric": {"dimensions": {"DBInstanceIdentifier": "orders-db"}}}},
        {"metricStat": {"metric": {"dimensions": {"FunctionName": "orders-api", "Resource": "orders-api"}}}},
        {"metricStat": {"metric": {"dimensions": {"LoadBalancer": "app/orders/abc"}}}},
        {"metricStat": {"metric": {"dimensions": {"ClusterName": "prod", "ServiceName": "orders"}}}},
        {"metricStat": {"metric": {"dimensions": {"ClusterName": "batch"}}}},
        {"metricStat": {"metric": {"dimensions": {"ApiId": "a1b2c3", "Stage": "$default"}}}},
        {"metricStat": {"metric": {"dimensions": {"StreamName": "orders-events"}}}},
        {"metricStat": {"metric": {"dimensions": {"DomainName": "search", "ClientId": "123456789012"}}}},
        {"expression": "m1+m2", "id": "e1"},
    ]}
    arns, parents = projects.resource_arns(alarm)
    assert "arn:aws:ecs:eu-north-1:123456789012:cluster/prod" in parents
    assert "arn:aws:rds:eu-north-1:123456789012:db:orders-db" in arns
    assert "arn:aws:lambda:eu-north-1:123456789012:function:orders-api" in arns
    assert "arn:aws:elasticloadbalancing:eu-north-1:123456789012:loadbalancer/app/orders/abc" in arns
    assert "arn:aws:ecs:eu-north-1:123456789012:service/prod/orders" in arns
    assert "arn:aws:ecs:eu-north-1:123456789012:cluster/batch" in arns
    assert "arn:aws:apigateway:eu-north-1::/apis/a1b2c3" in arns
    assert "arn:aws:kinesis:eu-north-1:123456789012:stream/orders-events" in arns
    assert "arn:aws:es:eu-north-1:123456789012:domain/search" in arns


def test_an_alarm_on_an_auto_scaling_group_goes_to_its_agent(stub, crew):
    tags, _ = crew
    group = "arn:aws:autoscaling:eu-north-1:123456789012:autoScalingGroup:0f1e2d3c-aaaa-bbbb-cccc-1234567890ab:autoScalingGroupName/"
    tags.resource_tags[group + "orders-web"] = {"devops-agent-repo": "orders-service"}
    tags.resource_tags[group + "orders-web-canary"] = {"devops-agent-repo": "billing"}
    expect_create_in(stub, "space-pixel", "assoc-pixel")
    out = at.handler(disk_event(name="orders-cpu", AutoScalingGroupName="orders-web"))
    assert out["status"] == "created" and out["repo"] == "orders-service"


def test_without_the_crew_room_prefixes_still_decide(monkeypatch):
    monkeypatch.delenv("CREW_TABLE_NAME", raising=False)
    assert at.handler(event(name="other-alarm"))["status"] == "ignored"


def test_tag_lookups_match_the_real_aws_apis(monkeypatch):
    """Stubber checks the request shapes against the real CloudWatch and tagging models."""
    from devops_agent_lambdas import projects
    cw = boto3.client("cloudwatch", region_name="eu-north-1")
    tagging = boto3.client("resourcegroupstaggingapi", region_name="eu-north-1")
    monkeypatch.setattr(projects, "_CLIENTS", {"cloudwatch": cw, "resourcegroupstaggingapi": tagging})
    instance = "arn:aws:ec2:eu-north-1:123456789012:instance/i-0abc"
    with Stubber(cw) as s1, Stubber(tagging) as s2:
        s1.add_response("list_tags_for_resource", {"Tags": []}, {"ResourceARN": ALARM_ARN})
        s2.add_response("get_resources", {"ResourceTagMappingList": [], "PaginationToken": "p2"}, {"ResourceARNList": [instance]})
        s2.add_response("get_resources", {"ResourceTagMappingList": [
            {"ResourceARN": instance, "Tags": [{"Key": "devops-agent-repo", "Value": "orders-service"}]}]},
            {"ResourceARNList": [instance], "PaginationToken": "p2"})
        alarm = at.parse_alarm_event(disk_event())
        alarm["arn"] = ALARM_ARN
        assert projects.project_of(alarm) == ("orders-service", "resource tag")


def test_scaling_group_lookup_matches_the_real_tagging_api(monkeypatch):
    from devops_agent_lambdas import projects
    tagging = boto3.client("resourcegroupstaggingapi", region_name="eu-north-1")
    monkeypatch.setattr(projects, "_CLIENTS", {"resourcegroupstaggingapi": tagging})
    group = "arn:aws:autoscaling:eu-north-1:123456789012:autoScalingGroup:0f1e2d3c:autoScalingGroupName/orders-web"
    with Stubber(tagging) as s:
        s.add_response("get_resources", {"ResourceTagMappingList": [
            {"ResourceARN": group, "Tags": [{"Key": "devops-agent-repo", "Value": "orders-service"}]}]},
            {"ResourceTypeFilters": ["autoscaling:autoScalingGroup"], "TagFilters": [{"Key": "devops-agent-repo"}]})
        assert projects._scaling_group_repos(["orders-web"]) == {"orders-service"}


def test_scaling_alarms_made_by_aws_are_ignored(crew):
    tags, _ = crew
    tags.resource_tags["arn:aws:ec2:eu-north-1:123456789012:instance/i-0abc"] = {"devops-agent-repo": "orders-service"}
    out = at.handler(disk_event(name="TargetTracking-table/orders-AlarmHigh-1a2b"))
    assert out["status"] == "ignored" and out["why"] == "managed by AWS"


def test_the_service_decides_over_a_shared_cluster(stub, crew):
    tags, _ = crew
    tags.resource_tags["arn:aws:ecs:eu-north-1:123456789012:service/prod/orders"] = {"devops-agent-repo": "orders-service"}
    tags.resource_tags["arn:aws:ecs:eu-north-1:123456789012:cluster/prod"] = {"devops-agent-repo": "platform"}
    expect_create_in(stub, "space-pixel", "assoc-pixel")
    out = at.handler(disk_event(ClusterName="prod", ServiceName="orders"))
    assert out["status"] == "created" and out["repo"] == "orders-service"


def test_a_cluster_decides_when_the_service_has_no_tag(crew):
    tags, _ = crew
    tags.resource_tags["arn:aws:ecs:eu-north-1:123456789012:cluster/prod"] = {"devops-agent-repo": "platform"}
    out = at.handler(disk_event(ClusterName="prod", ServiceName="orders"))
    assert out["status"] == "no-agent" and out["repo"] == "platform"


def test_this_stacks_own_alarms_stay_with_the_main_space(stub, crew, monkeypatch):
    monkeypatch.setenv("OWN_ALARM_PREFIX", "symptom-acme-pilot-")
    expect_list(stub, [])
    now = datetime(2026, 11, 25, 10, 0, tzinfo=timezone.utc)
    stub.add_response("create_backlog_task", {"task": {
        "agentSpaceId": "space-1", "taskId": "t-1", "title": "x", "taskType": "INVESTIGATION", "priority": "HIGH",
        "status": "PENDING_START", "createdAt": now, "updatedAt": now, "version": 1}})
    assert at.handler(event(name="symptom-acme-pilot-smoke-test"))["status"] == "created"


def test_an_alarm_deleted_since_it_fired_is_not_an_error(crew, monkeypatch):
    from botocore.exceptions import ClientError
    tags, _ = crew

    def gone(ResourceARN):
        raise ClientError({"Error": {"Code": "ResourceNotFoundException", "Message": ""}}, "ListTagsForResource")
    monkeypatch.setattr(tags, "list_tags_for_resource", gone)
    assert at.handler(disk_event())["status"] == "not-in-project"


def test_missing_permission_is_loud(crew, monkeypatch):
    from botocore.exceptions import ClientError
    tags, _ = crew

    def denied(ResourceARN):
        raise ClientError({"Error": {"Code": "AccessDeniedException", "Message": ""}}, "ListTagsForResource")
    monkeypatch.setattr(tags, "list_tags_for_resource", denied)
    with pytest.raises(ClientError):  # nobody else can take this alarm: Lambda tries again
        at.handler(disk_event())


def test_routed_alarm_tells_the_owner_were_on_it(stub, crew, monkeypatch):
    from devops_agent_lambdas import slack
    told = []
    monkeypatch.setattr(slack, "owner_of", lambda repo: {"channel": "C0123ABCD9", "mention": ""})
    monkeypatch.setattr(slack, "tell_owner", lambda repo, kind, headline, what, todo=None, thread="", waiting="":
                        told.append((repo, kind, headline, "\n".join(what), thread, waiting)))
    tags, _ = crew
    tags.resource_tags["arn:aws:ec2:eu-north-1:123456789012:instance/i-0abc"] = {"devops-agent-repo": "orders-service"}
    evt = disk_event()
    evt["detail"]["state"]["reasonData"] = '{"recentDatapoints": [85.3], "threshold": 80.0}'
    expect_create_in(stub, "space-pixel", "assoc-pixel")
    at.handler(evt)
    repo, kind, headline, text, thread, waiting = told[0]
    assert (repo, kind) == ("orders-service", "working") and "orders-disk-80" in headline
    assert "disk_used_percent is 85.3, past the limit of 80." in text and "Pixel" in text
    assert thread == slack.thread_for("eu-north-1", "123456789012", "orders-disk-80", evt["detail"]["state"]["timestamp"])
    assert waiting == "Pixel's findings are in the AWS DevOps Agent web app."  # no promise it cannot keep


def test_disk_alarm_promises_a_next_message_only_with_the_disk_fix_on(stub, crew, monkeypatch):
    from devops_agent_lambdas import slack
    told = []
    monkeypatch.setenv("DISK_FIX_ENABLED", "true")
    monkeypatch.setattr(slack, "owner_of", lambda repo: {"channel": "C0123ABCD9", "mention": ""})
    monkeypatch.setattr(slack, "tell_owner", lambda *a, waiting="", **k: told.append(waiting))
    tags, _ = crew
    tags.resource_tags["arn:aws:ec2:eu-north-1:123456789012:instance/i-0abc"] = {"devops-agent-repo": "orders-service"}
    expect_create_in(stub, "space-pixel", "assoc-pixel")
    at.handler(disk_event(name="symptom-orders-disk-80"))
    assert told == ["We post here again when the disk is fixed, or if you need to act."]


def test_duplicate_alarm_does_not_message_again(stub, crew, monkeypatch):
    from devops_agent_lambdas import slack
    told = []
    monkeypatch.setattr(slack, "tell_owner", lambda *a, **k: told.append(a))
    tags, _ = crew
    tags.alarm_tags[ALARM_ARN] = {"devops-agent-repo": "orders-service"}
    stub.add_response("list_backlog_tasks", {"tasks": [{**task(), "agentSpaceId": "space-pixel"}]},
                      {"agentSpaceId": "space-pixel", "filter": ANY, "limit": 100, "sortField": "CREATED_AT", "order": "DESC"})
    assert at.handler(event())["status"] == "duplicate" and told == []


def test_a_broken_slack_message_never_fails_the_alarm(stub, crew, monkeypatch):
    from devops_agent_lambdas import slack

    def boom(*a, **k):
        raise RuntimeError("bad message")
    monkeypatch.setattr(slack, "plain_reason", boom)
    tags, _ = crew
    tags.alarm_tags[ALARM_ARN] = {"devops-agent-repo": "orders-service"}
    expect_create_in(stub, "space-pixel", "assoc-pixel")
    assert at.handler(event())["status"] == "created"


@pytest.mark.parametrize("name,dims,promised", [
    ("symptom-orders-disk", {"InstanceId": "i-0abc", "path": "/"}, True),
    ("orders-disk", {"InstanceId": "i-0abc", "path": "/"}, False),   # the disk fix's rule never sees it
    ("symptom-orders-disk", {"InstanceId": "i-0abc"}, False),        # no path: it can only tell, not fix
])
def test_disk_follow_up_is_promised_only_when_the_disk_fix_gets_the_alarm(monkeypatch, name, dims, promised):
    monkeypatch.setenv("DISK_FIX_ENABLED", "true")
    alarm = {"name": name, "metrics": [{"metricStat": {"metric": {"name": "disk_used_percent", "dimensions": dims}}}]}
    assert at.disk_fix_will_answer(alarm, ["symptom-"]) is promised
    monkeypatch.setenv("DISK_FIX_ENABLED", "false")
    assert at.disk_fix_will_answer(alarm, ["symptom-"]) is False


def test_code_fixes_remember_the_investigation_for_the_fixer(stub, crew, monkeypatch):
    from devops_agent_lambdas import incidents, slack
    kept = []
    monkeypatch.setenv("CODE_FIXES_ENABLED", "true")
    monkeypatch.setattr(incidents, "alarm_state", lambda arn: {})
    monkeypatch.setattr(incidents, "record", lambda task, alarm, project, execution="": kept.append((task, alarm["name"], project["repo"])))
    monkeypatch.setattr(slack, "tell_owner", lambda *a, **k: True)
    tags, _ = crew
    tags.alarm_tags[ALARM_ARN] = {"devops-agent-repo": "orders-service"}
    expect_create_in(stub, "space-pixel", "assoc-pixel")
    out = at.handler(event())
    assert kept == [(out["taskId"], out["alarm"], "orders-service")]


def test_a_failed_incident_record_never_stops_the_investigation(stub, crew, monkeypatch):
    from devops_agent_lambdas import incidents

    def boom(*a, **k):
        raise RuntimeError("table gone")
    monkeypatch.setenv("CODE_FIXES_ENABLED", "true")
    monkeypatch.setattr(incidents, "alarm_state", lambda arn: {})
    monkeypatch.setattr(incidents, "record", boom)
    tags, _ = crew
    tags.alarm_tags[ALARM_ARN] = {"devops-agent-repo": "orders-service"}
    expect_create_in(stub, "space-pixel", "assoc-pixel")
    assert at.handler(event())["status"] == "created"


def test_with_code_fixes_the_agent_is_asked_for_the_exact_change(monkeypatch):
    monkeypatch.setenv("CODE_FIXES_ENABLED", "true")
    alarm = at.parse_alarm_event(event())
    assert "file, current value, new value" in at.build_task(
        alarm, {"agent_space_id": "s", "association_id": "a", "priority": "HIGH"},
        {"repo": "orders-service", "how": "alarm tag", "agent": {"name": "Pixel"}})["description"]


# --- an alarm is never lost on its way to an agent -------------------------------------------------

def failures(capsys):
    """RoutingFailures data points, as CloudWatch reads them from the log (embedded metric format)."""
    found = [json.loads(line) for line in capsys.readouterr().out.splitlines() if '"_aws"' in line]
    for line in found:
        rule = line["_aws"]["CloudWatchMetrics"][0]
        assert rule["Namespace"] == "DevOpsAgent/Alarms" and rule["Metrics"][0]["Name"] == "RoutingFailures"
        assert all(name in line for name in rule["Dimensions"][0]) and isinstance(line["_aws"]["Timestamp"], int)
    return sum(line["RoutingFailures"] for line in found)


@pytest.mark.parametrize("code", ["AccessDeniedException", "ThrottlingException"])
def test_a_symptom_alarm_goes_to_the_main_space_when_its_project_cannot_be_looked_up(stub, crew, monkeypatch, capsys, code):
    tags, _ = crew

    def denied(ResourceARN):
        raise ClientError({"Error": {"Code": code, "Message": ""}}, "ListTagsForResource")
    monkeypatch.setattr(tags, "list_tags_for_resource", denied)
    expect_create_in(stub, "space-1", "assoc-1")
    assert at.handler(event())["status"] == "created"
    assert failures(capsys) == 1


def expect_refused(stub, code):
    stub.add_response("list_backlog_tasks", {"tasks": []},
                      {"agentSpaceId": "space-pixel", "filter": ANY, "limit": 100, "sortField": "CREATED_AT", "order": "DESC"})
    stub.add_client_error("create_backlog_task", code)


def test_a_symptom_alarm_goes_to_the_main_space_when_the_agents_space_refuses_it(stub, crew, capsys):
    tags, _ = crew
    tags.alarm_tags[ALARM_ARN] = {"devops-agent-repo": "orders-service"}
    expect_refused(stub, "ResourceNotFoundException")
    expect_create_in(stub, "space-1", "assoc-1")
    out = at.handler(event())
    assert out["status"] == "created" and "repo" not in out and failures(capsys) == 1


@pytest.mark.parametrize("name,code", [
    ("symptom-orders-5xx", "InternalServerException"),  # a task may have been made: another one could be a duplicate
    ("orders-5xx", "ResourceNotFoundException"),        # not for the main space
])
def test_other_failures_to_start_are_tried_again(stub, crew, capsys, name, code):
    tags, _ = crew
    tags.alarm_tags[f"arn:aws:cloudwatch:eu-north-1:123456789012:alarm:{name}"] = {"devops-agent-repo": "orders-service"}
    expect_refused(stub, code)
    with pytest.raises(ClientError):
        at.handler(event(name=name))
    assert failures(capsys) == 0


# --- linked investigations ---------------------------------------------------------------------------

@pytest.mark.parametrize("primary,status", [("IN_PROGRESS", "duplicate"), ("COMPLETED", "created")])
def test_a_linked_investigation_is_open_only_while_its_primary_is(stub, primary, status):
    expect_list(stub, [{**task("t-9", "LINKED"), "primaryTaskId": "t-0"}])
    stub.add_response("get_backlog_task", {"task": task("t-0", primary)}, {"agentSpaceId": "space-1", "taskId": "t-0"})
    if status == "created":
        stub.add_response("create_backlog_task", {"task": task("t-10")}, None)
    assert at.handler(event())["status"] == status


# --- code fixes: retries, and a fix that waits ----------------------------------------------------------

@pytest.fixture
def fixes(crew, monkeypatch):
    """Code fixes on, with the incidents and alarm records in memory and Slack's messages."""
    from devops_agent_lambdas import incidents, slack
    tags, _ = crew
    tags.alarm_tags[ALARM_ARN] = {"devops-agent-repo": "orders-service"}
    monkeypatch.setenv("CODE_FIXES_ENABLED", "true")
    monkeypatch.setattr(slack, "owner_of", lambda repo: {"channel": "C0123ABCD9", "mention": ""})
    box = {"incidents": {}, "alarm": {}, "told": [], "reminded": set()}

    def record(task_id, alarm, project, execution_id=""):
        new = task_id not in box["incidents"]
        box["incidents"].setdefault(task_id, alarm["name"])
        return new

    def remind(task_id):
        first = task_id not in box["reminded"]
        box["reminded"].add(task_id)
        return first
    monkeypatch.setattr(incidents, "record", record)
    monkeypatch.setattr(incidents, "remind", remind)
    monkeypatch.setattr(incidents, "alarm_state", lambda arn: dict(box["alarm"]))
    monkeypatch.setattr(incidents, "set_alarm_state", lambda arn, fields: box["alarm"].update(fields))
    monkeypatch.setattr(slack, "tell_owner", lambda repo, kind, headline, what, todo=None, thread="", waiting="":
                        box["told"].append((kind, headline, waiting, todo)))
    return box


def expect_open_in_pixel(stub):
    stub.add_response("list_backlog_tasks", {"tasks": [{**task("t-9"), "agentSpaceId": "space-pixel"}]},
                      {"agentSpaceId": "space-pixel", "filter": ANY, "limit": 100, "sortField": "CREATED_AT", "order": "DESC"})


def test_a_retry_after_a_failed_record_still_remembers_and_tells_once(stub, fixes, monkeypatch):
    from devops_agent_lambdas import incidents
    works = incidents.record

    def throttled(*a, **k):
        raise ClientError({"Error": {"Code": "ProvisionedThroughputExceededException", "Message": ""}}, "PutItem")
    monkeypatch.setattr(incidents, "record", throttled)
    expect_create_in(stub, "space-pixel", "assoc-pixel")
    with pytest.raises(ClientError):  # so Lambda tries again
        at.handler(event())
    monkeypatch.setattr(incidents, "record", works)
    for _ in range(2):  # the retry, and one more delivery
        expect_open_in_pixel(stub)
        assert at.handler(event())["status"] == "duplicate"
    assert fixes["incidents"] == {"t-9": "symptom-orders-5xx"}
    assert [t[0] for t in fixes["told"]] == ["working"] and "makes a fix in the code" in fixes["told"][0][2]


def test_no_new_investigation_while_the_alarms_fix_waits(stub, fixes):
    fixes["alarm"].update(openTask="t-1", openPrUrl="https://github.com/acme-ab/orders-service/pull/7",
                          investigatedAt=int(time.time()) - 3600)
    for _ in range(3):
        stub.add_response("list_backlog_tasks", {"tasks": []}, None)
        assert at.handler(event())["status"] == "fix-waiting"  # the stubber fails the test on a create call
    assert len(fixes["told"]) == 1
    kind, headline, _, todo = fixes["told"][0]
    assert kind == "needs_you" and "waiting to be merged" in headline and "pull/7" in todo[0]


def test_a_day_later_the_alarm_is_investigated_again_even_with_a_fix_waiting(stub, fixes):
    fixes["alarm"].update(openTask="t-1", openPrUrl="https://x/pull/7", investigatedAt=int(time.time()) - 25 * 3600)
    expect_create_in(stub, "space-pixel", "assoc-pixel")
    assert at.handler(event())["status"] == "created"
    assert fixes["alarm"]["investigatedAt"] > time.time() - 60  # and then not again for a day


def test_an_unreadable_alarm_record_never_stops_the_investigation(stub, fixes, monkeypatch):
    from devops_agent_lambdas import incidents

    def denied(arn):
        raise ClientError({"Error": {"Code": "AccessDeniedException", "Message": ""}}, "GetItem")
    monkeypatch.setattr(incidents, "alarm_state", denied)
    expect_create_in(stub, "space-pixel", "assoc-pixel")
    assert at.handler(event())["status"] == "created"
