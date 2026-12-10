"""Apply an agent's loadout to AWS DevOps Agent, and run its chats.

An agent record holds what the operator wants (name, skills, orders, repos,
code review) and what has been applied (resource ids). `apply` moves AWS to the
wanted state one step at a time and records each step as soon as it succeeds,
so an interrupted apply resumes where it stopped instead of creating twice.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Callable

from botocore.exceptions import BotoCoreError, ClientError

LOG = logging.getLogger(__name__)

CREW_TAG = "devops-agent-crew"
REVIEW = "RELEASE_READINESS_REVIEW"
HIDDEN_BLOCKS = {"thinking", "reasoning", "redacted_thinking", "tool_use", "tool_result"}


def knowledge_dir() -> Path:
    here = Path(__file__).resolve().parent
    packaged = here / "knowledge"  # copied in by scripts/build_lambda.sh
    return packaged if packaged.is_dir() else here.parents[2] / "knowledge"


def available_skills() -> dict[str, dict[str, str]]:
    skills: dict[str, dict[str, str]] = {}
    for path in sorted(knowledge_dir().glob("skills/*/SKILL.md")):
        text = path.read_text(encoding="utf-8")
        match = re.search(r"(?m)^description:\s*(.+)$", text)
        skills[path.parent.name] = {
            "name": path.parent.name,
            "description": (match.group(1).strip() if match else f"Skill {path.parent.name}")[:1024],
            "content": text,
        }
    return skills


def standing_orders(orders: str) -> str:
    base = knowledge_dir() / "AGENTS.md"
    text = base.read_text(encoding="utf-8") if base.exists() else "# Standing instructions\n"
    if orders.strip():
        text += "\n\n## Orders from your operator\n\n" + orders.strip() + "\n"
    return text


def space_name(prefix: str, agent: dict[str, Any]) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", agent["name"].lower()).strip("-")[:16] or "agent"
    return f"{prefix}-{slug}-{agent['id'][:6]}"[:64]


class ApplyError(Exception):
    pass


def _error(exc: Exception) -> str:
    if isinstance(exc, ClientError):
        err = exc.response.get("Error", {})
        return f"{err.get('Code', 'Error')}: {err.get('Message', '')}".strip(": ")
    return str(exc) or exc.__class__.__name__


class Crew:
    """Talks to the AWS DevOps Agent API for the agents on the board."""

    def __init__(self, client: Any, store: Any, env: dict[str, str] | None = None):
        self.client = client
        self.store = store
        self.env = env if env is not None else dict(os.environ)

    # --- apply -------------------------------------------------------------------

    def apply(self, agent: dict[str, Any], repos: dict[str, dict[str, Any]], skills: dict[str, dict[str, str]]) -> dict[str, Any]:
        """Bring the agent's Agent Space in line with its loadout. Returns the
        updated record; raises ApplyError (after saving progress) on failure."""
        applied: dict[str, Any] = dict(agent.get("applied") or {})
        applied.setdefault("repos", {})
        applied.setdefault("skills", {})

        def save(**extra: Any) -> None:
            self.store.set_fields("AGENT", agent["id"], {"applied": applied, **extra})

        try:
            space = applied.get("agentSpaceId")
            if not space:
                space = self._create_space(agent)
                applied["agentSpaceId"] = space
                save()
            if not applied.get("operatorApp"):
                applied["operatorApp"] = self._enable_operator_app(space)
                save()
            if not applied.get("monitorAssociationId"):
                applied["monitorAssociationId"] = self._associate(space, "aws", {
                    "aws": {
                        "assumableRoleArn": self.env["AGENTSPACE_ROLE_ARN"],
                        "accountId": self.env["ACCOUNT_ID"],
                        "accountType": "monitor",
                    }
                })
                save()

            orders_hash = hashlib.sha256(standing_orders(agent.get("orders", "")).encode()).hexdigest()
            if applied.get("ordersHash") != orders_hash:
                old = applied.get("ordersAssetId")
                applied["ordersAssetId"] = self._create_file_asset(
                    space, "agents_md", {"agent_type": "GENERIC"}, "AGENTS.md", standing_orders(agent.get("orders", "")))
                applied["ordersHash"] = orders_hash
                save()
                if old:
                    self._delete_asset(space, old)

            wanted_skills = [s for s in agent.get("skills", []) if s in skills]
            for name in wanted_skills:
                if name not in applied["skills"]:
                    skill = skills[name]
                    applied["skills"][name] = self._create_file_asset(
                        space, "skill",
                        {"name": name, "description": skill["description"], "agent_types": ["GENERIC"]},
                        "SKILL.md", skill["content"])
                    save()
            for name in [s for s in applied["skills"] if s not in wanted_skills]:
                self._delete_asset(space, applied["skills"].pop(name))
                save()

            wanted_repos = [r for r in agent.get("repos", []) if r in repos]
            review = bool(agent.get("codeReview", True))
            if wanted_repos and not self.env.get("GITHUB_SERVICE_ID"):
                raise ApplyError("GitHub is not connected: set GITHUB_MODE=app in project.env and finish the GitHub App registration")
            for name in wanted_repos:
                link = applied["repos"].get(name)
                config = {"github": {
                    "repoName": name,
                    "repoId": repos[name]["id"],
                    "owner": self.env["GITHUB_OWNER"],
                    "ownerType": self.env.get("GITHUB_OWNER_TYPE", "user"),
                }}
                capabilities = {REVIEW: {"enabled": review}}
                if not link:
                    association = self._associate(space, self.env["GITHUB_SERVICE_ID"], config, capabilities)
                    applied["repos"][name] = {"associationId": association, "codeReview": review}
                    save()
                elif link.get("codeReview") != review:
                    self.client.update_association(agentSpaceId=space, associationId=link["associationId"],
                                                   configuration=config, capabilities=capabilities)
                    link["codeReview"] = review
                    save()
            for name in [r for r in applied["repos"] if r not in wanted_repos]:
                link = applied["repos"].pop(name)
                self._disassociate(space, link["associationId"])
                save()
        except ApplyError as exc:
            save(status="error", error=str(exc))
            raise
        except (ClientError, BotoCoreError) as exc:
            LOG.exception("apply failed for agent %s", agent["id"])
            message = _error(exc)
            save(status="error", error=message)
            raise ApplyError(message) from exc

        save(status="ready", error="")
        return {**agent, "applied": applied, "status": "ready", "error": ""}

    def _create_space(self, agent: dict[str, Any]) -> str:
        prefix = self.env["NAME_PREFIX"]
        kwargs: dict[str, Any] = {
            "name": space_name(prefix, agent),
            "description": f"Crew agent {agent['name']} ({prefix} crew room)"[:250],
            "clientToken": f"crew-{agent['id']}",
            "tags": {CREW_TAG: prefix, "crew-agent-id": agent["id"]},
        }
        if self.env.get("AGENT_LOCALE"):
            kwargs["locale"] = self.env["AGENT_LOCALE"]
        return self.client.create_agent_space(**kwargs)["agentSpace"]["agentSpaceId"]

    def _enable_operator_app(self, space: str) -> bool:
        """Lets operators open this agent in the AWS web app too. Optional:
        a failure here does not stop the agent from working."""
        try:
            self.client.enable_operator_app(agentSpaceId=space, authFlow="iam",
                                            operatorAppRoleArn=self.env["OPERATOR_ROLE_ARN"])
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] in ("ConflictException", "ValidationException"):
                LOG.warning("operator app not enabled for %s: %s", space, _error(exc))
                return True
            raise

    def _associate(self, space: str, service: str, configuration: dict[str, Any],
                   capabilities: dict[str, Any] | None = None) -> str:
        kwargs: dict[str, Any] = {"agentSpaceId": space, "serviceId": service, "configuration": configuration}
        if capabilities:
            kwargs["capabilities"] = capabilities
        return self.client.associate_service(**kwargs)["association"]["associationId"]

    def _disassociate(self, space: str, association: str) -> None:
        try:
            self.client.disassociate_service(agentSpaceId=space, associationId=association)
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ResourceNotFoundException":
                raise

    def _create_file_asset(self, space: str, kind: str, metadata: dict[str, Any], path: str, text: str) -> str:
        response = self.client.create_asset(
            agentSpaceId=space, assetType=kind, metadata=metadata,
            content={"file": {"path": path, "body": {"text": text}}},
        )
        return response["asset"]["assetId"]

    def _delete_asset(self, space: str, asset: str) -> None:
        try:
            self.client.delete_asset(agentSpaceId=space, assetId=asset)
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ResourceNotFoundException":
                raise

    def dismiss(self, agent: dict[str, Any]) -> None:
        space = (agent.get("applied") or {}).get("agentSpaceId")
        if not space:
            return
        if space == self.env.get("MAIN_AGENT_SPACE_ID"):
            raise ApplyError("the main Agent Space is managed by Terraform")
        try:
            self.client.delete_agent_space(agentSpaceId=space)
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ResourceNotFoundException":
                raise ApplyError(_error(exc)) from exc

    # --- chat --------------------------------------------------------------------

    def chat_turn(self, agent: dict[str, Any], text: str, write: Callable[[str, bool], None]) -> None:
        """Send one operator message and stream the answer through write(text, done)."""
        applied = agent.get("applied") or {}
        space = applied.get("agentSpaceId")
        if not space:
            raise ApplyError("deploy this agent before talking to it")
        execution = agent.get("chatExecutionId")
        if not execution:
            execution = self.client.create_chat(agentSpaceId=space, userType="IAM")["executionId"]
            self.store.set_fields("AGENT", agent["id"], {"chatExecutionId": execution})

        response = self.client.send_message(agentSpaceId=space, executionId=execution, content=text)
        blocks: dict[int, str] = {}
        shown: dict[int, bool] = {}
        last_flush = 0.0

        def answer() -> str:
            return "".join(blocks[i] for i in sorted(blocks) if shown.get(i, True)).strip()

        for event in response["events"]:
            if "contentBlockStart" in event:
                start = event["contentBlockStart"]
                shown[start.get("index", 0)] = (start.get("type") or "text") not in HIDDEN_BLOCKS
            elif "contentBlockDelta" in event:
                delta = event["contentBlockDelta"]
                piece = (delta.get("delta") or {}).get("textDelta", {}).get("text", "")
                if piece:
                    index = delta.get("index", 0)
                    blocks[index] = blocks.get(index, "") + piece
                    if time.monotonic() - last_flush > 1.0:
                        write(answer(), False)
                        last_flush = time.monotonic()
            elif "contentBlockStop" in event:
                stop = event["contentBlockStop"]
                index = stop.get("index", 0)
                if stop.get("text") and not blocks.get(index):
                    blocks[index] = stop["text"]
            elif "responseFailed" in event:
                failed = event["responseFailed"]
                raise ApplyError(failed.get("errorMessage") or failed.get("errorCode") or "the agent could not answer")
        write(answer() or "(no answer)", True)
