#!/usr/bin/env python3
"""Run the crew room locally with a simulated AWS DevOps Agent and GitHub.

    make crew-dev                      # http://localhost:8787
    CREW_DEV_EMPTY=1 make crew-dev     # a new crew room: no projects, agents or cases (tests/browser)
    CREW_DEV_EMPTY=all make crew-dev   # the same, and GitHub, Slack and ServiceNow are not connected yet
    CREW_DEV_PRIVATE=0 make crew-dev   # GitHub shows public projects only
    CREW_DEV_APP=0 make crew-dev       # the newest release has no desktop app to download
    CREW_DEV_HELP=0 make crew-dev      # without Help
    CREW_DEV_MODELS=1 make crew-dev    # choose a model for each agent, with a model in every status

Nothing here touches AWS or needs credentials: the real Lambda handler runs
against in-memory fakes, and sign-in is skipped. Use it to demo the app, to
develop the UI, and in the unit tests (tests/test_crew.py imports the fakes).

It starts with sample projects, and cases in every state (scripts/crew_samples.py). Only here:

    POST /api/dev/alarm  {"ends"?: "fixed" | "pr" | "hand-over" | "no-project"}
    POST /api/dev/ticket {"ends"?: "merged" | "hand-over" | "no-project"}
                                a test alarm or ticket that goes through its life in seconds;
                                without "ends", each press shows the next ending
    POST /api/dev/help {"ends"}  how the next question to Help ends (scripts/crew_help.py): busy, broken,
                                not-ready, starting, refused, cut, failed or limit; "" is well again.
                                "script", "used" and "full" say it more exactly
    POST /api/dev/models {"ends"} how the next answers and checks of a chosen model end (scripts/crew_models.py): a code
                                of models.TEXTS, like busy, needs-admin, day-limit or off; "" is well again
    POST /api/dev/github {"owner"?} the GitHub owner presses Install (another owner: the wrong account)
    POST /api/dev/account {"id", "step": "paste" | "link" | "alarm" | "ok"}
                                what happens in AWS after a text was pasted: the other account sends its test
                                signal, or an alarm; the admin links every agent that waits
    GET  /api/dev/messages      what Slack, Teams, e-mail and the tickets got, newest first

For "Other tools" in Setup, https://docs.example.com/mcp and https://metrics.example.com/mcp are pretend
tool servers. They take any key without "wrong" in it (tests/fake_tools.py).
"""

from __future__ import annotations

import base64
import datetime
import functools
import hashlib
import itertools
import json
import os
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import unquote_plus, urlsplit

import botocore
import botocore.session
from botocore.exceptions import ClientError, ParamValidationError
from botocore.validate import ParamValidator

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests"), str(ROOT / "scripts")]

DEV_ENV = {
    "AWS_REGION": "eu-north-1",
    "AWS_DEFAULT_REGION": "eu-north-1",
    "TABLE_NAME": "dev-crew",
    "USER_POOL_ID": "eu-north-1_dev",
    "USER_POOL_CLIENT_ID": "devclient",
    "NAME_PREFIX": "acme-pilot",
    "ACCOUNT_ID": "123456789012",
    "MAIN_AGENT_SPACE_ID": "space-main",
    "AGENTSPACE_ROLE_ARN": "arn:aws:iam::123456789012:role/DevOpsAgentRole-AgentSpace-acme-pilot",
    "OPERATOR_ROLE_ARN": "arn:aws:iam::123456789012:role/DevOpsAgentRole-WebappAdmin-acme-pilot",
    "GITHUB_SERVICE_ID": "svc-github",
    "GITHUB_MODE": "app",
    "GITHUB_OWNER": "acme-ab",
    "GITHUB_OWNER_TYPE": "organization",
    "AGENT_LOCALE": "",
    "AWS_LAMBDA_FUNCTION_NAME": "acme-pilot-crew",
    "SLACK_TEAM_ID": "T0DEVTEAM1",
    "SLACK_ROLE_ARN": "arn:aws:iam::123456789012:role/acme-pilot-fn-slack",
    "GITHUB_SECRET_ARN": "arn:aws:secretsmanager:eu-north-1:123456789012:secret:acme-pilot-github-fixer",
    "CODE_FIXES": "false",
    "DISK_REMEDIATION": "true",
    "SERVICENOW_MODE": "notes",
    "ALERT_EMAILS_SET": "true",
    "APP_REPOSITORY": "example/crew-room",  # made up: the downloads lead nowhere
    "DESK_FUNCTION_NAME": "",  # nothing to wake: main() looks for jobs all the time
}


