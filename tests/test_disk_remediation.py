"""disk_remediation tests. botocore's Stubber checks every request against the
real EC2, SSM and SNS API models, so a wrong parameter fails here."""

from datetime import datetime, timedelta, timezone

import json
import boto3
import pytest
from botocore.stub import ANY, Stubber

from devops_agent_lambdas import cases
from devops_agent_lambdas import disk_remediation as dr
from memory_db import db  # noqa: F401

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
INSTANCE = "i-0abc1234def567890"
VOLUME = "vol-0123456789abcdef0"
C1 = "11111111-2222-3333-4444-555555555555"
C2 = "66666666-7777-8888-9999-000000000000"
CFG = {"grow_percent": 50, "max_gib": 2048, "topic_arn": "arn:aws:sns:eu-north-1:123456789012:acme-pilot-owners",
       "report_document": "acme-pilot-disk-report", "grow_document": "acme-pilot-disk-grow",
       "prefixes": ["symptom-"], "project": "acme-pilot"}
REPORT = "source=/dev/nvme1n1\nfstype=xfs\nlayout=disk\ndisk=nvme1n1\nserial=vol0123456789abcdef0\nsize_kb=104857600\nused_kb=96468992\nused_pct=92%\ntop=/data/logs 61.0G;/data/db 25.2G;\n"
AFTER = "size_kb=157286400\nused_kb=96469000\nused_pct=62%\n"


ARN = "arn:aws:cloudwatch:eu-north-1:123456789012:alarm:symptom-orders-disk"


def event(name="symptom-orders-disk", metric="disk_used_percent", state="ALARM"):
    return {
        "detail-type": "CloudWatch Alarm State Change",
        "region": "eu-north-1", "account": "123456789012", "time": "2026-12-10T11:59:00Z",
        "detail": {
            "alarmName": name,
            "state": {"value": state, "reason": "Threshold Crossed: 92 > 90", "timestamp": "2026-12-10T11:59:00.000+0000"},
            "configuration": {"metrics": [{"id": "m1", "metricStat": {"metric": {
                "namespace": "CWAgent", "name": metric,
                "dimensions": {"InstanceId": INSTANCE, "path": "/data", "device": "nvme1n1", "fstype": "xfs"}}}}]},
        },
    }


def volume(tags=None, size=100, state="in-use", kind="gp3"):
    return {"VolumeId": VOLUME, "Size": size, "State": state, "VolumeType": kind,
            "Tags": [{"Key": k, "Value": v} for k, v in (tags or {}).items()]}


@pytest.fixture
def aws(monkeypatch):
    monkeypatch.setattr(dr.time, "sleep", lambda s: None)
    clients = {n: boto3.client(n, region_name="eu-north-1") for n in ("ec2", "ssm", "sns")}
    monkeypatch.setattr(dr, "_CLIENTS", clients)
    stubs = {n: Stubber(c) for n, c in clients.items()}
    for s in stubs.values():
        s.activate()
    yield stubs
    for s in stubs.values():
        s.assert_no_pending_responses()
        s.deactivate()


def expect_instance(stubs, tags=None):
    stubs["ec2"].add_response("describe_instances", {"Reservations": [{"Instances": [{
        "InstanceId": INSTANCE, "Tags": [{"Key": k, "Value": v} for k, v in (tags or {}).items()],
        "BlockDeviceMappings": [{"DeviceName": "/dev/xvda", "Ebs": {"VolumeId": "vol-0aaaaaaaaaaaaaaaa"}}]}]}]},
        {"InstanceIds": [INSTANCE]})


def expect_command(stubs, document, output, command_id):
    stubs["ssm"].add_response("send_command", {"Command": {"CommandId": command_id}},
                              {"DocumentName": document, "InstanceIds": [INSTANCE], "Parameters": {"MountPath": ["/data"]},
                               "TimeoutSeconds": ANY, "Comment": ANY})
    stubs["ssm"].add_response("get_command_invocation", {"Status": "Success", "StandardOutputContent": output},
                              {"CommandId": command_id, "InstanceId": INSTANCE})


def expect_publish(stubs, owner):
    stubs["sns"].add_response("publish", {"MessageId": "m1"}, {
        "TopicArn": CFG["topic_arn"], "Subject": ANY, "Message": ANY,
        "MessageAttributes": {"owner": {"DataType": "String", "StringValue": owner}}})


# --- parsing and deciding ---------------------------------------------------------------

def test_only_disk_alarms_with_our_prefix_in_alarm_are_handled():
    assert dr.parse_alarm(event(), ["symptom-"])["path"] == "/data"
    assert dr.parse_alarm(event(name="other-disk"), ["symptom-"]) is None
    assert dr.parse_alarm(event(metric="CPUUtilization"), ["symptom-"]) is None
    assert dr.parse_alarm(event(state="OK"), ["symptom-"]) is None


def test_volume_is_found_by_nvme_serial_or_device_name():
    assert dr.volume_for({"serial": "vol0123456789abcdef0", "disk": "nvme1n1"}, []) == VOLUME
    mappings = [{"DeviceName": "/dev/sdf", "Ebs": {"VolumeId": "vol-0fff"}}]
    assert dr.volume_for({"serial": "", "disk": "xvdf"}, mappings) == "vol-0fff"
    with pytest.raises(dr.Stop, match="not an EBS volume"):
        dr.volume_for({"serial": "", "disk": "dm-0"}, mappings)


@pytest.mark.parametrize("vol, mods, expected", [
    (volume({"devops-agent-disk-auto-grow": "true"}), [], ("grow", 150)),
    (volume(), [], "not tagged"),
    (volume({"devops-agent-disk-auto-grow": "true", "devops-agent-disk-max-gib": "120"}), [], ("grow", 120)),
    (volume({"devops-agent-disk-auto-grow": "true", "devops-agent-disk-max-gib": "100"}), [], "allowed maximum of 100"),
    (volume({"devops-agent-disk-auto-grow": "true"}, size=2048), [], "allowed maximum of 2048"),
    (volume({"devops-agent-disk-auto-grow": "true"}, kind="standard", size=1000), [], ("grow", 1024)),
    (volume({"devops-agent-disk-auto-grow": "true"}), [{"ModificationState": "optimizing", "StartTime": NOW - timedelta(hours=1), "OriginalSize": 60, "TargetSize": 100}],
     "still working on the last change"),
    (volume({"devops-agent-disk-auto-grow": "true"}), [{"ModificationState": "modifying", "StartTime": NOW - timedelta(minutes=2), "OriginalSize": 100, "TargetSize": 150}],
     ("wait", 150)),
    # A new type or speed is no new space: nothing to wait for.
    (volume({"devops-agent-disk-auto-grow": "true"}), [{"ModificationState": "optimizing", "StartTime": NOW, "OriginalSize": 100, "TargetSize": 100}],
     "still working on the last change"),
    (volume({"devops-agent-disk-auto-grow": "true"}), [{"ModificationState": "completed", "StartTime": NOW - timedelta(hours=2)}], ("grow", 150)),
    (volume({"devops-agent-disk-auto-grow": "true"}), [{"ModificationState": "completed", "StartTime": NOW - timedelta(hours=7)}], ("grow", 150)),
    (volume({"devops-agent-disk-auto-grow": "true"}, size=1), [], ("grow", 2)),
    (volume({"devops-agent-disk-auto-grow": "TRUE"}), [], "exactly true"),
])
def test_decide(vol, mods, expected):
    action, value = dr.decide(vol, mods, CFG, NOW)
    if isinstance(expected, tuple):
        assert (action, value) == expected
    else:
        assert action == "notify" and expected in value


# --- whole runs ---------------------------------------------------------------------------

TAGGED = {"devops-agent-disk-auto-grow": "true"}


