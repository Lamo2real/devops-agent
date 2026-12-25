"""Which project (repository) an alarm or a ticket belongs to, and which agent owns it.

A project is one GitHub repository. Everything that repository deploys carries
the tag devops-agent-repo=<repository name> (Terraform default_tags), alarms
included. decide_alarm() asks, in this order, and stops at the first answer:

1. is it an alarm nobody needs to look at: it watches the agent itself, AWS made
   it for scaling, or a person said to ignore it;
2. is it from this account and Region; one from a connected account (accounts.py) is decided by
   what a person said about it, the tags in its event, and that account's project, in this order;
3. what did a person decide in the crew room;
4. the tags of the alarm: devops-agent-ignore=true, then devops-agent-repo;
5. the tags of what it watches (from its metric dimensions: instance, Auto
   Scaling group, volume, database, function, table, queue, load balancer,
   cluster..., its log groups, or the table or service of an alarm over many that went off);
6. for a composite alarm: 4 and 5 for the alarms that set it off, then for all
   the alarms it combines.

Two different repositories at one step are no answer: a person is asked. So is
nothing at all. An error from AWS is raised, never taken for "no project".

decide_ticket() uses only what the operator mapped in the crew room. The agent for
a project is the one agent the crew room put on that repository (one agent per
repository), once it is deployed.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from . import accounts, alarms, cases, channels

LOG = logging.getLogger(__name__)

PROJECT_TAG = "devops-agent-repo"
IGNORE_TAG = "devops-agent-ignore"
# Alarms AWS creates and manages itself (scaling policies): they go to ALARM as part
# of normal scaling, so they are never an incident.
MANAGED_ALARM_PREFIXES = ("TargetTracking-", "AWSApplicationAutoScaling-")
MAX_ARNS = 100  # tag:GetResources ResourceARNList limit
MAX_ARN = 1011  # its longest ARN
# Whose cluster a ClusterName is.
CLUSTERS = {"AWS/ECS": ("ecs",), "AWS/ECS/ManagedScaling": ("ecs",), "ECS/ContainerInsights": ("ecs",),
            "AWS/EKS": ("eks",), "ContainerInsights": ("eks",), "AWS/MemoryDB": ("memorydb",)}
# Services that use a dimension of another service for something of their own.
NOT_THEIRS = {"TableName": ("AWS/Cassandra", "AWS/Timestream"), "StreamName": ("AWS/KinesisVideo",),
              "QueueName": ("AWS/Connect",), "InstanceId": ("AWS/Connect",), "RuleName": ("AWS/IoT",)}

_CLIENTS: dict[str, Any] = {}


def client(name: str) -> Any:
    """AWS client, created once per container (tests replace them)."""
    if name not in _CLIENTS:
        # Adaptive: when many alarms fire at once, back off on the tagging API limits.
        _CLIENTS[name] = boto3.client(name, config=Config(retries={"mode": "adaptive", "max_attempts": 8},
                                                          connect_timeout=5, read_timeout=10))
    return _CLIENTS[name]


def tag_key() -> str:
    return os.environ.get("PROJECT_TAG_KEY") or PROJECT_TAG


@dataclass(frozen=True)
class Decision:
    verdict: str                          # 'ours', 'ignored' or 'unknown'
    repo: str = ""                        # only with 'ours'
    how: str = ""                         # how it was found: 'alarm tag', 'operator', ...
    code: str = ""                        # a cases.REASONS key; '' when an agent can take it
    detail: str = ""                      # one more sentence for people, to go after that reason
    candidates: tuple[str, ...] = ()      # the names that were found but do not decide
    agent: dict[str, Any] | None = None   # agent_for(repo); None with code 'no-agent'


# --- alarm -> resources -----------------------------------------------------------------

def _arns_for(namespace: str, dims: dict[str, str], partition: str, region: str, account: str) -> tuple[list[str], list[str]]:
    """ARNs of the resources one metric's dimensions point at (best effort; namespace "" = not known):
    (the resources themselves, shared parents). A parent (cluster, load balancer)
    is often deployed by another repository, so it only decides when the
    resource itself has no project tag."""
    base = f"arn:{partition}"
    out: list[str] = []
    parents: list[str] = []
    dims = {k: v for k, v in dims.items() if namespace not in NOT_THEIRS.get(k, ())}

    def add(arn: str, parent: bool = False) -> None:
        target = parents if parent else out
        if arn not in target and len(arn) <= MAX_ARN:
            target.append(arn)

    if dims.get("InstanceId"):
        add(f"{base}:ec2:{region}:{account}:instance/{dims['InstanceId']}")
    if dims.get("VolumeId"):
        add(f"{base}:ec2:{region}:{account}:volume/{dims['VolumeId']}")
    if dims.get("DBInstanceIdentifier"):
        add(f"{base}:rds:{region}:{account}:db:{dims['DBInstanceIdentifier']}")
    if dims.get("DBClusterIdentifier"):
        add(f"{base}:rds:{region}:{account}:cluster:{dims['DBClusterIdentifier']}")
    if dims.get("FunctionName"):
        add(f"{base}:lambda:{region}:{account}:function:{dims['FunctionName']}")
    if dims.get("TableName"):
        add(f"{base}:dynamodb:{region}:{account}:table/{dims['TableName']}")
    if dims.get("QueueName"):
        add(f"{base}:sqs:{region}:{account}:{dims['QueueName']}")
    if dims.get("TopicName"):
        add(f"{base}:sns:{region}:{account}:{dims['TopicName']}")
    if dims.get("BucketName"):
        add(f"{base}:s3:::{dims['BucketName']}")
    if dims.get("CacheClusterId"):
        add(f"{base}:elasticache:{region}:{account}:cluster:{dims['CacheClusterId']}")
    if dims.get("ReplicationGroupId"):
        add(f"{base}:elasticache:{region}:{account}:replicationgroup:{dims['ReplicationGroupId']}")
    if dims.get("NatGatewayId"):
        add(f"{base}:ec2:{region}:{account}:natgateway/{dims['NatGatewayId']}")
    if dims.get("FileSystemId"):  # EFS and FSx use the same dimension
        add(f"{base}:elasticfilesystem:{region}:{account}:file-system/{dims['FileSystemId']}")
        add(f"{base}:fsx:{region}:{account}:file-system/{dims['FileSystemId']}")
    for key in ("StateMachineArn", "CertificateArn"):
        parts = dims.get(key, "").split(":")
        if parts[0] == "arn" and parts[3:5] == [region, account]:
            add(dims[key])
    if dims.get("ApiId"):  # HTTP and WebSocket APIs; REST APIs are named, not identified, in metrics
        add(f"{base}:apigateway:{region}::/apis/{dims['ApiId']}")
    if dims.get("StreamName"):
        add(f"{base}:kinesis:{region}:{account}:stream/{dims['StreamName']}")
    for key, service, kind in (
            ("ClusterIdentifier", "redshift", "cluster:"), ("DeliveryStreamName", "firehose", "deliverystream/"),
            ("LoadBalancerName", "elasticloadbalancing", "loadbalancer/"), ("TransitGateway", "ec2", "transit-gateway/"),
            ("VpnId", "ec2", "vpn-connection/"), ("UserPool", "cognito-idp", "userpool/"),
            ("GraphQLAPIId", "appsync", "apis/"), ("LogGroupName", "logs", "log-group:")):
        if dims.get(key):
            add(f"{base}:{service}:{region}:{account}:{kind}{dims[key]}")
    if dims.get("RuleName") and dims.get("EventBusName", "default") == "default":
        add(f"{base}:events:{region}:{account}:rule/{dims['RuleName']}")
    if dims.get("DomainName") and dims.get("ClientId") == account:  # OpenSearch: ClientId is the account
        add(f"{base}:es:{region}:{dims['ClientId']}:domain/{dims['DomainName']}")
    for key, kind in (("TargetGroup", "targetgroup"), ("LoadBalancer", "loadbalancer")):
        if dims.get(key):  # app/name/id, net/name/id, targetgroup/name/id
            value = dims[key]
            arn = f"{base}:elasticloadbalancing:{region}:{account}:{value if value.startswith(kind) else f'{kind}/{value}'}"
            add(arn, parent=key == "LoadBalancer" and bool(dims.get("TargetGroup")))
    if dims.get("ClusterName"):
        cluster = dims["ClusterName"]
        shared = bool(dims.get("ServiceName"))
        if shared:
            add(f"{base}:ecs:{region}:{account}:service/{cluster}/{dims['ServiceName']}")
        # A namespace we do not know (a customer's own metric) can mean either.
        for service in CLUSTERS.get(namespace, ("ecs", "eks")):
            add(f"{base}:{service}:{region}:{account}:cluster/{cluster}", parent=shared)
    return out, parents


def contributors(alarm: dict[str, Any]) -> list[dict[str, Any]]:
    """The parts of an alarm over many series (one table, one service) that went off, each once: the one
    of this event (contributor) and those the case has seen (contributors)."""
    found = {c.get("id") or str(c): c for c in [alarm.get("contributor"), *(alarm.get("contributors") or [])] if c}
    return list(found.values())


def _dimensions(alarm: dict[str, Any]) -> list[tuple[str, dict[str, str]]]:
    """(namespace, dimensions) of everything the alarm looks at in its own account. A metric of another
    account is left out: something here with the same name would answer for it."""
    out, spaces = [], set()
    elsewhere = any(g.count(":") >= 6 and g.split(":")[4] != alarm["account"] for g in alarm.get("logGroups") or [])
    for entry in alarm.get("metrics") or []:
        if (entry.get("accountId") or alarm["account"]) != alarm["account"]:
            elsewhere = True
            continue
        metric = (entry.get("metricStat") or {}).get("metric") or {}
        out.append((str(metric.get("namespace") or ""), {k: str(v) for k, v in (metric.get("dimensions") or {}).items()}))
        spaces |= set(re.findall(r'\bFROM\s+(?:SCHEMA\s*\(\s*)?"?([\w./#:-]+)', entry.get("expression") or "", re.IGNORECASE))
    for part in contributors(alarm):
        # The values can come from log lines, and one bad ARN makes AWS refuse the whole lookup.
        names = {k: str(v) for k, v in (part.get("attributes") or {}).items() if re.fullmatch(r"[\w+=,.@:/$#-]{1,512}", str(v), re.ASCII)}
        if not elsewhere and names.get("AWS.AccountId", alarm["account"]) == alarm["account"]:
            out.append((next(iter(spaces)) if len(spaces) == 1 else "", names))
    return out


def _log_arns(alarm: dict[str, Any], partition: str) -> list[str]:
    """A log alarm's log groups (names, or ARNs that may end in :*) and the functions that write to them."""
    out: list[str] = []
    for group in alarm.get("logGroups") or []:
        parts = group.removesuffix(":*").split(":", 6)
        if len(parts) == 7 and (parts[3], parts[4]) != (alarm["region"], alarm["account"]):
            continue  # another account's: its tags are not ours to read
        here = f"{alarm['region']}:{alarm['account']}"
        out.append(f"arn:{partition}:logs:{here}:log-group:{parts[-1]}")
        if parts[-1].startswith("/aws/lambda/"):
            out.append(f"arn:{partition}:lambda:{here}:function:{parts[-1].removeprefix('/aws/lambda/')}")
    return out