class FakeStore:
    """Same interface as crew.store.Store, kept in memory: the rows of a MemoryDb, so that projects
    and cases are in one table, as in AWS."""

    def __init__(self, db: Any = None) -> None:
        self.items: dict[tuple[str, str], dict[str, Any]] = db.items if db else {}

    def list(self, pk: str, after: str | None = None, limit: int | None = None,
             since: str | None = None, newest_first: bool = False) -> list[dict[str, Any]]:
        out = [dict(v) for (p, s), v in sorted(self.items.items(), reverse=newest_first)
               if p == pk and (after is None or s > after) and (since is None or s >= since)]
        return out[:limit] if limit else out

    def get(self, pk: str, sk: str) -> dict[str, Any] | None:
        item = self.items.get((pk, sk))
        return json.loads(json.dumps(item)) if item else None

    def put(self, pk: str, sk: str, item: dict[str, Any]) -> None:
        self.items[(pk, sk)] = json.loads(json.dumps({**item, "pk": pk, "sk": sk}))

    def set_fields(self, pk: str, sk: str, fields: dict[str, Any]) -> None:
        if (pk, sk) not in self.items:  # the real store's condition: the item exists
            raise ClientError({"Error": {"Code": "ConditionalCheckFailedException", "Message": "gone"}}, "UpdateItem")
        self.items[(pk, sk)].update(json.loads(json.dumps(fields)))

    def upsert(self, pk: str, sk: str, fields: dict[str, Any]) -> None:
        self.items.setdefault((pk, sk), {"pk": pk, "sk": sk}).update(json.loads(json.dumps(fields)))

    def delete(self, pk: str, sk: str) -> None:
        self.items.pop((pk, sk), None)

    def delete_all(self, pk: str) -> None:
        for key in [k for k in self.items if k[0] == pk]:
            del self.items[key]

    def claim(self, pk: str, sk: str, flag: str, now_ms: int, stale_ms: int) -> bool:
        item = self.items.get((pk, sk))
        if item is None:
            return False
        held = item.get(flag) or 0
        if held and held >= now_ms - stale_ms:
            return False
        item[flag] = now_ms
        return True

    def release(self, pk: str, sk: str, flag: str) -> None:
        if (pk, sk) in self.items:
            self.items[(pk, sk)][flag] = 0

    def create(self, pk: str, sk: str, item: dict[str, Any]) -> bool:
        if (pk, sk) in self.items:
            return False
        self.put(pk, sk, item)
        return True

    def take(self, pk: str, sk: str, field: str, owner: str) -> bool:
        item = self.items.get((pk, sk))
        if item is None or item.get(field) not in (None, "", owner):
            return False
        item[field] = owner
        return True

    def delete_unless_held(self, pk: str, sk: str, field: str) -> bool:
        if (self.items.get((pk, sk)) or {}).get(field):
            return False
        self.items.pop((pk, sk), None)
        return True

    def give_back(self, pk: str, sk: str, field: str, owner: str) -> None:
        item = self.items.get((pk, sk))
        if item is not None and item.get(field) == owner:
            item[field] = ""


@functools.lru_cache
def aws_model() -> Any:
    """What boto3 knows about the AWS DevOps Agent API."""
    return botocore.session.get_session().get_service_model("devops-agent")


def check_shape(operation: str, request: dict[str, Any], patterns: bool = False) -> None:
    """A request with a wrong or missing field fails here as it would in boto3. patterns: also what AWS would
    refuse for the form of a text. operation: as in AWS or as in boto3."""
    named = {botocore.xform_name(name): name for name in aws_model().operation_names}
    top = aws_model().operation_model(named.get(operation, operation)).input_shape
    report = ParamValidator().validate(request, top)
    if not patterns:  # the made-up ids of this file are shorter than the real ones
        report._errors = [e for e in report._errors if e[0] != "invalid length"]
    if report.has_errors():
        raise ParamValidationError(report=report.generate_report())

    def walk(value: Any, shape: Any, at: str) -> None:
        if shape.type_name == "structure":
            for key, inner in value.items():
                walk(inner, shape.members[key], f"{at}.{key}")
        elif shape.type_name == "list":
            for inner in value:
                walk(inner, shape.member, at)
        elif shape.type_name == "string":
            pattern = shape.metadata.get("pattern", "")
            if shape.enum and value not in shape.enum or len(value) > shape.metadata.get("max", len(value)) \
                    or (pattern and "\\p{" not in pattern and not re.fullmatch(pattern, value)):
                raise ClientError({"Error": {"Code": "ValidationException", "Message": f"{at} has the wrong form"}}, operation)

    if patterns:
        walk(request, top, operation)


def check_answer(value: Any, shape: Any, where: str = "") -> None:
    """Raise when a pretend answer has a field or a type that AWS does not send."""
    if shape.type_name == "structure":
        for key, part in value.items():
            assert key in shape.members, f"{where}.{key} is not in the AWS model"
            check_answer(part, shape.members[key], f"{where}.{key}")
        assert set(shape.required_members) <= set(value), f"{where} misses {set(shape.required_members) - set(value)}"
    elif shape.type_name == "list":
        for part in value:
            check_answer(part, shape.member, f"{where}[]")
    elif shape.type_name == "string":
        assert isinstance(value, str) and (not getattr(shape, "enum", None) or value in shape.enum), f"{where}: {value!r}"