def expect_up_to_decision(aws, vol_tags=TAGGED, report=REPORT, owner_tags=None):
    expect_instance(aws, owner_tags)
    expect_command(aws, "acme-pilot-disk-report", report, C1)
    aws["ec2"].add_response("describe_volumes", {"Volumes": [volume(vol_tags)]}, {"VolumeIds": [VOLUME]})
    aws["ec2"].add_response("describe_volumes_modifications", {"VolumesModifications": []}, {"VolumeIds": [VOLUME]})


def expect_snapshot_and_resize(aws, stale_first=False):
    aws["ec2"].add_response("create_snapshot", {"SnapshotId": "snap-1", "State": "pending"},
                            {"VolumeId": VOLUME, "Description": ANY, "TagSpecifications": ANY})
    aws["ec2"].add_response("describe_snapshots", {"Snapshots": [{"SnapshotId": "snap-1", "State": "pending"}]}, {"SnapshotIds": ["snap-1"]})
    aws["ec2"].add_response("modify_volume", {"VolumeModification": {"VolumeId": VOLUME, "TargetSize": 150}}, {"VolumeId": VOLUME, "Size": 150})
    if stale_first:  # an older, finished change is all EC2 shows at first
        aws["ec2"].add_response("describe_volumes_modifications", {"VolumesModifications": [
            {"ModificationState": "completed", "TargetSize": 100}]}, {"VolumeIds": [VOLUME]})
    aws["ec2"].add_response("describe_volumes_modifications", {"VolumesModifications": [
        {"ModificationState": "optimizing", "TargetSize": 150}]}, {"VolumeIds": [VOLUME]})


def expect_growing(aws):
    expect_snapshot_and_resize(aws)
    expect_command(aws, "acme-pilot-disk-grow", AFTER, C2)
    aws["ec2"].add_response("describe_snapshots", {"Snapshots": [{"SnapshotId": "snap-1", "State": "completed"}]}, {"SnapshotIds": ["snap-1"]})


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(dr, "notify", lambda cfg, owner, subject, lines: out.append((owner, subject, "\n".join(lines))))
    return out


def run():
    return dr.remediate(dr.parse_alarm(event(), ["symptom-"]), CFG, NOW)


def test_tagged_volume_is_snapshotted_then_grown_and_owner_told(aws):
    expect_up_to_decision(aws, owner_tags={"devops-agent-owner": "payments"})
    expect_snapshot_and_resize(aws, stale_first=True)
    expect_command(aws, "acme-pilot-disk-grow", AFTER, C2)
    aws["ec2"].add_response("describe_snapshots", {"Snapshots": [{"SnapshotId": "snap-1", "State": "completed"}]}, {"SnapshotIds": ["snap-1"]})
    expect_publish(aws, "payments")
    assert run() == {"action": "grown", "volume": VOLUME, "size": 150, "snapshot": "snap-1"}


def test_success_message_says_what_was_done(aws, sent):
    expect_up_to_decision(aws)
    expect_snapshot_and_resize(aws)
    expect_command(aws, "acme-pilot-disk-grow", AFTER, C2)
    aws["ec2"].add_response("describe_snapshots", {"Snapshots": [{"SnapshotId": "snap-1", "State": "pending"}]}, {"SnapshotIds": ["snap-1"]})
    assert run()["action"] == "grown"
    owner, subject, body = sent[0]
    assert owner == "" and subject.startswith("Disk grown")
    assert "100 -> 150 GiB" in body and "62% used" in body and "still being copied" in body
    assert "set its size to 150 GiB" in body and "volume_size" in body  # the owner's Terraform must follow


def test_untagged_volume_is_left_alone_and_owner_told(aws, sent):
    expect_up_to_decision(aws, vol_tags={}, owner_tags={"devops-agent-owner": "payments"})
    assert run()["action"] == "notified"
    owner, subject, body = sent[0]
    assert owner == "payments" and "action needed" in subject
    assert "Nothing was changed" in body and "92% used" in body and "/data/logs 61.0G" in body
    assert "tag it devops-agent-disk-auto-grow=true" in body


def test_tag_value_must_be_exactly_true_like_iam(aws, sent):
    expect_up_to_decision(aws, vol_tags={"devops-agent-disk-auto-grow": "True"})
    result = run()
    assert result["action"] == "notified" and "exactly true" in result["reason"]


def test_lvm_is_refused_before_anything_changes(aws, sent):
    expect_instance(aws)
    expect_command(aws, "acme-pilot-disk-report", REPORT.replace("layout=disk", "layout=lvm"), C1)
    result = run()  # no describe_volumes, snapshot or resize: the stubber would fail on them
    assert result["action"] == "notified" and "LVM" in result["reason"]
    assert "Nothing was changed" in sent[0][2]


def test_failed_snapshot_means_the_volume_is_not_touched(aws, sent):
    expect_up_to_decision(aws)
    aws["ec2"].add_response("create_snapshot", {"SnapshotId": "snap-1"}, {"VolumeId": VOLUME, "Description": ANY, "TagSpecifications": ANY})
    aws["ec2"].add_response("describe_snapshots", {"Snapshots": [{"SnapshotId": "snap-1", "State": "error"}]}, {"SnapshotIds": ["snap-1"]})
    result = run()  # the stubber fails the test on any modify_volume call
    assert result["action"] == "notified" and "snapshot" in result["reason"]
    assert "the volume itself was not changed" in sent[0][2]


def test_grow_document_failure_after_resize_says_what_is_left(aws, sent):
    expect_up_to_decision(aws)
    expect_snapshot_and_resize(aws)
    aws["ssm"].add_response("send_command", {"Command": {"CommandId": C2}}, {
        "DocumentName": "acme-pilot-disk-grow", "InstanceIds": [INSTANCE], "Parameters": {"MountPath": ["/data"]},
        "TimeoutSeconds": ANY, "Comment": ANY})
    aws["ssm"].add_response("get_command_invocation", {"Status": "Failed", "StandardOutputContent": "file system did not grow"},
                            {"CommandId": C2, "InstanceId": INSTANCE})
    result = run()
    assert result["action"] == "resized"
    owner, subject, body = sent[0]
    assert "resized, file system not grown" in subject
    assert "resized to 150 GiB" in body and "snap-1" in body and "xfs_growfs -d /data" in body
    assert "tag it" not in body and "set its size to 150 GiB" in body
    todo = body.split("What to do now:\n", 1)[1]
    assert todo.startswith("- Finish on the server:\n    sudo xfs_growfs -d /data\n- If this disk is defined in Terraform")


def test_unchanged_size_is_not_reported_as_grown(aws, sent):
    expect_up_to_decision(aws)
    expect_snapshot_and_resize(aws)
    expect_command(aws, "acme-pilot-disk-grow", "size_kb=104857600\nused_kb=96468992\nused_pct=92%\n", C2)
    result = run()
    assert result["action"] == "resized" and "did not grow" in result["reason"]


def test_too_little_time_left_changes_nothing(aws, sent):
    expect_up_to_decision(aws)
    aws["ec2"].add_response("create_snapshot", {"SnapshotId": "snap-1"}, {"VolumeId": VOLUME, "Description": ANY, "TagSpecifications": ANY})
    aws["ec2"].add_response("describe_snapshots", {"Snapshots": [{"SnapshotId": "snap-1", "State": "pending"}]}, {"SnapshotIds": ["snap-1"]})
    remaining = iter([800_000] * 2 + [300_000] * 10)  # report, snapshot wait; then the resize check
    result = dr.remediate(dr.parse_alarm(event(), ["symptom-"]), CFG, NOW, dr.Clock(lambda: next(remaining)))
    assert result["action"] == "notified" and "not enough time" in result["reason"]