def resource_arns(alarm: dict[str, Any]) -> tuple[list[str], list[str]]:
    """(resources the alarm watches, their shared parents), at most MAX_ARNS each."""
    parts = alarm["arn"].split(":")
    partition = parts[1] if len(parts) > 1 and parts[1] else "aws"
    own = _log_arns(alarm, partition)
    parents: list[str] = []
    for namespace, dims in _dimensions(alarm):
        found, up = _arns_for(namespace, dims, partition, alarm["region"], alarm["account"])
        own += [a for a in found if a not in own]
        parents += [a for a in up if a not in parents and a not in own]
    return own[:MAX_ARNS], parents[:MAX_ARNS]


def can_tell_what_it_watches(alarm: dict[str, Any]) -> bool:
    """False: a tag on what it watches would not help, only one on the alarm itself."""
    return bool(alarm.get("alarmRule") or any(resource_arns(alarm)) or scaling_groups(alarm))


# --- resources -> project ---------------------------------------------------------------

def alarm_repo(alarm_arn: str) -> str:
    """The project tag on the alarm itself, or ""."""
    return _value(alarms.tags({"arn": alarm_arn}, (tag_key(),)), tag_key())


def _value(tags: dict[str, str], key: str) -> str:
    return str(tags.get(key) or "").strip()


