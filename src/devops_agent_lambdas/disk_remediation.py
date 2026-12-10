"""Fix a full disk when its alarm fires, without losing data, or tell the owner.

Trigger: EventBridge rule on "CloudWatch Alarm State Change" to ALARM for
alarms on the CloudWatch agent metric disk_used_percent (dimensions InstanceId
and path) whose name starts with one of ALARM_NAME_PREFIXES. The alarm also
starts an AWS DevOps Agent investigation (alarm_trigger.py), which looks for the
root cause; this function only deals with the space.

Steps:
1. Find the EBS volume behind the mount path (read-only SSM document).
2. Decide: grow only volumes tagged devops-agent-disk-auto-grow=true, within
   DISK_MAX_GIB (or the volume's devops-agent-disk-max-gib tag), when AWS allows
   a change (one modification per volume every 6 hours).
3. Grow: snapshot first (a point-in-time copy, so nothing can be lost), then
   resize the volume in place (EBS Elastic Volumes: the data stays where it is,
   the instance keeps running), then grow the partition and file system
   (SSM document that can only do that).
4. Tell the owner (instance tag devops-agent-owner) and the first contacts what
   was done, or, when the disk may not or cannot be grown, what is wrong and
   what to do.

Nothing is ever deleted or shrunk. Any failure ends in a notification.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

LOG = logging.getLogger(__name__)
LOG.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

METRIC = "disk_used_percent"
TAG_AUTO_GROW = "devops-agent-disk-auto-grow"
TAG_MAX_GIB = "devops-agent-disk-max-gib"
TAG_OWNER = "devops-agent-owner"
MOUNT_PATH = re.compile(r"^/[A-Za-z0-9_./-]{0,200}$")
INSTANCE_ID = re.compile(r"^i-[0-9a-f]{8,17}$")
MAX_GIB_BY_TYPE = {"standard": 1024}
DEFAULT_MAX_GIB = 16384
COOLDOWN = timedelta(hours=6)

_CLIENTS: dict[str, Any] = {}


def client(name: str) -> Any:
    if name not in _CLIENTS:
        _CLIENTS[name] = boto3.client(name, config=Config(retries={"mode": "standard", "max_attempts": 5}))
    return _CLIENTS[name]


def settings() -> dict[str, Any]:
    return {
        "grow_percent": int(os.environ.get("DISK_GROW_PERCENT", "50")),
        "max_gib": int(os.environ.get("DISK_MAX_GIB", "2048")),
        "topic_arn": os.environ["OWNERS_TOPIC_ARN"],
        "report_document": os.environ["DISK_REPORT_DOCUMENT"],
        "grow_document": os.environ["DISK_GROW_DOCUMENT"],
        "prefixes": [p for p in os.environ.get("ALARM_NAME_PREFIXES", "").split(",") if p],
        "project": os.environ.get("NAME_PREFIX", ""),
    }


class Stop(Exception):
    """Remediation cannot go on; the message tells the owner why."""


# --- reading the alarm ------------------------------------------------------------------

def parse_alarm(event: dict[str, Any], prefixes: list[str]) -> dict[str, Any] | None:
    detail = event.get("detail") or {}
    name = detail.get("alarmName", "")
    if (detail.get("state") or {}).get("value") != "ALARM":
        return None
    if prefixes and not any(name.startswith(p) for p in prefixes):
        return None
    for metric in (detail.get("configuration") or {}).get("metrics", []):
        stat = (metric.get("metricStat") or {}).get("metric") or {}
        if stat.get("name") == METRIC:
            dims = stat.get("dimensions") or {}
            return {
                "name": name,
                "region": event.get("region", ""),
                "account": event.get("account", ""),
                "time": event.get("time", ""),
                "reason": (detail.get("state") or {}).get("reason", ""),
                "instance": dims.get("InstanceId", ""),
                "path": dims.get("path", ""),
                "device": dims.get("device", ""),
                "fstype": dims.get("fstype", ""),
            }
    return None


def parse_report(text: str) -> dict[str, str]:
    """key=value lines printed by the SSM documents."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and re.fullmatch(r"[a-z_]+", key):
            out[key] = value.strip()
    return out