def test_metric_math_alarm_is_reported_not_fixed(sent):
    ev = event()
    ev["detail"]["configuration"]["metrics"].append({"id": "e1", "expression": "MAX(METRICS())", "returnData": True})
    alarm = dr.parse_alarm(ev, ["symptom-"])
    result = dr.remediate(alarm, CFG, NOW)
    assert result["action"] == "notified" and "metric math" in result["reason"]


def test_alarm_without_instance_dimension_notifies(sent):
    alarm = dr.parse_alarm(event(), ["symptom-"]) | {"instance": ""}
    assert dr.remediate(alarm, CFG, NOW)["action"] == "notified"
    assert sent[0][0] == ""


# --- the alarm's case ----------------------------------------------------------------------------

class Case:
    """The case of the alarm, and what the disk fix said on it."""

    def __init__(self, memory):
        self.db, self.id = memory, ""

    def open(self):
        self.id = dr.open_case(with_arn())
        return self.id

    @property
    def told(self):
        return [j["note"] for j in self.db.jobs("say")]

    @property
    def disk(self):
        return cases.get(self.id).get("disk")


def with_arn(evt=None):
    return {**(evt or event()), "resources": [ARN]}


@pytest.fixture
def case(db, monkeypatch):  # noqa: F811
    """The crew room is on and the alarm has its case; run() works on it."""
    monkeypatch.setenv("CREW_TABLE_NAME", "acme-pilot-crew")
    monkeypatch.setattr(dr.alarms, "tags", lambda alarm, keys: {})
    out = Case(db)
    parse = dr.parse_alarm

    def parsed(evt, prefixes):
        alarm = parse(with_arn(evt), prefixes)
        return alarm and {**alarm, "caseId": out.id or out.open()}
    monkeypatch.setattr(dr, "parse_alarm", parsed)
    return out


def test_grown_disk_is_told_on_the_case_which_does_not_move(aws, sent, case):
    expect_up_to_decision(aws)
    expect_snapshot_and_resize(aws)
    expect_command(aws, "acme-pilot-disk-grow", AFTER, C2)
    aws["ec2"].add_response("describe_snapshots", {"Snapshots": [{"SnapshotId": "snap-1", "State": "completed"}]}, {"SnapshotIds": ["snap-1"]})
    run()
    (msg,) = case.told
    assert msg["key"] == "disk" and msg["kind"] == "update" and "made it bigger" in msg["headline"]
    assert "from 100 GB to 150 GB" in msg["did"] and "62% full" in msg["did"] and "snap-1" in msg["did"]
    assert len(msg["todo"]) == 1 and "set its size to 150 GB" in msg["todo"][0] and "deploy fails" in msg["todo"][0]
    assert case.disk["result"] == "grown" and "150 GB" in case.disk["text"]
    assert cases.get(case.id)["state"] == "NEW" and len(case.db.jobs("start")) == 1  # the investigation starts as always


def test_an_aws_error_during_the_resize_tells_the_owner_once_and_fails_the_run(aws, sent):
    expect_up_to_decision(aws)
    aws["ec2"].add_response("create_snapshot", {"SnapshotId": "snap-1", "State": "pending"},
                            {"VolumeId": VOLUME, "Description": ANY, "TagSpecifications": ANY})
    aws["ec2"].add_response("describe_snapshots", {"Snapshots": [{"SnapshotId": "snap-1", "State": "pending"}]}, {"SnapshotIds": ["snap-1"]})
    aws["ec2"].add_client_error("modify_volume", "UnauthorizedOperation", "not allowed")
    with pytest.raises(dr.ClientError):
        run()
    assert len(sent) == 1
    _, subject, body = sent[0]
    assert "automatic fix failed" in subject and "UnauthorizedOperation" in body and "snap-1" in body


def test_disk_that_could_not_be_grown_is_told_on_the_case(aws, sent, case):
    expect_up_to_decision(aws, vol_tags={})
    run()
    (msg,) = case.told
    assert "could not make it bigger" in msg["headline"] and "not tagged" in msg["why"]
    assert "92% full" in msg["happened"] and any("devops-agent-disk-auto-grow=true" in t for t in msg["todo"])
    assert case.disk["result"] == "not-grown" and cases.get(case.id)["state"] == "NEW"


def test_without_the_crew_room_only_the_email_goes_out(aws, sent, monkeypatch):
    monkeypatch.delenv("CREW_TABLE_NAME", raising=False)
    for name in ("open_alarm", "route_of", "paused", "say", "update", "db"):
        monkeypatch.setattr(dr.cases, name, lambda *a, **k: pytest.fail("the crew room is off"))
    monkeypatch.setattr(dr, "settings", lambda: CFG)
    monkeypatch.setattr(dr.alarms, "tags", lambda *a: pytest.fail("the crew room is off"))
    expect_up_to_decision(aws, vol_tags={})
    assert dr.handler(with_arn())["action"] == "notified" and len(sent) == 1


def test_grown_disk_whose_snapshot_check_failed_is_still_reported_fixed(aws, sent, case):
    expect_up_to_decision(aws)
    expect_snapshot_and_resize(aws)
    expect_command(aws, "acme-pilot-disk-grow", AFTER, C2)
    aws["ec2"].add_client_error("describe_snapshots", "RequestLimitExceeded", "slow down")
    result = run()  # no raise: a retry must not grow the disk again
    assert result["action"] == "grown" and result["size"] == 150
    assert [m["key"] for m in case.told] == ["disk"] and case.disk["result"] == "grown"
    assert "Disk grown" in sent[0][1] and "could not be read" in sent[0][2]


def test_failed_email_after_growing_does_not_turn_the_case_into_not_fixed(aws, monkeypatch, case):
    expect_up_to_decision(aws)
    expect_snapshot_and_resize(aws)
    expect_command(aws, "acme-pilot-disk-grow", AFTER, C2)
    aws["ec2"].add_response("describe_snapshots", {"Snapshots": [{"SnapshotId": "snap-1", "State": "completed"}]}, {"SnapshotIds": ["snap-1"]})
    from botocore.exceptions import ClientError

    def broken(*a):
        raise ClientError({"Error": {"Code": "KMSAccessDenied", "Message": "no"}}, "Publish")
    monkeypatch.setattr(dr, "notify", broken)
    assert run()["action"] == "grown"
    assert [m["key"] for m in case.told] == ["disk"] and case.disk["result"] == "grown"


def test_fixed_message_says_when_there_is_no_backup(aws, sent, case):
    expect_up_to_decision(aws)
    expect_snapshot_and_resize(aws)
    expect_command(aws, "acme-pilot-disk-grow", AFTER, C2)
    aws["ec2"].add_response("describe_snapshots", {"Snapshots": [{"SnapshotId": "snap-1", "State": "error"}]}, {"SnapshotIds": ["snap-1"]})
    run()
    assert "no copy from before the change" in case.told[0]["did"] and "backup copy was started" not in case.told[0]["did"]


@pytest.mark.parametrize("chosen,alarm_tag,volume_tag,grown", [
    ("", "", "orders-service", False),
    ("", "orders-service", "other-repo", False),
    ("orders-service", "other-repo", "other-repo", False),  # what a person chose wins, like in the alarm router
    ("other-repo", "orders-service", "orders-service", True),
    ("", "", "", True),            # no project
])
def test_only_a_project_set_to_look_and_tell_stops_the_disk_fix(aws, sent, case, monkeypatch, chosen, alarm_tag, volume_tag, grown):
    case.db.items[("REPO", "orders-service")] = {"pk": "REPO", "sk": "orders-service", "policy": "look"}
    case.db.items[("REPO", "other-repo")] = {"pk": "REPO", "sk": "other-repo", "policy": ""}
    monkeypatch.setattr(dr.alarms, "tags", lambda alarm, keys: {"devops-agent-repo": alarm_tag} if alarm_tag else {})
    if chosen:
        cases.decide(ARN, "a person", repo=chosen)
    expect_up_to_decision(aws, vol_tags={**TAGGED, **({"devops-agent-repo": volume_tag} if volume_tag else {})})
    if grown:
        expect_growing(aws)
    result = run()  # the stubber fails the test on any snapshot or resize
    assert result["action"] == ("grown" if grown else "notified")
    if not grown:
        assert "look and tell only" in result["reason"] and "Nothing was changed" in sent[0][2]
        assert case.disk["result"] == "not-grown" and "Look and tell only" in case.told[0]["todo"][1]