def _resource_repos(arns: list[str]) -> set[str]:
    if not arns:
        return set()
    repos: set[str] = set()
    kwargs: dict[str, Any] = {"ResourceARNList": arns}
    while True:
        page = client("resourcegroupstaggingapi").get_resources(**kwargs)
        for item in page.get("ResourceTagMappingList", []):
            for tag in item.get("Tags", []):
                if tag.get("Key") == tag_key() and tag.get("Value", "").strip():
                    repos.add(tag["Value"].strip())
        token = page.get("PaginationToken")
        if not token:
            return repos
        kwargs["PaginationToken"] = token


def scaling_groups(alarm: dict[str, Any]) -> list[str]:
    return sorted({d["AutoScalingGroupName"] for _, d in _dimensions(alarm) if d.get("AutoScalingGroupName")})


def _scaling_group_repos(names: list[str], unread: set[str]) -> set[str]:
    """The tagging API leaves out Auto Scaling groups, so Auto Scaling itself is asked. That right came
    with a later release: until the customer has run the bootstrap again AWS refuses, and the groups
    count as untagged and are added to unread. Any other error is raised."""
    if not names:
        return set()
    repos: set[str] = set()
    kwargs: dict[str, Any] = {"Filters": [{"Name": "auto-scaling-group", "Values": names}, {"Name": "key", "Values": [tag_key()]}],
                              "MaxRecords": 100}
    while True:
        try:
            page = client("autoscaling").describe_tags(**kwargs)
        except ClientError as exc:
            if exc.response["Error"]["Code"] not in ("AccessDenied", "AccessDeniedException"):
                raise
            LOG.warning("may not read the tags of Auto Scaling groups; the bootstrap has to run again: %s", exc)
            unread.update(names)
            return set()
        repos |= {t["Value"].strip() for t in page.get("Tags", []) if (t.get("Value") or "").strip()}
        if not page.get("NextToken"):
            return repos
        kwargs["NextToken"] = page["NextToken"]


