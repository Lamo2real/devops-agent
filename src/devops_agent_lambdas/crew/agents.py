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
from typing import Any, Callable

from botocore.exceptions import BotoCoreError, ClientError

from .. import accounts, channels
from ..chat import Answer, ChatFailed
from . import account_texts, vault
from .skills import knowledge_dir

LOG = logging.getLogger(__name__)

CREW_TAG = "devops-agent-crew"
REVIEW = "RELEASE_READINESS_REVIEW"
EVENT_CHANNEL = "event_channel"


def skill_digest(skill: dict[str, Any]) -> str:
    """Changes whenever the uploaded skill would: the agent then needs a redeploy."""
    return hashlib.sha256(f"{skill['description']}\n{skill['content']}".encode()).hexdigest()


def standing_orders(orders: str) -> str:
    base = knowledge_dir() / "AGENTS.md"
    text = base.read_text(encoding="utf-8") if base.exists() else "# Standing instructions\n"
    if orders.strip():
        text += "\n\n## Orders from your operator\n\n" + orders.strip() + "\n"
    return text


def orders_digest(orders: str) -> str:
    """Changes whenever the agent's AGENTS.md would: the agent then needs a redeploy."""
    return hashlib.sha256(standing_orders(orders).encode()).hexdigest()


def tools_digest(names: list[str]) -> str:
    """Changes whenever the list of tools an agent may read on one server does."""
    return hashlib.sha256("\n".join(sorted(names)).encode()).hexdigest()


def space_name(prefix: str, agent: dict[str, Any]) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", agent["name"].lower()).strip("-")[:16] or "agent"
    return f"{prefix}-{slug}-{agent['id'][:6]}"[:64]


class ApplyError(Exception):
    pass


GITHUB_NOT_CONNECTED = "Projects can't be linked until your admin connects GitHub."
GITHUB_BY_TOKEN = "GitHub is connected with a token. Agents need the GitHub app. Ask your admin to set GITHUB_MODE=app."
GITHUB_UNKNOWN = "We could not look at your GitHub connection just now. Try again."
GITHUB_KEPT = 60  # seconds an answer of ListServices about GitHub is used again
# What AWS says when it cannot see the repository. Busy, not allowed or full mean something else, and so does
# an answer that names another part of the link: an Agent Space or a connection that was deleted in AWS.
NOT_VISIBLE = {"ValidationException", "InvalidParameterException", "ResourceNotFoundException"}
OTHER_PART = re.compile(r"agent[\s_-]?space|service[\s_-]?id|\bservice\b[^.]*\bnot (?:found|exist)|association", re.IGNORECASE)
# A workspace that is gone may answer that we are not allowed: our rights depend on a tag on it.
MAYBE_GONE = {"ResourceNotFoundException", "AccessDeniedException"}
SPACE_GONE = "The workspace of this agent was deleted in AWS. Remove this agent here, then add a new one."
REPLACED = "AWS dropped the agent's link to your main account when this one was added. We made that link again. Press Save changes on the agent to get the text for your AWS admin once more."
NOT_USABLE = "AWS cannot use the access in that account. Run the text for that account again."
STILL_LINKED = "The agent can still read this account. Press Save changes on the agent to try again."
NO_ANSWER = "No answer this time. Try asking another way."


def _error(exc: Exception) -> str:
    if isinstance(exc, ClientError):
        err = exc.response.get("Error", {})
        return f"{err.get('Code', 'Error')}: {err.get('Message', '')}".strip(": ")
    return str(exc) or exc.__class__.__name__


def not_visible(repo: str) -> str:
    return f"AWS cannot see {repo} on GitHub. Ask your GitHub owner to add it to the AWS app."


