"""Fix a full disk when its alarm fires, without losing data, or tell the owner.

Trigger: EventBridge rule on "CloudWatch Alarm State Change" to ALARM for
alarms on the CloudWatch agent metric disk_used_percent (dimensions InstanceId
and path) whose name starts with one of ALARM_NAME_PREFIXES. The alarm also
starts an AWS DevOps Agent investigation (alarm_trigger.py), which looks for the
root cause; this function only deals with the space.

Steps:
1. Find the EBS volume behind the mount path (read-only SSM document).
2. Decide: grow only volumes tagged devops-agent-disk-auto-grow=true, within
   DISK_MAX_GIB (or the volume's devops-agent-disk-max-gib tag), when the server
   can use the new space and AWS allows a change (the last one is completed, at
   most four in 24 hours). A volume that is already bigger than its file system
   is not resized again: only the file system step runs. When another run is
   resizing the volume, this one waits for its result.
3. Grow: snapshot first (a point-in-time copy, so nothing can be lost), then
   resize the volume in place (EBS Elastic Volumes: the data stays where it is,
   the instance keeps running), then grow the partition and file system
   (SSM document that can only do that).
4. Tell the owner (instance tag devops-agent-owner) and the first contacts what
   was done, or, when the disk may not or cannot be grown, what is wrong and
   what to do.

Nothing is ever deleted or shrunk. Any failure ends in a notification: every
wait is capped by the time the Lambda has left, so the owner is told even when
AWS is slow, and once the volume was resized the message says so (size and
snapshot) and what is left to do by hand.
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

from . import incidents, projects, slack

LOG = logging.getLogger(__name__)
LOG.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

METRIC = "disk_used_percent"
TAG_AUTO_GROW = "devops-agent-disk-auto-grow"
TAG_MAX_GIB = "devops-agent-disk-max-gib"
TAG_OWNER = "devops-agent-owner"
MOUNT_PATH = re.compile(r"^/[A-Za-z0-9_./-]{0,200}$")
INSTANCE_ID = re.compile(r"^i-[0-9a-f]{8,17}$")
SUPPORTED_LAYOUTS = {"disk", "part"}
SUPPORTED_FS = {"ext2", "ext3", "ext4", "xfs"}
# Another snapshot of this volume was just started, most likely by another run.
SNAPSHOT_LIMITS = {"SnapshotCreationPerVolumeRateExceeded", "ConcurrentSnapshotLimitExceeded"}
MAX_GIB_BY_TYPE = {"standard": 1024}
# Time the Lambda keeps for the final notification, and needs from the resize on.
RESERVE_SECONDS = 45
NEEDED_FOR_RESIZE_SECONDS = 600
DEFAULT_MAX_GIB = 16384
# A run lasts at most this long (the Lambda's timeout), so an older resize is nobody's work in progress.
RUN_TIME = timedelta(minutes=15)
GIB = 1024 ** 3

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
    """Remediation cannot go on; the message tells the owner why, and todo what to do
    when that is not simply "free up space or make the disk bigger"."""

    def __init__(self, message: str, todo: list[str] | None = None):
        super().__init__(message)
        self.todo = todo or []


class Busy(Exception):
    """Another run is resizing this volume."""


class Clock:
    """Seconds left in this invocation (the Lambda context), minus a reserve for notifying."""

    def __init__(self, remaining_ms: Callable[[], int] | None = None):
        self._remaining_ms = remaining_ms or (lambda: 900_000)

    def left(self) -> float:
        return self._remaining_ms() / 1000 - RESERVE_SECONDS


# --- reading the alarm ------------------------------------------------------------------

def threshold_of(state: dict[str, Any]) -> float | None:
    """The alarm's limit in percent, or None when the event does not say."""
    try:
        return float(json.loads(state["reasonData"])["threshold"])
    except (KeyError, TypeError, ValueError):
        return None