def _watched_repos(alarm: dict[str, Any], unread: set[str]) -> set[str]:
    own, parents = resource_arns(alarm)
    # When the resource has no tag, its cluster or load balancer may say.
    return _resource_repos(own) | _scaling_group_repos(scaling_groups(alarm), unread) or _resource_repos(parents)


def _repos_of(alarm: dict[str, Any], tags: dict[str, str], seen: set[str], unread: set[str]) -> tuple[set[str], str]:
    """tags: the alarm's own. (every repository the first step with an answer names, how it was found).
    unread gets the Auto Scaling groups whose tags we may not read."""
    seen.add(alarm["arn"])
    repo = _value(tags, tag_key())
    if repo:
        return {repo}, "alarm tag"
    repos = _watched_repos(alarm, unread)
    if repos:
        return repos, "resource tag"
    if alarm.get("alarmRule"):
        for children in (lambda: alarm.get("triggeringAlarms") or [],
                         lambda: [a["arn"] for a in alarms.every(children_of=alarm["name"])]):
            for child in alarms.read([a for a in children() if a not in seen and alarms.here(a)]):
                repos |= _repos_of(child, alarms.tags(child, (tag_key(),)), seen, unread)[0]
            if repos:
                return repos, "tag of an alarm it combines"
    return set(), ""


