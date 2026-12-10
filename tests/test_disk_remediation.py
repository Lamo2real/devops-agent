"""disk_remediation tests. botocore's Stubber checks every request against the
real EC2, SSM and SNS API models, so a wrong parameter fails here."""

from datetime import datetime, timedelta, timezone

import boto3
import pytest
from botocore.stub import ANY, Stubber

from devops_agent_lambdas import disk_remediation as dr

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


def event(name="symptom-orders-disk", metric="disk_used_percent", state="ALARM"):
    return {
        "region": "eu-north-1", "account": "123456789012", "time": "2026-12-10T11:59:00Z",
        "detail": {
            "alarmName": name,
            "state": {"value": state, "reason": "Threshold Crossed: 92 > 90"},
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
    (volume({"devops-agent-disk-auto-grow": "true"}), [{"ModificationState": "optimizing", "StartTime": NOW}], "already being resized"),
    (volume({"devops-agent-disk-auto-grow": "true"}), [{"ModificationState": "completed", "StartTime": NOW - timedelta(hours=2)}], "every 6 hours"),
    (volume({"devops-agent-disk-auto-grow": "true"}), [{"ModificationState": "completed", "StartTime": NOW - timedelta(hours=7)}], ("grow", 150)),
    (volume({"devops-agent-disk-auto-grow": "TRUE"}, size=1), [], ("grow", 2)),
])
def test_decide(vol, mods, expected):
    action, value = dr.decide(vol, mods, CFG, NOW)
    if isinstance(expected, tuple):
        assert (action, value) == expected
    else:
        assert action == "notify" and expected in value


# --- whole runs ---------------------------------------------------------------------------

def test_tagged_volume_is_snapshotted_then_grown_and_owner_told(aws):
    expect_instance(aws, {"devops-agent-owner": "payments"})
    expect_command(aws, "acme-pilot-disk-report", REPORT, C1)
    aws["ec2"].add_response("describe_volumes", {"Volumes": [volume({"devops-agent-disk-auto-grow": "true"})]}, {"VolumeIds": [VOLUME]})
    aws["ec2"].add_response("describe_volumes_modifications", {"VolumesModifications": []}, {"VolumeIds": [VOLUME]})
    aws["ec2"].add_response("create_snapshot", {"SnapshotId": "snap-1", "State": "pending"},
                            {"VolumeId": VOLUME, "Description": ANY, "TagSpecifications": ANY})
    aws["ec2"].add_response("describe_snapshots", {"Snapshots": [{"SnapshotId": "snap-1", "State": "pending"}]}, {"SnapshotIds": ["snap-1"]})
    aws["ec2"].add_response("modify_volume", {"VolumeModification": {"VolumeId": VOLUME}}, {"VolumeId": VOLUME, "Size": 150})
    aws["ec2"].add_response("describe_volumes_modifications", {"VolumesModifications": [{"ModificationState": "modifying"}]}, {"VolumeIds": [VOLUME]})
    aws["ec2"].add_response("describe_volumes_modifications", {"VolumesModifications": [{"ModificationState": "optimizing"}]}, {"VolumeIds": [VOLUME]})
    expect_command(aws, "acme-pilot-disk-grow", AFTER, C2)
    expect_publish(aws, "payments")

    result = dr.remediate(dr.parse_alarm(event(), ["symptom-"]), CFG, NOW)
    assert result == {"action": "grown", "volume": VOLUME, "size": 150, "snapshot": "snap-1"}


def test_untagged_volume_is_left_alone_and_owner_told(aws, monkeypatch):
    sent = []
    monkeypatch.setattr(dr, "notify", lambda cfg, owner, subject, lines: sent.append((owner, subject, "\n".join(lines))))
    expect_instance(aws, {"devops-agent-owner": "payments"})
    expect_command(aws, "acme-pilot-disk-report", REPORT, C1)
    aws["ec2"].add_response("describe_volumes", {"Volumes": [volume()]}, {"VolumeIds": [VOLUME]})
    aws["ec2"].add_response("describe_volumes_modifications", {"VolumesModifications": []}, {"VolumeIds": [VOLUME]})

    result = dr.remediate(dr.parse_alarm(event(), ["symptom-"]), CFG, NOW)
    assert result["action"] == "notified"
    owner, subject, body = sent[0]
    assert owner == "payments" and "action needed" in subject
    assert "92% used" in body and "/data/logs 61.0G" in body and "devops-agent-disk-auto-grow=true" in body


def test_failed_snapshot_means_the_volume_is_not_touched(aws, monkeypatch):
    sent = []
    monkeypatch.setattr(dr, "notify", lambda cfg, owner, subject, lines: sent.append("\n".join(lines)))
    expect_instance(aws)
    expect_command(aws, "acme-pilot-disk-report", REPORT, C1)
    aws["ec2"].add_response("describe_volumes", {"Volumes": [volume({"devops-agent-disk-auto-grow": "true"})]}, {"VolumeIds": [VOLUME]})
    aws["ec2"].add_response("describe_volumes_modifications", {"VolumesModifications": []}, {"VolumeIds": [VOLUME]})
    aws["ec2"].add_response("create_snapshot", {"SnapshotId": "snap-1"}, {"VolumeId": VOLUME, "Description": ANY, "TagSpecifications": ANY})
    aws["ec2"].add_response("describe_snapshots", {"Snapshots": [{"SnapshotId": "snap-1", "State": "error"}]}, {"SnapshotIds": ["snap-1"]})
    result = dr.remediate(dr.parse_alarm(event(), ["symptom-"]), CFG, NOW)
    assert result["action"] == "notified" and "snapshot" in result["reason"]
    # The stubber fails the test on any unexpected call, so modify_volume was never made.


def test_unsupported_layout_reported_by_the_grow_document(aws, monkeypatch):
    sent = []
    monkeypatch.setattr(dr, "notify", lambda cfg, owner, subject, lines: sent.append("\n".join(lines)))
    expect_instance(aws)
    aws["ssm"].add_response("send_command", {"Command": {"CommandId": C1}})
    aws["ssm"].add_response("get_command_invocation", {"Status": "Failed", "StandardOutputContent": "unsupported disk layout: lvm"})
    result = dr.remediate(dr.parse_alarm(event(), ["symptom-"]), CFG, NOW)
    assert result["action"] == "notified" and "unsupported disk layout: lvm" in result["reason"]


def test_alarm_without_instance_dimension_notifies(aws, monkeypatch):
    sent = []
    monkeypatch.setattr(dr, "notify", lambda cfg, owner, subject, lines: sent.append(owner))
    alarm = dr.parse_alarm(event(), ["symptom-"]) | {"instance": ""}
    assert dr.remediate(alarm, CFG, NOW)["action"] == "notified"
    assert sent == [""]