class FakeDevOpsAgent:
    """Records calls and answers like the AWS DevOps Agent API."""

    def __init__(self, delay: float = 0.0, fail_on: str | None = None) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.ids = itertools.count(1)
        self.delay = delay
        self.fail_on = fail_on
        self.spaces: dict[str, dict[str, Any]] = {}
        self.associations: list[dict[str, Any]] = []
        self.tokens: dict[Any, str] = {}
        self.assets: dict[str, dict[str, Any]] = {}
        self.tool_servers: dict[str, dict[str, Any]] = {}  # service id -> what was registered
        self.more_steps = False                  # a new tool server wants a sign-in window
        self.slack_registered = True
        self.github_owners: list[tuple[str, dict[str, Any]]] = []  # (owner, more details) connected in the AWS console
        self.slack_status = "valid"              # what AWS says about an agent's Slack link
        self.one_slack_link = False              # a new Slack link takes the place of the one before it
        self.slack_channels: list[str] = []      # channels set up for owner messages
        self.slack_teams: list[str] = []         # and the workspace each was set up for
        self.slack_messages: list[tuple[str, dict[str, Any]]] = []  # (channel, message) sent
        self.ended_chats: set[str] = set()       # conversations AWS has expired
        self.alerts: list[tuple[str, bytes, dict[str, str]]] = []  # (url, body, headers) posted to webhooks

    def _call(self, name: str, kwargs: dict[str, Any]) -> None:
        check_shape(name, kwargs, patterns=name in ("register_service", "deregister_service", "list_services")
                    or "mcpserver" in (kwargs.get("configuration") or {}))
        self.calls.append((name, kwargs))
        if self.delay:
            time.sleep(self.delay)
        if self.fail_on == name:
            raise ClientError({"Error": {"Code": "ValidationException", "Message": f"{name} refused (simulated)"}}, name)

    def names(self) -> list[str]:
        return [c[0] for c in self.calls]

    def create_agent_space(self, **kw: Any) -> dict[str, Any]:
        self._call("create_agent_space", kw)
        sid = f"space-{next(self.ids)}"
        self.spaces[sid] = kw
        return {"agentSpace": {"agentSpaceId": sid, "name": kw["name"]}}

    def enable_operator_app(self, **kw: Any) -> dict[str, Any]:
        self._call("enable_operator_app", kw)
        return {"agentSpaceId": kw["agentSpaceId"], "operatorAppUrl": f"https://{kw['agentSpaceId']}.aidevops.example"}

    def get_operator_app(self, **kw: Any) -> dict[str, Any]:
        self._call("get_operator_app", kw)
        return {"operatorAppUrl": f"https://{kw['agentSpaceId']}.aidevops.example"}

    def associate_service(self, **kw: Any) -> dict[str, Any]:
        self._call("associate_service", kw)
        assoc = {"associationId": f"assoc-{next(self.ids)}", "serviceId": kw["serviceId"],
                 "configuration": kw["configuration"], "agentSpaceId": kw["agentSpaceId"],
                 "status": self.slack_status if kw["serviceId"] == "svc-slack" else "valid"}
        if kw["serviceId"] == "event_channel" and any(
                a["serviceId"] == "event_channel" and a["agentSpaceId"] == kw["agentSpaceId"] for a in self.associations):
            raise ClientError({"Error": {"Code": "ConflictException", "Message": "event_channel already registered"}},
                              "AssociateService")
        if self.one_slack_link and kw["serviceId"] == "svc-slack" or kw["serviceId"] in self.tool_servers:
            # "It overwrites the existing association of the same service."
            self.associations = [a for a in self.associations if (a["serviceId"], a["agentSpaceId"]) != (kw["serviceId"], kw["agentSpaceId"])]
        self.associations.append(assoc)
        if kw["serviceId"] != "event_channel":
            return {"association": assoc}
        hook = next(self.ids)
        return {"association": assoc, "webhook": {
            "webhookUrl": f"https://event-ai.eu-north-1.api.aws/webhook/generic/hook-{hook}",
            "webhookId": f"hook-{hook}", "webhookType": "hmac", "webhookSecret": f"secret-{hook}"}}

    def list_services(self, **kw: Any) -> dict[str, Any]:
        """One service a page, so that whoever forgets the next page finds out."""
        self._call("list_services", kw)
        when = {"createdAt": datetime.datetime(2026, 10, 1), "updatedAt": datetime.datetime(2026, 10, 1)}
        found = [{"serviceId": f"svc-github-{owner.lower()}", "serviceType": "github", "name": owner, **when,
                  "additionalServiceDetails": {"github": {"owner": owner, "ownerType": "organization", **more}}} for owner, more in self.github_owners]
        if self.slack_registered:
            found.append({"serviceId": "svc-slack", "serviceType": "slack", **when,
                          "additionalServiceDetails": {"slack": {"teamId": "T0DEVTEAM1", "teamName": "Acme"}}})
        found += [{"serviceId": sid, "serviceType": "mcpserver", **when, "additionalServiceDetails": {"mcpserver": {
            "name": s["name"], "endpoint": s["endpoint"], "authorizationMethod": s["how"]}}} for sid, s in self.tool_servers.items()]
        found = [s for s in found if kw.get("filterServiceType") in (None, s["serviceType"])]
        at = int(kw.get("nextToken") or 0)
        answer = {"services": found[at:at + 1], **({"nextToken": str(at + 1)} if at + 1 < len(found) else {})}
        check_answer(answer, aws_model().operation_model("ListServices").output_shape)
        return answer

    def set_up_slack(self, channel: str, team: str) -> None:
        self.slack_channels.append(channel)
        self.slack_teams.append(team)

    def register_service(self, **kw: Any) -> dict[str, Any]:
        self._call("register_service", kw)
        about = kw["serviceDetails"][kw["service"]]
        if self.more_steps:  # as documented: no service id until the sign-in is done
            return {"additionalStep": {"oauth": {"authorizationUrl": "https://signin.example.com/authorize"}}}
        sid = f"svc-tools-{next(self.ids)}"
        self.add_tool_server(sid, about["name"], about["endpoint"], "bearer-token" if "bearerToken" in about["authorizationConfig"] else "api-key",
                             kw.get("tags"))
        return {"serviceId": sid, "tags": kw.get("tags", {})}

    def add_tool_server(self, sid: str, name: str, endpoint: str, how: str = "bearer-token", tags: dict[str, str] | None = None) -> None:
        """Without tags: as if somebody added it in the AWS console."""
        self.tool_servers[sid] = {"name": name, "endpoint": endpoint, "how": how, "tags": tags or {}}

    def deregister_service(self, **kw: Any) -> dict[str, Any]:
        self._call("deregister_service", kw)
        server = self.tool_servers.get(kw["serviceId"])
        if not server:
            raise ClientError({"Error": {"Code": "ResourceNotFoundException", "Message": "no such service"}}, "DeregisterService")
        if server["tags"].get("devops-agent-crew") != DEV_ENV["NAME_PREFIX"]:  # crew.tf allows only our own
            raise ClientError({"Error": {"Code": "AccessDeniedException", "Message": "not allowed (simulated)"}}, "DeregisterService")
        del self.tool_servers[kw["serviceId"]]
        return {}

    def list_associations(self, **kw: Any) -> dict[str, Any]:
        self._call("list_associations", kw)
        return {"associations": [a for a in self.associations if a["agentSpaceId"] == kw["agentSpaceId"]]}

    def update_association(self, **kw: Any) -> dict[str, Any]:
        self._call("update_association", kw)
        assoc = self._association(kw, "UpdateAssociation")
        assoc["configuration"] = kw["configuration"]
        return {"association": self._seen(assoc)}

    def get_association(self, **kw: Any) -> dict[str, Any]:
        self._call("get_association", kw)
        return {"association": self._seen(self._association(kw, "GetAssociation"))}

    def _association(self, kw: dict[str, Any], op: str) -> dict[str, Any]:
        for assoc in self.associations:
            if (assoc["agentSpaceId"], assoc["associationId"]) == (kw["agentSpaceId"], kw["associationId"]):
                return assoc
        raise ClientError({"Error": {"Code": "ResourceNotFoundException", "Message": "Association not found"}}, op)

    def _seen(self, assoc: dict[str, Any]) -> dict[str, Any]:
        return {**assoc, "status": self.slack_status} if assoc["serviceId"] == "svc-slack" else dict(assoc)

    def disassociate_service(self, **kw: Any) -> dict[str, Any]:
        self._call("disassociate_service", kw)
        self.associations = [a for a in self.associations if a["associationId"] != kw["associationId"]]
        return {}

    def create_asset(self, **kw: Any) -> dict[str, Any]:
        self._call("create_asset", kw)
        token = kw.get("clientToken")
        if token not in self.tokens:  # same token, same asset (idempotent like the API)
            metadata = kw.get("metadata") or {}
            if kw["assetType"] == "agents_md" and any(
                    a["assetType"] == "agents_md" and a["agentSpaceId"] == kw["agentSpaceId"]
                    and a["metadata"].get("agent_type") == metadata.get("agent_type") for a in self.assets.values()):
                raise ClientError({"Error": {"Code": "ConflictException", "Message": "one AGENTS.md per agent_type"}},
                                  "CreateAsset")
            self.tokens[token] = f"asset-{next(self.ids)}"
            self.assets[self.tokens[token]] = {"assetId": self.tokens[token], "agentSpaceId": kw["agentSpaceId"],
                                               "assetType": kw["assetType"], "metadata": metadata, "content": kw["content"]}
        return {"asset": {"assetId": self.tokens[token]}}

    def _asset(self, op: str, kw: dict[str, Any]) -> dict[str, Any]:
        asset = self.assets.get(kw["assetId"])
        if not asset or asset["agentSpaceId"] != kw["agentSpaceId"]:
            raise ClientError({"Error": {"Code": "ResourceNotFoundException", "Message": "no such asset"}}, op)
        return asset

    def update_asset(self, **kw: Any) -> dict[str, Any]:
        self._call("update_asset", kw)
        asset = self._asset("UpdateAsset", kw)
        if kw.get("clientToken") not in self.tokens:  # a repeated token changes nothing
            self.tokens[kw.get("clientToken")] = asset["assetId"]
            asset["content"] = kw["content"]
        return {"asset": {"assetId": asset["assetId"]}}

    def list_assets(self, **kw: Any) -> dict[str, Any]:
        self._call("list_assets", kw)
        return {"items": [{k: a[k] for k in ("assetId", "assetType", "metadata")} for a in self.assets.values()
                          if a["agentSpaceId"] == kw["agentSpaceId"] and kw.get("assetType") in (None, a["assetType"])]}

    def delete_asset(self, **kw: Any) -> dict[str, Any]:
        self._call("delete_asset", kw)
        self._asset("DeleteAsset", kw)
        del self.assets[kw["assetId"]]
        return {}

    def get_agent_space(self, **kw: Any) -> dict[str, Any]:
        self._call("get_agent_space", kw)
        if kw["agentSpaceId"] not in self.spaces:
            raise ClientError({"Error": {"Code": "ResourceNotFoundException", "Message": "no such agent space"}}, "GetAgentSpace")
        return {"agentSpace": {"agentSpaceId": kw["agentSpaceId"], "name": self.spaces[kw["agentSpaceId"]].get("name", "")}}

    def delete_agent_space(self, **kw: Any) -> dict[str, Any]:
        self._call("delete_agent_space", kw)
        self.spaces.pop(kw["agentSpaceId"], None)
        self.assets = {k: a for k, a in self.assets.items() if a["agentSpaceId"] != kw["agentSpaceId"]}
        return {}

    def create_chat(self, **kw: Any) -> dict[str, Any]:
        self._call("create_chat", kw)
        return {"executionId": f"exec-{next(self.ids)}"}

    def get_chat(self, **kw: Any) -> dict[str, Any]:
        self._call("get_chat", kw)
        return {"executionId": kw["executionId"], "summary": "Repository health check"}

    def send_message(self, **kw: Any) -> dict[str, Any]:
        self._call("send_message", kw)
        if kw["executionId"] in self.ended_chats:
            raise ClientError({"Error": {"Code": "ResourceNotFoundException", "Message": "execution expired"}}, "SendMessage")
        answer = (
            "On it. Here is what I see in **your repositories**:\n\n"
            "1. CI on `main` is green; the last deploy was 3 hours ago.\n"
            "2. One open pull request touches IAM: it widens `s3:*` on the leaderboard bucket. I would block it.\n\n"
            "```\nresource \"aws_iam_policy\" \"api\" {\n  # suggested: s3:GetObject, s3:PutObject only\n}\n```\n\n"
            "Want me to open an issue with the fix?"
        )

        def events():
            yield {"responseCreated": {"responseId": "r1"}}
            yield {"contentBlockStart": {"index": 0, "type": "thinking"}}
            yield {"contentBlockDelta": {"index": 0, "delta": {"textDelta": {"text": "internal reasoning"}}}}
            yield {"contentBlockStart": {"index": 1, "type": "text"}}
            for word in answer.split(" "):
                if self.delay:
                    time.sleep(0.04)
                yield {"contentBlockDelta": {"index": 1, "delta": {"textDelta": {"text": word + " "}}}}
            yield {"contentBlockStop": {"index": 1, "type": "text"}}
            # The live service repeats the answer and adds the chat's title as blocks of their own.
            yield {"contentBlockStart": {"index": 2, "type": "text"}}
            yield {"contentBlockStop": {"index": 2, "type": "text", "text": answer}}
            yield {"contentBlockStart": {"index": 3, "type": "text"}}
            yield {"contentBlockStop": {"index": 3, "type": "text", "text": "Repository health check", "last": True}}
            yield {"responseCompleted": {"responseId": "r1"}}

        return {"events": events()}

    def get_account_usage(self, **kw: Any) -> dict[str, Any]:
        return {
            "monthlyAccountOnDemandHours": {"usage": 3.4, "limit": 20},
            "monthlyAccountInvestigationHours": {"usage": 14.6, "limit": 20},
            "monthlyAccountEvaluationHours": {"usage": 1.2, "limit": 10},
            "monthlyAccountSystemLearningHours": {"usage": 0.4, "limit": -1},
            "usagePeriodEndTime": datetime.datetime(2027, 1, 1, tzinfo=datetime.timezone.utc),
        }


