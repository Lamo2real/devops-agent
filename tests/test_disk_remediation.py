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


# --- the owner channel in Slack (step 2) -------------------------------------------------

@pytest.fixture
def slack_sent(monkeypatch):
    out = []
    monkeypatch.setattr(dr.slack, "tell_owner", lambda repo, kind, headline, what, todo=None, thread="":
                        out.append({"repo": repo, "kind": kind, "headline": headline, "text": "\n".join(what),
                                    "todo": todo or [], "thread": thread}))
    return out


def test_grown_disk_is_reported_fixed_to_the_projects_channel(aws, sent, slack_sent):
    expect_up_to_decision(aws, vol_tags={**TAGGED, "devops-agent-repo": "orders-service"})
    expect_snapshot_and_resize(aws)
    expect_command(aws, "acme-pilot-disk-grow", AFTER, C2)
    aws["ec2"].add_response("describe_snapshots", {"Snapshots": [{"SnapshotId": "snap-1", "State": "completed"}]}, {"SnapshotIds": ["snap-1"]})
    run()
    msg = slack_sent[0]
    assert msg["repo"] == "orders-service" and msg["kind"] == "fixed"
    assert "from 100 GB to 150 GB" in msg["text"] and "62% full" in msg["text"] and "snap-1" in msg["text"]
    assert msg["thread"].startswith("alarm-")
    assert len(msg["todo"]) == 1 and "set its size to 150 GB" in msg["todo"][0] and "deploy fails" in msg["todo"][0]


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


def test_disk_that_could_not_be_grown_asks_the_owner_to_act(aws, sent, slack_sent):
    expect_up_to_decision(aws, vol_tags={}, owner_tags={"devops-agent-repo": "orders-service"})
    run()
    msg = slack_sent[0]
    assert msg["kind"] == "needs_you" and "could not fix it" in msg["headline"]
    assert "92% full" in msg["text"] and any("devops-agent-disk-auto-grow=true" in t for t in msg["todo"])


def test_disk_outside_every_project_sends_nothing_to_slack(aws, sent, slack_sent):
    expect_up_to_decision(aws, vol_tags={})
    run()
    assert slack_sent == [] and len(sent) == 1  # the e-mail still goes out


def test_grown_disk_whose_snapshot_check_failed_is_still_reported_fixed(aws, sent, slack_sent):
    expect_up_to_decision(aws, vol_tags={**TAGGED, "devops-agent-repo": "orders-service"})
    expect_snapshot_and_resize(aws)
    expect_command(aws, "acme-pilot-disk-grow", AFTER, C2)
    aws["ec2"].add_client_error("describe_snapshots", "RequestLimitExceeded", "slow down")
    result = run()  # no raise: a retry must not grow the disk again
    assert result["action"] == "grown" and result["size"] == 150
    assert [m["kind"] for m in slack_sent] == ["fixed"]
    assert "Disk grown" in sent[0][1] and "could not be read" in sent[0][2]


def test_failed_email_after_growing_does_not_turn_slack_into_not_fixed(aws, monkeypatch, slack_sent):
    expect_up_to_decision(aws, vol_tags={**TAGGED, "devops-agent-repo": "orders-service"})
    expect_snapshot_and_resize(aws)
    expect_command(aws, "acme-pilot-disk-grow", AFTER, C2)
    aws["ec2"].add_response("describe_snapshots", {"Snapshots": [{"SnapshotId": "snap-1", "State": "completed"}]}, {"SnapshotIds": ["snap-1"]})
    from botocore.exceptions import ClientError

    def broken(*a):
        raise ClientError({"Error": {"Code": "KMSAccessDenied", "Message": "no"}}, "Publish")
    monkeypatch.setattr(dr, "notify", broken)
    assert run()["action"] == "grown"
    assert [m["kind"] for m in slack_sent] == ["fixed"]


def test_fixed_message_says_when_there_is_no_backup(aws, sent, slack_sent):
    expect_up_to_decision(aws, vol_tags={**TAGGED, "devops-agent-repo": "orders-service"})
    expect_snapshot_and_resize(aws)
    expect_command(aws, "acme-pilot-disk-grow", AFTER, C2)
    aws["ec2"].add_response("describe_snapshots", {"Snapshots": [{"SnapshotId": "snap-1", "State": "error"}]}, {"SnapshotIds": ["snap-1"]})
    run()
    assert "no copy from before the change" in slack_sent[0]["text"] and "backup copy was started" not in slack_sent[0]["text"]


def test_no_agent_means_no_claim_that_one_is_looking(aws, sent, slack_sent, monkeypatch):
    monkeypatch.setattr(dr.projects, "agent_for", lambda repo: None)
    expect_up_to_decision(aws, vol_tags={}, owner_tags={"devops-agent-repo": "orders-service"})
    run()
    assert "looking for the cause" not in slack_sent[0]["text"]
    monkeypatch.setattr(dr.projects, "agent_for", lambda repo: {"name": "Pixel"})
    expect_up_to_decision(aws, vol_tags={}, owner_tags={"devops-agent-repo": "orders-service"})
    run()
    assert "looking for the cause" in slack_sent[1]["text"]


def test_the_alarms_own_project_tag_wins_like_in_the_alarm_router(aws, sent, slack_sent, monkeypatch):
    monkeypatch.setenv("CREW_TABLE_NAME", "acme-pilot-crew")
    monkeypatch.setattr(dr.projects, "alarm_repo", lambda arn: "orders-service" if arn.endswith(":alarm:symptom-orders-disk") else "")
    expect_up_to_decision(aws, vol_tags={"devops-agent-repo": "other-repo"})
    evt = event()
    evt["resources"] = ["arn:aws:cloudwatch:eu-north-1:123456789012:alarm:symptom-orders-disk"]
    dr.remediate(dr.parse_alarm(evt, ["symptom-"]), CFG, NOW)
    assert slack_sent[0]["repo"] == "orders-service"


