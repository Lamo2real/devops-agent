"""projects: whose alarm or ticket is this? One test per row of the decision order, and every way it
can fail. The fakes answer as CloudWatch, the tagging API and the table do; the Stubber tests at the
end check the requests against the real API models."""

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.stub import Stubber

from devops_agent_lambdas import alarms, cases, projects
from memory_db import db  # noqa: F401 - the db fixture

HERE = "eu-north-1:123456789012"
TAG = "devops-agent-repo"
ORDERS, BILLING, PLATFORM = {TAG: "orders-service"}, {TAG: "billing"}, {TAG: "platform"}
INSTANCE = f"arn:aws:ec2:{HERE}:instance/i-0abc"
VOLUME = f"arn:aws:ec2:{HERE}:volume/vol-1"
SERVICE, CLUSTER = f"arn:aws:ecs:{HERE}:service/prod/orders", f"arn:aws:ecs:{HERE}:cluster/prod"
GROUP = f"arn:aws:autoscaling:{HERE}:autoScalingGroup:0f1e2d3c-aaaa-bbbb-cccc-1234567890ab:autoScalingGroupName/"
LOGS, FUNCTION = f"arn:aws:logs:{HERE}:log-group:/aws/lambda/orders-api", f"arn:aws:lambda:{HERE}:function:orders-api"


def arn(name):
    return f"arn:aws:cloudwatch:{HERE}:alarm:{name}"


class Aws:
    """The tags and alarms of an account. calls: every request that was made."""

    def __init__(self):
        self.alarm_tags, self.resource_tags, self.alarms, self.children = {}, {}, {}, {}
        self.calls, self.broken = [], {}

    def _call(self, name, asked):
        self.calls.append((name, asked))
        if name in self.broken:
            raise ClientError({"Error": {"Code": self.broken[name], "Message": ""}}, name)

    def list_tags_for_resource(self, ResourceARN):
        self._call("list_tags", ResourceARN)
        return {"Tags": [{"Key": k, "Value": v} for k, v in self.alarm_tags.get(ResourceARN, {}).items()]}

    def describe_alarms(self, AlarmNames=None, AlarmTypes=None, MaxRecords=None, ChildrenOfAlarmName=None):
        self._call("describe_alarms", ChildrenOfAlarmName or AlarmNames)
        if ChildrenOfAlarmName:
            assert AlarmTypes is None  # AWS refuses it together with ChildrenOfAlarmName
            return {"MetricAlarms": [{"AlarmName": n, "AlarmArn": arn(n), "StateValue": "ALARM"}
                                     for n in self.children.get(ChildrenOfAlarmName, [])]}
        assert set(AlarmTypes) == {"CompositeAlarm", "MetricAlarm", "LogAlarm"} and 1 <= len(AlarmNames) <= 100
        found = [{"AlarmName": n, "AlarmArn": arn(n), "StateValue": "ALARM", **self.alarms[n]} for n in AlarmNames if n in self.alarms]
        return {"MetricAlarms": [a for a in found if "AlarmRule" not in a], "CompositeAlarms": [a for a in found if "AlarmRule" in a]}

    def get_resources(self, ResourceARNList):
        """AWS leaves out Auto Scaling groups, whatever their tags are."""
        self._call("get_resources", ResourceARNList)
        assert 1 <= len(ResourceARNList) <= 100
        return {"ResourceTagMappingList": [{"ResourceARN": a, "Tags": [{"Key": k, "Value": v} for k, v in self.resource_tags[a].items()]}
                                           for a in ResourceARNList if a in self.resource_tags and ":autoscaling:" not in a]}

    def describe_tags(self, Filters, MaxRecords=50, NextToken=None):
        """One tag at a time, so that every answer has more pages."""
        self._call("describe_tags", Filters)
        wanted = {f["Name"]: f["Values"] for f in Filters}
        assert set(wanted) == {"auto-scaling-group", "key"}
        found = [{"ResourceId": name, "ResourceType": "auto-scaling-group", "Key": k, "Value": v, "PropagateAtLaunch": True}
                 for a, tags in self.resource_tags.items() if ":autoscaling:" in a
                 for name in [a.rsplit("/", 1)[-1]] if name in wanted["auto-scaling-group"]
                 for k, v in tags.items() if k in wanted["key"]]
        at = int(NextToken or 0)
        return {"Tags": found[at:at + 1], **({"NextToken": str(at + 1)} if at + 1 < len(found) else {})}