def test_a_paused_agent_grows_nothing(aws, sent, case):
    cases.set_pause(True, "a person")
    expect_up_to_decision(aws)
    assert "paused" in run()["reason"] and case.disk["result"] == "not-grown" and len(sent) == 1


def test_a_crew_table_that_does_not_answer_never_stops_the_disk_fix(aws, sent, case, monkeypatch):
    case.open()

    def broken(*a, **k):
        raise dr.ClientError({"Error": {"Code": "ThrottlingException", "Message": "slow down"}}, "GetItem")
    for name in ("get", "query", "transact"):
        monkeypatch.setattr(case.db, name, broken)
    expect_up_to_decision(aws, vol_tags={**TAGGED, "devops-agent-repo": "orders-service"})
    expect_growing(aws)
    assert run()["action"] == "grown" and len(sent) == 1
    assert dr.open_case(with_arn()) == ""


def test_the_case_is_the_one_of_the_alarm_router(case, monkeypatch):
    seen = []
    monkeypatch.setattr(dr, "settings", lambda: CFG)
    monkeypatch.setattr(dr, "remediate", lambda alarm, cfg, now, clock: seen.append(alarm["caseId"]) or {})
    made, answer = cases.open_alarm(dr.alarm_trigger.parse_alarm_event(with_arn()), 60)
    case.id = "unused"
    monkeypatch.setattr(dr, "parse_alarm", lambda evt, prefixes: {"name": "symptom-orders-disk", "arn": ARN})
    dr.handler(with_arn())
    assert seen == [made["sk"]] and answer == "new" and len(case.db.all("CASE")) == 1
    cases.decide(ARN, "a person", ignore=True)
    assert dr.handler(with_arn()) == {"action": "ignored"}
    assert len(seen) == 1 and dr.open_case(with_arn()) == ""  # ignored: the disk is left alone too, as the screen says


def test_a_second_run_on_the_same_case_that_makes_the_disk_bigger_after_all_is_told(aws, sent, case):
    expect_up_to_decision(aws, vol_tags={})
    run()
    expect_up_to_decision(aws)
    expect_growing(aws)
    run()
    assert [m["key"] == "disk" for m in case.told] == [True, False] and "made it bigger" in case.told[1]["headline"]
    assert case.disk["result"] == "grown" and case.disk["size"]


@pytest.mark.parametrize("size,told", [(150, 1), (225, 2)])
def test_a_disk_that_grows_again_is_told_with_its_new_size(monkeypatch, case, size, told):
    alarm = {"caseId": case.open(), "name": "a", "instance": "i-1", "path": "/data"}
    clock = iter(range(2_000_000_000, 2_000_000_100))
    monkeypatch.setattr(dr.time, "time", lambda: next(clock))
    dr.grown_message(alarm, {"Size": 100}, 150, {"snapshot": "snap-1"}, {"used_pct": "61%"})
    dr.grown_message(alarm, {"Size": 100 if size == 150 else 150}, size, {"snapshot": "snap-2"}, {"used_pct": "60%"})
    assert len(case.told) == told and f"{size} GB" in case.told[-1]["did"]


@pytest.mark.parametrize("resized", [False, True])
def test_a_failed_email_does_not_keep_bad_news_from_the_case(aws, monkeypatch, case, resized):
    if resized:
        expect_up_to_decision(aws)
        expect_snapshot_and_resize(aws)
        aws["ssm"].add_client_error("send_command", "InvalidInstanceId", "the server does not answer")
    else:
        expect_up_to_decision(aws, vol_tags={})

    def broken(*a):
        raise dr.ClientError({"Error": {"Code": "KMSAccessDenied", "Message": "no"}}, "Publish")
    monkeypatch.setattr(dr, "notify", broken)
    with pytest.raises(dr.ClientError):
        run()
    (msg,) = case.told
    assert case.disk["result"] == "not-grown" and ("last step failed" if resized else "could not make it bigger") in msg["headline"]


def test_an_early_stop_is_told_on_the_case(sent, case):
    # A metric-math alarm stops before any instance or volume is read.
    evt = event()
    evt["detail"]["configuration"]["metrics"].append({"id": "e1", "expression": "MAX(METRICS())", "returnData": True})
    assert dr.remediate(dr.parse_alarm(evt, ["symptom-"]), CFG, NOW)["action"] == "notified"
    assert "metric math" in case.told[0]["why"]


# --- a disk is never bought bigger without use ------------------------------------------------

GIB = 1024 ** 3


def part_report(disk_gib=100, part_gib=100, fs_gib=99, last="yes", growpart="yes", used_gib=92):
    """A disk of disk_gib whose partition starts at 1 MiB."""
    return ("source=/dev/nvme1n1p1\nfstype=ext4\nlayout=part\ndisk=nvme1n1\nserial=vol0123456789abcdef0\n"
            f"part_bytes={part_gib * GIB - 2 ** 21}\npart_end_bytes={part_gib * GIB - 2 ** 20}\n"
            f"last_partition={last}\ngrowpart={growpart}\n"
            f"size_kb={fs_gib * 2 ** 20}\nused_kb={used_gib * 2 ** 20}\nused_pct=93%\n")


def expect_volume(aws, size, mods=(), tags=TAGGED):
    aws["ec2"].add_response("describe_volumes", {"Volumes": [volume(tags, size=size)]}, {"VolumeIds": [VOLUME]})
    expect_mods(aws, *mods)


def expect_mods(aws, *mods):
    aws["ec2"].add_response("describe_volumes_modifications", {"VolumesModifications": list(mods)}, {"VolumeIds": [VOLUME]})


def resizing(state="optimizing", minutes=2, before=100, after=150):
    return {"ModificationState": state, "OriginalSize": before, "TargetSize": after, "StartTime": NOW - timedelta(minutes=minutes)}


def clock(seconds=900):
    """Every look at the clock is 20 seconds later."""
    left = iter(range(seconds, -100000, -20))
    return dr.Clock(lambda: next(left) * 1000)


@pytest.mark.parametrize("over,why,todo", [
    ({"growpart": "no"}, "no growpart", "cloud-guest-utils"),
    ({"last": "no"}, "not on the last partition", "a disk of its own"),
])
def test_a_disk_whose_partition_cannot_follow_is_not_resized(aws, sent, case, over, why, todo):
    expect_up_to_decision(aws, report=part_report(**over))
    result = run()  # the stubber fails the test on any snapshot or resize
    assert result["action"] == "notified" and why in result["reason"]
    assert "Nothing was changed" in sent[0][2] and todo in sent[0][2]
    assert todo in " ".join(case.told[0]["todo"]) and "make the disk bigger" not in " ".join(case.told[0]["todo"])


def test_a_partitioned_disk_that_can_follow_is_grown(aws, sent):
    expect_up_to_decision(aws, report=part_report())
    expect_snapshot_and_resize(aws)
    expect_command(aws, "acme-pilot-disk-grow", f"size_kb={148 * 2 ** 20}\nused_kb=1\nused_pct=62%\n", C2)
    aws["ec2"].add_response("describe_snapshots", {"Snapshots": [{"SnapshotId": "snap-1", "State": "completed"}]}, {"SnapshotIds": ["snap-1"]})
    assert run()["action"] == "grown"