class Crew:
    """Talks to the AWS DevOps Agent API for the agents on the board."""

    def __init__(self, client: Any, store: Any, env: dict[str, str] | None = None, chat_client: Any = None, *,
                 secrets: Any):
        self.client = client
        self.chat_client = chat_client or client
        self.store = store
        self.secrets = secrets
        self.env = env if env is not None else dict(os.environ)
        self._cache: dict[str, Any] = {}

    # --- apply -------------------------------------------------------------------

    def apply(self, agent: dict[str, Any], repos: dict[str, dict[str, Any]], skills: dict[str, dict[str, str]]) -> dict[str, Any]:
        """Bring the agent's Agent Space in line with its loadout. Returns the
        updated record; raises ApplyError (after saving progress) on failure.

        Every step is recorded as soon as it succeeds. Creates are idempotent
        (client tokens for assets, a lookup for associations and AGENTS.md), so an
        apply cut off between a create and its save does not create twice. Ids are
        forgotten only after their delete succeeded."""
        applied: dict[str, Any] = dict(agent.get("applied") or {})
        applied.setdefault("repos", {})
        applied.setdefault("skills", {})
        applied.setdefault("staleAssets", [])
        # Older records kept a bare asset id per skill.
        applied["skills"] = {k: (v if isinstance(v, dict) else {"assetId": v, "hash": ""}) for k, v in applied["skills"].items()}
        found: dict[str, list[dict[str, Any]]] = {}

        def save(**extra: Any) -> None:
            self.store.set_fields("AGENT", agent["id"], {"applied": applied, **extra})

        def token(kind: str, name: str, digest: str) -> str:
            # Stable while a step is retried, new after changed orders, a delete or a finished apply.
            return f"crew-{agent['id']}-{applied.get('gen', 0)}-{kind}-{name}-{digest[:12]}"[:128]

        def retire(asset: str) -> None:
            applied["staleAssets"].append(asset)
            save()

        try:
            space = applied.get("agentSpaceId")
            if not space:
                space = self._create_space(agent)
                applied["agentSpaceId"] = space
                found["all"] = []  # a new space has no associations to look up
                save()
            if not applied.get("operatorApp"):
                url = self._enable_operator_app(space)
                if url is not None:
                    applied.update(operatorApp=True, operatorAppUrl=url)
                    save()
            elif not applied.get("operatorAppUrl"):  # an agent from before the address was kept
                applied["operatorAppUrl"] = self._operator_app_url(space)

            existing = self._finder(space, found)

            if not applied.get("monitorAssociationId"):
                applied["monitorAssociationId"] = existing(
                    "aws", lambda c: (c.get("aws") or {}).get("accountId") == self.env["ACCOUNT_ID"]
                ) or self._associate(space, "aws", self._main_account())
                save()

            orders = standing_orders(agent.get("orders", ""))
            orders_hash = orders_digest(agent.get("orders", ""))
            if applied.get("ordersHash") != orders_hash:
                applied["ordersAssetId"] = self._put_orders(
                    space, applied.get("ordersAssetId"), orders, token("orders", "agents", orders_hash))
                applied["ordersHash"] = orders_hash
                applied["gen"] = applied.get("gen", 0) + 1
                save()

            wanted_skills = [s for s in agent.get("skills", []) if s in skills]
            for name in wanted_skills:
                skill = skills[name]
                digest = skill_digest(skill)
                have = applied["skills"].get(name)
                if have and have.get("hash") == digest:
                    continue
                applied["skills"][name] = {
                    "assetId": self._create_file_asset(
                        space, "skill",
                        {"name": name, "description": skill["description"], "agent_types": ["GENERIC"]},
                        "SKILL.md", skill["content"], token("skill", name, digest)),
                    "hash": digest,
                }
                save()
                if have:  # the skill's text changed: the new version replaced the old
                    retire(have["assetId"])
            for name in [s for s in applied["skills"] if s not in wanted_skills]:
                retire(applied["skills"].pop(name)["assetId"])

            # Old assets go last, and an id is dropped only once its delete succeeded.
            for asset in list(applied["staleAssets"]):
                self._delete_asset(space, asset)
                applied["staleAssets"].remove(asset)
                applied["gen"] = applied.get("gen", 0) + 1
                save()

            wanted_repos = [r for r in agent.get("repos", []) if r in repos]
            review = bool(agent.get("codeReview", True))
            github_service = ""
            if wanted_repos:
                look = self.github_service()
                if not look["serviceId"]:
                    raise ApplyError(self.github_refusal(look))
                github_service = look["serviceId"]
            for name in wanted_repos:
                link = applied["repos"].get(name)
                repo_id = str(repos[name]["id"])
                config = {"github": {
                    "repoName": name,
                    "repoId": repo_id,
                    "owner": self.env["GITHUB_OWNER"],
                    "ownerType": self.env.get("GITHUB_OWNER_TYPE", "user"),
                }}
                capabilities = {REVIEW: {"enabled": review}}
                made_for = self._made_for(github_service)
                now = self._association(space, link["associationId"]) if link else None
                if link and (not now or now["serviceId"] != github_service):
                    # Removed in AWS, or left from an earlier registration of GitHub: it is made again. The
                    # record stays until then: the agent keeps its alarms, and a failed try is repeated.
                    if now:
                        self._disassociate(space, link["associationId"])
                    link = None
                if not link:
                    association = existing(
                        github_service, lambda c: str((c.get("github") or {}).get("repoId")) == repo_id)
                    if association:  # created by an apply that stopped before saving it
                        self.client.update_association(agentSpaceId=space, associationId=association,
                                                       configuration=config, capabilities=capabilities)
                    else:
                        try:
                            association = self._associate(space, github_service, config, capabilities)
                        except ClientError as exc:
                            if exc.response["Error"]["Code"] not in NOT_VISIBLE or OTHER_PART.search(exc.response["Error"].get("Message") or ""):
                                raise
                            LOG.warning("AWS did not link %s: %s", name, _error(exc))
                            save(errorDetail=_error(exc))
                            raise ApplyError(not_visible(name)) from exc
                    applied["repos"][name] = {"associationId": association, "codeReview": review, "madeFor": made_for}
                    save()
                elif link.get("codeReview") != review or self._other_owner(now, config):
                    self.client.update_association(agentSpaceId=space, associationId=link["associationId"],
                                                   configuration=config, capabilities=capabilities)
                    link.update(codeReview=review, madeFor=made_for)
                    save()
                else:
                    link["madeFor"] = made_for  # records from before this was kept
            for name in [r for r in applied["repos"] if r not in wanted_repos]:
                association = applied["repos"][name]["associationId"]
                # A renamed repository keeps its association under the new name.
                if not any(r != name and link["associationId"] == association for r, link in applied["repos"].items()):
                    self._disassociate(space, association)
                applied["repos"].pop(name)
                save()

            # The agent posts its own findings in its project's Slack channels.
            # Optional, like the operator app: a Slack problem never fails the deploy.
            try:
                self._link_slack(space, agent, applied, repos, wanted_repos, existing, save)
            except (ClientError, BotoCoreError, ApplyError):
                LOG.warning("agent %s: Slack link not changed", agent.get("name"), exc_info=True)

            # Other tools it may read. Optional too: what went wrong stays on the tool.
            try:
                self._link_tools(space, agent, applied, existing, save)
            except (ClientError, BotoCoreError):
                LOG.warning("agent %s: tools not changed", agent.get("name"), exc_info=True)

            # Which extra AWS accounts it may read. An admin makes those links (accounts.py); here
            # they are looked at, and the ones nobody wants any more are taken away.
            if "accounts" in agent or accounts.links(agent):
                try:
                    self._sort_accounts(agent, applied, save, again=True)
                except (ClientError, BotoCoreError):
                    LOG.warning("agent %s: links to other accounts not looked at", agent.get("name"), exc_info=True)

            # Failed GitHub Actions runs reach the agent through its webhook. Optional
            # too: without it the agent works, and the next Save tries again.
            if not applied.get("webhook"):
                try:
                    self._add_webhook(space, agent, applied, existing, save)
                except (ClientError, BotoCoreError):
                    LOG.warning("agent %s: no webhook for GitHub Actions yet", agent.get("name"), exc_info=True)
        except ApplyError as exc:
            save(status="error", error=str(exc))
            raise
        except (ClientError, BotoCoreError) as exc:
            LOG.exception("apply failed for agent %s", agent["id"])
            message = SPACE_GONE if self._space_gone(applied.get("agentSpaceId"), exc) else _error(exc)
            save(status="error", error=message, errorDetail=_error(exc))
            raise ApplyError(message) from exc

        applied["gen"] = applied.get("gen", 0) + 1
        save(status="ready", error="")
        return {**agent, "applied": applied, "status": "ready", "error": ""}

    def relink_slack(self, agent: dict[str, Any], repos: dict[str, dict[str, Any]]) -> dict[str, Any]:
        """Make only the agent's own Slack links follow its project's channels, leaving the rest of its
        deploy and its status alone. Returns what is applied now; raises ClientError or BotoCoreError."""
        applied: dict[str, Any] = dict(agent.get("applied") or {})
        space = applied["agentSpaceId"]

        def save() -> None:
            self.store.set_fields("AGENT", agent["id"], {"applied": applied})

        wanted_repos = [r for r in agent.get("repos", []) if r in repos]
        self._link_slack(space, agent, applied, repos, wanted_repos, self._finder(space, {}), save)
        return applied

    def slack_statuses(self, applied: dict[str, Any], again: bool = False) -> dict[str, str]:
        """What AWS says now about the agent's Slack links, by association id. A valid one is asked about only again."""
        asked = [link["associationId"] for link in channels.slack_links(applied).values() if again or link.get("status") != "valid"]
        return {i: self.client.get_association(agentSpaceId=applied["agentSpaceId"], associationId=i)["association"].get("status", "") for i in asked}

    def relink_tools(self, agent: dict[str, Any]) -> dict[str, dict[str, Any]]:
        """Bring only the agent's other tools in line, leaving the rest of its deploy alone. Returns what
        is linked now (applied.tools); a tool that could not be changed says so in its state."""
        applied: dict[str, Any] = dict(agent.get("applied") or {})
        space = applied["agentSpaceId"]

        def save() -> None:
            self.store.set_fields("AGENT", agent["id"], {"applied": applied})

        self._link_tools(space, agent, applied, self._finder(space, {}), save)
        return applied["tools"]

    def _main_account(self) -> dict[str, Any]:
        return {"aws": {"assumableRoleArn": self.env["AGENTSPACE_ROLE_ARN"], "accountId": self.env["ACCOUNT_ID"], "accountType": "monitor"}}

    def accounts_state(self, agent: dict[str, Any]) -> dict[str, Any]:
        """The agent, with what AWS now says about its links to other accounts stored on it. The caller holds
        the agent (applying), and gets ClientError or BotoCoreError when AWS does not answer."""
        applied = dict(agent.get("applied") or {})

        def save() -> None:
            self.store.set_fields("AGENT", agent["id"], {"applied": applied})
        try:
            self._sort_accounts(agent, applied, save)
        except ClientError as exc:
            if not self._space_gone(applied.get("agentSpaceId"), exc):
                raise
            # A workspace that is gone reads nothing: no link is left, and the accounts it should read say why.
            before = applied.get("accounts")
            now = {a: {"associationId": "", "state": accounts.FAILED, "problem": SPACE_GONE} for a in accounts.wanted(agent)}
            if now != before:
                if any(link.get("associationId") for link in (before or {}).values()):
                    applied["outsideUntil"] = int(time.time())
                applied["accounts"] = now
                save()
        return {**agent, "applied": applied}

    def accounts_in_line(self, agent: dict[str, Any]) -> bool:
        """Is what we stored about its links to other accounts what AWS says, with nothing to take away or to make
        again? Only looks, so nobody has to hold the agent. Raises as accounts_state does."""
        applied = agent.get("applied") or {}
        try:
            listed = self._list_associations(applied["agentSpaceId"])
        except ClientError as exc:
            if self._space_gone(applied["agentSpaceId"], exc):
                return False  # accounts_state stores that
            raise
        extra, main, wanted = self._extra_accounts(listed), self._main_link(listed), accounts.wanted(agent)
        before = applied.get("accounts")
        return bool(main and main == applied.get("monitorAssociationId") and before is not None and not set(extra) - set(wanted)
                    and self._links_now(wanted, extra, before) == before)

    def _main_link(self, listed: list[dict[str, Any]]) -> str:
        return next((a["associationId"] for a in listed
                     if ((a.get("configuration") or {}).get("aws") or {}).get("accountId") == self.env["ACCOUNT_ID"]), "")

    @staticmethod
    def _links_now(wanted: list[str], extra: dict[str, dict[str, Any]], known: dict[str, Any], lost: bool = False) -> dict[str, dict[str, Any]]:
        """What to store about the accounts an agent wants. One that is not in it waits for an admin."""
        now: dict[str, dict[str, Any]] = {}
        for account in wanted:
            link, had = extra.get(account), known.get(account) or {}
            if lost and had.get("state") != accounts.LINKED:
                now[account] = {"associationId": "", "state": accounts.FAILED, "problem": REPLACED}
            elif not link:
                if had.get("state") == accounts.FAILED:
                    now[account] = {**had, "associationId": ""}
            elif link.get("status") == "invalid":
                now[account] = {"associationId": link["associationId"], "state": accounts.FAILED, "problem": NOT_USABLE}
            elif link.get("status") != "pending-confirmation":
                now[account] = {"associationId": link["associationId"], "state": accounts.LINKED, "problem": ""}
        return now

    def _sort_accounts(self, agent: dict[str, Any], applied: dict[str, Any], save: Callable[[], None], again: bool = False) -> None:
        """Never makes a link to another account: AWS would ask for the right to pass every role. An admin does
        that, with a text from account_texts.link. again: a link that failed may be tried once more."""
        space, wanted = applied["agentSpaceId"], accounts.wanted(agent)
        before = {a: dict(link) for a, link in (applied.get("accounts") or {}).items()}
        known = {a: link for a, link in before.items() if not (again and link["state"] == accounts.FAILED and not link.get("associationId"))}
        listed = self._list_associations(space)
        extra = self._extra_accounts(listed)
        main = self._main_link(listed)
        lost = not main and bool(applied.get("monitorAssociationId"))
        if lost:  # the admin's text may have replaced it: without it the agent sees nothing
            LOG.error("agent %s: its link to the main account was gone, so it is made again", agent.get("name"))
            main = self._associate(space, "aws", self._main_account())
        if main and main != applied.get("monitorAssociationId"):
            applied["monitorAssociationId"] = main
            save()
        now = self._links_now(wanted, extra, known, lost)
        unlinked = False
        for account, link in extra.items():
            if account in wanted:
                continue
            try:
                self._disassociate(space, link["associationId"])  # only from _extra_accounts: never the main account's
            except (ClientError, BotoCoreError):
                LOG.warning("agent %s: could not be unlinked from another account", agent.get("name"), exc_info=True)
                now[account] = {"associationId": link["associationId"], "state": accounts.FAILED, "problem": STILL_LINKED}
            else:
                unlinked = True
        gone = unlinked or any(link.get("associationId") and a not in now for a, link in before.items())
        if gone or now != before or "accounts" not in applied:
            if gone:
                applied["outsideUntil"] = int(time.time())
            applied["accounts"] = now
            save()

    def _extra_accounts(self, listed: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        """The associations with our own role in another account, by account. One that AWS or an admin made for
        something else, and the link to the main account, are never among them."""
        out = {}
        partition = self.env["AGENTSPACE_ROLE_ARN"].split(":")[1]
        for assoc in listed:
            config = assoc.get("configuration") or {}
            source = config.get("sourceAws") or {}
            account = str(source.get("accountId") or "")
            if "aws" not in config and accounts.ID.fullmatch(account) and account != self.env["ACCOUNT_ID"] \
                    and source.get("assumableRoleArn") == account_texts.role_arn(partition, account, self.env["NAME_PREFIX"]):
                out[account] = assoc
        return out

    def _finder(self, space: str, found: dict[str, list[dict[str, Any]]]) -> Callable[..., str | None]:
        """Looks up an association of the space, listing them once (into found["all"])."""
        def existing(service: str, match: Callable[[dict[str, Any]], bool], but: set[str] = frozenset()) -> str | None:
            if "all" not in found:
                found["all"] = self._list_associations(space)
            for assoc in found["all"]:
                if assoc.get("serviceId") == service and assoc["associationId"] not in but and match(assoc.get("configuration") or {}):
                    return assoc["associationId"]
            return None
        return existing

    def _space_gone(self, space: str | None, exc: Exception) -> bool:
        """Was this error AWS's answer about a workspace that somebody deleted there?"""
        if not space or not isinstance(exc, ClientError) or exc.response["Error"]["Code"] not in MAYBE_GONE:
            return False
        try:
            self.client.get_agent_space(agentSpaceId=space)
        except ClientError as answer:
            return answer.response["Error"]["Code"] == "ResourceNotFoundException"
        except BotoCoreError:
            pass
        return False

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

    def _link_slack(self, space: str, agent: dict[str, Any], applied: dict[str, Any], repos: dict[str, Any],
                    wanted_repos: list[str], existing: Callable[..., str | None], save: Callable[..., None]) -> None:
        """One link for each Slack channel its project uses, kept in applied["slackLinks"]."""
        wanted = list(dict.fromkeys(c for r in wanted_repos for c in channels.slack_channels(repos[r])))
        slack = self._slack_service() if wanted else None
        off = bool(wanted and not slack)  # an optional step the admin has not done: nothing to try again here
        links = channels.slack_links(applied)

        def store(**flags: bool) -> None:
            applied.pop("slack", None)  # the one link of older records
            applied["slackLinks"] = links
            for flag, on in flags.items():
                applied.update({flag: True}) if on else applied.pop(flag, None)
            save()

        if off != bool(applied.get("slackOff")):
            store(slackOff=off)
        if off:
            return  # what is linked now may work again once Slack is registered
        if len(wanted) < 2 and applied.get("slackOne"):
            store(slackOne=False)  # with a second channel again, AWS is asked again
        removed: set[str] = set()
        for channel in [c for c in wanted if (links.get(c) or {}).get("status") == "invalid"]:
            self._disassociate(space, links[channel]["associationId"])  # AWS says it does not work: make a new one
            removed.add(links.pop(channel)["associationId"])
            store()
        for channel in wanted:
            if channel in links:
                continue
            if applied.get("slackOne") and any(c in links for c in wanted):
                break  # AWS keeps one link per agent, and it has a channel
            config = self._slack_config(slack, channel)
            # A link to a channel that is not used any more moves. So does one that an apply cut off before saving
            # it left behind: AWS knows it, we do not.
            unused = next((c for c in links if c not in wanted), "")
            ours = {link["associationId"] for link in links.values()}
            left = None if unused else self._slack_left(existing, slack["serviceId"], channel, ours | removed)
            association = links[unused]["associationId"] if unused else left
            kept = next((c for c in wanted if c in links), "")
            link = self._moved(space, association, config) if association else None
            if not link:
                try:
                    link = self._new_association(space, slack["serviceId"], config)
                except ClientError as exc:
                    if not kept or exc.response["Error"]["Code"] != "ConflictException":
                        raise
                    store(slackOne=True)
                    break
                if kept and self._replaced(space, links[kept]["associationId"], link["associationId"]):
                    back = self._moved(space, link["associationId"], self._slack_config(slack, kept)) or link
                    links[kept] = {"associationId": link["associationId"], "status": back.get("status", "")}
                    store(slackOne=True)
                    break
            links.pop(unused, None)
            links[channel] = {"associationId": link["associationId"], "status": link.get("status", "")}
            store()
        for channel in [c for c in links if c not in wanted]:
            self._disassociate(space, links[channel]["associationId"])
            links.pop(channel)
            store()

    @staticmethod
    def _slack_config(slack: dict[str, str], channel: str) -> dict[str, Any]:
        return {"slack": {
            "workspaceId": slack["teamId"], "workspaceName": slack["teamName"],
            "transmissionTarget": {"opsOncallTarget": {"channelId": channel}},
        }}

    @staticmethod
    def _slack_left(existing: Callable[..., str | None], service: str, channel: str, ours: set[str]) -> str | None:
        """An association AWS has and we do not know: the one to this channel, else any other to Slack."""
        def target(c: dict[str, Any]) -> str:
            return (((c.get("slack") or {}).get("transmissionTarget") or {}).get("opsOncallTarget") or {}).get("channelId", "")
        for match in (lambda c: target(c) == channel, lambda c: "slack" in c):
            found = existing(service, match, ours)
            if found:
                return found
        return None

    def _moved(self, space: str, association: str, config: dict[str, Any]) -> dict[str, Any] | None:
        """The link after it was pointed at another channel; None when it was removed outside the app."""
        try:
            return self.client.update_association(agentSpaceId=space, associationId=association, configuration=config)["association"]
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ResourceNotFoundException":
                raise
            return None

    def _replaced(self, space: str, before: str, now: str) -> bool:
        """Did the new link take the place of the one before? AWS says a new association "overwrites the existing
        association of the same service", and not whether that holds for a second Slack channel."""
        return before == now or before not in {a["associationId"] for a in self._list_associations(space)}

    def _add_webhook(self, space: str, agent: dict[str, Any], applied: dict[str, Any],
                     existing: Callable[..., str | None], save: Callable[..., None]) -> None:
        """Give the agent a webhook and keep its secret, which AWS shows only once."""
        left = existing(EVENT_CHANNEL, lambda c: True)
        if left:  # made by an apply that stopped before saving it: its secret is lost
            self._disassociate(space, left)
        response = self.client.associate_service(agentSpaceId=space, serviceId=EVENT_CHANNEL,
                                                 configuration={"eventChannel": {}})
        association = response["association"]["associationId"]
        hook = response.get("webhook") or {}
        kind = hook.get("webhookType") or "hmac"
        missing = [field for field in ("webhookUrl", "webhookSecret") if not hook.get(field)]
        if missing or kind != "hmac":  # AWS promises none of these fields, and the relay signs with HMAC only
            LOG.warning("agent %s: AWS gave no usable webhook (type %s, missing: %s)",
                        agent.get("name"), kind, ", ".join(missing) or "nothing")
            self._disassociate(space, association)
            return
        prefix = self.env["NAME_PREFIX"]
        vault.save(self.secrets, vault.agent_webhook_name(prefix, agent["id"]), hook["webhookSecret"], {CREW_TAG: prefix})
        applied["webhook"] = {"associationId": association, "webhookId": hook.get("webhookId", ""),
                              "url": hook["webhookUrl"]}
        save()

    def github_service(self, fresh: bool = False) -> dict[str, Any]:
        """The GitHub app registered in AWS DevOps Agent for this crew room's owner:

            {serviceId: "" or the id, state, others: [owners it is connected to instead]}

        state: connected | none | other-owner | token (a token cannot be used by the agents here) |
        no-owner (GITHUB_OWNER is empty) | unknown (AWS did not answer)."""
        def look(state: str, service: str = "", others: list[str] | None = None) -> dict[str, Any]:
            return {"state": state, "serviceId": service, "others": others or []}

        if self.env.get("GITHUB_SERVICE_ID"):
            return look("connected", self.env["GITHUB_SERVICE_ID"])
        if self.env.get("GITHUB_MODE") == "token":
            return look("token")
        owner = self.env.get("GITHUB_OWNER", "")
        if not owner:
            return look("no-owner")
        kept = self._cache.get("github")
        if kept and not fresh and time.monotonic() < kept[0]:
            return kept[1]
        others: list[str] = []
        kwargs: dict[str, Any] = {"filterServiceType": "github"}
        found = None
        try:
            while not found:
                page = self.client.list_services(**kwargs)
                for svc in page.get("services", []):
                    details = (svc.get("additionalServiceDetails") or {}).get("github") or {}
                    if svc.get("serviceType") != "github" or not details.get("owner") or details.get("targetUrl"):
                        continue  # targetUrl: a GitHub Enterprise Server
                    if details["owner"].lower() == owner.lower():
                        found = look("connected", svc["serviceId"])
                        break
                    others.append(details["owner"])
                if not page.get("nextToken"):
                    break
                kwargs["nextToken"] = page["nextToken"]
        except (ClientError, BotoCoreError):
            LOG.warning("could not read which GitHub is connected", exc_info=True)
            return look("unknown")
        answer = found or look("other-owner" if others else "none", others=sorted(set(others)))
        self._cache["github"] = (time.monotonic() + GITHUB_KEPT, answer)
        return answer

    def github_refusal(self, look: dict[str, Any]) -> str:
        """Why no project can be linked, for a person."""
        if look["state"] == "other-owner":
            return f"GitHub is connected, but to {', '.join(look['others'])}. This crew room is set up for {self.env['GITHUB_OWNER']}."
        return {"token": GITHUB_BY_TOKEN, "unknown": GITHUB_UNKNOWN}.get(look["state"], GITHUB_NOT_CONNECTED)
    def _link_tools(self, space: str, agent: dict[str, Any], applied: dict[str, Any],
                    existing: Callable[..., str | None], save: Callable[..., None]) -> None:
        """Link the tool servers this agent uses, each with only its tools that read (TOOL rows, tools.py).
        One that fails does not stop the others."""
        linked = applied.setdefault("tools", {})
        if not linked and not agent.get("tools"):
            return
        rows = {row["sk"]: row for row in self.store.list("TOOL")}
        wanted = [t for t in agent.get("tools", []) if rows.get(t, {}).get("tools")]
        for service in [t for t in linked if t not in wanted]:  # first what it may not read any more
            association = linked[service].get("associationId") or existing(service, lambda c: True)
            try:
                if association:
                    self._disassociate(space, association)
            except (ClientError, BotoCoreError) as exc:
                LOG.warning("agent %s: a tool server could not be taken off (%s)", agent.get("name"), type(exc).__name__)
                linked[service] = {**linked[service], "state": "stuck"}
            else:
                linked.pop(service)
                applied["outsideUntil"] = int(time.time())  # an investigation from before may have read it (accounts.outside)
            save()
        for service in wanted:
            names = sorted(t["name"] for t in rows[service]["tools"])
            digest = tools_digest(names)
            have = linked.get(service) or {}
            if have.get("hash") == digest and have.get("state") == "valid":
                continue
            # Every tool is sent with its class: AWS asks for it, and none that writes is ever in the list.
            config = {"mcpserver": {"tools": names, "toolDetails": [
                {"name": name, "toolClassification": "READ_ONLY"} for name in names]}}
            # On record before the call, so that its fixes wait for a person whatever becomes of the answer.
            linked[service] = {"associationId": have.get("associationId", ""), "state": "failed", "hash": ""}
            save()
            try:
                link = self._new_association(space, service, config)  # replaces the one it may have
            except (ClientError, BotoCoreError) as exc:
                LOG.warning("agent %s: a tool server could not be linked (%s)", agent.get("name"), _error(exc)
                            if isinstance(exc, ClientError) else type(exc).__name__)
                continue
            linked[service] = {"associationId": link["associationId"], "state": link.get("status") or "valid", "hash": digest}
            save()

    def _slack_service(self) -> dict[str, str] | None:
        """The Slack workspace registered in AWS DevOps Agent (console, once), or None.
        Only a found one is kept: the admin may register Slack while this container lives."""
        if not self._cache.get("slack"):
            found = None
            kwargs: dict[str, Any] = {"filterServiceType": "slack"}
            while not found:
                page = self.client.list_services(**kwargs)
                for svc in page.get("services", []):
                    details = (svc.get("additionalServiceDetails") or {}).get("slack") or {}
                    if details.get("teamId"):
                        found = {"serviceId": svc["serviceId"], "teamId": details["teamId"],
                                 "teamName": details.get("teamName") or details["teamId"]}
                        break
                if not page.get("nextToken"):
                    break
                kwargs["nextToken"] = page["nextToken"]
            self._cache["slack"] = found
        return self._cache["slack"]

    def _enable_operator_app(self, space: str) -> str | None:
        """Lets operators open this agent in the AWS web app too. Returns its address ("" when
        AWS gives none), or None: a failure here does not stop the agent from working."""
        try:
            return self.client.enable_operator_app(agentSpaceId=space, authFlow="iam",
                                                   operatorAppRoleArn=self.env["OPERATOR_ROLE_ARN"]).get("operatorAppUrl") or ""
        except ClientError as exc:
            code = exc.response["Error"]["Code"]
            if code == "ConflictException":  # already enabled
                return self._operator_app_url(space)
            if code == "ValidationException":  # retried on the next deploy
                LOG.warning("operator app not enabled for %s: %s", space, _error(exc))
                return None
            raise

    def _operator_app_url(self, space: str) -> str:
        try:
            return self.client.get_operator_app(agentSpaceId=space).get("operatorAppUrl") or ""
        except (ClientError, BotoCoreError):
            LOG.warning("no address of the operator app of %s", space, exc_info=True)
            return ""

    def _associate(self, space: str, service: str, configuration: dict[str, Any],
                   capabilities: dict[str, Any] | None = None) -> str:
        return self._new_association(space, service, configuration, capabilities)["associationId"]

    def _new_association(self, space: str, service: str, configuration: dict[str, Any],
                         capabilities: dict[str, Any] | None = None) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"agentSpaceId": space, "serviceId": service, "configuration": configuration}
        if capabilities:
            kwargs["capabilities"] = capabilities
        return self.client.associate_service(**kwargs)["association"]

    def _list_associations(self, space: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {"agentSpaceId": space}
        while True:
            page = self.client.list_associations(**kwargs)
            out.extend(page.get("associations", []))
            if not page.get("nextToken"):
                return out
            kwargs["nextToken"] = page["nextToken"]

    def _association(self, space: str, association: str) -> dict[str, Any] | None:
        """This link as AWS has it, or None when it is not there any more."""
        try:
            return self.client.get_association(agentSpaceId=space, associationId=association)["association"]
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ResourceNotFoundException":
                raise
            return None

    def _made_for(self, service: str) -> str:
        return f"{service} {self.env.get('GITHUB_OWNER', '').lower()} {self.env.get('GITHUB_OWNER_TYPE', 'user')}"

    def stale_repos(self, applied: dict[str, Any]) -> list[str]:
        """The projects whose link was made for another registration or owner of GitHub: the next save renews
        it. Asks AWS nothing, and says nothing while it does not know which registration is used now."""
        service = self.env.get("GITHUB_SERVICE_ID") or (self._cache.get("github") or (0, {}))[1].get("serviceId")
        if not service:
            return []
        return sorted(name for name, link in (applied.get("repos") or {}).items()
                      if isinstance(link, dict) and link.get("madeFor") not in (None, self._made_for(service)))

    @staticmethod
    def _other_owner(association: dict[str, Any], config: dict[str, Any]) -> bool:
        """Does the link still name an earlier owner? AWS does not follow a new name on GitHub by itself."""
        have, want = association["configuration"].get("github") or {}, config["github"]
        return (have.get("owner", "").lower(), have.get("ownerType")) != (want["owner"].lower(), want["ownerType"])

    def _disassociate(self, space: str, association: str) -> None:
        try:
            self.client.disassociate_service(agentSpaceId=space, associationId=association)
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ResourceNotFoundException":
                raise

    def _put_orders(self, space: str, asset: str | None, text: str, client_token: str) -> str:
        """Write the agent's AGENTS.md and return its asset id. AWS allows only one per
        agent, so the one it has is updated; a new one is made only when there is none."""
        if asset and self._update_file_asset(space, asset, "AGENTS.md", text, client_token):
            return asset
        left = self._find_orders(space)  # made by an apply that stopped before saving it
        if left and self._update_file_asset(space, left, "AGENTS.md", text, client_token):
            return left
        return self._create_file_asset(space, "agents_md", {"agent_type": "GENERIC"}, "AGENTS.md", text, client_token)

    def _find_orders(self, space: str) -> str | None:
        kwargs: dict[str, Any] = {"agentSpaceId": space, "assetType": "agents_md"}
        while True:
            page = self.client.list_assets(**kwargs)
            for asset in page["items"]:
                if (asset.get("metadata") or {}).get("agent_type", "GENERIC") == "GENERIC":
                    return asset["assetId"]
            if not page.get("nextToken"):
                return None
            kwargs["nextToken"] = page["nextToken"]

    def _update_file_asset(self, space: str, asset: str, path: str, text: str, client_token: str) -> bool:
        """False when the asset is gone (deleted outside the app)."""
        try:
            self.client.update_asset(agentSpaceId=space, assetId=asset,
                                     content={"file": {"path": path, "body": {"text": text}}}, clientToken=client_token)
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ResourceNotFoundException":
                raise
            return False

    def _create_file_asset(self, space: str, kind: str, metadata: dict[str, Any], path: str, text: str,
                           client_token: str) -> str:
        response = self.client.create_asset(
            agentSpaceId=space, assetType=kind, metadata=metadata,
            content={"file": {"path": path, "body": {"text": text}}}, clientToken=client_token,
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
            if exc.response["Error"]["Code"] != "ResourceNotFoundException" and not self._space_gone(space, exc):
                raise ApplyError(_error(exc)) from exc
        except BotoCoreError as exc:
            raise ApplyError(_error(exc)) from exc
        # A secret left behind signs nothing once the space is gone, and
        # scripts/destroy.sh deletes it: never keep an agent for it.
        try:
            vault.forget(self.secrets, vault.agent_webhook_name(self.env["NAME_PREFIX"], agent["id"]))
        except (ClientError, BotoCoreError):
            LOG.warning("agent %s: webhook secret not deleted", agent.get("name"), exc_info=True)

    # --- chat --------------------------------------------------------------------

    def chat_turn(self, agent: dict[str, Any], text: str, write: Callable[[str, bool], None],
                  forgot: Callable[[], None] = lambda: None) -> None:
        """Send one operator message and stream the answer through write(text, done). forgot() is called
        when the conversation had ended at AWS, so the agent does not know the earlier messages."""
        applied = agent.get("applied") or {}
        space = applied.get("agentSpaceId")
        if not space:
            raise ApplyError("Start this agent first, then you can chat.")
        stored = agent.get("chatExecutionId")
        execution = stored or self._open_chat(space)
        try:
            response = self.chat_client.send_message(agentSpaceId=space, executionId=execution, content=text)
        except ClientError as exc:
            if not stored or exc.response["Error"]["Code"] != "ResourceNotFoundException":
                raise
            # AWS expired or deleted the conversation before reading the message,
            # so it is safe to send once more in a new one.
            LOG.info("agent %s: conversation %s is gone (%s), starting a new one", agent["id"], stored, _error(exc))
            execution = self._open_chat(space)
            forgot()
            response = self.chat_client.send_message(agentSpaceId=space, executionId=execution, content=text)
        if execution != stored:
            self.store.set_fields("AGENT", agent["id"], {"chatExecutionId": execution})
        answer = Answer()
        last_flush = 0.0
        for event in response["events"]:
            if answer.add(event) and time.monotonic() - last_flush > 1.0:
                write(answer.text(), False)
                last_flush = time.monotonic()
        LOG.info("agent %s: answer blocks %s", agent["id"], answer.shape())
        write(answer.text(self._chat_title(space, execution)) or NO_ANSWER, True)

    def _chat_title(self, space: str, execution: str) -> str:
        """The title AWS gives the conversation, so the answer can leave it out."""
        try:
            return self.chat_client.get_chat(agentSpaceId=space, executionId=execution).get("summary") or ""
        except (ClientError, BotoCoreError) as exc:
            # The answer is already complete; without the title it may only end with it.
            LOG.warning("conversation %s: no title (%s)", execution, _error(exc))
            return ""

    def _open_chat(self, space: str) -> str:
        return self.chat_client.create_chat(agentSpaceId=space, userType="IAM")["executionId"]