def test_an_early_stop_still_reaches_the_alarms_project(sent, slack_sent, monkeypatch):
    # A metric-math alarm stops before any instance or volume is read: only the
    # alarm's own tag says which project it is, and that must be enough.
    monkeypatch.setenv("CREW_TABLE_NAME", "acme-pilot-crew")
    monkeypatch.setattr(dr.projects, "alarm_repo", lambda arn: "orders-service")
    evt = event()
    evt["resources"] = ["arn:aws:cloudwatch:eu-north-1:123456789012:alarm:symptom-orders-disk"]
    evt["detail"]["configuration"]["metrics"].append({"id": "e1", "expression": "MAX(METRICS())", "returnData": True})
    assert dr.remediate(dr.parse_alarm(evt, ["symptom-"]), CFG, NOW)["action"] == "notified"
    assert slack_sent and slack_sent[0]["repo"] == "orders-service" and slack_sent[0]["kind"] == "needs_you"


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
def test_a_disk_whose_partition_cannot_follow_is_not_resized(aws, sent, slack_sent, over, why, todo):
    expect_up_to_decision(aws, vol_tags={**TAGGED, "devops-agent-repo": "orders-service"}, report=part_report(**over))
    result = run()  # the stubber fails the test on any snapshot or resize
    assert result["action"] == "notified" and why in result["reason"]
    assert "Nothing was changed" in sent[0][2] and todo in sent[0][2]
    assert todo in " ".join(slack_sent[0]["todo"]) and "make the disk bigger" not in " ".join(slack_sent[0]["todo"])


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
def test_a_volume_already_bigger_than_its_file_system_is_not_resized_again(aws, sent, slack_sent, report, mods):
    expect_instance(aws)
    expect_command(aws, "acme-pilot-disk-report", report, C1)
    expect_volume(aws, 150, mods, {**TAGGED, "devops-agent-repo": "orders-service"})
    expect_command(aws, "acme-pilot-disk-grow", f"size_kb={148 * 2 ** 20}\nused_kb=1\nused_pct=62%\n", C2)
    assert run() == {"action": "file-system-grown", "volume": VOLUME, "size": 150}
    assert [m["kind"] for m in slack_sent] == ["fixed"] and "already 150 GB" in slack_sent[0]["text"]
    assert "Disk grown" in sent[0][1] and "62% used" in sent[0][2]


def test_three_alarms_with_a_failing_last_step_buy_one_resize(aws, sent, slack_sent):
    def failing_grow():
        aws["ssm"].add_response("send_command", {"Command": {"CommandId": C2}}, {
            "DocumentName": "acme-pilot-disk-grow", "InstanceIds": [INSTANCE], "Parameters": {"MountPath": ["/data"]},
            "TimeoutSeconds": ANY, "Comment": ANY})
        aws["ssm"].add_response("get_command_invocation", {"Status": "Failed", "StandardOutputContent": "growpart failed"},
                                {"CommandId": C2, "InstanceId": INSTANCE})
    expect_up_to_decision(aws, vol_tags={**TAGGED, "devops-agent-repo": "orders-service"}, report=part_report())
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
    assert "sudo env TMPDIR=/dev/shm growpart /dev/nvme1n1" in slack_sent[-1]["todo"][0]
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

def test_a_second_alarm_waits_for_the_first_ones_resize_and_stays_quiet(aws, sent, slack_sent):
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
    assert sent == [] and slack_sent == []


def test_a_resize_by_someone_else_that_does_not_help_in_time_tells_the_owner(aws, sent, slack_sent):
    expect_instance(aws, {"devops-agent-repo": "orders-service"})
    expect_command(aws, "acme-pilot-disk-report", REPORT, C1)
    expect_volume(aws, 150, [resizing()])
    expect_mods(aws, resizing())
    expect_command(aws, "acme-pilot-disk-report", REPORT, C1)
    expect_mods(aws, resizing())
    result = dr.remediate(dr.parse_alarm(event(), ["symptom-"]), CFG, NOW, clock(160))
    assert result["action"] == "notified" and "already being made bigger" in result["reason"]
    assert slack_sent[0]["kind"] == "needs_you" and "If it is still full" in slack_sent[0]["todo"][0]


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
def test_two_alarms_at_the_same_moment_wait_for_the_first_ones_resize(aws, sent, slack_sent, code, state):
    expect_up_to_decision(aws)
    aws["ec2"].add_client_error("create_snapshot", code, "wait")
    expect_mods(aws)  # the first run has its snapshot, but did not resize yet
    aws["ec2"].add_client_error("create_snapshot", code, "wait")
    expect_mods(aws, resizing(state))
    expect_mods(aws, resizing(state))
    expect_command(aws, "acme-pilot-disk-report", AFTER, C2)
    expect_mods(aws, resizing(state))
    assert dr.remediate(dr.parse_alarm(event(), ["symptom-"]), CFG, NOW, clock())["action"] == "grown-by-another-run"
    assert sent == [] and slack_sent == []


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
def test_losing_the_race_to_resize_waits_for_the_winner(aws, sent, slack_sent, code):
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
    assert sent == [] and slack_sent == []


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
    monkeypatch.setattr(dr.projects, "alarm_repo", lambda arn: "")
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