@pytest.mark.parametrize("report", [
    part_report(disk_gib=150),                                # the partition never followed
    part_report(disk_gib=150, part_gib=150, fs_gib=99),       # the partition did, the file system did not
    REPORT,                                                   # no partition at all
])
@pytest.mark.parametrize("mods", [(), (resizing(minutes=120),), (resizing("completed", minutes=120),)])
def test_a_volume_already_bigger_than_its_file_system_is_not_resized_again(aws, sent, case, report, mods):
    expect_instance(aws)
    expect_command(aws, "acme-pilot-disk-report", report, C1)
    expect_volume(aws, 150, mods, {**TAGGED, "devops-agent-repo": "orders-service"})
    expect_command(aws, "acme-pilot-disk-grow", f"size_kb={148 * 2 ** 20}\nused_kb=1\nused_pct=62%\n", C2)
    assert run() == {"action": "file-system-grown", "volume": VOLUME, "size": 150}
    assert [m["key"] for m in case.told] == ["disk"] and case.disk["result"] == "grown" and "already 150 GB" in case.told[0]["did"]
    assert "Disk grown" in sent[0][1] and "62% used" in sent[0][2]


def test_three_alarms_with_a_failing_last_step_buy_one_resize(aws, sent, case):
    def failing_grow():
        aws["ssm"].add_response("send_command", {"Command": {"CommandId": C2}}, {
            "DocumentName": "acme-pilot-disk-grow", "InstanceIds": [INSTANCE], "Parameters": {"MountPath": ["/data"]},
            "TimeoutSeconds": ANY, "Comment": ANY})
        aws["ssm"].add_response("get_command_invocation", {"Status": "Failed", "StandardOutputContent": "growpart failed"},
                                {"CommandId": C2, "InstanceId": INSTANCE})
    expect_up_to_decision(aws, report=part_report())
    expect_snapshot_and_resize(aws)
    failing_grow()
    assert run()["action"] == "resized"
    for _ in range(2):  # the stubber fails the test on a second snapshot or resize
        expect_instance(aws)
        expect_command(aws, "acme-pilot-disk-report", part_report(), C1)
        expect_volume(aws, 150, [resizing("completed", minutes=24 * 60)], {**TAGGED, "devops-agent-repo": "orders-service"})
        failing_grow()
        result = run()
        assert result["action"] == "notified" and "already 150 GB" in result["reason"]
    assert "sudo env TMPDIR=/dev/shm growpart /dev/nvme1n1" in case.told[0]["todo"][0]
    assert "growpart failed" in sent[-1][2]


@pytest.mark.parametrize("fs_gib,part_gib,unused", [
    (98, 100, False),   # ext4 keeps about 2% for itself
    (19, 20, False),
    (0, 1, False),      # too small to tell, and less than any resize adds
    (90, 100, True),    # the smallest growth, 10 percent
])
def test_normal_file_system_overhead_is_not_unused_space(fs_gib, part_gib, unused):
    report = dr.parse_report(part_report(part_gib=part_gib, fs_gib=fs_gib))
    assert dr.has_unused_space(report, part_gib) is unused


# --- two alarms on one disk --------------------------------------------------------------------

def test_a_second_alarm_waits_for_the_first_ones_resize_and_stays_quiet(aws, sent, case):
    expect_instance(aws)
    expect_command(aws, "acme-pilot-disk-report", REPORT, C1)
    expect_volume(aws, 100, [resizing("modifying")])
    expect_mods(aws, resizing("modifying"))
    expect_command(aws, "acme-pilot-disk-report", REPORT, C1)
    expect_mods(aws, resizing())
    expect_command(aws, "acme-pilot-disk-report", AFTER, C1)
    expect_mods(aws, resizing())
    result = dr.remediate(dr.parse_alarm(event(), ["symptom-"]), CFG, NOW, clock())  # never runs the grow document
    assert result == {"action": "grown-by-another-run", "volume": VOLUME, "size": 150}
    assert sent == [] and case.told == [] and case.disk["result"] == "grown"  # the other run tells


def test_a_resize_by_someone_else_that_does_not_help_in_time_tells_the_owner(aws, sent, case):
    expect_instance(aws, {"devops-agent-repo": "orders-service"})
    expect_command(aws, "acme-pilot-disk-report", REPORT, C1)
    expect_volume(aws, 150, [resizing()])
    expect_mods(aws, resizing())
    expect_command(aws, "acme-pilot-disk-report", REPORT, C1)
    expect_mods(aws, resizing())
    result = dr.remediate(dr.parse_alarm(event(), ["symptom-"]), CFG, NOW, clock(160))
    assert result["action"] == "notified" and "already being made bigger" in result["reason"]
    assert case.disk["result"] == "not-grown" and "If it is still full" in case.told[0]["todo"][0]


def test_a_disk_filling_up_again_right_after_a_resize_is_not_hidden(aws, sent):
    expect_instance(aws)
    expect_command(aws, "acme-pilot-disk-report", f"{REPORT}size_kb={149 * 2 ** 20}\nused_kb={140 * 2 ** 20}\n", C1)
    expect_volume(aws, 150, [resizing()])
    expect_mods(aws, resizing())
    result = run()
    assert result["action"] == "notified" and "filling up again" in result["reason"] and len(sent) == 1


@pytest.mark.parametrize("data,action", [
    ('{"threshold": 80.0}', "notified"),
    ('{"threshold": 86}', "notified"),
    ('{"threshold": 90.0}', "grown-by-another-run"),
    ("{}", "grown-by-another-run"), ("not json", "grown-by-another-run"), ("[]", "grown-by-another-run"),
    ('{"threshold": null}', "grown-by-another-run"), (None, "grown-by-another-run"),
])
def test_a_small_resize_that_leaves_the_disk_above_its_limit_is_not_hidden(aws, sent, data, action):
    evt = event()
    evt["detail"]["state"]["reasonData"] = data
    expect_instance(aws)
    expect_command(aws, "acme-pilot-disk-report",
                   f"{REPORT}size_kb={104 * 2 ** 20}\nused_kb={90 * 2 ** 20}\nused_pct=86%\n", C1)
    expect_volume(aws, 105, [resizing(after=105, minutes=10)])
    expect_mods(aws, resizing(after=105, minutes=10))
    result = dr.remediate(dr.parse_alarm(evt, ["symptom-"]), CFG, NOW)
    assert result["action"] == action
    if action == "notified":
        assert "still, or again, above its alarm limit" in result["reason"] and len(sent) == 1
    else:
        assert sent == []


SNAPSHOT_LIMITS = ["SnapshotCreationPerVolumeRateExceeded", "ConcurrentSnapshotLimitExceeded"]


@pytest.mark.parametrize("code", SNAPSHOT_LIMITS)
@pytest.mark.parametrize("state", ["modifying", "completed"])
def test_two_alarms_at_the_same_moment_wait_for_the_first_ones_resize(aws, sent, case, code, state):
    expect_up_to_decision(aws)
    aws["ec2"].add_client_error("create_snapshot", code, "wait")
    expect_mods(aws)  # the first run has its snapshot, but did not resize yet
    aws["ec2"].add_client_error("create_snapshot", code, "wait")
    expect_mods(aws, resizing(state))
    expect_mods(aws, resizing(state))
    expect_command(aws, "acme-pilot-disk-report", AFTER, C2)
    expect_mods(aws, resizing(state))
    assert dr.remediate(dr.parse_alarm(event(), ["symptom-"]), CFG, NOW, clock())["action"] == "grown-by-another-run"
    assert sent == [] and case.told == [] and case.disk["result"] == "grown"  # the other run tells