class FakeSecretsManager:
    """Secrets by name, answering like AWS Secrets Manager."""

    def __init__(self) -> None:
        self.secrets: dict[str, dict[str, Any]] = {}
        self.fail = False  # every call is refused, as without permission

    def _check(self, name: str) -> None:
        if self.fail:
            raise ClientError({"Error": {"Code": "AccessDeniedException", "Message": "not allowed (simulated)"}}, name)

    def _missing(self, op: str, name: str) -> ClientError:
        return ClientError({"Error": {"Code": "ResourceNotFoundException", "Message": f"{name} not found"}}, op)

    def create_secret(self, **kw: Any) -> dict[str, Any]:
        self._check("CreateSecret")
        if kw["Name"] in self.secrets:
            raise ClientError({"Error": {"Code": "ResourceExistsException", "Message": "exists"}}, "CreateSecret")
        self.secrets[kw["Name"]] = {"value": kw["SecretString"], "tags": kw.get("Tags", [])}
        return {"Name": kw["Name"]}

    def put_secret_value(self, **kw: Any) -> dict[str, Any]:
        self._check("PutSecretValue")
        if kw["SecretId"] not in self.secrets:
            raise self._missing("PutSecretValue", kw["SecretId"])
        self.secrets[kw["SecretId"]]["value"] = kw["SecretString"]
        return {"Name": kw["SecretId"]}

    def get_secret_value(self, **kw: Any) -> dict[str, Any]:
        self._check("GetSecretValue")
        if kw["SecretId"] not in self.secrets:
            raise self._missing("GetSecretValue", kw["SecretId"])
        return {"Name": kw["SecretId"], "SecretString": self.secrets[kw["SecretId"]]["value"]}

    def delete_secret(self, **kw: Any) -> dict[str, Any]:
        self._check("DeleteSecret")
        if kw["SecretId"] not in self.secrets:
            raise self._missing("DeleteSecret", kw["SecretId"])
        del self.secrets[kw["SecretId"]]
        return {"Name": kw["SecretId"]}