@pytest.fixture
def aws(monkeypatch, db):  # noqa: F811
    fake = Aws()
    monkeypatch.setattr(alarms, "_CLIENT", [fake])
    monkeypatch.setattr(projects, "_CLIENTS", {"resourcegroupstaggingapi": fake, "autoscaling": fake})
    for name, value in {"ACCOUNT_ID": "123456789012", "AWS_REGION": "eu-north-1", "NAME_PREFIX": "acme-pilot",
                        "ALARM_NAME_PREFIXES": "symptom-", "GITHUB_OWNER": "acme-ab"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("PROJECT_TAG_KEY", raising=False)
    for repo, agent in (("orders-service", "a1"), ("billing", ""), ("platform", "a2")):
        db.items[("REPO", repo)] = {"pk": "REPO", "sk": repo, "name": repo, "agent": agent}
    for sk, name, repo in (("a1", "Pixel", "orders-service"), ("a2", "Dot", "platform")):
        db.items[("AGENT", sk)] = {"pk": "AGENT", "sk": sk, "name": name, "repos": [repo], "applied": {
            "agentSpaceId": f"space-{sk}", "monitorAssociationId": f"assoc-{sk}", "repos": {repo: {}},
            "operatorAppUrl": f"https://{sk}.example.com"}}
    return fake


def alarm(name="cpu", dims=None, **more):
    metrics = [{"metricStat": {"metric": {"namespace": "x", "name": "y", "dimensions": d}}} for d in (dims or [])]
    return {"name": name, "arn": arn(name), "region": "eu-north-1", "account": "123456789012", "timestamp": "2026-11-25T10:00:00.000+0000",
            "previous": "OK", "reason": "", "reason_data": "", "description": "", "metrics": metrics, **more}


def metric(namespace, dims, **more):
    return {"metricStat": {"metric": {"namespace": namespace, "name": "y", "dimensions": dims}}, **more}


def short(decision):
    return decision.verdict, decision.repo, decision.how, decision.code


# --- alarms: the decision order ---------------------------------------------------------------

ON_INSTANCE = [{"InstanceId": "i-0abc"}]
QUEUE, TABLE = f"arn:aws:sqs:{HERE}:orders", f"arn:aws:dynamodb:{HERE}:table/"
EKS, MEMORYDB = f"arn:aws:eks:{HERE}:cluster/prod", f"arn:aws:memorydb:{HERE}:cluster/prod"
BY_TABLE = {"id": "m1", "expression": 'SELECT AVG(ConsumedWriteCapacityUnits) FROM "AWS/DynamoDB" GROUP BY TableName ORDER BY MAX() DESC'}
TABLE_A, TABLE_B = ({"id": n, "attributes": {"TableName": n}} for n in "ab")
COMPOSITE = {"alarmRule": "ALARM(a) OR ALARM(b)"}
UNKNOWN = ("unknown", "", "", "no-project")

ROWS = {
    # what: (alarm, tags on alarms, tags on resources, a person's decision, the answer)
    "internal, also with an inherited tag": (alarm("acme-pilot-desk-errors"), {"acme-pilot-desk-errors": ORDERS}, {}, None,
                                             ("ignored", "", "", "internal")),
    "our own smoke test alarm": (alarm("symptom-acme-pilot-smoke-test"), {}, {}, None, ("ignored", "", "", "internal")),
    "made by AWS": (alarm("TargetTracking-orders", ON_INSTANCE), {}, {INSTANCE: ORDERS}, None, ("ignored", "", "", "aws-managed")),
    "made by AWS, by its description": (alarm(description="DO NOT EDIT OR DELETE. For policy x"), {}, {}, None, ("ignored", "", "", "aws-managed")),
    "a person ignores it, over its tag": (alarm(), {"cpu": ORDERS}, {}, {"ignore": True}, ("ignored", "", "", "operator-ignore")),
    "another account, over a person's choice": (alarm(arn="arn:aws:cloudwatch:eu-north-1:999999999999:alarm:cpu", account="999999999999"),
                                                {}, {}, {"repo": "platform"}, ("unknown", "", "", "other-account")),
    "another Region": (alarm(arn="arn:aws:cloudwatch:eu-west-1:123456789012:alarm:cpu", region="eu-west-1"), {}, {}, None,
                       ("unknown", "", "", "other-account")),
    "a person's choice, over its tag": (alarm(), {"cpu": ORDERS}, {}, {"repo": "platform"}, ("ours", "platform", "operator", "")),
    "a person's choice that left the board": (alarm(), {"cpu": ORDERS}, {}, {"repo": "gone"}, ("unknown", "", "operator", "not-on-board")),
    "the ignore tag, over the project tag": (alarm(), {"cpu": {**ORDERS, "devops-agent-ignore": "True "}}, {}, None,
                                             ("ignored", "", "alarm tag", "tag-ignore")),
    "the ignore tag switched off": (alarm(), {"cpu": {**ORDERS, "devops-agent-ignore": "false"}}, {}, None, ("ours", "orders-service", "alarm tag", "")),
    "the alarm's tag, over what it watches": (alarm(dims=ON_INSTANCE), {"cpu": ORDERS}, {INSTANCE: PLATFORM}, None,
                                              ("ours", "orders-service", "alarm tag", "")),
    "the tag in the event": (alarm(tags=ORDERS), {}, {}, None, ("ours", "orders-service", "alarm tag", "")),
    "a typing error in the tag": (alarm(dims=ON_INSTANCE), {"cpu": {TAG: "orders-servce"}}, {INSTANCE: ORDERS}, None,
                                  ("unknown", "", "alarm tag", "not-on-board")),
    "an empty tag is no tag": (alarm(dims=ON_INSTANCE), {"cpu": {TAG: " "}}, {INSTANCE: ORDERS}, None, ("ours", "orders-service", "resource tag", "")),
    "no agent on the project": (alarm(), {"cpu": BILLING}, {}, None, ("ours", "billing", "alarm tag", "no-agent")),
    "what it watches": (alarm(dims=ON_INSTANCE), {}, {INSTANCE: ORDERS}, None, ("ours", "orders-service", "resource tag", "")),
    "two resources of one project": (alarm(dims=[{"InstanceId": "i-0abc"}, {"VolumeId": "vol-1"}]), {}, {INSTANCE: ORDERS, VOLUME: ORDERS}, None,
                                     ("ours", "orders-service", "resource tag", "")),
    "two resources of two projects": (alarm(dims=[{"InstanceId": "i-0abc"}, {"VolumeId": "vol-1"}]), {}, {INSTANCE: ORDERS, VOLUME: BILLING}, None,
                                      ("unknown", "", "resource tag", "conflict")),
    "a service, over its shared cluster": (alarm(dims=[{"ClusterName": "prod", "ServiceName": "orders"}]), {}, {SERVICE: ORDERS, CLUSTER: PLATFORM},
                                           None, ("ours", "orders-service", "resource tag", "")),
    "a service without a tag: its cluster": (alarm(dims=[{"ClusterName": "prod", "ServiceName": "orders"}]), {}, {CLUSTER: PLATFORM}, None,
                                             ("ours", "platform", "resource tag", "")),
    "an Auto Scaling group, by its exact name": (alarm(dims=[{"AutoScalingGroupName": "web"}]), {}, {GROUP + "web": ORDERS, GROUP + "web-canary": BILLING},
                                                 None, ("ours", "orders-service", "resource tag", "")),
    "a log group": (alarm(logGroups=["/aws/lambda/orders-api"]), {}, {LOGS: ORDERS}, None, ("ours", "orders-service", "resource tag", "")),
    "a log group as an ARN": (alarm(logGroups=[LOGS + ":*"]), {}, {LOGS: ORDERS}, None, ("ours", "orders-service", "resource tag", "")),
    "the function of a log group": (alarm(logGroups=["/aws/lambda/orders-api"]), {}, {FUNCTION: ORDERS}, None, ("ours", "orders-service", "resource tag", "")),
    "a log group and its function disagree": (alarm(logGroups=["/aws/lambda/orders-api"]), {}, {LOGS: PLATFORM, FUNCTION: ORDERS}, None,
                                              ("unknown", "", "resource tag", "conflict")),
    "no tag anywhere": (alarm(dims=ON_INSTANCE), {}, {}, None, UNKNOWN),
    "two Auto Scaling groups of two projects": (alarm(dims=[{"AutoScalingGroupName": "web"}, {"AutoScalingGroupName": "api"}]), {},
                                                {GROUP + "web": ORDERS, GROUP + "api": BILLING}, None, ("unknown", "", "resource tag", "conflict")),
    "an Auto Scaling group with an empty tag": (alarm(dims=[{"AutoScalingGroupName": "web"}]), {}, {GROUP + "web": {TAG: " "}}, None, UNKNOWN),
    "the metric of another account": (alarm(metrics=[metric("AWS/SQS", {"QueueName": "orders"}, accountId="999999999999")]), {},
                                      {QUEUE: ORDERS}, None, UNKNOWN),
    "a group in another account": (alarm(metrics=[metric("AWS/EC2", {"AutoScalingGroupName": "web"}, accountId="999999999999")]), {},
                                   {GROUP + "web": ORDERS}, None, UNKNOWN),
    "the metric of this account, by its number": (alarm(metrics=[metric("AWS/SQS", {"QueueName": "orders"}, accountId="123456789012")]), {},
                                                  {QUEUE: ORDERS}, None, ("ours", "orders-service", "resource tag", "")),
    "a MemoryDB cluster, not its ECS namesake": (alarm(metrics=[metric("AWS/MemoryDB", {"ClusterName": "prod"})]), {},
                                                 {MEMORYDB: ORDERS, CLUSTER: PLATFORM}, None, ("ours", "orders-service", "resource tag", "")),
    "an ECS cluster, not its EKS namesake": (alarm(metrics=[metric("AWS/ECS", {"ClusterName": "prod"})]), {}, {CLUSTER: ORDERS, EKS: PLATFORM},
                                             None, ("ours", "orders-service", "resource tag", "")),
    "an EKS cluster, not its ECS namesake": (alarm(metrics=[metric("ContainerInsights", {"ClusterName": "prod"})]), {},
                                             {CLUSTER: PLATFORM, EKS: ORDERS}, None, ("ours", "orders-service", "resource tag", "")),
    "one table of an alarm over many": (alarm(metrics=[BY_TABLE], contributor=TABLE_A), {}, {TABLE + "a": ORDERS, TABLE + "b": BILLING}, None,
                                        ("ours", "orders-service", "resource tag", "")),
    "two tables of an alarm over many": (alarm(metrics=[BY_TABLE], contributor=TABLE_A, contributors=[TABLE_A, TABLE_B]), {},
                                         {TABLE + "a": ORDERS, TABLE + "b": BILLING}, None, ("unknown", "", "resource tag", "conflict")),
    "one group of an alarm over many": (alarm(contributors=[{"id": "1", "attributes": {"AutoScalingGroupName": "web"}}]), {},
                                        {GROUP + "web": ORDERS}, None, ("ours", "orders-service", "resource tag", "")),
    "one cluster of an alarm over many": (alarm(metrics=[{"expression": 'SELECT MAX(CPUUtilization) FROM SCHEMA("AWS/MemoryDB", ClusterName) GROUP BY ClusterName'}],
                                                contributor={"id": "1", "attributes": {"ClusterName": "prod"}}), {},
                                          {MEMORYDB: ORDERS, CLUSTER: PLATFORM}, None, ("ours", "orders-service", "resource tag", "")),
    "one table of an alarm over another account": (alarm(metrics=[{**BY_TABLE, "accountId": "999999999999"}], contributor=TABLE_A), {},
                                                   {TABLE + "a": ORDERS}, None, UNKNOWN),
    "one table in the logs of another account": (alarm(logGroups=[LOGS.replace("123456789012", "999999999999")], contributor=TABLE_A), {},
                                                {TABLE + "a": ORDERS}, None, UNKNOWN),
    "one table of an alarm over many accounts": (alarm(metrics=[BY_TABLE], contributor={"id": "1", "attributes": {
        "TableName": "a", "AWS.AccountId": "999999999999"}}), {}, {TABLE + "a": ORDERS}, None, UNKNOWN),
    "nothing that could have a tag": (alarm(metrics=[{"id": "m1", "expression": "SELECT AVG(x) FROM y GROUP BY z"}]), {}, {}, None, UNKNOWN),
}


@pytest.mark.parametrize("row", ROWS)
def test_whose_alarm_is_it(aws, db, row):  # noqa: F811
    given, alarm_tags, resource_tags, decision, answer = ROWS[row]
    aws.alarm_tags = {arn(k): v for k, v in alarm_tags.items()}
    aws.resource_tags = resource_tags
    if decision:
        db.items[("ROUTE", given["arn"])] = {"pk": "ROUTE", "sk": given["arn"], "decision": {**decision, "by": "ops", "at": 1}}
    decided = projects.decide_alarm(given)
    assert short(decided) == answer
    assert (decided.agent is not None) == (decided.verdict == "ours" and not decided.code)
    assert not decided.code or decided.code in cases.REASONS
    if decided.verdict == "ignored" and decided.code != "tag-ignore" or decided.code == "other-account":
        assert aws.calls == []  # nothing to ask AWS


# --- composite alarms ------------------------------------------------------------------------

METRIC = {"MetricName": "CPUUtilization", "Namespace": "AWS/EC2", "Dimensions": [{"Name": "InstanceId", "Value": "i-0abc"}]}
FOUND = "tag of an alarm it combines"


@pytest.mark.parametrize("own,set_off,tags,children,answer", [
    ({"all": ORDERS}, ["a"], {"a": BILLING}, ["a"], ("ours", "orders-service", "alarm tag", "")),    # its own tag first
    ({}, ["a", "b"], {"a": ORDERS, "b": ORDERS}, ["a", "b"], ("ours", "orders-service", FOUND, "")),
    ({}, ["a", "b"], {"a": ORDERS, "b": BILLING}, ["a", "b"], ("unknown", "", FOUND, "conflict")),
    ({}, ["a"], {"a": ORDERS, "b": BILLING}, ["a", "b"], ("ours", "orders-service", FOUND, "")),     # b did not go off
    ({}, ["a"], {"b": ORDERS}, ["a", "b"], ("ours", "orders-service", FOUND, "")),                   # a does not know: all of them
    ({}, [], {"a": ORDERS, "b": BILLING}, ["a", "b"], ("unknown", "", FOUND, "conflict")),
    ({}, [], {}, ["a", "b"], UNKNOWN),
    ({}, ["deleted"], {"b": ORDERS}, ["b"], ("ours", "orders-service", FOUND, "")),
    ({}, ["deleted"], {}, [], UNKNOWN),
])
def test_a_composite_alarm_belongs_to_what_its_children_say(aws, own, set_off, tags, children, answer):
    aws.alarm_tags = {arn(k): v for k, v in {**own, **tags}.items()}
    aws.alarms, aws.children = {"a": METRIC, "b": {}}, {"all": children}
    given = alarm("all", triggeringAlarms=[arn(n) for n in set_off], **COMPOSITE)
    assert short(projects.decide_alarm(given)) == answer


def test_a_childs_resources_count_too(aws):
    aws.alarms, aws.resource_tags = {"a": METRIC}, {INSTANCE: ORDERS}
    decided = projects.decide_alarm(alarm("all", triggeringAlarms=[arn("a")], **COMPOSITE))
    assert short(decided) == ("ours", "orders-service", FOUND, "")


def test_composites_of_composites_and_circles_come_to_an_end(aws):
    aws.alarms = {"inner": {"AlarmRule": "ALARM(all) OR ALARM(leaf)"}, "all": {"AlarmRule": "ALARM(inner)"}, "leaf": METRIC}
    aws.children = {"all": ["inner"], "inner": ["all", "leaf"]}
    given = alarm("all", triggeringAlarms=[arn("inner")], **COMPOSITE)
    assert projects.decide_alarm(given).code == "no-project"
    aws.resource_tags = {INSTANCE: ORDERS}
    assert projects.decide_alarm(given).repo == "orders-service"


def test_a_child_in_another_account_is_not_asked_for(aws):
    given = alarm("all", triggeringAlarms=["arn:aws:cloudwatch:eu-north-1:999999999999:alarm:a"], **COMPOSITE)
    assert projects.decide_alarm(given).code == "no-project"
    assert ("describe_alarms", ["a"]) not in aws.calls


def test_more_children_than_one_request_takes(aws):
    names = [f"c{i}" for i in range(130)]
    aws.alarms, aws.children, aws.alarm_tags = {n: {} for n in names}, {"all": names}, {arn("c129"): ORDERS}
    assert projects.decide_alarm(alarm("all", **COMPOSITE)).repo == "orders-service"


# --- no answer is never "no project" ------------------------------------------------------------

@pytest.mark.parametrize("call,code", [
    *((call, code) for call in ("list_tags", "get_resources", "describe_alarms") for code in ("AccessDeniedException", "ThrottlingException")),
    ("describe_tags", "Throttling"), ("describe_tags", "InternalFailure"),
])
def test_an_aws_error_is_raised(aws, call, code):
    aws.broken = {call: code}
    given = alarm("all", [*ON_INSTANCE, {"AutoScalingGroupName": "web"}], triggeringAlarms=[arn("a")], **COMPOSITE)
    with pytest.raises(ClientError):
        projects.decide_alarm(given)


NOT_ALLOWED = ("We found no tag devops-agent-repo on the alarm, and we may not read the tags of the Auto Scaling group web yet. "
               "Tag the alarm itself, or ask an AWS administrator to run the bootstrap again.")


@pytest.mark.parametrize("code", ["AccessDenied", "AccessDeniedException"])
def test_a_group_we_may_not_read_yet_counts_as_untagged_and_says_so(aws, code):
    """Until the customer's administrator has run the bootstrap of this release again."""
    aws.broken = {"describe_tags": code}
    web = {"AutoScalingGroupName": "web"}
    decided = projects.decide_alarm(alarm(dims=[web]))
    assert short(decided) == UNKNOWN and decided.detail == NOT_ALLOWED
    aws.resource_tags = {INSTANCE: ORDERS}
    assert projects.decide_alarm(alarm(dims=[web, *ON_INSTANCE])).repo == "orders-service"   # the rest still decides
    aws.resource_tags, aws.alarms = {}, {"a": {**METRIC, "Dimensions": [{"Name": "AutoScalingGroupName", "Value": "web"}]}}
    decided = projects.decide_alarm(alarm("all", triggeringAlarms=[arn("a")], **COMPOSITE))
    assert short(decided) == UNKNOWN and decided.detail == NOT_ALLOWED


def test_a_table_error_is_raised(aws, db, monkeypatch):  # noqa: F811
    def down(*a):
        raise ClientError({"Error": {"Code": "ThrottlingException", "Message": ""}}, "GetItem")
    monkeypatch.setattr(db, "get", down)
    with pytest.raises(ClientError):
        projects.decide_alarm(alarm())
    with pytest.raises(ClientError):
        projects.decide_ticket(ticket(groupId="g1"), SETTING)


def test_an_alarm_that_was_deleted_since_has_no_tag(aws):
    aws.broken = {"list_tags": "ResourceNotFoundException"}
    aws.resource_tags = {INSTANCE: ORDERS}
    assert projects.decide_alarm(alarm(dims=ON_INSTANCE)).repo == "orders-service"


def test_an_untagged_alarm_is_asked_for_its_tags_once(aws):
    projects.decide_alarm(alarm(tags={"Environment": "prod"}))
    assert [c[0] for c in aws.calls] == ["list_tags"]


# --- what people read -----------------------------------------------------------------------------

@pytest.mark.parametrize("tags,resources,detail,candidates", [
    ({}, {}, "Neither the alarm nor what it watches has the tag devops-agent-repo.", ()),
    ({TAG: "orders-servce"}, {}, 'The name is "orders-servce". Check the spelling of the tag.', ("orders-servce",)),
    ({}, {INSTANCE: ORDERS, VOLUME: BILLING}, "It could be billing or orders-service.", ("billing", "orders-service")),
])
def test_the_reason_says_what_to_do(aws, tags, resources, detail, candidates):
    aws.alarm_tags, aws.resource_tags = {arn("cpu"): tags}, resources
    decided = projects.decide_alarm(alarm(dims=[{"InstanceId": "i-0abc"}, {"VolumeId": "vol-1"}]))
    assert (decided.detail, decided.candidates) == (detail, candidates)


CANNOT_TELL = "The alarm has no tag devops-agent-repo, and we cannot tell from it what it watches. Tag the alarm itself."


@pytest.mark.parametrize("given,known", [
    (alarm(), False),
    (alarm(dims=[{"Cluster Name": "orders"}]), False),       # MSK: its ARN has a generated id
    (alarm(metrics=[BY_TABLE]), False),                      # many tables, and the event names none
    (alarm(metrics=[BY_TABLE], contributor=TABLE_A), True),
    (alarm(dims=ON_INSTANCE), True),
    (alarm(dims=[{"ClusterName": "prod", "ServiceName": "x"}]), True),
    (alarm(dims=[{"AutoScalingGroupName": "web"}]), True),
    (alarm(logGroups=["/ecs/orders"]), True),
    (alarm("all", **COMPOSITE), True),
])
def test_we_say_so_when_we_cannot_tell_what_an_alarm_watches(aws, given, known):
    assert projects.can_tell_what_it_watches(given) is known
    decided = projects.decide_alarm(given)
    assert short(decided) == UNKNOWN and (decided.detail == CANNOT_TELL) is not known


def test_another_tag_name_can_be_set(aws, monkeypatch):
    monkeypatch.setenv("PROJECT_TAG_KEY", "repo")
    aws.alarm_tags = {arn("cpu"): {"repo": "orders-service", TAG: "billing"}}
    assert projects.decide_alarm(alarm()).repo == "orders-service"


# --- tickets ---------------------------------------------------------------------------------------

def route(kind, sys_id, repo):
    return {"kind": kind, "sysId": sys_id, "name": sys_id, "repo": repo}


SETTING = {"routes": [route("group", "g1", "orders-service"), route("group", "g2", "billing"), route("group", "g3", "gone"),
                      route("group", "g4", "orders-service"), route("group", "g4", "platform"),
                      route("service", "s1", "platform"), route("ci", "c1", "orders-service"), route("ci", "", "platform")]}


def ticket(**more):
    return {"sysId": "a" * 32, "number": "INC0010001", "short": "Orders are slow", "text": "", "groupId": "", "serviceId": "", "ciId": "", **more}


@pytest.mark.parametrize("given,answer", [
    ({"groupId": "g1", "serviceId": "s1", "ciId": "c1"}, ("ours", "orders-service", "assignment group", "")),
    ({"groupId": "other", "serviceId": "s1", "ciId": "c1"}, ("ours", "platform", "service", "")),
    ({"ciId": "c1"}, ("ours", "orders-service", "configuration item", "")),
    ({"groupId": "g2"}, ("ours", "billing", "assignment group", "no-agent")),
    ({"groupId": "g3"}, ("unknown", "", "assignment group", "not-on-board")),
    ({"groupId": "g4", "ciId": "c1"}, ("unknown", "", "assignment group", "conflict")),
    ({"groupId": "G1"}, UNKNOWN),              # exact ids only
    ({"serviceId": "g1"}, UNKNOWN),            # a group's id is not a service
    ({}, UNKNOWN),                             # an empty field matches nothing
])
def test_whose_ticket_is_it(aws, given, answer):
    decided = projects.decide_ticket(ticket(**given), SETTING)
    assert short(decided) == answer and (decided.agent is not None) == (answer[0] == "ours" and not answer[3])


@pytest.mark.parametrize("setting", [None, {}, {"routes": []}])
def test_a_ticket_without_any_mapping_goes_to_a_person(aws, setting):
    assert short(projects.decide_ticket(ticket(groupId="g1"), setting)) == UNKNOWN


NAMES_ORDERS = " The text names orders-service."


@pytest.mark.parametrize("text,said", [
    ("See https://github.com/acme-ab/orders-service/pull/7.", NAMES_ORDERS),
    ("clone GitHub.com/Acme-AB/orders-service.git", NAMES_ORDERS),
    ("github.com/acme-ab/orders-service and github.com/acme-ab/billing", " The text names billing or orders-service."),
    (f"The server {INSTANCE}.", NAMES_ORDERS),
    ("https://github.com/someone-else/orders-service", ""),
    ("https://github.com/acme-ab/not-on-the-board", ""),
    (INSTANCE.replace("123456789012", "999999999999"), ""),
    ("orders-service is slow", ""),
])
def test_the_text_of_a_ticket_only_suggests_a_project(aws, text, said):
    aws.resource_tags = {INSTANCE: ORDERS}
    decided = projects.decide_ticket(ticket(text=text), SETTING)
    assert short(decided) == UNKNOWN and decided.agent is None
    assert decided.detail == "Its assignment group, service and configuration item are not linked to a project." + said


def test_an_auto_scaling_group_in_a_ticket_is_a_hint_too(aws):
    aws.resource_tags = {GROUP + "web": ORDERS}
    assert projects.decide_ticket(ticket(text=f"See {GROUP}web."), SETTING).detail.endswith(NAMES_ORDERS)
    aws.broken = {"describe_tags": "AccessDenied"}
    assert "names" not in projects.decide_ticket(ticket(text=f"See {GROUP}web."), SETTING).detail


def test_the_text_of_a_ticket_never_wins_over_the_mapping(aws):
    decided = projects.decide_ticket(ticket(groupId="g1", text="https://github.com/acme-ab/platform"), SETTING)
    assert decided.repo == "orders-service"


def test_a_suggestion_that_cannot_be_looked_up_is_left_out(aws):
    aws.broken = {"get_resources": "ThrottlingException"}
    decided = projects.decide_ticket(ticket(text=f"{INSTANCE} github.com/acme-ab/orders-service"), SETTING)
    assert decided.detail.endswith(NAMES_ORDERS)


# --- project -> agent ------------------------------------------------------------------------------

def test_the_agent_of_a_project(aws):
    assert projects.agent_for("orders-service") == {
        "id": "a1", "name": "Pixel", "agentSpaceId": "space-a1", "associationId": "assoc-a1", "repoLinked": True,
        "slackChannel": "", "appUrl": "https://a1.example.com"}


@pytest.mark.parametrize("key,change", [
    (("REPO", "orders-service"), None),                                     # not on the board
    (("REPO", "orders-service"), {"agent": ""}),                            # no agent on it
    (("AGENT", "a1"), None),                                                # the agent is gone
    (("AGENT", "a1"), {"applied": {}}),                                     # never deployed
    (("AGENT", "a1"), {"applied": {"agentSpaceId": "space-a1"}}),           # half deployed
    (("AGENT", "a1"), {"repos": ["billing"]}),                              # moved away
])
def test_a_project_without_a_deployed_agent(aws, db, key, change):  # noqa: F811
    if change is None:
        db.items.pop(key)
    else:
        db.items[key].update(change)
    assert projects.agent_for("orders-service") is None
    aws.alarm_tags = {arn("cpu"): ORDERS}
    gone = key[0] == "REPO" and change is None
    assert projects.decide_alarm(alarm()).code == ("not-on-board" if gone else "no-agent")


# --- the ARNs we ask about ---------------------------------------------------------------------------

@pytest.mark.parametrize("dims,own,parents", [
    ({"DBInstanceIdentifier": "orders-db"}, [f"arn:aws:rds:{HERE}:db:orders-db"], []),
    ({"FunctionName": "orders-api", "Resource": "orders-api"}, [FUNCTION], []),
    ({"LoadBalancer": "app/orders/abc"}, [f"arn:aws:elasticloadbalancing:{HERE}:loadbalancer/app/orders/abc"], []),
    ({"ClusterName": "prod", "ServiceName": "orders"}, [SERVICE], [CLUSTER, f"arn:aws:eks:{HERE}:cluster/prod"]),
    ({"ClusterName": "batch"}, [f"arn:aws:ecs:{HERE}:cluster/batch", f"arn:aws:eks:{HERE}:cluster/batch"], []),
    ({"ApiId": "a1b2c3", "Stage": "$default"}, ["arn:aws:apigateway:eu-north-1::/apis/a1b2c3"], []),
    ({"StreamName": "orders-events"}, [f"arn:aws:kinesis:{HERE}:stream/orders-events"], []),
    ({"DomainName": "search", "ClientId": "123456789012"}, [f"arn:aws:es:{HERE}:domain/search"], []),
    ({"ReplicationGroupId": "cache"}, [f"arn:aws:elasticache:{HERE}:replicationgroup:cache"], []),
    ({"NatGatewayId": "nat-1"}, [f"arn:aws:ec2:{HERE}:natgateway/nat-1"], []),
    ({"FileSystemId": "fs-1"}, [f"arn:aws:elasticfilesystem:{HERE}:file-system/fs-1", f"arn:aws:fsx:{HERE}:file-system/fs-1"], []),
    ({"ClusterIdentifier": "dw", "NodeID": "Leader"}, [f"arn:aws:redshift:{HERE}:cluster:dw"], []),
    ({"DeliveryStreamName": "clicks"}, [f"arn:aws:firehose:{HERE}:deliverystream/clicks"], []),
    ({"LoadBalancerName": "old"}, [f"arn:aws:elasticloadbalancing:{HERE}:loadbalancer/old"], []),
    ({"TransitGateway": "tgw-1"}, [f"arn:aws:ec2:{HERE}:transit-gateway/tgw-1"], []),
    ({"VpnId": "vpn-1"}, [f"arn:aws:ec2:{HERE}:vpn-connection/vpn-1"], []),
    ({"UserPool": "eu-north-1_x"}, [f"arn:aws:cognito-idp:{HERE}:userpool/eu-north-1_x"], []),
    ({"GraphQLAPIId": "g1"}, [f"arn:aws:appsync:{HERE}:apis/g1"], []),
    ({"LogGroupName": "/ecs/orders"}, [f"arn:aws:logs:{HERE}:log-group:/ecs/orders"], []),
    ({"RuleName": "nightly"}, [f"arn:aws:events:{HERE}:rule/nightly"], []),
    ({"RuleName": "nightly", "EventBusName": "default"}, [f"arn:aws:events:{HERE}:rule/nightly"], []),
    ({"RuleName": "nightly", "EventBusName": "shop"}, [], []),
    ({"CertificateArn": f"arn:aws:acm:{HERE}:certificate/1"}, [f"arn:aws:acm:{HERE}:certificate/1"], []),
    ({"CertificateArn": "arn:aws:acm:eu-north-1:999999999999:certificate/1"}, [], []),     # another account's
    ({"StateMachineArn": f"arn:aws:states:{HERE}:stateMachine:s"}, [f"arn:aws:states:{HERE}:stateMachine:s"], []),
    ({"StateMachineArn": "arn:aws:states:eu-north-1:999999999999:stateMachine:s"}, [], []),
    ({"StateMachineArn": "s"}, [], []),
    ({"DomainName": "search", "ClientId": "999999999999"}, [], []),
    ({"DistributionId": "E1"}, [], []),   # CloudFront's alarms are in another Region
])
def test_resource_arns_cover_common_services(dims, own, parents):
    assert projects.resource_arns(alarm(dims=[dims])) == (own, parents)


@pytest.mark.parametrize("namespace,dims,own", [
    ("AWS/ECS", {"ClusterName": "prod"}, [CLUSTER]),
    ("ECS/ContainerInsights", {"ClusterName": "prod"}, [CLUSTER]),
    ("AWS/EKS", {"ClusterName": "prod"}, [EKS]),
    ("ContainerInsights", {"ClusterName": "prod"}, [EKS]),
    ("AWS/MemoryDB", {"ClusterName": "prod"}, [MEMORYDB]),
    ("OurShop", {"ClusterName": "prod"}, [CLUSTER, EKS]),
    ("", {"ClusterName": "prod"}, [CLUSTER, EKS]),
    ("AWS/DynamoDB", {"TableName": "a"}, [TABLE + "a"]),
    ("OurShop", {"TableName": "a"}, [TABLE + "a"]),
    ("AWS/Cassandra", {"Keyspace": "shop", "TableName": "a"}, []),       # the same names in other services
    ("AWS/Timestream", {"DatabaseName": "shop", "TableName": "a"}, []),
    ("AWS/KinesisVideo", {"StreamName": "door"}, []),
    ("AWS/Connect", {"InstanceId": "0abc", "QueueName": "orders"}, []),
    ("AWS/IoT", {"RuleName": "nightly"}, []),
])
def test_the_namespace_says_whose_name_it_is(namespace, dims, own):
    assert projects.resource_arns(alarm(metrics=[metric(namespace, dims)])) == (own, [])


@pytest.mark.parametrize("value", ["two words", "a\nb", "x" * 600, "", "*"])
def test_a_log_field_that_is_no_resource_name_is_not_asked_for(aws, value):
    """What a log alarm is split by can hold anything, and AWS refuses the whole request for one bad ARN."""
    given = alarm(contributor={"id": "1", "attributes": {"QueueName": value, "FunctionName": "orders-api"}})
    assert projects.resource_arns(given) == ([FUNCTION], [])


@pytest.mark.parametrize("groups,own", [
    (["/ecs/orders"], [f"arn:aws:logs:{HERE}:log-group:/ecs/orders"]),
    (["/aws/lambda/orders-api"], [LOGS, FUNCTION]),
    ([LOGS + ":*"], [LOGS, FUNCTION]),
    ([LOGS.replace("123456789012", "999999999999")], []),
])
def test_log_groups_as_arns(groups, own):
    assert projects.resource_arns(alarm(logGroups=groups))[0] == own


def test_tag_lookups_match_the_real_aws_apis(aws, monkeypatch):
    cw = boto3.client("cloudwatch", region_name="eu-north-1")
    tagging = boto3.client("resourcegroupstaggingapi", region_name="eu-north-1")
    monkeypatch.setattr(alarms, "_CLIENT", [cw])
    monkeypatch.setattr(projects, "_CLIENTS", {"resourcegroupstaggingapi": tagging})
    tagged = {"ResourceARN": INSTANCE, "Tags": [{"Key": TAG, "Value": "orders-service"}]}
    with Stubber(cw) as s1, Stubber(tagging) as s2:
        s1.add_response("list_tags_for_resource", {"Tags": []}, {"ResourceARN": arn("all")})
        s1.add_response("describe_alarms", {"MetricAlarms": [{"AlarmName": "a", "AlarmArn": arn("a"), **METRIC}]},
                        {"AlarmNames": ["a"], "AlarmTypes": alarms.TYPES, "MaxRecords": 100})
        s1.add_response("list_tags_for_resource", {"Tags": []}, {"ResourceARN": arn("a")})
        s2.add_response("get_resources", {"ResourceTagMappingList": [], "PaginationToken": "p2"}, {"ResourceARNList": [INSTANCE]})
        s2.add_response("get_resources", {"ResourceTagMappingList": [tagged]}, {"ResourceARNList": [INSTANCE], "PaginationToken": "p2"})
        assert projects.decide_alarm(alarm("all", triggeringAlarms=[arn("a")], **COMPOSITE)).repo == "orders-service"
        s1.assert_no_pending_responses()


def test_scaling_group_lookup_matches_the_real_auto_scaling_api(monkeypatch):
    api = boto3.client("autoscaling", region_name="eu-north-1")
    monkeypatch.setattr(projects, "_CLIENTS", {"autoscaling": api})
    asked = {"Filters": [{"Name": "auto-scaling-group", "Values": ["orders-web"]}, {"Name": "key", "Values": [TAG]}], "MaxRecords": 100}
    found = {"ResourceId": "orders-web", "ResourceType": "auto-scaling-group", "Key": TAG, "Value": "orders-service", "PropagateAtLaunch": True}
    with Stubber(api) as s:
        s.add_response("describe_tags", {"Tags": [], "NextToken": "p2"}, asked)
        s.add_response("describe_tags", {"Tags": [found]}, {**asked, "NextToken": "p2"})
        assert projects._scaling_group_repos(["orders-web"], set()) == {"orders-service"}
        s.assert_no_pending_responses()


def test_the_disk_fix_reads_the_alarms_own_tag(aws):
    aws.alarm_tags = {arn("cpu"): {TAG: " orders-service "}}
    assert projects.alarm_repo(arn("cpu")) == "orders-service" and projects.alarm_repo(arn("other")) == ""