def parse_alarm(event: dict[str, Any], prefixes: list[str]) -> dict[str, Any] | None:
    detail = event.get("detail") or {}
    name = detail.get("alarmName", "")
    if (detail.get("state") or {}).get("value") != "ALARM":
        return None
    if prefixes and not any(name.startswith(p) for p in prefixes):
        return None
    metrics = (detail.get("configuration") or {}).get("metrics", [])
    disk = [m for m in metrics if ((m.get("metricStat") or {}).get("metric") or {}).get("name") == METRIC]
    if not disk:
        return None
    alarm = {
        "name": name,
        "region": event.get("region", ""),
        "account": event.get("account", ""),
        "time": event.get("time", ""),
        "arn": next(iter(event.get("resources") or []), ""),
        # Same value the alarm router uses for the Slack thread of this alarm firing.
        "since": (detail.get("state") or {}).get("timestamp") or event.get("time", ""),
        "reason": (detail.get("state") or {}).get("reason", ""),
        "threshold": threshold_of(detail.get("state") or {}),
        "instance": "", "path": "", "device": "", "fstype": "",
        "problem": "",
    }
    if len(metrics) != 1:
        # Metric math over several disks: which one breached is not known, so nothing is changed.
        alarm["problem"] = "the alarm combines several metrics (metric math); only single-disk alarms are fixed automatically"
        return alarm
    dims = disk[0]["metricStat"]["metric"].get("dimensions") or {}
    alarm.update(instance=dims.get("InstanceId", ""), path=dims.get("path", ""),
                 device=dims.get("device", ""), fstype=dims.get("fstype", ""))
    return alarm