SAMPLE_REPOS = [
    {"name": "devops-agent-demo-app", "id": 1101, "description": "Starfall Dodge: arcade game and leaderboard API on AWS", "language": "Python", "html_url": "https://github.com/acme-ab/devops-agent-demo-app", "owner": {"login": "acme-ab"}},
    {"name": "orders-service", "id": 1102, "description": "Order intake, payment events and fulfilment queue", "language": "Go", "html_url": "https://github.com/acme-ab/orders-service", "owner": {"login": "acme-ab"}},
    {"name": "platform-infra", "id": 1103, "description": "Terraform for VPC, EKS and shared services", "language": "HCL", "html_url": "https://github.com/acme-ab/platform-infra", "owner": {"login": "acme-ab"}},
    {"name": "web-storefront", "id": 1104, "description": "Next.js storefront", "language": "TypeScript", "html_url": "https://github.com/acme-ab/web-storefront", "owner": {"login": "acme-ab"}},
]


# Only a request with the code-fix credential sees these.
PRIVATE_REPOS = [
    {"name": "billing-private", "id": 1201, "private": True, "description": "Invoices and payment reconciliation", "language": "Python", "html_url": "https://github.com/acme-ab/billing-private", "owner": {"login": "acme-ab"}},
]


def fake_github(method: str, url: str, token: str = "", body: Any = None) -> Any:
    from devops_agent_lambdas.crew.github import GitHubError
    if url.endswith("/rate_limit"):
        return {"resources": {}}
    visible = SAMPLE_REPOS + (PRIVATE_REPOS if token else [])
    if "/repos?" in url:
        return visible
    name = url.rsplit("/", 1)[-1]
    for repo in visible:
        if repo["name"] == name:
            return repo
    raise GitHubError("not found on GitHub", 404)