# --- the decision -----------------------------------------------------------------------

def ignore_code(alarm: dict[str, Any], decision: dict[str, Any] | None) -> str:
    """Why nobody needs to look at this alarm (a cases.REASONS key), or "". decision: a person's, from
    cases.route_of(arn). Asks AWS nothing. An alarm that watches the agent itself already sends an
    e-mail, and investigating it could go round in circles. In another account our names mean nothing."""
    own = os.environ.get("NAME_PREFIX", "")
    prefixes = ["", *os.environ.get("ALARM_NAME_PREFIXES", "").split(",")]
    if own and alarms.here(alarm["arn"]) and alarm["name"].startswith(tuple(f"{p}{own}-" for p in prefixes)):
        return "internal"
    if alarm["name"].startswith(MANAGED_ALARM_PREFIXES) or "DO NOT EDIT OR DELETE" in alarm["description"]:
        return "aws-managed"
    return "operator-ignore" if (decision or {}).get("ignore") else ""


def _either(names: Any) -> str:
    return " or ".join(sorted(names))


def _found(repos: set[str], how: str) -> Decision:
    """The decision for the repositories one step found (at least one)."""
    if len(repos) > 1:
        return Decision("unknown", how=how, code="conflict", detail=f"It could be {_either(repos)}.", candidates=tuple(sorted(repos)))
    repo = next(iter(repos))
    if not repo_item(repo):
        typed = " Check the spelling of the tag." if "tag" in how else ""
        return Decision("unknown", how=how, code="not-on-board", detail=f'The name is "{repo}".{typed}', candidates=(repo,))
    agent = agent_for(repo)
    return Decision("ours", repo, how, code="" if agent else "no-agent", agent=agent)


def decide_alarm(alarm: dict[str, Any]) -> Decision:
    """Whose alarm this is, in the order at the top of this file. AWS errors are raised."""
    decision = cases.route_of(alarm["arn"]).get("decision") or {}
    code = ignore_code(alarm, decision)
    if code:
        return Decision("ignored", code=code)
    if not alarms.here(alarm["arn"]):
        return _elsewhere(alarm, decision)
    if decision.get("repo"):
        return _found({decision["repo"]}, "operator")
    tags = alarms.tags(alarm, (IGNORE_TAG, tag_key()))
    if _value(tags, IGNORE_TAG).lower() == "true":
        return Decision("ignored", how="alarm tag", code="tag-ignore")
    unread: set[str] = set()
    repos, how = _repos_of(alarm, tags, set(), unread)
    if repos:
        return _found(repos, how)
    if unread:
        groups = f"Auto Scaling group{'s' if len(unread) > 1 else ''} {', '.join(sorted(unread)[:5])}"
        detail = (f"We found no tag {tag_key()} on the alarm, and we may not read the tags of the {groups} yet. "
                  "Tag the alarm itself, or ask an AWS administrator to run the bootstrap again.")
    elif not can_tell_what_it_watches(alarm):
        detail = f"The alarm has no tag {tag_key()}, and we cannot tell from it what it watches. Tag the alarm itself."
    else:
        detail = f"Neither the alarm nor what it watches has the tag {tag_key()}."
    return Decision("unknown", code="no-project", detail=detail)