def parse_report(text: str) -> dict[str, str]:
    """key=value lines printed by the SSM documents."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and re.fullmatch(r"[a-z_]+", key):
            out[key] = value.strip()
    return out


def check_layout(report: dict[str, str]) -> None:
    """Refuse, before anything is changed, disks the grow document cannot finish."""
    layout, fstype = report.get("layout", ""), report.get("fstype", "")
    if layout not in SUPPORTED_LAYOUTS:
        raise Stop(f"the mount sits on a {layout or 'unknown'} device (LVM, RAID and encrypted disks are not grown automatically)")
    if fstype not in SUPPORTED_FS:
        raise Stop(f"the file system is {fstype or 'unknown'}; only ext4 and XFS are grown automatically")


def check_partition(report: dict[str, str]) -> None:
    """Refuse, before anything is changed, a disk whose partition could not follow: it would be
    made bigger, and paid for, at every alarm without helping."""
    if report.get("layout") != "part":
        return
    if report.get("last_partition") != "yes":
        raise Stop("the mount is not on the last partition of its disk, so it cannot use the space a bigger disk adds",
                   ["Free up space on the server (old logs, caches, temporary files), or move the data to a disk of its own."])
    if report.get("growpart") != "yes":
        raise Stop("the server has no growpart, the tool that lets it use a bigger disk",
                   ["Free up space on the server (old logs, caches, temporary files).",
                    "Install growpart, so this can be fixed automatically next time: the package cloud-utils-growpart "
                    "(Amazon Linux, Red Hat) or cloud-guest-utils (Ubuntu, Debian)."])


def has_unused_space(report: dict[str, str], size_gib: int) -> bool:
    """Is a disk of this size clearly bigger than what the file system uses of it? Every resize
    adds at least 1 GiB, and a file system keeps up to about 5% of its partition for itself."""
    try:
        partition = size_gib * GIB
        filesystem = int(report["size_kb"]) * 1024
        if report.get("layout") == "part":
            if partition - int(report["part_end_bytes"]) >= GIB:
                return True
            partition = int(report["part_bytes"])
    except (KeyError, ValueError):
        raise Stop("the server did not say how big the disk and its file system are") from None
    gap = partition - filesystem
    return gap >= GIB and gap > partition * 0.05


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
    raise Stop(f"the disk {disk or '?'} behind this mount is not an EBS volume the agent can identify (instance store?)")


# --- deciding ---------------------------------------------------------------------------

def tags_of(resource: dict[str, Any]) -> dict[str, str]:
    return {t["Key"]: t["Value"] for t in resource.get("Tags", [])}


def in_progress(modifications: list[dict[str, Any]]) -> dict[str, Any] | None:
    return next((m for m in modifications if m.get("ModificationState") in ("modifying", "optimizing")), None)


def decide(volume: dict[str, Any], modifications: list[dict[str, Any]], cfg: dict[str, Any],
           now: datetime, unused: bool = False) -> tuple[str, int | str]:
    """("grow", new size in GiB), ("finish", its size) when the volume is big enough already and
    only the file system must follow (unused), ("wait", the size another run is making it), or
    ("notify", why not)."""
    tags = tags_of(volume)
    size = int(volume["Size"])
    opt_in = tags.get(TAG_AUTO_GROW)
    if opt_in is None:
        return "notify", f"the volume is not tagged {TAG_AUTO_GROW}=true, so the agent may not change it"
    if opt_in != "true":  # IAM compares exactly, so the code does too
        return "notify", f"the volume is tagged {TAG_AUTO_GROW}={opt_in!r}; the value must be exactly true"
    if volume.get("State") != "in-use":
        return "notify", f"the volume is {volume.get('State')}"
    mod = in_progress(modifications)
    if mod:
        started, target = mod.get("StartTime"), int(mod.get("TargetSize") or 0)
        if isinstance(started, datetime) and now - started < RUN_TIME and target > int(mod.get("OriginalSize") or 0):
            return "wait", target
        if not unused or mod["ModificationState"] == "modifying":
            return "notify", (f"AWS is still working on the last change of this volume ({mod['ModificationState']}). "
                              "That can take hours, and it allows no new change until it is done")
    if unused:
        return "finish", size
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


# --- waiting ------------------------------------------------------------------------------

def wait_until(check: Callable[[], bool], seconds: float, what: str, step: float = 5) -> None:
    deadline = time.monotonic() + max(0, seconds)
    while not check():
        if time.monotonic() > deadline:
            raise Stop(f"timed out waiting for {what}")
        time.sleep(step)


def run_document(document: str, instance: str, path: str, wait_seconds: float) -> dict[str, str]:
    ssm = client("ssm")
    if wait_seconds < 30:
        raise Stop(f"not enough time left to run {document}")
    try:
        command = ssm.send_command(
            DocumentName=document, InstanceIds=[instance], Parameters={"MountPath": [path]},
            TimeoutSeconds=max(30, int(wait_seconds)), Comment=f"disk remediation for {path}"[:100],
        )["Command"]["CommandId"]
    except ClientError as exc:
        code = exc.response["Error"]["Code"]
        if code in ("InvalidInstanceId", "InvalidDocument", "UnsupportedPlatformType"):
            raise Stop(f"Systems Manager cannot run commands on {instance} ({code}); "
                       "the SSM agent must be online and the instance Linux") from exc
        raise
    result: dict[str, Any] = {}

    def finished() -> bool:
        try:
            out = ssm.get_command_invocation(CommandId=command, InstanceId=instance)
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "InvocationDoesNotExist":
                raise
            return False
        status = out.get("Status")
        if status == "Success":
            result.update(parse_report(out.get("StandardOutputContent", "")))
            return True
        if status in ("Failed", "Cancelled", "TimedOut", "Undeliverable", "Terminated", "InvalidPlatform", "AccessDenied"):
            detail = (out.get("StandardOutputContent", "") + "\n" + out.get("StandardErrorContent", "")).strip()
            raise Stop(f"{document} {status.lower()} on {instance}: {detail[-600:] or 'no output'}")
        return False

    wait_until(finished, wait_seconds, f"{document} on {instance}", step=3)
    return result


def modifications_of(volume_id: str) -> list[dict[str, Any]]:
    try:
        return client("ec2").describe_volumes_modifications(VolumeIds=[volume_id])["VolumesModifications"]
    except ClientError as exc:  # never modified: some regions answer "not found"
        if "NotFound" not in exc.response["Error"]["Code"]:
            raise
        return []


# --- growing --------------------------------------------------------------------------------

def start_snapshot(volume_id: str, target: int, **request: Any) -> str:
    """The new snapshot's id. AWS allows one per volume at a time (or per 15 seconds), so when two
    alarms fire together the second run is refused: Busy once the first one's resize shows."""
    for attempt in range(4):
        try:
            return client("ec2").create_snapshot(VolumeId=volume_id, **request)["SnapshotId"]
        except ClientError as exc:
            if exc.response["Error"]["Code"] not in SNAPSHOT_LIMITS or attempt == 3:
                raise
            time.sleep(20)
            # The size, not "in progress": a small volume may be done by now.
            if any(int(m.get("TargetSize") or 0) >= target and m.get("ModificationState") != "failed"
                   for m in modifications_of(volume_id)):
                raise Busy from exc
    raise AssertionError("not reached")