def fake_release(repository: str) -> dict[str, Any]:
    """The newest release of the product, as GitHub describes it."""
    names = {"devops-agent-v1.3.0.tar.gz": 1_900_000, "release.json": 210}
    if os.environ.get("CREW_DEV_APP", "1") != "0":
        for name, size in {"Crew-Room.dmg": 9_300_000, "Crew-Room-Setup.exe": 3_400_000,
                           "Crew-Room.AppImage": 84_000_000, "Crew-Room.deb": 4_100_000}.items():
            names.update({name: size, f"{name}.sha256": 80})
    return {"tag_name": "v1.3.0", "assets": [
        {"name": name, "size": size, "state": "uploaded",
         "browser_download_url": f"https://github.com/{repository}/releases/download/v1.3.0/{name}"} for name, size in names.items()]}


class FakeTeams:
    """teams.py as the crew room uses it. The links it knows are the ones Teams makes today."""

    def __init__(self) -> None:
        self.posts: list[tuple[str, dict[str, Any]]] = []  # (link, card)
        self.error: Exception | None = None

    def check_url(self, url: str) -> str:
        parts = urlsplit(url)
        if parts.scheme == "https" and (parts.hostname or "").endswith(".api.powerplatform.com"):
            return ""
        return f"This is not a link from a Teams workflow: {parts.hostname or 'no address'}."

    def secret_name(self, prefix: str, key: str) -> str:
        return f"{prefix}-crew-teams-{hashlib.sha256(key.encode()).hexdigest()[:16]}"

    def card(self, note: dict[str, Any], case: dict[str, Any]) -> dict[str, Any]:
        return {"headline": note["headline"], "happened": note["happened"]}

    def post(self, url: str, card: dict[str, Any]) -> None:
        if self.error:
            raise self.error
        self.posts.append((url, card))


class ServiceNowError(Exception):
    def __init__(self, plain: str) -> None:
        super().__init__(plain)
        self.plain = plain


class FakeServiceNowModule:
    """servicenow.py as the crew room uses it, with a few groups and services to choose from."""

    ServiceNowError = ServiceNowError
    GROUPS = [("a1" * 16, "Web shop operations"), ("b2" * 16, "Platform team"), ("c3" * 16, "Service desk")]
    CHOICES = {"service": [("d4" * 16, "Web shop"), ("e5" * 16, "Leaderboard")], "ci": [("f6" * 16, "web-storefront-prod")]}

    def __init__(self) -> None:
        self.error = ""
        self.checks: list[tuple[str, bool]] = []

    def secret_name(self, prefix: str) -> str:
        return f"{prefix}-crew-servicenow"

    def _find(self, items: list[tuple[str, str]], text: str) -> list[dict[str, str]]:
        if self.error:
            raise ServiceNowError(self.error)
        return [{"sysId": i, "name": n} for i, n in items if text.lower() in n.lower()]

    def Client(self, secret: dict[str, str]) -> Any:  # noqa: N802 - the name in servicenow.py
        return SimpleNamespace(groups=lambda text: self._find(self.GROUPS, text),
                               choices=lambda kind, text: self._find(self.CHOICES[kind], text))

    def check(self, sys_id: str = "", write_test: bool = False) -> list[dict[str, Any]]:
        self.checks.append((sys_id, write_test))
        steps = [{"step": "sign-in", "ok": True, "plain": "ServiceNow accepts our sign-in."}]
        if sys_id:
            steps.append({"step": "ticket", "ok": True, "plain": "We can read this ticket."})
        if write_test:
            steps.append({"step": "note", "ok": False, "plain": "ServiceNow did not add the note. Check that our user may write work notes."})
        return steps


def fake_jira_module() -> Any:
    """The real jira.py against a pretend site (.site): what the crew room checks is checked here too."""
    import functools

    from devops_agent_lambdas import jira
    from fake_jira import FakeJira
    site = FakeJira()
    return SimpleNamespace(**{**vars(jira), "Client": functools.partial(jira.Client, request=site.request), "site": site})


def wire(delay: float = 0.0, private_visible: bool = False) -> dict[str, Any]:
    """Point the real handler at the fakes. Returns the dependency dict. With
    private_visible the code-fix secret holds a token, so private projects show."""
    os.environ.update(DEV_ENV)
    from crew_help import help_deps
    from crew_samples import decide_alarm, sample_alarms
    from devops_agent_lambdas import cases, mcp
    from devops_agent_lambdas.crew import account_routes, app, desk_routes
    from devops_agent_lambdas.crew.agents import Crew
    from devops_agent_lambdas.crew.skills import available_skills
    from fake_tools import ToolServers
    from memory_db import MemoryDb

    db = MemoryDb()
    cases.use(db)
    desk_routes.forget_numbers()
    account_routes.forget()
    teams, servicenow, jira, tool_servers = FakeTeams(), FakeServiceNowModule(), fake_jira_module(), ToolServers()
    store = FakeStore(db)
    devops = FakeDevOpsAgent(delay=delay)
    secrets = FakeSecretsManager()
    if private_visible:  # the code-fix secret holds a token
        secrets.secrets[DEV_ENV["GITHUB_SECRET_ARN"]] = {"value": json.dumps({"token": "dev-github-token"}), "tags": []}
    app._DEPS.clear()
    app._GITHUB.clear()
    app.installers._CACHE.clear()
    app._DEPS.update({
        "store": store,
        "devops": devops,
        "secrets": secrets,
        "webhook_post": lambda url, body, headers: devops.alerts.append((url, body, headers)),
        "crew": Crew(devops, store, os.environ, secrets=secrets),
        "get_user": lambda token: {"Username": "dev", "UserAttributes": [
            {"Name": "email", "Value": "operator@example.com"}, {"Name": "email_verified", "Value": "true"}]},
        "check_signature": lambda *args: True,  # the dev token is unsigned
        "invoke": lambda payload: app.handler(payload),
        "hand_on": hand_on,
        "github_call": fake_github,
        "latest_release": fake_release,
        "slack_setup": devops.set_up_slack,
        "slack_publish": lambda channel, body: devops.slack_messages.append((channel, body)),
        "skills": available_skills,
        "alarms": sample_alarms,
        "read_alarms": lambda arns: [a for a in sample_alarms() if a["arn"] in arns],
        "decide_alarm": decide_alarm,
        "tool_servers": tool_servers,
        "look_at_tools": lambda url, headers: mcp.look(url, headers, request=tool_servers.request),
        "teams": lambda: teams,
        "servicenow": lambda: servicenow,
        "jira": lambda: jira,
        "now_ms": lambda: int(time.time() * 1000),
        **help_deps(delay / 8),
    })
    return app._DEPS