def test_a_snapshot_limit_without_another_resize_is_tried_again(aws, sent):
    expect_up_to_decision(aws)
    aws["ec2"].add_client_error("create_snapshot", SNAPSHOT_LIMITS[0], "wait")
    expect_mods(aws, resizing("failed"))  # an older change that never happened
    expect_snapshot_and_resize(aws)
    expect_command(aws, "acme-pilot-disk-grow", AFTER, C2)
    aws["ec2"].add_response("describe_snapshots", {"Snapshots": [{"SnapshotId": "snap-1", "State": "completed"}]}, {"SnapshotIds": ["snap-1"]})
    assert run()["action"] == "grown" and len(sent) == 1


def test_a_snapshot_limit_that_stays_is_reported(aws, sent):
    expect_up_to_decision(aws)
    for _ in range(3):
        aws["ec2"].add_client_error("create_snapshot", SNAPSHOT_LIMITS[1], "wait")
        expect_mods(aws)
    aws["ec2"].add_client_error("create_snapshot", SNAPSHOT_LIMITS[1], "wait")
    with pytest.raises(dr.ClientError):
        run()
    assert len(sent) == 1 and "automatic fix failed" in sent[0][1]


@pytest.mark.parametrize("code", ["IncorrectModificationState", "VolumeModificationRateExceeded"])
def test_losing_the_race_to_resize_waits_for_the_winner(aws, sent, case, code):
    expect_up_to_decision(aws)
    aws["ec2"].add_response("create_snapshot", {"SnapshotId": "snap-1", "State": "pending"},
                            {"VolumeId": VOLUME, "Description": ANY, "TagSpecifications": ANY})
    aws["ec2"].add_response("describe_snapshots", {"Snapshots": [{"SnapshotId": "snap-1", "State": "pending"}]}, {"SnapshotIds": ["snap-1"]})
    aws["ec2"].add_client_error("modify_volume", code, "in progress")
    if code == "VolumeModificationRateExceeded":
        expect_mods(aws, resizing())
    expect_mods(aws, resizing())
    expect_command(aws, "acme-pilot-disk-report", AFTER, C2)
    expect_mods(aws, resizing())
    assert dr.remediate(dr.parse_alarm(event(), ["symptom-"]), CFG, NOW, clock())["action"] == "grown-by-another-run"
    assert sent == [] and case.told == [] and case.disk["result"] == "grown"  # the other run tells


def test_the_aws_limit_on_changes_is_reported_in_its_own_words(aws, sent):
    expect_up_to_decision(aws)
    aws["ec2"].add_response("create_snapshot", {"SnapshotId": "snap-1", "State": "pending"},
                            {"VolumeId": VOLUME, "Description": ANY, "TagSpecifications": ANY})
    aws["ec2"].add_response("describe_snapshots", {"Snapshots": [{"SnapshotId": "snap-1", "State": "pending"}]}, {"SnapshotIds": ["snap-1"]})
    aws["ec2"].add_client_error("modify_volume", "VolumeModificationRateExceeded", "Wait until 18:00 UTC.")
    expect_mods(aws, resizing("completed", minutes=60))
    result = run()
    assert result["action"] == "notified" and "Wait until 18:00 UTC." in result["reason"]


# --- the real size, for the code fixes -----------------------------------------------------------

@pytest.mark.parametrize("fixes,kept", [("true", [100, 150]), ("false", [])])
def test_the_new_size_is_kept_for_the_code_fix(aws, sent, monkeypatch, fixes, kept):
    monkeypatch.setenv("CREW_TABLE_NAME", "acme-pilot-crew")
    monkeypatch.setenv("CODE_FIXES_ENABLED", fixes)
    monkeypatch.setattr(dr, "alarm_repo", lambda alarm: "")
    monkeypatch.setattr(dr, "check_allowed", lambda repo: None)
    noted = []
    monkeypatch.setattr(dr.incidents, "set_alarm_state", lambda arn, fields: noted.append((arn, fields["diskGib"])))
    expect_up_to_decision(aws)
    expect_snapshot_and_resize(aws)
    expect_command(aws, "acme-pilot-disk-grow", AFTER, C2)
    aws["ec2"].add_response("describe_snapshots", {"Snapshots": [{"SnapshotId": "snap-1", "State": "completed"}]}, {"SnapshotIds": ["snap-1"]})
    dr.remediate(dr.parse_alarm({**event(), "resources": ["arn:alarm"]}, ["symptom-"]), CFG, NOW)
    assert noted == [("arn:alarm", gib) for gib in kept]


def test_the_new_size_is_kept_even_when_the_last_step_failed(aws, sent, monkeypatch):
    noted = []
    monkeypatch.setattr(dr, "remember_size", lambda alarm, gib: noted.append(gib))
    expect_up_to_decision(aws)
    expect_snapshot_and_resize(aws)
    expect_command(aws, "acme-pilot-disk-grow", "size_kb=104857600\n", C2)
    assert run()["action"] == "resized" and noted == [100, 150]


# --- the same case again, storms, and a slow crew table --------------------------------------------

def at(timestamp, name="symptom-orders-disk", **dimensions):
    """The event of a firing at another moment, or of another alarm."""
    evt = event(name)
    evt["resources"] = [ARN.rsplit(":", 1)[0] + ":" + name]
    evt["detail"]["state"]["timestamp"] = timestamp
    evt["detail"]["configuration"]["metrics"][0]["metricStat"]["metric"]["dimensions"].update(dimensions)
    return evt


FIRST, LATER = "2026-12-10T11:59:00.000+0000", "2026-12-10T13:00:00.000+0000"


@pytest.fixture
def crew(db, monkeypatch):  # noqa: F811
    """The crew room is on, for whole runs of the handler."""
    monkeypatch.setenv("CREW_TABLE_NAME", "acme-pilot-crew")
    monkeypatch.setattr(dr, "settings", lambda: CFG)
    monkeypatch.setattr(dr.alarms, "tags", lambda alarm, keys: alarm.get("tags") or {})
    return db


def expect_still_busy(aws):
    """AWS is not done with an earlier change, so the disk cannot be grown."""
    expect_instance(aws)
    expect_command(aws, "acme-pilot-disk-report", REPORT, C1)
    expect_volume(aws, 100, [resizing(minutes=60, before=67, after=100)])


def disk_notes(crew):
    return [(j["caseId"], j["note"]) for j in crew.jobs("say") if j["note"]["key"].startswith("disk")]


def test_a_disk_that_fills_up_again_and_cannot_be_grown_is_told_once(aws, sent, crew):
    expect_up_to_decision(aws)
    expect_growing(aws)
    assert dr.handler(at(FIRST))["action"] == "grown"
    for minute in range(3):
        expect_still_busy(aws)
        assert dr.handler(at(f"2026-12-10T12:0{minute}:00.000+0000"))["action"] == "notified"
    (made,) = crew.all("CASE")
    notes = [note for _, note in disk_notes(crew)]
    assert [n["kind"] for n in notes] == [dr.notes.UPDATE, dr.notes.NEEDS_YOU]  # the same failure is not repeated
    assert "still working on the last change" in notes[1]["why"] and made["disk"]["result"] == "not-grown"


def test_a_joined_alarm_that_fires_again_writes_on_its_own_case(aws, sent, crew):
    for name in ("symptom-a-disk", "symptom-c-disk"):
        expect_up_to_decision(aws)
        expect_growing(aws)
        dr.handler(at(FIRST, name))
    a, c = (next(x["sk"] for x in crew.all("CASE") if name in x["title"]) for name in ("-a-", "-c-"))
    assert cases.join(c, a, "storm")
    expect_still_busy(aws)
    dr.handler(at(LATER, "symptom-c-disk"))
    assert cases.get(a)["disk"]["result"] == "grown" and cases.get(c)["disk"]["result"] == "not-grown"
    assert [case_id for case_id, note in disk_notes(crew) if note["kind"] == dr.notes.NEEDS_YOU] == [c]