def grow(alarm: dict[str, Any], volume: dict[str, Any], target: int, report: dict[str, str],
         cfg: dict[str, Any], clock: Clock, progress: dict[str, Any]) -> dict[str, str]:
    """Snapshot, resize, grow the file system. Records each step in `progress`."""
    ec2 = client("ec2")
    vid = volume["VolumeId"]
    snapshot = start_snapshot(
        vid, target,
        Description=f"Before automatic resize {volume['Size']}->{target} GiB ({alarm['name']})"[:255],
        TagSpecifications=[{"ResourceType": "snapshot", "Tags": [
            {"Key": "Name", "Value": f"{vid} before resize"},
            {"Key": "devops-agent-remediation", "Value": cfg["project"] or "disk"},
            {"Key": "devops-agent-alarm", "Value": alarm["name"][:255]},
        ]}],
    )
    progress["snapshot"] = snapshot

    # A snapshot is a point-in-time copy from the moment it starts; it finishes in the background.
    def started() -> bool:
        snaps = ec2.describe_snapshots(SnapshotIds=[snapshot])["Snapshots"]
        state = snaps[0]["State"] if snaps else ""
        if state == "error":
            raise Stop(f"the safety snapshot {snapshot} failed, so the volume was not changed")
        return state in ("pending", "completed")

    wait_until(started, min(60, clock.left()), "the safety snapshot to start")
    if clock.left() < NEEDED_FOR_RESIZE_SECONDS:
        raise Stop("not enough time was left to resize safely in this run; nothing was changed")

    try:
        ec2.modify_volume(VolumeId=vid, Size=target)
    except ClientError as exc:
        code = exc.response["Error"]["Code"]
        if code == "IncorrectModificationState" or (
                code == "VolumeModificationRateExceeded" and in_progress(modifications_of(vid))):
            raise Busy from exc
        if code == "VolumeModificationRateExceeded":  # AWS's message says when the next change is possible
            raise Stop(f"AWS allows no new size change of this volume yet. {exc.response['Error'].get('Message', '')}".strip()) from exc
        raise
    progress["resized_to"] = target

    def resized() -> bool:
        mods = [m for m in ec2.describe_volumes_modifications(VolumeIds=[vid])["VolumesModifications"]
                if int(m.get("TargetSize", 0)) == target]  # ignore older, already finished changes
        if not mods:
            return False
        state = mods[0]["ModificationState"]
        if state == "failed":
            progress.pop("resized_to", None)
            raise Stop(f"AWS could not resize {vid}: {mods[0].get('StatusMessage', 'no reason given')}")
        return state in ("optimizing", "completed")

    wait_until(resized, min(420, clock.left() - 120), f"{vid} to reach {target} GiB")
    after = grow_file_system(alarm, report, cfg, clock)
    progress["fs_grown"] = True
    snaps = ec2.describe_snapshots(SnapshotIds=[snapshot])["Snapshots"]
    progress["snapshot_state"] = snaps[0]["State"] if snaps else "unknown"
    return after


def grow_file_system(alarm: dict[str, Any], report: dict[str, str], cfg: dict[str, Any], clock: Clock) -> dict[str, str]:
    """Let the partition and file system use the whole disk."""
    after = run_document(cfg["grow_document"], alarm["instance"], alarm["path"], wait_seconds=min(180, clock.left()))
    try:
        grew = int(after.get("size_kb", 0)) > int(report.get("size_kb", 0))
    except ValueError:
        grew = False
    if not grew:
        raise Stop("the partition or file system did not grow (is it the last partition on the disk?)")
    return after


def above_limit(alarm: dict[str, Any], report: dict[str, str]) -> bool:
    try:
        return alarm["threshold"] is not None and float(report["used_pct"].rstrip("%")) >= alarm["threshold"]
    except (KeyError, ValueError):
        return False