SAMPLE_PLAYBOOK = {
    "name": "team-find-stuck-order-workers", "title": "Find stuck order workers", "acts": "looks",
    "when": "The orders queue is older than 10 minutes",
    "steps": "1. Look at the age of the oldest message in the orders queue.\n"
             "2. Check that the worker tasks are running and not restarting.\n"
             "3. Say which worker is stuck, since when, and the command the on-call person should run.",
    "tell": "The payments team in #orders-oncall", "createdBy": "operator@example.com", "updatedBy": "operator@example.com",
}


def dev_token() -> str:
    claims = {
        "iss": f"https://cognito-idp.{DEV_ENV['AWS_REGION']}.amazonaws.com/{DEV_ENV['USER_POOL_ID']}",
        "client_id": DEV_ENV["USER_POOL_CLIENT_ID"], "token_use": "access", "exp": time.time() + 86400, "sub": "dev-person",
    }
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"e30.{body}.dev"


def pretend_servicenow(deps: dict[str, Any], signed_in: bool = True) -> None:
    """The real servicenow.py against the pretend instance of its tests."""
    import functools

    from devops_agent_lambdas import cases, servicenow
    from fake_servicenow import FakeServiceNow

    snow = FakeServiceNow()
    group = snow.add_group("Web shop operations")
    snow.add_group("Platform team")
    snow.add_service("Web shop")
    snow.add_ci("web-storefront-prod")
    snow.add_ticket(group, "Checkout is slow for some customers", description="Since this morning.", priority="2")
    servicenow.Client = functools.partial(servicenow.Client, request=snow.request)
    servicenow._SECRETS[:] = [deps["secrets"]]
    deps["servicenow"] = lambda: servicenow
    if not signed_in:
        return
    deps["secrets"].secrets[servicenow.secret_name(DEV_ENV["NAME_PREFIX"])] = {"value": json.dumps(snow.secret), "tags": []}
    cases.save("SETTING", "servicenow", {"instanceUrl": snow.secret["instanceUrl"]}, "operator@example.com", "the ServiceNow sign-in")


def hand_on(function: str, event: dict[str, Any]) -> None:
    """The Lambda that gets an alarm of another account, run at once."""
    from unittest import mock

    from devops_agent_lambdas import alarm_trigger, fixer
    its_own = {"CREW_TABLE_NAME": DEV_ENV["TABLE_NAME"], "AGENT_SPACE_ID": "space-main", "ASSOCIATION_ID": "assoc-main"}
    with mock.patch.dict(os.environ, its_own):
        (alarm_trigger if function == "TRIGGER_FUNCTION_NAME" else fixer).handler(event)


def other_account(account: str, step: str) -> tuple[int, Any]:
    """Plays the part of an admin and of EventBridge in the other account. The key is not known here (only its
    hash is stored), so the simulation puts one of its own in the place of it."""
    from devops_agent_lambdas import accounts
    from devops_agent_lambdas.crew import account_routes, app
    from devops_agent_lambdas.table import db

    if step == "link":
        rows = {r["sk"]: r for r in app._DEPS["store"].list("ACCOUNT")}
        for agent in app._DEPS["store"].list("AGENT"):
            space = (agent.get("applied") or {}).get("agentSpaceId")
            for one in accounts.wanted(agent):
                if space and rows[one]["state"] == accounts.CONNECTED and accounts.link_state(agent, one) == accounts.WAITING:
                    app._DEPS["devops"].associate_service(agentSpaceId=space, serviceId="aws", configuration={"sourceAws": {
                        "accountId": one, "accountType": "source", "assumableRoleArn": rows[one]["roleArn"]}})
        account_routes.forget()
        return 200, {"ok": True}
    key = "dev" + "0" * 40
    db().transact([{"update": ("ACCOUNT", account), "set": {"keyHash": hashlib.sha256(key.encode()).hexdigest(), **({"nextKeys": []} if step == "paste" else {})}, "if": [("pk", "exists")]}])
    account_routes.forget()
    event: dict[str, Any] = {"account": account, "region": DEV_ENV["AWS_REGION"], "source": "crew-room.check", "detail-type": "Crew room check", "detail": {}}
    if step in ("alarm", "ok"):
        name, at = "checkout-errors", datetime.datetime.now(datetime.timezone.utc).isoformat()
        event.update({"source": "aws.cloudwatch", "detail-type": "CloudWatch Alarm State Change", "time": at,
                      "resources": [f"arn:aws:cloudwatch:{DEV_ENV['AWS_REGION']}:{account}:alarm:{name}"],
                      "detail": {"alarmName": name, "state": {"value": "ALARM" if step == "alarm" else "OK", "timestamp": at,
                                                              "reason": "Threshold Crossed: 12 errors in 5 minutes."}}})
    result = account_routes.alarm_hook({"headers": {"x-crew-key": key}, "body": json.dumps(event)}, app._DEPS)
    return 200, {"answer": result["statusCode"]}