# --- finding the volume -----------------------------------------------------------------

def _base(device: str) -> str:
    """/dev/xvdf1, sdf, /dev/sda1 -> sdf / sda (EC2 maps xvd* to sd*)."""
    name = device.rsplit("/", 1)[-1]
    name = re.sub(r"^xvd", "sd", name)
    return re.sub(r"\d+$", "", name)


def volume_for(report: dict[str, str], mappings: list[dict[str, Any]]) -> str:
    serial = report.get("serial", "")
    if re.fullmatch(r"vol[0-9a-f]{8,17}", serial):  # Nitro: NVMe serial is the volume id
        return "vol-" + serial[3:]
    disk = report.get("disk", "")
    for mapping in mappings:
        if disk and _base(mapping.get("DeviceName", "")) == _base(disk) and "Ebs" in mapping:
            return mapping["Ebs"]["VolumeId"]
    raise Stop(f"the disk {disk or '?'} behind this mount is not an EBS volume the agent can identify "
               "(instance store, LVM or RAID layouts are not grown automatically)")


# --- deciding ---------------------------------------------------------------------------

def tags_of(resource: dict[str, Any]) -> dict[str, str]:
    return {t["Key"]: t["Value"] for t in resource.get("Tags", [])}


def decide(volume: dict[str, Any], modifications: list[dict[str, Any]], cfg: dict[str, Any],
           now: datetime) -> tuple[str, int | str]:
    """("grow", new size in GiB) or ("notify", why not)."""
    tags = tags_of(volume)
    size = int(volume["Size"])
    if tags.get(TAG_AUTO_GROW, "").lower() != "true":
        return "notify", f"the volume is not tagged {TAG_AUTO_GROW}=true, so the agent may not change it"
    if volume.get("State") != "in-use":
        return "notify", f"the volume is {volume.get('State')}"
    for mod in modifications:
        state = mod.get("ModificationState")
        if state in ("modifying", "optimizing"):
            return "notify", f"the volume is already being resized ({state})"
        started = mod.get("StartTime")
        if isinstance(started, datetime) and now - started < COOLDOWN:
            when = (started + COOLDOWN).strftime("%H:%M UTC")
            return "notify", f"AWS allows one size change per volume every 6 hours; the next is possible after {when}"
    limit = min(cfg["max_gib"], MAX_GIB_BY_TYPE.get(volume.get("VolumeType", ""), DEFAULT_MAX_GIB))
    if TAG_MAX_GIB in tags:
        try:
            limit = min(limit, int(tags[TAG_MAX_GIB]))
        except ValueError:
            return "notify", f"the tag {TAG_MAX_GIB}={tags[TAG_MAX_GIB]!r} is not a whole number of GiB"
    target = min(limit, max(size + 1, math.ceil(size * (100 + cfg["grow_percent"]) / 100)))
    if target <= size:
        return "notify", f"the volume is already at its allowed maximum of {limit} GiB"
    return "grow", target


# --- SSM ----------------------------------------------------------------------------------

def run_document(document: str, instance: str, path: str, wait_seconds: int = 240) -> dict[str, str]:
    ssm = client("ssm")
    try:
        command = ssm.send_command(
            DocumentName=document, InstanceIds=[instance], Parameters={"MountPath": [path]},
            TimeoutSeconds=max(30, wait_seconds), Comment=f"disk remediation for {path}"[:100],
        )["Command"]["CommandId"]
    except ClientError as exc:
        code = exc.response["Error"]["Code"]
        if code in ("InvalidInstanceId", "InvalidDocument", "UnsupportedPlatformType"):
            raise Stop(f"Systems Manager cannot run commands on {instance} ({code}); "
                       "the SSM agent must be online and the instance Linux") from exc
        raise
    deadline = time.monotonic() + wait_seconds
    while True:
        time.sleep(3)
        try:
            out = ssm.get_command_invocation(CommandId=command, InstanceId=instance)
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "InvocationDoesNotExist":
                raise
            out = {"Status": "Pending"}
        status = out.get("Status")
        if status == "Success":
            return parse_report(out.get("StandardOutputContent", ""))
        if status in ("Failed", "Cancelled", "TimedOut", "Undeliverable", "Terminated", "InvalidPlatform", "AccessDenied"):
            detail = (out.get("StandardOutputContent", "") + "\n" + out.get("StandardErrorContent", "")).strip()
            raise Stop(f"{document} {status.lower()} on {instance}: {detail[-600:] or 'no output'}")
        if time.monotonic() > deadline:
            raise Stop(f"{document} did not finish on {instance} within {wait_seconds} s")