def wait_for_other_run(alarm: dict[str, Any], volume_id: str, report: dict[str, str], cfg: dict[str, Any],
                       clock: Clock) -> int:
    """The new size, once the server uses it; the other run tells the owner. Only looks, because the
    other run may be growing the file system right now. Stop when the disk still needs someone."""
    for _ in range(20):
        mods = modifications_of(volume_id)
        target, before = (int(mods[0].get(k) or 0) for k in ("TargetSize", "OriginalSize")) if mods else (0, 0)
        if target and not has_unused_space(report, target):
            if int(report.get("used_kb") or 0) * 1024 > before * GIB:  # more data than the old disk could hold
                raise Stop("the disk was made bigger a few minutes ago and is filling up again. AWS allows no new "
                           "change until it is done with the last one",
                           ["Free up space on the server (old logs, caches, temporary files) and check what fills the disk."])
            if above_limit(alarm, report):
                raise Stop("the disk was made bigger a few minutes ago but is still, or again, above its alarm limit. "
                           "AWS allows no new change until it is done with the last one",
                           ["Free up space on the server (old logs, caches, temporary files) and check what fills the disk."])
            return target
        if clock.left() < 60:
            break
        time.sleep(20)
        try:
            report = {**report, **run_document(cfg["report_document"], alarm["instance"], alarm["path"],
                                               wait_seconds=min(90, clock.left()))}
        except Stop as exc:
            LOG.info("could not look at the disk, trying again: %s", exc)
    raise Stop("the disk was already being made bigger, by another alarm or by someone else, but the server "
               "does not use the new space yet",
               ["Check the disk on the server. If it is still full, free up space (old logs, caches, temporary files)."])


# --- notifying -----------------------------------------------------------------------------

def size_in_code(size: str) -> str:
    """The resize happened outside the owner's infrastructure code, which still has the old size.
    size carries its unit: GiB in the e-mails, GB in Slack, as each says everywhere else."""
    return (f"If this disk is defined in Terraform, set its size to {size} there: `size` on the aws_ebs_volume, "
            "or `volume_size` in the server's root_block_device or ebs_block_device. Otherwise the next deploy "
            "tries to make the disk smaller again, which AWS does not allow, and the deploy fails.")


def tell_slack(alarm: dict[str, Any], repo: str, kind: str, headline: str, what: list[str],
               todo: list[str] | None = None) -> None:
    """The same news for the repository's owner channel, in plain words (step 2)."""
    if repo:
        slack.tell_owner(repo, kind, headline, what, todo,
                         thread=slack.thread_for(alarm.get("region", ""), alarm.get("account", ""), alarm["name"],
                                                 alarm.get("since", "")))


def grown_message(alarm: dict[str, Any], repo: str, volume: dict[str, Any], value: int | str,
                  progress: dict[str, Any], after: dict[str, str] | None) -> None:
    """Slack: the disk is bigger and in use. Says plainly when there is no backup, and
    that the size in the owner's Terraform must follow."""
    state = progress.get("snapshot_state")
    if state == "error":
        backup = (f"The backup copy ({progress.get('snapshot', '?')}) failed after the resize, so there is "
                  "no copy from before the change.")
    else:
        backup = f"A backup copy was started first ({progress.get('snapshot', '?')})."
    what = [
        f"*What was wrong:* the disk at {alarm['path']} was almost full.",
        f"*What we did:* made it bigger, from {volume['Size']} GB to {value} GB. Nothing was moved or deleted. {backup}",
    ]
    if after and after.get("used_pct"):
        what.append(f"*Now:* {after['used_pct']} full.")
    tell_slack(alarm, repo, slack.FIXED, f"the disk on server {alarm['instance']} was almost full, so we made it bigger.", what,
               [size_in_code(f"{value} GB")])


def alarm_repo(alarm: dict[str, Any]) -> str:
    """The repository tag on the alarm itself, which the alarm router checks first."""
    if not alarm.get("arn") or not os.environ.get("CREW_TABLE_NAME"):
        return ""
    try:
        return projects.alarm_repo(alarm["arn"])
    except Exception:  # noqa: BLE001 - only decides where the Slack message goes
        LOG.warning("could not read the tags of %s", alarm["arn"], exc_info=True)
        return ""