def _elsewhere(alarm: dict[str, Any], decision: dict[str, Any]) -> Decision:
    """An alarm of another account. Nothing is asked from AWS: we may not read that account."""
    account = accounts.of(alarm["arn"])
    if not account:
        return Decision("unknown", code="other-account", detail=f"It is from account {alarm['account']}, Region {alarm['region']}.")
    if decision.get("repo"):
        return _found({decision["repo"]}, "operator")
    tags = alarm.get("tags") or {}
    if _value(tags, IGNORE_TAG).lower() == "true":
        return Decision("ignored", how="alarm tag", code="tag-ignore")
    if _value(tags, tag_key()):
        return _found({_value(tags, tag_key())}, "alarm tag")
    if account.get("repo"):
        return _found({account["repo"]}, "its AWS account")
    return Decision("unknown", code="no-project", detail=f"This alarm is in {account['name']}. Which project is it?")


TICKET_STEPS = (("group", "groupId", "assignment group"), ("service", "serviceId", "service"), ("ci", "ciId", "configuration item"))


def decide_ticket(ticket: dict[str, Any], setting: dict[str, Any] | None) -> Decision:
    """Whose ticket this is: only by the operator's mapping (SETTING/servicenow, routes), by exact
    sys_id. What the text of the ticket names is a suggestion for the person, no more: anyone who can
    open a ticket writes it."""
    for kind, field, how in TICKET_STEPS:
        repos = {r["repo"] for r in (setting or {}).get("routes") or []
                 if r["kind"] == kind and r.get("repo") and ticket.get(field) and r["sysId"] == ticket[field]}
        if repos:
            return _found(repos, how)
    detail = "Its assignment group, service and configuration item are not linked to a project."
    named = _named_in(f"{ticket.get('short') or ''}\n{ticket.get('text') or ''}")
    return Decision("unknown", code="no-project", detail=detail + (f" The text names {_either(named)}." if named else ""))


def _named_in(text: str) -> set[str]:
    """Projects on the board that this text names, by a GitHub link or by the ARN of a tagged resource."""
    owner, account = os.environ.get("GITHUB_OWNER", ""), os.environ.get("ACCOUNT_ID", "")
    names = {n.rstrip(".").removesuffix(".git") for n in
             re.findall(rf"github\.com/{re.escape(owner)}/([\w.-]+)", text, re.IGNORECASE)[:10]} if owner else set()
    arns = [a.rstrip(".:") for a in re.findall(rf"arn:aws[\w-]*:[\w-]+:[\w-]*:{account}:[\w./:$@+=-]+", text, re.ASCII)[:10]] if account else []
    try:
        names |= _resource_repos(list(dict.fromkeys(arns)))
        names |= _scaling_group_repos(sorted({a.split(":autoScalingGroupName/", 1)[1] for a in arns if ":autoScalingGroupName/" in a}), set())
    except (ClientError, BotoCoreError):  # a person is asked anyway, only without this hint
        LOG.warning("could not look up the resources a ticket names", exc_info=True)
    return {n for n in names if n and repo_item(n)}


# --- project -> agent -------------------------------------------------------------------

def repo_item(repo: str) -> dict[str, Any] | None:
    """The project on the crew room's board, or None."""
    return cases.db().get("REPO", repo)


def agent_for(repo: str) -> dict[str, Any] | None:
    """The deployed crew agent on this repository, or None."""
    agent_id = (repo_item(repo) or {}).get("agent")
    if not agent_id:
        return None
    agent = cases.db().get("AGENT", agent_id)
    applied = (agent or {}).get("applied") or {}
    # Deployed far enough to take tasks: its own space and its AWS monitoring link.
    if not agent or not applied.get("agentSpaceId") or not applied.get("monitorAssociationId") \
            or repo not in (agent.get("repos") or []):
        return None
    return {
        "id": agent_id,
        "name": agent.get("name", ""),
        "agentSpaceId": applied["agentSpaceId"],
        "associationId": applied["monitorAssociationId"],
        "repoLinked": repo in (applied.get("repos") or {}),
        "slackChannel": next(iter(sorted(channels.slack_links(applied))), ""),
        "appUrl": str(applied.get("operatorAppUrl") or ""),
    }