# --- growing --------------------------------------------------------------------------------

def wait_until(check: Callable[[], bool], seconds: int, what: str) -> None:
    deadline = time.monotonic() + seconds
    while not check():
        if time.monotonic() > deadline:
            raise Stop(f"timed out waiting for {what}")
        time.sleep(5)


def grow(alarm: dict[str, Any], volume: dict[str, Any], target: int, cfg: dict[str, Any]) -> dict[str, Any]:
    ec2 = client("ec2")
    vid = volume["VolumeId"]
    snapshot = ec2.create_snapshot(
        VolumeId=vid,
        Description=f"Before automatic resize {volume['Size']}->{target} GiB ({alarm['name']})"[:255],
        TagSpecifications=[{"ResourceType": "snapshot", "Tags": [
            {"Key": "Name", "Value": f"{vid} before resize"},
            {"Key": "devops-agent-remediation", "Value": cfg["project"] or "disk"},
            {"Key": "devops-agent-alarm", "Value": alarm["name"][:255]},
        ]}],
    )["SnapshotId"]
    # A snapshot is a point-in-time copy from the moment it starts; it does not need to finish first.
    def started() -> bool:
        snaps = ec2.describe_snapshots(SnapshotIds=[snapshot])["Snapshots"]
        state = snaps[0]["State"] if snaps else ""
        if state == "error":
            raise Stop(f"the safety snapshot {snapshot} failed, so the volume was not changed")
        return state in ("pending", "completed")

    wait_until(started, 120, "the safety snapshot to start")

    ec2.modify_volume(VolumeId=vid, Size=target)

    def resized() -> bool:
        mods = ec2.describe_volumes_modifications(VolumeIds=[vid])["VolumesModifications"]
        state = mods[0]["ModificationState"] if mods else "modifying"
        if state == "failed":
            raise Stop(f"AWS could not resize {vid}: {mods[0].get('StatusMessage', 'no reason given')}")
        return state in ("optimizing", "completed")

    wait_until(resized, 600, f"{vid} to reach {target} GiB")
    after = run_document(cfg["grow_document"], alarm["instance"], alarm["path"])
    return {"snapshot": snapshot, "after": after}


# --- notifying -----------------------------------------------------------------------------

def notify(cfg: dict[str, Any], owner: str, subject: str, lines: list[str]) -> None:
    attributes = {"owner": {"DataType": "String", "StringValue": owner or "unassigned"}}
    client("sns").publish(TopicArn=cfg["topic_arn"], Subject=subject[:99], Message="\n".join(lines),
                          MessageAttributes=attributes)


def _gib(kb: str) -> str:
    try:
        return f"{int(kb) / 1048576:.1f} GiB"
    except ValueError:
        return "?"


def summary_lines(alarm: dict[str, Any], report: dict[str, str], volume: dict[str, Any] | None) -> list[str]:
    lines = [
        f"Alarm:     {alarm['name']} ({alarm['time']})",
        f"Server:    {alarm['instance']}  mount {alarm['path']}",
    ]
    if report:
        lines.append(f"Disk:      {report.get('used_pct', '?')} used, {_gib(report.get('used_kb', ''))} of {_gib(report.get('size_kb', ''))}")
    if volume:
        lines.append(f"Volume:    {volume['VolumeId']} {volume.get('VolumeType', '')} {volume['Size']} GiB")
    if report.get("top"):
        lines.append(f"Largest folders: {report['top'].replace(';', ', ')}")
    return lines