def has_agent(repo: str) -> bool:
    try:
        return bool(repo and projects.agent_for(repo))
    except Exception:  # noqa: BLE001 - only changes one sentence of the message
        LOG.warning("could not look up the agent on %s", repo, exc_info=True)
        return False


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
        f"Server:    {alarm['instance'] or '?'}  mount {alarm['path'] or '?'}",
    ]
    if report.get("used_pct"):
        lines.append(f"Disk:      {report['used_pct']} used, {_gib(report.get('used_kb', ''))} of {_gib(report.get('size_kb', ''))}")
    if volume:
        lines.append(f"Volume:    {volume['VolumeId']} {volume.get('VolumeType', '')} {volume['Size']} GiB (before)")
    if report.get("top"):
        lines.append(f"Largest folders: {report['top'].rstrip(';').replace(';', ', ')}")
    return lines


def finish_commands(alarm: dict[str, Any], report: dict[str, str]) -> list[str]:
    """What is left on the server when the volume was resized but the file system step did not finish."""
    fs = report.get("fstype", "")
    tool = f"xfs_growfs -d {alarm['path']}" if fs == "xfs" else f"resize2fs {report.get('source', '<device>')}"
    # growpart keeps its own files in memory: a full disk has no room for them.
    commands = [f"sudo env TMPDIR=/dev/shm growpart /dev/{report.get('disk', '<disk>')} <partition number>"] if report.get("layout") == "part" else []
    return [*commands, f"sudo {tool}"]


def remember_size(alarm: dict[str, Any], gib: int) -> None:
    """Code fixes on: the fixer may not propose a disk smaller than it really is."""
    if os.environ.get("CODE_FIXES_ENABLED") != "true" or not os.environ.get("CREW_TABLE_NAME") or not alarm.get("arn"):
        return
    try:
        incidents.set_alarm_state(alarm["arn"], {"diskGib": gib})
    except Exception:  # noqa: BLE001 - only guards a later code fix; the disk comes first
        LOG.warning("could not note the disk size of %s", alarm["name"], exc_info=True)


def finish(alarm: dict[str, Any], repo: str, owner: str, volume: dict[str, Any], report: dict[str, str],
           cfg: dict[str, Any], clock: Clock, where: str) -> dict[str, Any]:
    """The volume is already bigger than its file system: only that step is left, so nothing is
    bought or copied again. A Stop here tells the owner as usual."""
    size = volume["Size"]
    try:
        after = grow_file_system(alarm, report, cfg, clock)
    except Stop as exc:
        raise Stop(f"the disk is already {size} GB, but the server does not use all of it, and the step that fixes "
                   f"that failed. {exc}",
                   ["Finish on the server: " + ", then ".join(f"`{c}`" for c in finish_commands(alarm, report))]) from exc
    tell_slack(alarm, repo, slack.FIXED, f"the disk on server {alarm['instance']} was almost full, and now has more space.", [
        f"*What was wrong:* the disk at {alarm['path']} was almost full.",
        f"*What we did:* the disk was already {size} GB, but the server used only a part of it. Now it uses all of it. "
        "Nothing was moved or deleted.",
        *([f"*Now:* {after['used_pct']} full."] if after.get("used_pct") else []),
    ], [size_in_code(f"{size} GB")])
    try:
        notify(cfg, owner, f"Disk grown on {where}", [
            "The disk was running out of space. The volume was already bigger than its file system, so the agent only "
            "grew the file system; no data was moved or deleted.", "",
            *summary_lines(alarm, report, volume), "",
            f"Now:       {after.get('used_pct', '?')} used of {_gib(after.get('size_kb', ''))}", "",
            "What to do now:",
            f"- {size_in_code(f'{size} GiB')}",
            "- Check why the disk filled up. The AWS DevOps Agent investigation for this alarm looks into it.",
        ])
    except (ClientError, BotoCoreError):  # the disk is fixed; do not report it as failed
        LOG.exception("could not e-mail the owner")
    return {"action": "file-system-grown", "volume": volume["VolumeId"], "size": size}


# --- entry point -------------------------------------------------------------------------------