@pytest.mark.parametrize("group_tag,grown", [("orders-service", False), ("", True)])
def test_look_and_tell_only_also_holds_when_only_the_scaling_group_names_the_project(aws, sent, crew, monkeypatch, group_tag, grown):
    crew.items[("REPO", "orders-service")] = {"pk": "REPO", "sk": "orders-service", "policy": "look"}
    tagging, scaling = (boto3.client(n, region_name="eu-north-1") for n in ("resourcegroupstaggingapi", "autoscaling"))
    monkeypatch.setattr(dr.projects, "_CLIENTS", {"resourcegroupstaggingapi": tagging, "autoscaling": scaling})
    with Stubber(tagging) as tags, Stubber(scaling) as groups:
        tags.add_response("get_resources", {"ResourceTagMappingList": []})
        groups.add_response("describe_tags", {"Tags": [{"Key": "devops-agent-repo", "Value": group_tag}]})
        expect_up_to_decision(aws)
        if grown:
            expect_growing(aws)
        result = dr.handler(at(FIRST, AutoScalingGroupName="orders-asg"))  # the stubber fails the test on a snapshot
        groups.assert_no_pending_responses()
    assert result["action"] == ("grown" if grown else "notified") and ("look and tell only" in result.get("reason", "")) is not grown


def test_an_unreadable_scaling_group_does_not_stop_the_disk_fix(aws, sent, crew, monkeypatch):
    def broken(alarm):
        raise dr.ClientError({"Error": {"Code": "AccessDeniedException", "Message": "no"}}, "GetResources")
    monkeypatch.setattr(dr.projects, "decide_alarm", broken)
    expect_up_to_decision(aws)
    expect_growing(aws)
    assert dr.handler(at(FIRST, AutoScalingGroupName="orders-asg"))["action"] == "grown"


@pytest.mark.parametrize("on", ["volume", "server"])
def test_a_space_after_the_project_name_does_not_hide_the_project(aws, sent, crew, on):
    crew.items[("REPO", "orders-service")] = {"pk": "REPO", "sk": "orders-service", "policy": "look"}
    tag = {"devops-agent-repo": "orders-service "}
    expect_up_to_decision(aws, vol_tags={**TAGGED, **(tag if on == "volume" else {})}, owner_tags=tag if on == "server" else None)
    assert "look and tell only" in dr.handler(at(FIRST))["reason"]


def test_a_crew_table_that_hangs_costs_seconds(crew, monkeypatch):
    dr.open_case(at(FIRST))
    assert cases.db() is crew  # a table that is there already stays
    cases.use(None)
    monkeypatch.setattr(cases, "route_of", lambda arn: {"decision": {"ignore": True}})
    dr.open_case(at(FIRST))
    config = cases.db().client.meta.config
    assert config.connect_timeout + config.read_timeout <= 5 and config.retries["total_max_attempts"] <= 3


def test_no_snapshot_is_bought_when_there_is_no_time_left_to_resize(aws, sent):
    expect_up_to_decision(aws)
    remaining = iter([800_000] + [300_000] * 10)  # the report took long; the stubber fails the test on a snapshot
    result = dr.remediate(dr.parse_alarm(event(), ["symptom-"]), CFG, NOW, dr.Clock(lambda: next(remaining)))
    assert result["action"] == "notified" and "not enough time" in result["reason"] and "Nothing was changed" in sent[0][2]


@pytest.mark.parametrize("how", ["not grown", "grown", "only the file system"])
@pytest.mark.parametrize("crew_url", [None, "", "https://crew.example.com/"])
def test_the_email_promises_an_investigation_only_without_the_crew_room(aws, sent, db, monkeypatch, how, crew_url):  # noqa: F811
    if crew_url is not None:
        monkeypatch.setenv("CREW_TABLE_NAME", "acme-pilot-crew")
        monkeypatch.setenv("CREW_URL", crew_url)
    if how == "only the file system":
        expect_instance(aws)
        expect_command(aws, "acme-pilot-disk-report", REPORT, C1)
        expect_volume(aws, 150)
        expect_command(aws, "acme-pilot-disk-grow", AFTER, C2)
    else:
        expect_up_to_decision(aws, vol_tags=TAGGED if how == "grown" else {})
        if how == "grown":
            expect_growing(aws)
    run()
    ((_, _, body),) = sent
    assert ("The AWS DevOps Agent investigation for this alarm looks into" in body) is (crew_url is None)
    assert ("The crew room shows whether an investigation looks into the cause" in body) is (crew_url is not None)
    assert ("cause: https://crew.example.com/" in body) is bool(crew_url)
    assert ("Check why the disk filled up." in body) is (how != "not grown")


@pytest.mark.parametrize("unused", [False, True])
def test_a_grown_disk_that_is_still_above_its_limit_asks_for_a_person(aws, sent, case, unused):
    evt = event()
    evt["detail"]["state"]["reasonData"] = '{"threshold": 80.0}'
    after = "size_kb=157286400\nused_kb=140000000\nused_pct=89%\n"
    if unused:
        expect_instance(aws)
        expect_command(aws, "acme-pilot-disk-report", REPORT, C1)
        expect_volume(aws, 150)
        expect_command(aws, "acme-pilot-disk-grow", after, C2)
    else:
        expect_up_to_decision(aws)
        expect_snapshot_and_resize(aws)
        expect_command(aws, "acme-pilot-disk-grow", after, C2)
        aws["ec2"].add_response("describe_snapshots", {"Snapshots": [{"SnapshotId": "snap-1", "State": "completed"}]}, {"SnapshotIds": ["snap-1"]})
    dr.remediate(dr.parse_alarm(evt, ["symptom-"]), CFG, NOW)
    (msg,) = case.told
    assert msg["kind"] == "needs_you" and "still almost full" in msg["headline"] and "Free up space" in msg["todo"][0]
    assert case.disk["result"] == "grown"
    assert sent[0][1].startswith("Disk still almost full") and "Free up space" in sent[0][2]


def test_ext4_made_for_small_files_is_not_taken_for_a_disk_with_unused_space():
    report = dr.parse_report(part_report(part_gib=100, fs_gib=93))
    assert dr.has_unused_space(report, 100) is True  # as df says it
    assert dr.has_unused_space({**report, "fs_bytes": str(100 * GIB - 2 ** 21)}, 100) is False
    assert dr.has_unused_space({**report, "fs_bytes": ""}, 100) is True  # not said: as before


@pytest.mark.parametrize("size,part,unused,decision", [
    (1500, 1500, False, ("grow", 2048)),
    (2048, 2048, False, "allowed maximum of 2048"),
    (3000, 2048, False, "allowed maximum of 2048"),  # grown before: the rest can never be used
    (3000, 1500, True, ("finish", 3000)),
])
def test_an_old_partition_table_is_never_grown_past_what_it_can_use(size, part, unused, decision):
    report = {**dr.parse_report(part_report(disk_gib=part, part_gib=part, fs_gib=int(part * 0.98))), "table": "dos"}
    assert dr.has_unused_space(report, size) is unused
    action, value = dr.decide(volume(TAGGED, size=size), [], {**CFG, "max_gib": 16384}, NOW, unused, dr.old_partition_table(report))
    assert (action, value) == decision if isinstance(decision, tuple) else action == "notify" and decision in value