def pretend_jira(deps: dict[str, Any]) -> None:
    """The desk's jira.py uses the pretend site too. Sign in with test-client and test-value."""
    from devops_agent_lambdas import jira
    jira.Client = deps["jira"]().Client
    jira._SECRETS[:] = [deps["secrets"]]


def dev_route(desk: Any, method: str, path: str, body: str) -> tuple[int, Any]:
    """The calls that exist only here."""
    if (method, path) == ("GET", "/api/dev/messages"):
        return 200, {"messages": desk.messages[::-1]}
    if (method, path) == ("POST", "/api/dev/github"):
        desk.deps["devops"].github_owners.append((json.loads(body or "{}").get("owner") or DEV_ENV["GITHUB_OWNER"], {}))
        return 202, {}
    if (method, path) == ("POST", "/api/dev/account"):
        asked = json.loads(body or "{}")
        return other_account(str(asked.get("id", "")), str(asked.get("step", "")))
    if method == "POST" and path in ("/api/dev/alarm", "/api/dev/ticket"):
        try:
            ends = json.loads(body or "{}").get("ends", "")
            return 202, {"id": desk.send_test(path.rsplit("/", 1)[-1], ends)}
        except (ValueError, AttributeError) as exc:
            return 400, {"error": str(exc)}
    if path == "/api/dev/help":
        from crew_help import dev_help, dev_help_state
        from devops_agent_lambdas.crew import app
        if method == "GET":
            return 200, dev_help_state(app._DEPS)
        try:
            dev_help(app._DEPS, **json.loads(body or '{"ends": ""}'))
        except (ValueError, AttributeError, TypeError, KeyError) as exc:
            return 400, {"error": str(exc)}
        return 200, {}
    if (method, path) == ("POST", "/api/dev/models") and "models_fakes" in desk.deps:
        from crew_models import dev_models
        try:
            dev_models(desk.deps, **json.loads(body or "{}"))
        except (ValueError, TypeError) as exc:
            return 400, {"error": str(exc)}
        return 200, {}
    return 404, {"error": "not found"}


def main() -> None:
    port = int(os.environ.get("PORT", "8787"))
    wire(delay=0.25, private_visible=os.environ.get("CREW_DEV_PRIVATE", "1") != "0")
    from crew_help import HELP_ENV
    from crew_samples import DevDesk, fill
    from devops_agent_lambdas.crew import app
    import threading

    # Background work runs in a thread, as the async Lambda invoke would.
    app._DEPS["invoke"] = lambda payload: threading.Thread(target=app.handler, args=(payload,), daemon=True).start()
    if os.environ.get("CREW_DEV_HELP", "1") != "0":
        os.environ.update(HELP_ENV)
    empty = os.environ.get("CREW_DEV_EMPTY", "")
    if empty == "all":
        os.environ.update(GITHUB_SERVICE_ID="", SLACK_TEAM_ID="")
    pretend_servicenow(app._DEPS, signed_in=empty != "all")
    pretend_jira(app._DEPS)
    if empty not in ("1", "all"):
        os.environ.update(CODE_FIXES="true", CODE_FIX_AUTO_MERGE="true")
        fill(app._DEPS)
    if os.environ.get("CREW_DEV_MODELS") == "1":
        import crew_models
        crew_models.outcomes(crew_models.turn_on(app._DEPS, delay=0.6))
        crew_models.seed(app._DEPS)
    desk = DevDesk(app._DEPS)
    threading.Thread(target=desk.run, daemon=True).start()
    # A playbook of the team's own, so the Setup tab shows one.
    now = int(time.time() * 1000)
    app._DEPS["store"].put("SKILL", SAMPLE_PLAYBOOK["name"], {**SAMPLE_PLAYBOOK, "createdAt": now, "updatedAt": now})
    token = dev_token()

    class Handler(BaseHTTPRequestHandler):
        def _run(self) -> None:
            url = urlsplit(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            binary = self.headers.get("Content-Type", "").startswith("application/octet-stream")  # AWS sends those as base64
            body = base64.b64encode(raw).decode() if binary else raw.decode()
            headers = {k: v for k, v in self.headers.items()}
            headers["Authorization"] = f"Bearer {token}"  # sign-in skipped locally
            query = {k: unquote_plus(v) for k, v in (p.split("=", 1) for p in url.query.split("&") if "=" in p)}
            event = {"rawPath": url.path, "requestContext": {"http": {"method": self.command}},
                     "headers": headers, "body": body, "isBase64Encoded": binary, "queryStringParameters": query or None}
            if url.path.startswith("/api/dev/"):
                result = app.respond(*dev_route(desk, self.command, url.path, body))
            else:
                result = app.handler(event)
            if url.path == "/api/config":
                result["body"] = json.dumps({**json.loads(result["body"]), "dev": True})
            payload = base64.b64decode(result["body"]) if result.get("isBase64Encoded") else result["body"].encode()
            self.send_response(result["statusCode"])
            for key, value in result["headers"].items():
                if key == "Content-Security-Policy":
                    continue  # the dev page talks to no Cognito
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        do_GET = do_POST = do_PUT = do_DELETE = _run

        def log_message(self, fmt: str, *args: Any) -> None:
            sys.stderr.write("crew-dev " + fmt % args + "\n")

    # The page loads many files at once; with Python's short waiting line a busy machine refuses some.
    ThreadingHTTPServer.request_queue_size = 128
    print(f"crew room (simulated AWS) on http://localhost:{port}")
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