def remediate(alarm: dict[str, Any], cfg: dict[str, Any], now: datetime, clock: Clock | None = None) -> dict[str, Any]:
    ec2 = client("ec2")
    clock = clock or Clock()
    owner, report, volume = "", {}, None
    # The alarm's own tag wins (as in the alarm router), then the volume's, then the
    # instance's. Read it first so even an early stop reaches the project's channel.
    tagged = alarm_repo(alarm)
    repo = tagged
    project_tag = os.environ.get("PROJECT_TAG_KEY") or "devops-agent-repo"
    progress: dict[str, Any] = {}
    where = f"{alarm['instance'] or '?'} {alarm['path'] or ''}".strip()
    try:
        if alarm.get("problem"):
            raise Stop(alarm["problem"])
        if not INSTANCE_ID.match(alarm["instance"]) or not MOUNT_PATH.match(alarm["path"]):
            raise Stop("the alarm needs the dimensions InstanceId and path (CloudWatch agent disk_used_percent)")
        reservations = ec2.describe_instances(InstanceIds=[alarm["instance"]])["Reservations"]
        if not reservations:
            raise Stop(f"instance {alarm['instance']} was not found")
        instance = reservations[0]["Instances"][0]
        owner = tags_of(instance).get(TAG_OWNER, "")
        repo = tagged or tags_of(instance).get(project_tag, "")
        if instance.get("Platform") == "windows":
            raise Stop("Windows disks are not grown automatically")

        report = run_document(cfg["report_document"], alarm["instance"], alarm["path"], wait_seconds=min(90, clock.left()))
        check_layout(report)
        volume_id = volume_for(report, instance.get("BlockDeviceMappings", []))
        volume = ec2.describe_volumes(VolumeIds=[volume_id])["Volumes"][0]
        owner = tags_of(volume).get(TAG_OWNER, owner)
        repo = tagged or tags_of(volume).get(project_tag, "") or repo
        remember_size(alarm, int(volume["Size"]))
        unused = has_unused_space(report, int(volume["Size"]))
        action, value = decide(volume, modifications_of(volume_id), cfg, now, unused)
        if action == "notify":
            raise Stop(str(value))
        if action != "wait":
            check_partition(report)
        if action == "finish":
            return finish(alarm, repo, owner, volume, report, cfg, clock, where)
        if action == "grow":
            try:
                after = grow(alarm, volume, int(value), report, cfg, clock, progress)
            except Busy:
                action = "wait"
        if action == "wait":
            size = wait_for_other_run(alarm, volume_id, report, cfg, clock)
            remember_size(alarm, size)
            LOG.info("another run grew %s (snapshot left by this one: %s)", volume_id, progress.get("snapshot", "none"))
            return {"action": "grown-by-another-run", "volume": volume_id, "size": size}
        remember_size(alarm, int(value))
        grown_message(alarm, repo, volume, int(value), progress, after)
        progress["told_slack"] = True
        snapshot_note = ("" if progress.get("snapshot_state") == "completed"
                         else " (still being copied in the background; the copy is of the moment before the resize)")
        if progress.get("snapshot_state") == "error":
            snapshot_note = " FAILED after the resize: there is no backup from before the change"
        progress["emailing"] = True
        notify(cfg, owner, f"Disk grown on {where}", [
            "The disk was running out of space. The agent grew it; no data was moved or deleted.", "",
            *summary_lines(alarm, report, volume), "",
            f"Done:      volume {volume['Size']} -> {value} GiB, partition and file system grown",
            f"Snapshot:  {progress['snapshot']}{snapshot_note}",
            f"Now:       {after.get('used_pct', '?')} used of {_gib(after.get('size_kb', ''))}", "",
            "What to do now:",
            f"- {size_in_code(f'{value} GiB')}",
            "- Check why the disk filled up. The AWS DevOps Agent investigation for this alarm looks into it.",
            "- Delete the snapshot once you no longer need it (it is billed while it exists).",
        ])
        return {"action": "grown", "volume": volume["VolumeId"], "size": value, "snapshot": progress["snapshot"]}
    except (Stop, ClientError, BotoCoreError) as exc:
        failed = not isinstance(exc, Stop)
        if failed:
            LOG.exception("disk remediation failed")
        else:
            LOG.info("disk not grown: %s", exc)
        reason = str(exc)
        size = progress.get("resized_to", "?")
        if progress.get("resized_to"):
            remember_size(alarm, int(size))
        if progress.get("fs_grown"):
            # The fix worked; only something after it failed (snapshot check, or the e-mail
            # itself). Report it as grown and do not raise: a retry must not grow it again.
            if not progress.get("told_slack"):
                grown_message(alarm, repo, volume or {"Size": "?"}, size, progress, None)
            if not progress.get("emailing"):
                try:
                    notify(cfg, owner, f"Disk grown on {where}", [
                        "The disk was running out of space. The agent grew it; no data was moved or deleted.", "",
                        *summary_lines(alarm, report, volume), "",
                        f"Done:      volume resized to {size} GiB, partition and file system grown",
                        f"Snapshot:  {progress.get('snapshot', '?')} (its state could not be read: {reason})", "",
                        f"What to do now: {size_in_code(f'{size} GiB')}",
                    ])
                except (ClientError, BotoCoreError):
                    LOG.exception("could not e-mail the owner")
            return {"action": "grown", "volume": (volume or {}).get("VolumeId", ""), "size": progress.get("resized_to"),
                    "snapshot": progress.get("snapshot", ""), "reason": reason}
        elif progress.get("resized_to"):
            notify(cfg, owner, f"Disk on {where} resized, file system not grown: action needed", [
                "A disk was running out of space. The agent resized the volume, but could not finish growing the file system.", "",
                f"Why:       {reason}", "",
                *summary_lines(alarm, report, volume), "",
                f"Done:      volume resized to {size} GiB; safety snapshot {progress.get('snapshot', '?')}", "",
                "What to do now:",
                "- Finish on the server:",
                *(f"    {command}" for command in finish_commands(alarm, report)),
                f"- {size_in_code(f'{size} GiB')}",
            ])
            tell_slack(alarm, repo, slack.NEEDS_YOU, f"the disk on server {alarm['instance']} was made bigger, but the last step failed.", [
                f"*What was wrong:* the disk at {alarm['path']} was almost full.",
                f"*What we did:* made the disk {size} GB (backup copy {progress.get('snapshot', '?')} first).",
                f"*What failed:* the server does not use the new space yet. {reason}",
            ], ["Finish on the server: " + ", then ".join(f"`{c}`" for c in finish_commands(alarm, report)),
                size_in_code(f"{size} GB")])
        else:
            snap = f"A safety snapshot {progress['snapshot']} was taken; the volume itself was not changed." if progress.get("snapshot") else "Nothing was changed."
            todo = getattr(exc, "todo", [])
            advice = []
            if volume is not None and TAG_AUTO_GROW not in tags_of(volume):
                advice = [f"To let the agent grow this volume next time, tag it {TAG_AUTO_GROW}=true "
                          f"(optional cap: {TAG_MAX_GIB}=<GiB>)."]
            notify(cfg, owner, f"Disk almost full on {where}: " + ("automatic fix failed" if failed else "action needed"), [
                "A disk is running out of space and the agent did not grow it automatically. " + snap, "",
                f"{'Error' if failed else 'Why not'}:   {reason}", "",
                *summary_lines(alarm, report, volume), "",
                *(["What to do:", *(f"- {step}" for step in todo)] if todo else
                  ["What to do: free space (old logs, caches, temporary files) or grow the volume."]),
                *advice,
                "The AWS DevOps Agent investigation for this alarm looks into the cause.",
            ])
            tell_slack(alarm, repo, slack.NEEDS_YOU, f"the disk on server {alarm['instance'] or '?'} is almost full and we could not fix it.", [
                f"*What is wrong:* the disk at {alarm['path'] or '?'} is {report.get('used_pct') or 'almost'} full.",
                f"*Why we could not fix it:* {reason}",
                *(["The agent on this repository is looking for the cause."] if has_agent(repo) else []),
            ], [*(todo or ["Free up space on the server (old logs, caches, temporary files), or make the disk bigger."]), *advice])
        if failed:
            raise
        return {"action": "resized" if progress.get("resized_to") else "notified", "reason": reason}


def handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    cfg = settings()
    alarm = parse_alarm(event, cfg["prefixes"])
    if not alarm:
        return {"action": "ignored"}
    LOG.info("disk alarm %s", json.dumps(alarm))
    clock = Clock(context.get_remaining_time_in_millis if context else None)
    return remediate(alarm, cfg, datetime.now(timezone.utc), clock)