# --- entry point -------------------------------------------------------------------------------

def remediate(alarm: dict[str, Any], cfg: dict[str, Any], now: datetime) -> dict[str, Any]:
    ec2 = client("ec2")
    owner, report, volume = "", {}, None
    try:
        if not INSTANCE_ID.match(alarm["instance"]) or not MOUNT_PATH.match(alarm["path"]):
            raise Stop("the alarm needs the dimensions InstanceId and path (CloudWatch agent disk_used_percent)")
        reservations = ec2.describe_instances(InstanceIds=[alarm["instance"]])["Reservations"]
        if not reservations:
            raise Stop(f"instance {alarm['instance']} was not found")
        instance = reservations[0]["Instances"][0]
        owner = tags_of(instance).get(TAG_OWNER, "")
        if instance.get("Platform") == "windows":
            raise Stop("Windows disks are not grown automatically")

        report = run_document(cfg["report_document"], alarm["instance"], alarm["path"], wait_seconds=120)
        volume_id = volume_for(report, instance.get("BlockDeviceMappings", []))
        volume = ec2.describe_volumes(VolumeIds=[volume_id])["Volumes"][0]
        owner = tags_of(volume).get(TAG_OWNER, owner)
        try:
            mods = ec2.describe_volumes_modifications(VolumeIds=[volume_id])["VolumesModifications"]
        except ClientError as exc:  # never modified: some regions answer "not found"
            if "NotFound" not in exc.response["Error"]["Code"]:
                raise
            mods = []
        action, value = decide(volume, mods, cfg, now)
        if action == "notify":
            raise Stop(str(value))

        result = grow(alarm, volume, int(value), cfg)
        after = result["after"]
        notify(cfg, owner, f"Disk grown on {alarm['instance']} {alarm['path']}", [
            "The disk was running out of space. The agent grew it; no data was moved or deleted.", "",
            *summary_lines(alarm, report, volume), "",
            f"Done:      snapshot {result['snapshot']} (safety copy), volume {volume['Size']} -> {value} GiB, file system grown",
            f"Now:       {after.get('used_pct', '?')} used of {_gib(after.get('size_kb', ''))}", "",
            "Still worth checking: why the disk filled up. The AWS DevOps Agent investigation for this alarm looks into it.",
            "Delete the snapshot once you no longer need it (it is billed while it exists).",
        ])
        return {"action": "grown", "volume": volume["VolumeId"], "size": value, "snapshot": result["snapshot"]}
    except Stop as stop:
        reason = str(stop)
        LOG.info("disk not grown: %s", reason)
        notify(cfg, owner, f"Disk almost full on {alarm['instance']} {alarm['path']}: action needed", [
            "A disk is running out of space and the agent did not grow it automatically.", "",
            f"Why not:   {reason}", "",
            *summary_lines(alarm, report, volume), "",
            "What to do: free space (old logs, caches, temporary files) or grow the volume.",
            f"To let the agent grow this volume next time, tag it {TAG_AUTO_GROW}=true "
            f"(optional cap: {TAG_MAX_GIB}=<GiB>).",
            "The AWS DevOps Agent investigation for this alarm looks into the cause.",
        ])
        return {"action": "notified", "reason": reason}
    except (ClientError, BotoCoreError) as exc:
        LOG.exception("disk remediation failed")
        notify(cfg, owner, f"Disk almost full on {alarm['instance']} {alarm['path']}: automatic fix failed", [
            "A disk is running out of space and the automatic fix stopped with an error. Nothing was deleted.", "",
            f"Error:     {exc}", "",
            *summary_lines(alarm, report, volume), "",
            "Please free space or grow the volume by hand, then check the fix's logs.",
        ])
        raise


def handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    cfg = settings()
    alarm = parse_alarm(event, cfg["prefixes"])
    if not alarm:
        return {"action": "ignored"}
    LOG.info("disk alarm %s", json.dumps(alarm))
    return remediate(alarm, cfg, datetime.now(timezone.utc))
