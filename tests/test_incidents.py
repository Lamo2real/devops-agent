"""incidents: one record per investigation, claimed once."""

import boto3
from botocore.stub import ANY, Stubber

from devops_agent_lambdas import cases, incidents
from devops_agent_lambdas.table import Table
from memory_db import db  # noqa: F401

NOW = 1_800_000_000
ARN = "arn:aws:cloudwatch:eu-north-1:123456789012:alarm:symptom-orders-disk"
ALARM = {"name": "symptom-orders-disk", "arn": ARN, "region": "eu-north-1", "timestamp": "2026-12-11T10:00:00.000+0000"}
PROJECT = {"repo": "orders-service", "agent": {"agentSpaceId": "s", "id": "a1", "name": "Pixel"}}


def before_cases(task_id, alarm=ALARM, project=PROJECT, execution_id="", now=NOW):
    """A record as the release before the cases wrote it."""
    agent = project["agent"]
    cases.db().transact([{"put": {
        "pk": "INCIDENT", "sk": task_id, "state": incidents.INVESTIGATING, "agentSpaceId": agent["agentSpaceId"], "agentId": agent["id"],
        "agentName": agent["name"], "repo": project["repo"], "alarmName": alarm["name"], "alarmArn": alarm["arn"], "region": alarm["region"],
        "account": alarm.get("account") or "", "since": alarm["timestamp"], "createdAt": now, "updatedAt": now, "expires_at": now + 1,
        **({"executionId": execution_id} if execution_id else {})}}])


def test_a_claim_is_for_one_caller_and_a_dead_one_is_taken_over(db):  # noqa: F811
    before_cases("t")
    rivals = []
    db.before_write.append(lambda: rivals.append(incidents.claim("t", stale_before=NOW - 1800, now=NOW)))
    assert incidents.claim("t", stale_before=NOW - 1800, now=NOW) is False and rivals == [True]
    assert incidents.claim("t", stale_before=NOW - 1800, now=NOW + 10) is False
    assert incidents.claim("t", stale_before=NOW + 1, now=NOW + 1801) is True
    assert incidents.get("t")["attempts"] == 2
    incidents.update("t", {"state": incidents.PARKED})
    assert incidents.claim("t", stale_before=0, now=NOW) is True  # findings that came after all
    incidents.update("t", {"state": incidents.NEEDS_YOU})
    assert incidents.claim("t", stale_before=NOW * 2, now=NOW) is False
    assert incidents.claim("gone", stale_before=NOW * 2, now=NOW) is False


def test_an_older_record_gets_one_case(db):  # noqa: F811
    before_cases("t", execution_id="e")
    incidents.update("t", {"state": incidents.PR_OPEN, "prUrl": "https://github.com/a/b/pull/1", "reason": "It was full."}, now=NOW)
    old = incidents.get("t")
    cid = incidents.adopt(incidents.get("t"))
    assert incidents.adopt(old) == cid and len(db.all("CASE")) == 1 and db.jobs() == []
    case, record = cases.get(cid), incidents.get("t")
    assert case["state"] == "PR_OPEN" and case["links"]["pr"].endswith("/pull/1") and case["found"] == "It was full."
    assert record["caseId"] == old["caseId"] == cid and record["attempt"] == 1 and record["fixKey"] == ARN


def test_alarm_records_are_updated_field_by_field():
    """The router, the fixer and the disk fix share the record: writing it whole would lose their fields."""
    client = boto3.client("dynamodb", region_name="eu-north-1")
    cases.use(Table("acme-pilot-crew", client))
    try:
        with Stubber(client) as stub:
            stub.add_response("transact_write_items", {}, {"ClientRequestToken": ANY, "TransactItems": [{"Update": {
                "TableName": "acme-pilot-crew", "Key": {"pk": {"S": "ALARM"}, "sk": {"S": ARN}}, "UpdateExpression": "SET #n0 = :v0, #n1 = :v1",
                "ExpressionAttributeNames": {"#n0": "diskGib", "#n1": "expires_at"},
                "ExpressionAttributeValues": {":v0": {"N": "150"}, ":v1": {"N": str(1000 + incidents.KEEP_SECONDS)}}}}]})
            incidents.set_alarm_state(ARN, {"diskGib": 150}, now=1000)
            stub.assert_no_pending_responses()
    finally:
        cases.use(None)