def test_a_disk_still_too_full_is_said_when_the_check_after_it_fails(aws, sent, case):
    evt = event()
    evt["detail"]["state"]["reasonData"] = '{"threshold": 80.0}'
    expect_up_to_decision(aws)
    expect_snapshot_and_resize(aws)
    expect_command(aws, "acme-pilot-disk-grow", "size_kb=157286400\nused_kb=140000000\nused_pct=89%\n", C2)
    aws["ec2"].add_client_error("describe_snapshots", "RequestLimitExceeded")
    dr.remediate(dr.parse_alarm(evt, ["symptom-"]), CFG, NOW)
    assert case.told[0]["kind"] == "needs_you" and "89% full" in case.told[0]["did"]
    assert sent[0][1].startswith("Disk still almost full") and "Free up space" in sent[0][2]


@pytest.mark.parametrize("tags", [TAGGED, {}])
def test_a_full_disk_with_an_old_partition_table_is_not_told_to_grow(aws, sent, case, tags):
    expect_instance(aws)
    expect_command(aws, "acme-pilot-disk-report", part_report(disk_gib=2048, part_gib=2048, fs_gib=2010) + "table=dos\n", C1)
    aws["ec2"].add_response("describe_volumes", {"Volumes": [volume(tags, size=2048)]}, {"VolumeIds": [VOLUME]})
    dr.remediate(dr.parse_alarm(event(), ["symptom-"]), {**CFG, "max_gib": 16384}, NOW)
    (msg,) = case.told
    assert "MBR" in msg["why"] and "GPT" in msg["todo"][0] and "bigger" not in " ".join(msg["todo"])
    assert "GPT" in sent[0][2] and "grow the volume" not in sent[0][2]


def test_finishing_a_disk_past_what_its_partition_table_can_use_says_so(aws, sent, case):
    expect_instance(aws)
    expect_command(aws, "acme-pilot-disk-report", part_report(disk_gib=1500, part_gib=1500, fs_gib=1470) + "table=dos\n", C1)
    expect_volume(aws, 3000)
    expect_command(aws, "acme-pilot-disk-grow", "size_kb=2107000000\nused_kb=1\nused_pct=67%\n", C2)
    assert run()["action"] == "file-system-grown"
    assert "uses 2 TB of it" in case.told[0]["did"] and "uses all of it" not in case.told[0]["did"]


# --- alarms about a disk that is not full --------------------------------------------------------

def silent(threshold=90.0):
    e = event()
    e["detail"]["state"]["reasonData"] = json.dumps({"recentDatapoints": [], "threshold": threshold})
    return dr.parse_alarm(e, ["symptom-"])


def test_a_disk_below_the_limit_is_not_made_bigger(aws, sent):
    expect_up_to_decision(aws, report=REPORT.replace("92%", "31%"))
    result = dr.remediate(silent(), CFG, NOW)
    assert result["action"] == "notified"
    subject, text = sent[0][1], sent[0][2]
    assert "is not full on" in subject and "31% used" in text and "below the alarm's limit of 90%" in text and "Nothing was changed" in text
    assert "almost full" not in subject + text and "running out" not in text


def test_an_unsupported_disk_that_is_not_full_is_not_called_full(aws, sent):
    expect_instance(aws)
    expect_command(aws, "acme-pilot-disk-report", REPORT.replace("92%", "31%").replace("layout=disk", "layout=lvm"), C1)
    dr.remediate(silent(), CFG, NOW)
    assert "is not full on" in sent[0][1] and "almost full" not in sent[0][1] + sent[0][2]


def test_a_server_that_does_not_answer_is_not_said_to_have_a_full_disk(aws, sent):
    expect_instance(aws)
    aws["ssm"].add_client_error("send_command", "InvalidInstanceId")
    dr.remediate(silent(), CFG, NOW)
    assert "No data about a disk" in sent[0][1] and "full" not in sent[0][1] and "running out" not in sent[0][2]


def test_with_nothing_mounted_at_the_path_the_disk_below_it_is_left_alone(aws, sent):
    expect_instance(aws)
    expect_command(aws, "acme-pilot-disk-report", REPORT + "target=/\n", C1)
    assert dr.remediate(silent(), CFG, NOW)["action"] == "notified"
    text = sent[0][1] + sent[0][2]
    assert "No disk is mounted at /data" in text and "Largest folders" not in text and "almost full" not in text


def test_a_disk_that_was_measured_too_full_and_is_well_below_now_is_told_as_that(aws, sent):
    expect_up_to_decision(aws, report=REPORT.replace("92%", "62%"))
    e = event()
    e["detail"]["state"]["reasonData"] = json.dumps({"recentDatapoints": [99.6, 97.2, 94.0], "threshold": 90.0})
    dr.remediate(dr.parse_alarm(e, ["symptom-"]), CFG, NOW)
    assert "almost full for a while" in sent[0][1] and "what filled the disk" in sent[0][2] and "CloudWatch agent" not in sent[0][2]


@pytest.mark.parametrize("points,silent", [([], True), ([31.0], True), ([31.0, 94.0], False), (None, False)])
def test_an_alarm_without_a_value_above_its_limit_is_silent(points, silent):
    data = {"threshold": 90.0, **({} if points is None else {"recentDatapoints": points})}
    assert dr.no_data({"reasonData": json.dumps(data)}) is silent


@pytest.mark.parametrize("used,target,threshold,quiet,stops", [
    ("89%", "/data", 90.0, True, False), ("88%", "/data", 90.0, True, True), ("31%", "/data", None, True, False),
    ("", "/data", 90.0, True, False), ("81%", "/data", 90.0, False, False), ("79%", "/data", 90.0, False, True)])
def test_rounding_or_an_unknown_limit_does_not_stop_the_disk_fix(used, target, threshold, quiet, stops):
    alarm = {"path": "/data", "threshold": threshold, "silent": quiet}
    dr.check_mounted(alarm, {"target": target})
    dr.check_mounted(alarm, {})  # the report of an older version
    dr.check_mounted({"path": "/"}, {"target": "/"})
    if stops:
        with pytest.raises(dr.Stop):
            dr.check_full(alarm, {"used_pct": used})
    else:
        dr.check_full(alarm, {"used_pct": used})


@pytest.mark.parametrize("how", ["not ours", "tag"])
def test_the_disk_of_an_ignored_alarm_is_left_alone(aws, sent, crew, monkeypatch, how):
    alarm_event = at(FIRST)
    arn = dr.parse_alarm(alarm_event, ["symptom-"])["arn"]
    if how == "tag":
        monkeypatch.setattr(dr.alarms, "tags", lambda alarm, keys: {"devops-agent-ignore": "True "})
    else:
        cases.decide(arn, "a person", ignore=True)
    assert dr.handler(alarm_event) == {"action": "ignored"} and sent == []  # the stubs fail the test on any call to EC2


def test_a_project_a_person_chose_wins_over_the_ignore_tag(crew, monkeypatch):
    alarm = dr.parse_alarm(at(FIRST), ["symptom-"])
    monkeypatch.setattr(dr.alarms, "tags", lambda alarm, keys: {"devops-agent-ignore": "true"})
    assert dr.ignored(alarm)
    cases.decide(alarm["arn"], "a person", repo="orders-service")
    assert not dr.ignored(alarm)


def test_the_disk_is_not_forgotten_when_nobody_can_say_if_the_alarm_is_ignored(crew, monkeypatch):
    monkeypatch.setattr(cases, "route_of", lambda arn: 1 / 0)
    assert not dr.ignored(dr.parse_alarm(at(FIRST), ["symptom-"]))


def test_the_case_says_in_plain_words_that_aws_refused_a_step():
    exc = dr.ClientError({"Error": {"Code": "UnauthorizedOperation", "Message": "You are not authorized: arn:aws:sts::1"}}, "ModifyVolume")
    assert dr.plain(exc) == "AWS refused a step (UnauthorizedOperation). The log of the disk fix says which one."
