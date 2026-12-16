"""Which project (repository) an alarm belongs to, and which agent owns it.

A project is one GitHub repository. Everything that repository deploys carries
the tag devops-agent-repo=<repository name> (Terraform default_tags), alarms
included. An alarm belongs to a project when:

1. the alarm itself has the tag, or
2. a resource the alarm watches (from its metric dimensions: instance, Auto
   Scaling group, volume, database, function, table, queue, topic, bucket, HTTP
   API, stream, search domain, load balancer, cluster...) has it, and all such
   resources agree on one repository.

Anything else is not in a project, and no agent acts on it. The agent for a
project is the one agent the crew room put on that repository (one agent per
repository), once it is deployed.
"""

from __future__ import annotations

import logging
import os
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

LOG = logging.getLogger(__name__)

PROJECT_TAG = "devops-agent-repo"
MAX_ARNS = 100  # tag:GetResources ResourceARNList limit

_CLIENTS: dict[str, Any] = {}


def client(name: str) -> Any:
    """AWS client, created once per container (tests replace them)."""
    if name not in _CLIENTS:
        if name == "dynamodb":
            _CLIENTS[name] = boto3.resource("dynamodb").Table(os.environ["CREW_TABLE_NAME"])
        else:
            # Adaptive: when many alarms fire at once, back off on the tagging API limits.
            _CLIENTS[name] = boto3.client(name, config=Config(retries={"mode": "adaptive", "max_attempts": 8},
                                                              connect_timeout=5, read_timeout=10))
    return _CLIENTS[name]


def tag_key() -> str:
    return os.environ.get("PROJECT_TAG_KEY") or PROJECT_TAG


# --- alarm -> resources -----------------------------------------------------------------

def _arns_for(dims: dict[str, str], partition: str, region: str, account: str) -> tuple[list[str], list[str]]:
    """ARNs of the resources one metric's dimensions point at (best effort):
    (the resources themselves, shared parents). A parent (cluster, load balancer)
    is often deployed by another repository, so it only decides when the
    resource itself has no project tag."""
    base = f"arn:{partition}"
    out: list[str] = []
    parents: list[str] = []

    def add(arn: str, parent: bool = False) -> None:
        target = parents if parent else out
        if arn not in target:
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
    if dims.get("StateMachineArn"):
        add(dims["StateMachineArn"])
    if dims.get("ApiId"):  # HTTP and WebSocket APIs; REST APIs are named, not identified, in metrics
        add(f"{base}:apigateway:{region}::/apis/{dims['ApiId']}")
    if dims.get("StreamName"):
        add(f"{base}:kinesis:{region}:{account}:stream/{dims['StreamName']}")
    if dims.get("DomainName") and dims.get("ClientId"):  # OpenSearch: ClientId is the account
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
        add(f"{base}:ecs:{region}:{account}:cluster/{cluster}", parent=shared)
        add(f"{base}:eks:{region}:{account}:cluster/{cluster}", parent=shared)
    return out, parents


def _dimensions(alarm: dict[str, Any]) -> list[dict[str, str]]:
    return [{k: str(v) for k, v in (((m.get("metricStat") or {}).get("metric") or {}).get("dimensions") or {}).items()}
            for m in alarm.get("metrics") or []]


def resource_arns(alarm: dict[str, Any]) -> tuple[list[str], list[str]]:
    """(resources the alarm watches, their shared parents), at most MAX_ARNS each."""
    parts = alarm["arn"].split(":")
    partition = parts[1] if len(parts) > 1 and parts[1] else "aws"
    own: list[str] = []
    parents: list[str] = []
    for dims in _dimensions(alarm):
        found, up = _arns_for(dims, partition, alarm["region"], alarm["account"])
        own += [a for a in found if a not in own]
        parents += [a for a in up if a not in parents and a not in own]
    return own[:MAX_ARNS], parents[:MAX_ARNS]


# --- resources -> project ---------------------------------------------------------------

def alarm_repo(alarm_arn: str) -> str:
    try:
        tags = client("cloudwatch").list_tags_for_resource(ResourceARN=alarm_arn).get("Tags", [])
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ResourceNotFoundException":
            return ""  # deleted since it fired (autoscaling replaces its alarms): no tag
        raise  # AccessDenied: the bootstrap has not been run again; must be seen
    return next((t["Value"].strip() for t in tags if t.get("Key") == tag_key() and t.get("Value", "").strip()), "")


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
    return sorted({d["AutoScalingGroupName"] for d in _dimensions(alarm) if d.get("AutoScalingGroupName")})


def _scaling_group_repos(names: list[str]) -> set[str]:
    """An Auto Scaling group's ARN holds a generated id, so the groups with the
    project tag are listed and matched by name."""
    if not names:
        return set()
    repos: set[str] = set()
    kwargs: dict[str, Any] = {"ResourceTypeFilters": ["autoscaling:autoScalingGroup"], "TagFilters": [{"Key": tag_key()}]}
    while True:
        page = client("resourcegroupstaggingapi").get_resources(**kwargs)
        for item in page.get("ResourceTagMappingList", []):
            if item.get("ResourceARN", "").rsplit("autoScalingGroupName/", 1)[-1] in names:
                repos |= {t["Value"].strip() for t in item.get("Tags", [])
                          if t.get("Key") == tag_key() and t.get("Value", "").strip()}
        token = page.get("PaginationToken")
        if not token:
            return repos
        kwargs["PaginationToken"] = token


def project_of(alarm: dict[str, Any]) -> tuple[str, str]:
    """(repository, how it was found), or ("", why not)."""
    repo = alarm_repo(alarm["arn"])
    if repo:
        return repo, "alarm tag"
    own, parents = resource_arns(alarm)
    groups = scaling_groups(alarm)
    arns = own + parents + groups
    repos = _resource_repos(own) | _scaling_group_repos(groups)
    if not repos:  # the resource has no tag: its cluster or load balancer may say
        repos = _resource_repos(parents)
    if len(repos) == 1:
        return repos.pop(), "resource tag"
    if len(repos) > 1:
        return "", f"its resources belong to more than one project ({', '.join(sorted(repos))})"
    if not arns:
        return "", f"the alarm has no {tag_key()} tag and watches no resource that could have one"
    return "", f"neither the alarm nor what it watches has a {tag_key()} tag"


# --- project -> agent -------------------------------------------------------------------

def agent_for(repo: str) -> dict[str, Any] | None:
    """The deployed crew agent on this repository, or None."""
    table = client("dynamodb")
    item = table.get_item(Key={"pk": "REPO", "sk": repo}, ConsistentRead=True).get("Item")
    agent_id = (item or {}).get("agent")
    if not agent_id:
        return None
    agent = table.get_item(Key={"pk": "AGENT", "sk": agent_id}, ConsistentRead=True).get("Item")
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
        "slackChannel": str((applied.get("slack") or {}).get("channel") or ""),
    }
